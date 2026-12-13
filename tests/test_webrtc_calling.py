"""Automated test suite for WebRTC calling backend:
- DB-backed signaling concurrency (zero race conditions / lost ICE candidates)
- Authentication & cross-company authorization isolation
- Double-ACCEPT guard (409)
- Multiple concurrent calls across bookings
- Stale ringing call timeout & expired signal cleanup
- TURN config endpoint (STUN fallback + HMAC-SHA1 ephemeral TURN credentials)
- Socket.IO room auth, join_call, call_signal, reconnect
- Call telemetry stats
"""
import concurrent.futures
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# Use an isolated temporary SQLite DB for testing so production DB is untouched
_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(prefix='triply_webrtc_test_', suffix='.db')
os.close(_TEST_DB_FD)
os.environ['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{_TEST_DB_PATH}'

from app import app
from extensions import db, socketio
from models import Booking, Bus, CallSession, CallSignal, Company, Route, Staff, Trip, User
from api.v1.auth import _generate_access_token


class WebRTCCallingBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        with app.app_context():
            db.create_all()
            cls._seed_fixtures()

    @classmethod
    def tearDownClass(cls):
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
        try:
            os.remove(_TEST_DB_PATH)
        except Exception:
            pass

    @classmethod
    def _seed_fixtures(cls):
        u1 = User(name='Khách A', email='khacha@test.local', password='x', phone='0901111111')
        u2 = User(name='Khách B', email='khachb@test.local', password='x', phone='0902222222')
        c1 = Company(name='Nhà Xe A', email='compa@test.local', password='x', phone='0911111111')
        c2 = Company(name='Nhà Xe B', email='compb@test.local', password='x', phone='0922222222')
        db.session.add_all([u1, u2, c1, c2])
        db.session.flush()

        s1 = Staff(company_id=c1.id, name='Tài xế A', email='drivera@test.local', password='x', phone='0933333333', role='DRIVER')
        db.session.add(s1)
        db.session.flush()

        r1 = Route(company_id=c1.id, start_point='TP.HCM', end_point='Đà Lạt', base_price=250000)
        r2 = Route(company_id=c2.id, start_point='Hà Nội', end_point='Hải Phòng', base_price=150000)
        b1 = Bus(company_id=c1.id, license_plate='51B-111.11', bus_type='limousine', total_seats=22, seat_map='{}')
        b2 = Bus(company_id=c2.id, license_plate='29B-222.22', bus_type='seat', total_seats=29, seat_map='{}')
        db.session.add_all([r1, r2, b1, b2])
        db.session.flush()

        t1 = Trip(route_id=r1.id, bus_id=b1.id, departure_time=datetime.utcnow() + timedelta(hours=3))
        t2 = Trip(route_id=r2.id, bus_id=b2.id, departure_time=datetime.utcnow() + timedelta(hours=4))
        db.session.add_all([t1, t2])
        db.session.flush()

        bk1 = Booking(trip_id=t1.id, user_id=u1.id, passenger_name=u1.name, passenger_phone=u1.phone, seat_number='1A', status='Confirmed', ticket_code='TK001', ticket_price=250000)
        bk2 = Booking(trip_id=t2.id, user_id=u2.id, passenger_name=u2.name, passenger_phone=u2.phone, seat_number='2B', status='Confirmed', ticket_code='TK002', ticket_price=150000)
        db.session.add_all([bk1, bk2])
        db.session.commit()

        cls.u1_id, cls.u2_id = u1.id, u2.id
        cls.c1_id, cls.c2_id = c1.id, c2.id
        cls.s1_id = s1.id
        cls.bk1_id, cls.bk2_id = bk1.id, bk2.id

        cls.u1_token, _ = _generate_access_token(u1, role='passenger')
        cls.u2_token, _ = _generate_access_token(u2, role='passenger')
        cls.c1_token, _ = _generate_access_token(c1, role='company', company_id=c1.id)
        cls.c2_token, _ = _generate_access_token(c2, role='company', company_id=c2.id)
        cls.s1_token, _ = _generate_access_token(s1, role='staff', company_id=c1.id, staff_role='DRIVER')

    def _hdr(self, token):
        return {'Authorization': f'Bearer {token}'}

    def test_01_auth_and_cross_company_isolation(self):
        client = app.test_client()
        # Invalid token must return 401
        r_bad = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id}, headers=self._hdr('invalid.jwt.token'))
        self.assertEqual(r_bad.status_code, 401)

        # Passenger B cannot call on Passenger A's booking
        r_forbid_u = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id}, headers=self._hdr(self.u2_token))
        self.assertEqual(r_forbid_u.status_code, 403)

        # Company B cannot call on Company A's booking
        r_forbid_c = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id}, headers=self._hdr(self.c2_token))
        self.assertEqual(r_forbid_c.status_code, 403)

        # Passenger A starts call -> Company A sees it, Company B does NOT!
        r_start = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u1_token))
        self.assertEqual(r_start.status_code, 200)
        call_id = r_start.get_json()['call_id']

        r_inc_c2 = client.get('/api/v1/communication/check-incoming?role=OPERATOR', headers=self._hdr(self.c2_token))
        self.assertFalse(r_inc_c2.get_json()['has_incoming'])

        r_inc_s1 = client.get('/api/v1/communication/check-incoming?role=OPERATOR', headers=self._hdr(self.s1_token))
        self.assertTrue(r_inc_s1.get_json()['has_incoming'])
        self.assertEqual(r_inc_s1.get_json()['call']['call_id'], call_id)

        # Cleanup
        client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': call_id, 'action': 'END'}, headers=self._hdr(self.u1_token))

    def test_02_concurrent_signaling_no_race_condition(self):
        client = app.test_client()
        r_start = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u1_token))
        call_id = r_start.get_json()['call_id']

        def send_candidate(i):
            c = app.test_client()
            return c.post(
                '/api/v1/communication/call/signal',
                json={
                    'booking_id': self.bk1_id,
                    'call_id': call_id,
                    'signal_type': 'candidate',
                    'client_id': 'caller_dev_1',
                    'sender_role': 'PASSENGER',
                    'payload': {
                        'candidate': f'candidate:{i} 1 udp 2122260223 192.168.1.{i} 5000{i} typ host',
                        'sdpMid': '0',
                        'sdpMLineIndex': 0,
                    },
                },
                headers=self._hdr(self.u1_token),
            ).status_code

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            statuses = list(pool.map(send_candidate, range(1, 16)))

        self.assertTrue(all(s == 200 for s in statuses), f'Unexpected statuses: {statuses}')

        r_poll = client.get(
            f'/api/v1/communication/{self.bk1_id}/call-status?call_id={call_id}&client_id=callee_dev_1&after_id=0',
            headers=self._hdr(self.c1_token),
        )
        sigs = r_poll.get_json()['signals']
        self.assertEqual(len(sigs), 15, 'All 15 concurrent ICE candidates must be preserved without loss!')

        # Cursor after_id must prevent re-fetching consumed signals
        last_id = sigs[-1]['id']
        r_poll2 = client.get(
            f'/api/v1/communication/{self.bk1_id}/call-status?call_id={call_id}&client_id=callee_dev_1&after_id={last_id}',
            headers=self._hdr(self.c1_token),
        )
        self.assertEqual(len(r_poll2.get_json()['signals']), 0)

        client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': call_id, 'action': 'END'}, headers=self._hdr(self.u1_token))

    def test_03_double_accept_guard_and_multiple_calls(self):
        client = app.test_client()
        c1_call = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u1_token)).get_json()['call_id']
        c2_call = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk2_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u2_token)).get_json()['call_id']
        self.assertNotEqual(c1_call, c2_call)

        # First ACCEPT succeeds -> CONNECTING and piggybacks caller signals
        client.post(
            '/api/v1/communication/call/signals-batch',
            json={
                'booking_id': self.bk1_id,
                'call_id': c1_call,
                'client_id': 'caller_fast',
                'sender_role': 'PASSENGER',
                'signals': [
                    {'signal_type': 'offer', 'payload': {'type': 'offer', 'sdp': 'v=0\r\nfast'}},
                    {'signal_type': 'candidate', 'payload': {'candidate': 'candidate:1 1 udp 2122 10.0.0.1 5000 typ host', 'sdpMid': '0', 'sdpMLineIndex': 0}},
                ],
            },
            headers=self._hdr(self.u1_token),
        )
        r1 = client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': c1_call, 'action': 'ACCEPT', 'client_id': 'callee_fast'}, headers=self._hdr(self.s1_token))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()['status'], 'CONNECTING')
        self.assertEqual(len(r1.get_json()['signals']), 2)

        # Second ACCEPT on same call must fail with 409 Conflict
        r2 = client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': c1_call, 'action': 'ACCEPT'}, headers=self._hdr(self.c1_token))
        self.assertEqual(r2.status_code, 409)

        # Mark CONNECTED with relay telemetry & check stats
        r_conn = client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': c1_call, 'action': 'CONNECTED', 'ice_state': 'connected', 'candidate_type': 'relay'}, headers=self._hdr(self.s1_token))
        self.assertEqual(r_conn.status_code, 200)
        self.assertEqual(r_conn.get_json()['status'], 'CONNECTED')

        r_stats = client.get('/api/v1/communication/call/stats', headers=self._hdr(self.c1_token))
        self.assertEqual(r_stats.status_code, 200)
        self.assertGreaterEqual(r_stats.get_json()['stats']['connected_calls'], 1)

        client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': c1_call, 'action': 'END', 'duration_seconds': 12}, headers=self._hdr(self.s1_token))
        client.post('/api/v1/communication/call/action', json={'booking_id': self.bk2_id, 'call_id': c2_call, 'action': 'REJECT'}, headers=self._hdr(self.c2_token))

    def test_04_stale_call_timeout_and_signal_expiry(self):
        with app.app_context():
            old_call = CallSession(
                booking_id=self.bk1_id,
                caller_role='PASSENGER',
                caller_name='Khách A',
                receiver_name='Tài xế',
                company_id=self.c1_id,
                status='RINGING',
                created_at=datetime.utcnow() - timedelta(seconds=60),
            )
            db.session.add(old_call)
            db.session.flush()
            old_sig = CallSignal(
                call_id=old_call.id,
                booking_id=self.bk1_id,
                sender_role='PASSENGER',
                client_id='old_client',
                signal_type='offer',
                payload='{"sdp":"x","type":"offer"}',
                created_at=datetime.utcnow() - timedelta(minutes=15),
            )
            db.session.add(old_sig)
            db.session.commit()
            old_call_id = old_call.id
            old_sig_id = old_sig.id

        client = app.test_client()
        client.get('/api/v1/communication/check-incoming?role=OPERATOR', headers=self._hdr(self.c1_token))

        with app.app_context():
            refreshed = db.session.get(CallSession, old_call_id)
            self.assertEqual(refreshed.status, 'MISSED')

        # Trigger signal cleanup via a fresh call start
        r_new = client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u1_token))
        new_id = r_new.get_json()['call_id']
        with app.app_context():
            self.assertIsNone(db.session.get(CallSignal, old_sig_id))
        client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': new_id, 'action': 'END'}, headers=self._hdr(self.u1_token))

    def test_05_turn_config_ephemeral_credentials(self):
        client = app.test_client()
        os.environ.pop('TURN_URLS', None)
        os.environ.pop('TURN_SECRET', None)
        r_stun = client.get('/api/v1/communication/turn-config', headers=self._hdr(self.u1_token)).get_json()
        self.assertFalse(r_stun['has_turn'])
        self.assertGreaterEqual(len(r_stun['iceServers']), 2)

        os.environ['TURN_URLS'] = 'turn:turn.example.com:3478?transport=udp,turns:turn.example.com:5349?transport=tcp'
        os.environ['TURN_SECRET'] = 'ephemeral-test-secret'
        try:
            r_turn = client.get('/api/v1/communication/turn-config', headers=self._hdr(self.u1_token)).get_json()
            self.assertTrue(r_turn['has_turn'])
            turn_entry = r_turn['iceServers'][-1]
            self.assertIn(':triply', turn_entry['username'])
            self.assertTrue(len(turn_entry['credential']) > 10)
        finally:
            os.environ.pop('TURN_URLS', None)
            os.environ.pop('TURN_SECRET', None)

    def test_06_socketio_room_signaling_and_reconnect(self):
        http_client = app.test_client()
        call_id = http_client.post('/api/v1/communication/call/start', json={'booking_id': self.bk1_id, 'caller_role': 'PASSENGER'}, headers=self._hdr(self.u1_token)).get_json()['call_id']

        sio_caller = socketio.test_client(app, auth={'token': self.u1_token})
        sio_callee = socketio.test_client(app, auth={'token': self.s1_token})
        self.assertTrue(sio_caller.is_connected())
        self.assertTrue(sio_callee.is_connected())

        sio_caller.emit('join_call', {'booking_id': self.bk1_id, 'call_id': call_id})
        sio_callee.emit('join_call', {'booking_id': self.bk1_id, 'call_id': call_id})
        sio_callee.get_received()  # clear buffer

        sio_caller.emit('call_signal', {
            'booking_id': self.bk1_id,
            'call_id': call_id,
            'signal_type': 'offer',
            'client_id': 'sio_caller',
            'payload': {'type': 'offer', 'sdp': 'v=0\r\n...'},
        })

        received = sio_callee.get_received()
        sig_events = [e for e in received if e['name'] == 'call_signal']
        self.assertGreaterEqual(len(sig_events), 1)
        self.assertEqual(sig_events[0]['args'][0]['signal_type'], 'offer')

        # Reconnect test
        sio_callee.disconnect()
        self.assertFalse(sio_callee.is_connected())
        sio_callee.connect(auth={'token': self.s1_token})
        self.assertTrue(sio_callee.is_connected())
        sio_caller.disconnect()
        sio_callee.disconnect()

        http_client.post('/api/v1/communication/call/action', json={'booking_id': self.bk1_id, 'call_id': call_id, 'action': 'END'}, headers=self._hdr(self.u1_token))


if __name__ == '__main__':
    unittest.main(verbosity=2)
