import base64
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timedelta

import jwt
from flask import Blueprint, jsonify, request, session
from flask_socketio import join_room, leave_room

from extensions import db, socketio
from models import Booking, CallSession, CallSignal, ChatMessage, Company, Staff, Trip, User
from .decorators import get_jwt_secret

communication_bp = Blueprint('communication', __name__)

call_logger = logging.getLogger('triply.webrtc')
if not call_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter('%(asctime)s [WEBRTC] %(message)s'))
    call_logger.addHandler(_handler)
    call_logger.setLevel(logging.INFO)

CALL_RING_TIMEOUT_SECONDS = 45
SIGNAL_TTL_SECONDS = 600  # 10 minutes
OPERATOR_ROLES = {'OPERATOR', 'COMPANY', 'ADMIN', 'STAFF', 'DRIVER', 'ASSISTANT', 'STATION_STAFF', 'DISPATCHER'}

DEFAULT_STUN_SERVERS = [
    {'urls': 'stun:stun.l.google.com:19302'},
    {'urls': 'stun:stun.cloudflare.com:3478'},
]


# ---------------------------------------------------------------------------
# Helpers: Structured Logging, Auth/Role Resolution, Access Control
# ---------------------------------------------------------------------------

def _log_call_event(event, call_id=None, booking_id=None, **fields):
    """Structured JSON log for WebRTC telemetry. Never logs tokens or secrets."""
    record = {
        'event': event,
        'call_id': call_id,
        'booking_id': booking_id,
        'ts': datetime.utcnow().isoformat() + 'Z',
    }
    for k, v in fields.items():
        if k.lower() in ('token', 'access_token', 'refresh_token', 'password', 'credential', 'secret'):
            continue
        if v is not None:
            record[k] = v
    call_logger.info(json.dumps(record, ensure_ascii=False))


def _digits(s):
    return ''.join(ch for ch in (s or '') if ch.isdigit())[-9:]


def _normalize_call_role(raw_role):
    r = (raw_role or 'PASSENGER').strip().upper()
    return 'OPERATOR' if r in OPERATOR_ROLES else 'PASSENGER'


def _booking_of(call):
    return db.session.get(Booking, call.booking_id) if call else None


def _booking_company_id(booking):
    if not booking or not booking.trip:
        return None
    if booking.trip.route and booking.trip.route.company_id:
        return booking.trip.route.company_id
    if booking.trip.bus and booking.trip.bus.company_id:
        return booking.trip.bus.company_id
    return None


def _get_booking_room(booking_id):
    return f"booking_{int(booking_id)}"


def _get_call_room(call_id):
    return f"call_{int(call_id)}"


def _get_user_room(role_group, actor_id):
    return f"user_{role_group.lower()}_{int(actor_id)}"


def _get_company_room(company_id):
    return f"company_{int(company_id)}"


def _decode_jwt_from_token(token):
    if not token:
        return None
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=['HS256'], leeway=60)
        if payload.get('type') != 'access':
            return None
        sub = payload.get('sub')
        if not sub:
            return None
        raw_role = (payload.get('role') or 'passenger').lower()
        actor_id = int(sub)
        company_id = payload.get('company_id')
        staff_role = payload.get('staff_role')
        phone = None
        name = payload.get('name') or ''
        if raw_role == 'company':
            ent = db.session.get(Company, actor_id)
            if not ent:
                return None
            company_id = ent.id
            phone = ent.phone
            name = ent.name
        elif raw_role == 'staff':
            ent = db.session.get(Staff, actor_id)
            if not ent:
                return None
            company_id = ent.company_id
            staff_role = ent.role
            phone = ent.phone
            name = ent.name
        else:
            ent = db.session.get(User, actor_id)
            if not ent:
                return None
            phone = ent.phone
            name = ent.name
        return {
            'authenticated': True,
            'id': actor_id,
            'raw_role': raw_role,
            'role_group': _normalize_call_role(raw_role),
            'company_id': company_id,
            'staff_role': staff_role,
            'phone': phone or '',
            'name': name or '',
        }
    except Exception:
        return None


def _resolve_actor():
    """Resolve current actor from JWT Bearer header or Flask web session."""
    auth_header = request.headers.get('Authorization', '')
    if auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == 'bearer':
            actor = _decode_jwt_from_token(parts[1])
            if actor:
                return actor
            return {'authenticated': False, 'invalid_token': True}

    # Fallback: Flask session (Web UI)
    if session.get('company_id') and session.get('role') in ('company', 'staff', 'operator', 'admin', 'driver'):
        raw_role = str(session.get('role')).lower()
        actor_id = session.get('staff_id') or session.get('company_id') or session.get('user_id')
        return {
            'authenticated': True,
            'id': int(actor_id) if actor_id else None,
            'raw_role': raw_role,
            'role_group': _normalize_call_role(raw_role),
            'company_id': int(session.get('company_id')),
            'staff_role': session.get('staff_role'),
            'phone': session.get('phone') or '',
            'name': session.get('user_name') or '',
        }
    if session.get('user_id'):
        raw_role = str(session.get('role', 'passenger')).lower()
        return {
            'authenticated': True,
            'id': int(session['user_id']),
            'raw_role': raw_role,
            'role_group': _normalize_call_role(raw_role),
            'company_id': session.get('company_id'),
            'staff_role': session.get('staff_role'),
            'phone': session.get('phone') or '',
            'name': session.get('user_name') or '',
        }

    return {'authenticated': False, 'invalid_token': False}


def _can_access_booking(booking, actor):
    """Verify actor is a legitimate participant (passenger or owning company/staff) of booking."""
    if not booking:
        return False
    if not actor or not actor.get('authenticated'):
        # Require auth if invalid token was explicitly sent
        return not (actor and actor.get('invalid_token'))

    if actor['raw_role'] == 'admin':
        return True

    if actor['role_group'] == 'OPERATOR':
        b_company_id = _booking_company_id(booking)
        if b_company_id and actor.get('company_id'):
            return int(b_company_id) == int(actor['company_id'])
        return True

    # PASSENGER check: match user_id or last 9 digits of phone
    if actor.get('id') and booking.user_id and int(booking.user_id) == int(actor['id']):
        return True
    if _digits(actor.get('phone')) and _digits(actor.get('phone')) == _digits(booking.passenger_phone):
        return True
    return False


def _expire_stale_ringing_calls(booking_id=None):
    """Mark RINGING calls older than CALL_RING_TIMEOUT_SECONDS as MISSED."""
    cutoff = datetime.utcnow() - timedelta(seconds=CALL_RING_TIMEOUT_SECONDS)
    q = CallSession.query.filter(
        CallSession.status == 'RINGING',
        CallSession.created_at < cutoff,
    )
    if booking_id is not None:
        q = q.filter(CallSession.booking_id == booking_id)
    stale = q.all()
    if stale:
        now = datetime.utcnow()
        for c in stale:
            c.status = 'MISSED'
            c.ended_at = now
            c.failure_reason = 'RING_TIMEOUT'
            _log_call_event('call_missed_timeout', call_id=c.id, booking_id=c.booking_id)
        db.session.commit()


def _cleanup_expired_signals():
    """Remove signals older than SIGNAL_TTL_SECONDS so table stays compact."""
    try:
        cutoff = datetime.utcnow() - timedelta(seconds=SIGNAL_TTL_SECONDS)
        CallSignal.query.filter(CallSignal.created_at < cutoff).delete(synchronize_session=False)
        db.session.commit()
    except Exception:
        db.session.rollback()


def _send_incoming_call_fcm(booking, call):
    """Send high-priority FCM push for incoming call when Firebase Admin is initialized."""
    try:
        import firebase_admin
        from firebase_admin import messaging
        if not firebase_admin._apps:
            return False
    except Exception:
        return False

    tokens = []
    if call.caller_role == 'OPERATOR':
        # Target: Passenger
        user = db.session.get(User, booking.user_id) if booking.user_id else None
        if not user and booking.passenger_phone:
            target_digits = _digits(booking.passenger_phone)
            if target_digits:
                for u in User.query.filter(User.fcm_token.isnot(None)).all():
                    if _digits(u.phone) == target_digits:
                        user = u
                        break
        if user and user.fcm_token:
            tokens.append(('user', user.id, user.fcm_token))
    else:
        # Target: Operator (Company + active Staff of that company)
        comp_id = _booking_company_id(booking)
        if comp_id:
            comp = db.session.get(Company, comp_id)
            if comp and comp.fcm_token:
                tokens.append(('company', comp.id, comp.fcm_token))
            staff_list = Staff.query.filter(
                Staff.company_id == comp_id,
                Staff.fcm_token.isnot(None),
            ).all()
            for st in staff_list:
                if st.fcm_token:
                    tokens.append(('staff', st.id, st.fcm_token))

    sent_any = False
    for ent_type, ent_id, token in tokens:
        try:
            msg = messaging.Message(
                token=token,
                data={
                    'type': 'INCOMING_CALL',
                    'call_id': str(call.id),
                    'booking_id': str(booking.id),
                    'caller_name': str(call.caller_name or 'Đối phương'),
                    'caller_role': str(call.caller_role or 'PASSENGER'),
                },
                notification=messaging.Notification(
                    title='Cuộc gọi thoại đến',
                    body=f'{call.caller_name} đang gọi cho bạn (Mã vé #{booking.id})',
                ),
                android=messaging.AndroidConfig(
                    priority='high',
                    ttl=timedelta(seconds=CALL_RING_TIMEOUT_SECONDS),
                    notification=messaging.AndroidNotification(
                        channel_id='incoming_call_channel',
                        priority='max',
                        sound='default',
                    ),
                ),
                apns=messaging.APNSConfig(
                    headers={'apns-priority': '10'},
                    payload=messaging.APNSPayload(
                        aps=messaging.Aps(sound='default', content_available=True)
                    ),
                ),
            )
            messaging.send(msg)
            sent_any = True
            _log_call_event('fcm_incoming_sent', call_id=call.id, booking_id=booking.id, target_type=ent_type, target_id=ent_id)
        except Exception as exc:
            err_str = str(exc)
            _log_call_event('fcm_incoming_error', call_id=call.id, booking_id=booking.id, target_type=ent_type, error=err_str[:120])
            if 'Requested entity was not found' in err_str or 'NotRegistered' in err_str:
                try:
                    model_cls = User if ent_type == 'user' else (Company if ent_type == 'company' else Staff)
                    ent = db.session.get(model_cls, ent_id)
                    if ent:
                        ent.fcm_token = None
                        db.session.commit()
                except Exception:
                    db.session.rollback()
    return sent_any


# ---------------------------------------------------------------------------
# TURN Server Configuration (No hardcoded credentials)
# ---------------------------------------------------------------------------

def _build_ice_servers():
    """Build ICE server list from environment config. Supports:
    1. Dynamic time-limited Coturn REST API (TURN_URLS + TURN_SECRET + TURN_TTL)
    2. Static env TURN credentials (TURN_URLS + TURN_USERNAME + TURN_CREDENTIAL)
    3. Default public STUN servers always included as baseline.
    """
    servers = list(DEFAULT_STUN_SERVERS)
    has_turn = False
    ttl = int(os.getenv('TURN_TTL', '3600'))

    raw_urls = (os.getenv('TURN_URLS') or '').strip()
    turn_urls = [u.strip() for u in raw_urls.split(',') if u.strip()]

    turn_secret = (os.getenv('TURN_SECRET') or '').strip()
    turn_user = (os.getenv('TURN_USERNAME') or '').strip()
    turn_pass = (os.getenv('TURN_CREDENTIAL') or '').strip()

    if turn_urls and turn_secret:
        # RFC / Coturn use-auth-secret HMAC-SHA1 time-limited credentials
        expiry = int(time.time()) + ttl
        username = f"{expiry}:triply"
        digest = hmac.new(turn_secret.encode('utf-8'), username.encode('utf-8'), hashlib.sha1).digest()
        credential = base64.b64encode(digest).decode('utf-8')
        servers.append({
            'urls': turn_urls if len(turn_urls) > 1 else turn_urls[0],
            'username': username,
            'credential': credential,
        })
        has_turn = True
    elif turn_urls and turn_user and turn_pass:
        servers.append({
            'urls': turn_urls if len(turn_urls) > 1 else turn_urls[0],
            'username': turn_user,
            'credential': turn_pass,
        })
        has_turn = True

    return servers, has_turn, ttl


@communication_bp.route('/turn-config', methods=['GET'])
def get_turn_config():
    """Trả về cấu hình STUN/TURN an toàn (credentials có thời hạn nếu cấu hình TURN_SECRET)."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    ice_servers, has_turn, ttl = _build_ice_servers()
    return jsonify({
        'success': True,
        'iceServers': ice_servers,
        'has_turn': has_turn,
        'ttl_seconds': ttl,
    })


@communication_bp.route('/fcm-token', methods=['POST'])
def register_fcm_token():
    """Đăng ký hoặc xóa FCM token cho cả Hành khách, Nhà xe và Nhân sự."""
    actor = _resolve_actor()
    if not actor.get('authenticated'):
        return jsonify({'success': False, 'message': 'Yêu cầu đăng nhập'}), 401

    data = request.get_json(silent=True) or {}
    token = (data.get('fcm_token') or '').strip() or None

    raw_role = actor['raw_role']
    ent = None
    if raw_role == 'company':
        ent = db.session.get(Company, actor['id'])
    elif raw_role == 'staff':
        ent = db.session.get(Staff, actor['id'])
    else:
        ent = db.session.get(User, actor['id'])

    if not ent:
        return jsonify({'success': False, 'message': 'Không tìm thấy tài khoản'}), 404

    ent.fcm_token = token
    db.session.commit()
    return jsonify({'success': True, 'registered': token is not None})


# ---------------------------------------------------------------------------
# Chat Messaging (Preserved & Compatible)
# ---------------------------------------------------------------------------

@communication_bp.route('/<int:booking_id>/messages', methods=['GET'])
def get_chat_messages(booking_id):
    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    trip = booking.trip

    driver_name = "Tài xế"
    bus_plate = "Chưa gán xe"
    if trip:
        if trip.bus and trip.bus.license_plate:
            bus_plate = trip.bus.license_plate
        if getattr(trip, 'driver', None) and trip.driver.name:
            driver_name = trip.driver.name
        elif trip.bus and getattr(trip.bus, 'driver_name', None):
            driver_name = trip.bus.driver_name

    messages = ChatMessage.query.filter_by(booking_id=booking_id).order_by(ChatMessage.created_at.asc()).all()

    actor = _resolve_actor()
    role = actor['role_group'] if actor.get('authenticated') else session.get('role', 'PASSENGER')
    for m in messages:
        if m.sender_role != role and not m.is_read:
            m.is_read = True
    db.session.commit()

    return jsonify({
        'success': True,
        'booking_id': booking.id,
        'ticket_code': booking.ticket_code,
        'passenger': {
            'name': booking.passenger_name,
            'phone': booking.passenger_phone,
            'seat': booking.seat_number,
        },
        'operator': {
            'driver_name': driver_name,
            'bus_plate': bus_plate,
            'company_name': trip.route.company.name if trip and trip.route and trip.route.company else 'Nhà xe',
        },
        'messages': [m.to_dict() for m in messages]
    })


@communication_bp.route('/<int:booking_id>/send', methods=['POST'])
def send_chat_message(booking_id):
    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    data = request.get_json(silent=True) or request.form or {}
    message_text = (data.get('message') or '').strip()

    if not message_text:
        return jsonify({'success': False, 'message': 'Nội dung tin nhắn không được để trống'}), 400

    actor = _resolve_actor()
    sender_role = data.get('sender_role') or (actor['role_group'] if actor.get('authenticated') else session.get('role', 'PASSENGER'))
    sender_name = data.get('sender_name') or (actor.get('name') if actor.get('authenticated') else session.get('user_name')) or (booking.passenger_name if sender_role == 'PASSENGER' else 'Tài xế / Nhà xe')
    message_type = data.get('message_type', 'TEXT')

    new_msg = ChatMessage(
        booking_id=booking.id,
        trip_id=booking.trip_id,
        sender_role=sender_role,
        sender_name=sender_name,
        sender_id=actor.get('id') if actor.get('authenticated') else (session.get('user_id') or session.get('staff_id')),
        message=message_text,
        message_type=message_type,
        created_at=datetime.utcnow()
    )
    db.session.add(new_msg)
    db.session.commit()

    msg_dict = new_msg.to_dict()

    try:
        socketio.emit('new_chat_message', msg_dict, room=_get_booking_room(booking.id))
    except Exception:
        pass

    return jsonify({
        'success': True,
        'message': msg_dict
    })


# ---------------------------------------------------------------------------
# IN-APP CALLING SIGNALING & CONTROL (DB-Backed + Socket.IO + Access Control)
# ---------------------------------------------------------------------------

@communication_bp.route('/check-incoming', methods=['GET'])
def check_incoming_call():
    """Kiểm tra cuộc gọi đến đang đổ chuông, lọc chặt theo role, company_id, user_id/phone."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    _expire_stale_ringing_calls()

    if actor.get('authenticated'):
        role_group = actor['role_group']
        user_id = actor.get('id')
        phone = actor.get('phone') or (request.args.get('phone') or '').strip()
        company_id = actor.get('company_id') or request.args.get('company_id', type=int)
    else:
        role_group = _normalize_call_role(request.args.get('role') or session.get('role', 'PASSENGER'))
        user_id = request.args.get('user_id', type=int) or session.get('user_id')
        phone = (request.args.get('phone') or session.get('phone') or '').strip()
        company_id = request.args.get('company_id', type=int) or session.get('company_id')

    trip_id = request.args.get('trip_id', type=int)
    booking_id = request.args.get('booking_id', type=int)
    now = datetime.utcnow()

    # 1. Nếu có booking_id cụ thể
    if booking_id:
        booking = db.session.get(Booking, booking_id)
        if booking and _can_access_booking(booking, actor):
            active_call = CallSession.query.filter(
                CallSession.booking_id == booking_id,
                CallSession.status == 'RINGING',
                CallSession.caller_role != role_group,
            ).order_by(CallSession.id.desc()).first()

            if active_call and (now - active_call.created_at).total_seconds() < CALL_RING_TIMEOUT_SECONDS:
                return jsonify({'has_incoming': True, 'call': active_call.to_dict()})

    # 2. Phía Nhà xe / Tài xế / Nhân sự (OPERATOR, COMPANY, STAFF, DRIVER)
    if role_group == 'OPERATOR':
        q = CallSession.query.filter(
            CallSession.status == 'RINGING',
            CallSession.caller_role == 'PASSENGER',
        )
        if company_id:
            q = q.filter(CallSession.company_id == company_id)
        if trip_id:
            q = q.filter(CallSession.trip_id == trip_id)

        calls = q.order_by(CallSession.id.desc()).limit(15).all()
        for c in calls:
            if (now - c.created_at).total_seconds() < CALL_RING_TIMEOUT_SECONDS:
                b = _booking_of(c)
                if b and company_id:
                    b_comp = _booking_company_id(b)
                    if b_comp and int(b_comp) != int(company_id):
                        continue
                if trip_id and b and b.trip_id != trip_id:
                    continue
                return jsonify({'has_incoming': True, 'call': c.to_dict()})

    # 3. Phía Hành khách (PASSENGER)
    else:
        calls = CallSession.query.filter(
            CallSession.status == 'RINGING',
            CallSession.caller_role == 'OPERATOR',
        ).order_by(CallSession.id.desc()).limit(15).all()

        for c in calls:
            if (now - c.created_at).total_seconds() < CALL_RING_TIMEOUT_SECONDS:
                b = _booking_of(c)
                if not b:
                    continue
                if user_id and b.user_id and int(b.user_id) == int(user_id):
                    return jsonify({'has_incoming': True, 'call': c.to_dict()})
                if _digits(phone) and _digits(phone) == _digits(b.passenger_phone):
                    return jsonify({'has_incoming': True, 'call': c.to_dict()})

    return jsonify({'has_incoming': False})


@communication_bp.route('/call/start', methods=['POST'])
def start_call():
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    data = request.get_json(silent=True) or request.form or {}
    booking_id = int(data.get('booking_id') or 0)
    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404

    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Bạn không có quyền gọi trên đơn vé này'}), 403

    _expire_stale_ringing_calls(booking_id=booking_id)

    raw_caller_role = data.get('caller_role') or (actor['role_group'] if actor.get('authenticated') else session.get('role', 'PASSENGER'))
    caller_role = _normalize_call_role(raw_caller_role)
    caller_id = actor.get('id') if actor.get('authenticated') else None
    company_id = _booking_company_id(booking)
    receiver_id = booking.user_id if caller_role == 'OPERATOR' else company_id

    caller_name = data.get('caller_name') or (
        booking.passenger_name if caller_role == 'PASSENGER' else (actor.get('name') or 'Tài xế xe')
    )
    receiver_name = (
        booking.passenger_name
        if caller_role == 'OPERATOR'
        else (booking.trip.bus.license_plate if booking.trip and booking.trip.bus else 'Tài xế')
    )

    # Đóng các phiên gọi treo trước đó của cùng booking_id để tránh xung đột
    lingering = CallSession.query.filter(
        CallSession.booking_id == booking_id,
        CallSession.status.in_(['RINGING', 'CONNECTING', 'CONNECTED']),
    ).all()
    now = datetime.utcnow()
    for old_call in lingering:
        old_call.status = 'ENDED'
        old_call.ended_at = now
        old_call.failure_reason = 'SUPERSEDED_BY_NEW_CALL'

    call = CallSession(
        booking_id=booking_id,
        caller_role=caller_role,
        caller_name=caller_name,
        receiver_name=receiver_name,
        caller_id=caller_id,
        receiver_id=receiver_id,
        company_id=company_id,
        trip_id=booking.trip_id,
        status='RINGING',
        created_at=now,
    )
    db.session.add(call)
    db.session.commit()

    _cleanup_expired_signals()

    call_payload = call.to_dict()
    _log_call_event(
        'call_started',
        call_id=call.id,
        booking_id=booking_id,
        caller_id=caller_id,
        receiver_id=receiver_id,
        caller_role=caller_role,
        company_id=company_id,
    )

    # Emit Socket.IO tới đúng room booking và room cá nhân của người nhận
    try:
        socketio.emit('incoming_call', call_payload, room=_get_booking_room(booking_id))
        if caller_role == 'OPERATOR' and booking.user_id:
            socketio.emit('incoming_call', call_payload, room=_get_user_room('PASSENGER', booking.user_id))
        elif caller_role == 'PASSENGER' and company_id:
            socketio.emit('incoming_call', call_payload, room=_get_company_room(company_id))
    except Exception:
        pass

    # Gửi FCM Push Notification đánh thức app nền (nếu Firebase Admin sẵn sàng)
    fcm_sent = _send_incoming_call_fcm(booking, call)

    return jsonify({
        'success': True,
        'call': call_payload,
        'call_id': call.id,
        'fcm_sent': fcm_sent,
    })


@communication_bp.route('/call/signal', methods=['POST'])
def post_signal():
    """Lưu tín hiệu WebRTC (offer/answer/candidate) vào Database (chống race condition)."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    data = request.get_json(silent=True) or request.form or {}
    booking_id = int(data.get('booking_id') or 0)
    call_id = data.get('call_id')
    signal_type = (data.get('signal_type') or '').strip().lower()
    payload = data.get('payload')
    sender_role = _normalize_call_role(data.get('sender_role') or (actor['role_group'] if actor.get('authenticated') else 'PASSENGER'))
    client_id = (data.get('client_id') or sender_role).strip()

    if not booking_id or signal_type not in ('offer', 'answer', 'candidate', 'renegotiate') or payload is None:
        return jsonify({'success': False, 'message': 'Thiếu tham số hoặc signal_type không hợp lệ'}), 400

    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Không có quyền gửi tín hiệu trên cuộc gọi này'}), 403

    if call_id:
        call = db.session.get(CallSession, int(call_id))
        if not call or call.booking_id != booking_id:
            return jsonify({'success': False, 'message': 'call_id không khớp booking_id'}), 404
    else:
        call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()
        if not call:
            return jsonify({'success': False, 'message': 'Chưa có phiên cuộc gọi nào cho vé này'}), 404

    if call.status in ('ENDED', 'REJECTED', 'MISSED', 'FAILED'):
        return jsonify({'success': False, 'message': 'Cuộc gọi đã kết thúc', 'status': call.status}), 409

    payload_str = json.dumps(payload, sort_keys=True, ensure_ascii=False) if not isinstance(payload, str) else payload

    # Chống lưu trùng hệt nhau (idempotency cho retry mạng)
    existing = CallSignal.query.filter_by(
        call_id=call.id,
        client_id=client_id,
        signal_type=signal_type,
        payload=payload_str,
    ).first()
    if existing:
        return jsonify({'success': True, 'signal_id': existing.id, 'call_id': call.id, 'duplicate': True})

    sender_id = actor.get('id') if actor.get('authenticated') else None
    receiver_id = call.receiver_id if sender_id == call.caller_id else call.caller_id

    sig = CallSignal(
        call_id=call.id,
        booking_id=booking_id,
        sender_id=sender_id,
        receiver_id=receiver_id,
        sender_role=sender_role,
        client_id=client_id,
        signal_type=signal_type,
        payload=payload_str,
        created_at=datetime.utcnow(),
    )
    db.session.add(sig)
    db.session.commit()

    sig_dict = sig.to_dict()

    # Phát tín hiệu real-time tới đúng room cuộc gọi
    try:
        socketio.emit('call_signal', sig_dict, room=_get_call_room(call.id))
        socketio.emit('call_signal', sig_dict, room=_get_booking_room(booking_id))
    except Exception:
        pass

    return jsonify({'success': True, 'signal_id': sig.id, 'call_id': call.id})


@communication_bp.route('/call/signals-batch', methods=['POST'])
def post_signals_batch():
    """Lưu hàng loạt tín hiệu WebRTC (nhiều ICE candidates) trong 1 giao dịch DB để giảm độ trễ kết nối."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    data = request.get_json(silent=True) or {}
    booking_id = int(data.get('booking_id') or 0)
    call_id = data.get('call_id')
    signals_in = data.get('signals') or []
    sender_role = _normalize_call_role(
        data.get('sender_role') or (actor['role_group'] if actor.get('authenticated') else 'PASSENGER')
    )
    client_id = (data.get('client_id') or sender_role).strip()

    if not booking_id or not isinstance(signals_in, list) or not signals_in:
        return jsonify({'success': False, 'message': 'Thiếu danh sách signals'}), 400

    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Không có quyền gửi tín hiệu trên cuộc gọi này'}), 403

    if call_id:
        call = db.session.get(CallSession, int(call_id))
        if not call or call.booking_id != booking_id:
            return jsonify({'success': False, 'message': 'call_id không khớp booking_id'}), 404
    else:
        call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()
        if not call:
            return jsonify({'success': False, 'message': 'Chưa có phiên cuộc gọi nào cho vé này'}), 404

    if call.status in ('ENDED', 'REJECTED', 'MISSED', 'FAILED'):
        return jsonify({'success': False, 'message': 'Cuộc gọi đã kết thúc', 'status': call.status}), 409

    sender_id = actor.get('id') if actor.get('authenticated') else None
    receiver_id = call.receiver_id if sender_id == call.caller_id else call.caller_id
    now = datetime.utcnow()

    existing_payloads = {
        (row.signal_type, row.payload)
        for row in CallSignal.query.filter_by(call_id=call.id, client_id=client_id).all()
    }

    inserted = []
    for item in signals_in[:60]:
        if not isinstance(item, dict):
            continue
        s_type = (item.get('signal_type') or '').strip().lower()
        payload = item.get('payload')
        if s_type not in ('offer', 'answer', 'candidate', 'renegotiate') or payload is None:
            continue
        payload_str = json.dumps(payload, sort_keys=True, ensure_ascii=False) if not isinstance(payload, str) else payload
        if (s_type, payload_str) in existing_payloads:
            continue
        existing_payloads.add((s_type, payload_str))
        sig = CallSignal(
            call_id=call.id,
            booking_id=booking_id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            sender_role=sender_role,
            client_id=client_id,
            signal_type=s_type,
            payload=payload_str,
            created_at=now,
        )
        db.session.add(sig)
        inserted.append(sig)

    db.session.commit()

    for sig in inserted:
        sig_dict = sig.to_dict()
        try:
            socketio.emit('call_signal', sig_dict, room=_get_call_room(call.id))
            socketio.emit('call_signal', sig_dict, room=_get_booking_room(booking_id))
        except Exception:
            pass

    return jsonify({
        'success': True,
        'call_id': call.id,
        'saved_count': len(inserted),
    })


@communication_bp.route('/<int:booking_id>/call-status', methods=['GET'])
def get_call_status(booking_id):
    """Lấy trạng thái cuộc gọi và các tín hiệu WebRTC mới từ Database (cursor after_id)."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Không có quyền truy cập cuộc gọi này'}), 403

    _expire_stale_ringing_calls(booking_id=booking_id)

    role = (request.args.get('role') or '').strip().upper()
    client_id = (request.args.get('client_id') or '').strip()
    after_id = request.args.get('after_id', type=int) or 0
    req_call_id = request.args.get('call_id', type=int)

    if req_call_id:
        last_call = db.session.get(CallSession, req_call_id)
        if last_call and last_call.booking_id != booking_id:
            last_call = None
    else:
        last_call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()

    status = last_call.status if last_call else 'IDLE'
    unread_signals = []

    if last_call:
        sig_q = CallSignal.query.filter(
            CallSignal.call_id == last_call.id,
            CallSignal.id > after_id,
        )
        if client_id:
            sig_q = sig_q.filter(CallSignal.client_id != client_id)
        elif role:
            sig_q = sig_q.filter(CallSignal.sender_role != _normalize_call_role(role))

        rows = sig_q.order_by(CallSignal.id.asc()).limit(150).all()
        now = datetime.utcnow()
        dirty = False
        for row in rows:
            unread_signals.append(row.to_dict())
            if row.consumed_at is None:
                row.consumed_at = now
                dirty = True
        if dirty:
            db.session.commit()

    return jsonify({
        'success': True,
        'booking_id': booking_id,
        'status': status,
        'call_id': last_call.id if last_call else None,
        'caller_role': last_call.caller_role if last_call else None,
        'caller_name': last_call.caller_name if last_call else None,
        'receiver_name': last_call.receiver_name if last_call else None,
        'ice_state': last_call.ice_state if last_call else None,
        'signals': unread_signals,
    })


@communication_bp.route('/<int:booking_id>/debug-signals', methods=['GET'])
def debug_signals(booking_id):
    """Endpoint chẩn đoán các tín hiệu WebRTC đang lưu trong Database cho cuộc gọi gần nhất."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401
    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Không có quyền truy cập'}), 403

    last_call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()
    sigs = []
    if last_call:
        rows = CallSignal.query.filter_by(call_id=last_call.id).order_by(CallSignal.id.asc()).all()
        sigs = [r.to_dict() for r in rows]

    return jsonify({
        'booking_id': booking_id,
        'call_status': last_call.status if last_call else 'IDLE',
        'call_id': last_call.id if last_call else None,
        'total_signals': len(sigs),
        'signals': sigs,
    })


@communication_bp.route('/call/action', methods=['POST'])
def call_action():
    """Hành động cuộc gọi: ACCEPT, CONNECTED, REJECT, END, FAILED."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    data = request.get_json(silent=True) or request.form or {}
    booking_id = int(data.get('booking_id') or 0)
    call_id = data.get('call_id')
    action = (data.get('action') or '').strip().upper()
    duration = int(data.get('duration_seconds') or 0)
    ice_state = (data.get('ice_state') or '').strip() or None
    candidate_type = (data.get('candidate_type') or '').strip() or None
    failure_reason = (data.get('failure_reason') or '').strip()[:200] or None

    if action not in ('ACCEPT', 'CONNECTED', 'REJECT', 'END', 'FAILED'):
        return jsonify({'success': False, 'message': 'Hành động không hợp lệ'}), 400

    booking = db.session.get(Booking, booking_id)
    if not booking:
        return jsonify({'success': False, 'message': 'Không tìm thấy vé'}), 404
    if not _can_access_booking(booking, actor):
        return jsonify({'success': False, 'message': 'Không có quyền thao tác trên cuộc gọi này'}), 403

    if call_id:
        last_call = db.session.get(CallSession, int(call_id))
        if last_call and last_call.booking_id != booking_id:
            last_call = None
    else:
        last_call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()

    if not last_call:
        return jsonify({'success': False, 'message': 'Không tìm thấy phiên cuộc gọi'}), 404

    now = datetime.utcnow()

    # Chống chấp nhận trùng lặp cùng 1 cuộc gọi
    if action == 'ACCEPT':
        if last_call.status != 'RINGING':
            return jsonify({
                'success': False,
                'error_code': 'CALL_ALREADY_HANDLED',
                'message': f'Cuộc gọi không còn ở trạng thái đổ chuông ({last_call.status})',
                'status': last_call.status,
            }), 409
        new_status = 'CONNECTING'
        last_call.status = new_status
        last_call.answered_at = now
        if actor.get('authenticated') and not last_call.receiver_id:
            last_call.receiver_id = actor.get('id')
    elif action == 'CONNECTED':
        if last_call.status in ('ENDED', 'REJECTED', 'MISSED', 'FAILED'):
            return jsonify({'success': True, 'action': action, 'status': last_call.status, 'call_id': last_call.id})
        new_status = 'CONNECTED'
        last_call.status = new_status
        if not last_call.connected_at:
            last_call.connected_at = now
    elif action == 'REJECT':
        if last_call.status not in ('RINGING', 'CONNECTING'):
            return jsonify({'success': True, 'action': action, 'status': last_call.status, 'call_id': last_call.id})
        new_status = 'REJECTED'
        last_call.status = new_status
        last_call.ended_at = now
    elif action == 'FAILED':
        new_status = 'FAILED'
        if last_call.status not in ('ENDED', 'REJECTED'):
            last_call.status = new_status
            last_call.ended_at = now
            last_call.failure_reason = failure_reason or 'WEBRTC_CONNECTION_FAILED'
    else:  # END
        new_status = 'ENDED'
        if last_call.status not in ('ENDED', 'REJECTED', 'MISSED', 'FAILED'):
            last_call.status = new_status
            last_call.duration_seconds = max(duration, last_call.duration_seconds or 0)
            last_call.ended_at = now

    if ice_state:
        last_call.ice_state = ice_state
    if candidate_type:
        last_call.candidate_type = candidate_type
    if failure_reason and not last_call.failure_reason:
        last_call.failure_reason = failure_reason

    db.session.commit()

    # Ghi nhật ký cuộc gọi vào chat khi kết thúc / từ chối / lỗi
    if action in ('END', 'REJECT', 'FAILED') and last_call.ended_at == now:
        if duration > 0:
            log_msg = f"📞 Cuộc gọi thoại ({duration // 60:02d}:{duration % 60:02d})"
        elif new_status == 'REJECTED':
            log_msg = "📞 Cuộc gọi bị từ chối"
        elif new_status == 'FAILED':
            log_msg = "📞 Cuộc gọi không kết nối được"
        else:
            log_msg = "📞 Cuộc gọi nhỡ"
        chat_log = ChatMessage(
            booking_id=booking_id,
            trip_id=booking.trip_id,
            sender_role=last_call.caller_role,
            sender_name=last_call.caller_name,
            message=log_msg,
            message_type='CALL_LOG',
            created_at=now,
        )
        db.session.add(chat_log)
        db.session.commit()

    _log_call_event(
        f'call_action_{action.lower()}',
        call_id=last_call.id,
        booking_id=booking_id,
        caller_id=last_call.caller_id,
        receiver_id=last_call.receiver_id,
        status=last_call.status,
        duration_seconds=last_call.duration_seconds,
        ice_state=last_call.ice_state,
        candidate_type=last_call.candidate_type,
        failure_reason=last_call.failure_reason,
    )

    event_payload = {
        'call_id': last_call.id,
        'booking_id': booking_id,
        'action': action,
        'status': last_call.status,
        'duration_seconds': last_call.duration_seconds,
        'failure_reason': last_call.failure_reason,
    }
    try:
        socketio.emit('call_action', event_payload, room=_get_call_room(last_call.id))
        socketio.emit('call_action', event_payload, room=_get_booking_room(booking_id))
    except Exception:
        pass

    # Khi ACCEPT, trả kèm ngay các tín hiệu Offer/ICE của người gọi để người nhận không tốn thêm 1 vòng HTTP GET
    initial_signals = []
    if action == 'ACCEPT':
        req_client_id = (data.get('client_id') or '').strip()
        sig_q = CallSignal.query.filter(CallSignal.call_id == last_call.id)
        if req_client_id:
            sig_q = sig_q.filter(CallSignal.client_id != req_client_id)
        rows = sig_q.order_by(CallSignal.id.asc()).limit(150).all()
        dirty = False
        for row in rows:
            initial_signals.append(row.to_dict())
            if row.consumed_at is None:
                row.consumed_at = now
                dirty = True
        if dirty:
            db.session.commit()

    return jsonify({
        'success': True,
        'call_id': last_call.id,
        'action': action,
        'status': last_call.status,
        'signals': initial_signals,
    })


@communication_bp.route('/call/stats', methods=['GET'])
def get_call_stats():
    """Thống kê giám sát chất lượng cuộc gọi WebRTC."""
    actor = _resolve_actor()
    if actor.get('invalid_token'):
        return jsonify({'success': False, 'message': 'Token không hợp lệ'}), 401

    q = CallSession.query
    if actor.get('authenticated') and actor['role_group'] == 'OPERATOR' and actor.get('company_id') and actor['raw_role'] != 'admin':
        q = q.filter(CallSession.company_id == actor['company_id'])

    all_calls = q.all()
    total = len(all_calls)
    connected = [c for c in all_calls if c.connected_at is not None or c.status == 'CONNECTED' or (c.duration_seconds or 0) > 0]
    failed = [c for c in all_calls if c.status == 'FAILED']
    missed = [c for c in all_calls if c.status == 'MISSED']
    rejected = [c for c in all_calls if c.status == 'REJECTED']
    relay_calls = [c for c in connected if (c.candidate_type or '').lower() == 'relay']

    connect_times = []
    for c in connected:
        if c.created_at and c.connected_at:
            diff = (c.connected_at - c.created_at).total_seconds()
            if 0 <= diff <= 120:
                connect_times.append(diff)

    return jsonify({
        'success': True,
        'stats': {
            'total_calls': total,
            'connected_calls': len(connected),
            'failed_calls': len(failed),
            'missed_calls': len(missed),
            'rejected_calls': len(rejected),
            'success_rate': round(len(connected) / total, 4) if total else 0.0,
            'failure_rate': round(len(failed) / total, 4) if total else 0.0,
            'avg_connect_seconds': round(sum(connect_times) / len(connect_times), 2) if connect_times else None,
            'turn_relay_rate': round(len(relay_calls) / len(connected), 4) if connected else 0.0,
        }
    })


# ---------------------------------------------------------------------------
# Socket.IO Real-Time Signaling Handlers
# ---------------------------------------------------------------------------

_socket_actors = {}  # sid -> actor dict


@socketio.on('connect')
def handle_socketio_connect(auth=None):
    token = None
    if isinstance(auth, dict):
        token = auth.get('token')
    if not token:
        token = request.args.get('token')
    if not token:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.lower().startswith('bearer '):
            token = auth_header.split(' ', 1)[1].strip()

    actor = _decode_jwt_from_token(token) if token else None
    if actor:
        _socket_actors[request.sid] = actor
        join_room(_get_user_room(actor['role_group'], actor['id']))
        if actor['role_group'] == 'OPERATOR' and actor.get('company_id'):
            join_room(_get_company_room(actor['company_id']))
        _log_call_event('socketio_connected', actor_id=actor['id'], role=actor['role_group'])
    return True


@socketio.on('disconnect')
def handle_socketio_disconnect():
    _socket_actors.pop(request.sid, None)


@socketio.on('join_call')
def handle_join_call(data):
    data = data or {}
    booking_id = data.get('booking_id')
    call_id = data.get('call_id')
    actor = _socket_actors.get(request.sid)

    if booking_id:
        booking = db.session.get(Booking, int(booking_id))
        if not booking or (actor and not _can_access_booking(booking, actor)):
            return {'success': False, 'message': 'Unauthorized'}
        join_room(_get_booking_room(booking_id))
    if call_id:
        join_room(_get_call_room(call_id))
    return {'success': True, 'booking_id': booking_id, 'call_id': call_id}


@socketio.on('leave_call')
def handle_leave_call(data):
    data = data or {}
    booking_id = data.get('booking_id')
    call_id = data.get('call_id')
    if booking_id:
        leave_room(_get_booking_room(booking_id))
    if call_id:
        leave_room(_get_call_room(call_id))
    return {'success': True}


@socketio.on('call_signal')
def handle_socket_call_signal(data):
    """Nhận tín hiệu WebRTC qua Socket.IO, lưu DB và chuyển tiếp ngay tới peer trong cùng room."""
    data = data or {}
    booking_id = int(data.get('booking_id') or 0)
    call_id = data.get('call_id')
    signal_type = (data.get('signal_type') or '').strip().lower()
    payload = data.get('payload')
    client_id = (data.get('client_id') or '').strip()
    actor = _socket_actors.get(request.sid)

    if not booking_id or signal_type not in ('offer', 'answer', 'candidate', 'renegotiate') or payload is None:
        return {'success': False, 'message': 'Invalid signal'}

    booking = db.session.get(Booking, booking_id)
    if not booking or (actor and not _can_access_booking(booking, actor)):
        return {'success': False, 'message': 'Unauthorized'}

    if call_id:
        call = db.session.get(CallSession, int(call_id))
    else:
        call = CallSession.query.filter_by(booking_id=booking_id).order_by(CallSession.id.desc()).first()
    if not call or call.status in ('ENDED', 'REJECTED', 'MISSED', 'FAILED'):
        return {'success': False, 'message': 'Call not active'}

    sender_role = _normalize_call_role(data.get('sender_role') or (actor['role_group'] if actor else 'PASSENGER'))
    client_id = client_id or sender_role
    payload_str = json.dumps(payload, sort_keys=True, ensure_ascii=False) if not isinstance(payload, str) else payload

    existing = CallSignal.query.filter_by(
        call_id=call.id,
        client_id=client_id,
        signal_type=signal_type,
        payload=payload_str,
    ).first()
    if existing:
        return {'success': True, 'signal_id': existing.id, 'duplicate': True}

    sender_id = actor.get('id') if actor else None
    receiver_id = call.receiver_id if sender_id == call.caller_id else call.caller_id
    sig = CallSignal(
        call_id=call.id,
        booking_id=booking_id,
        sender_id=sender_id,
        receiver_id=receiver_id,
        sender_role=sender_role,
        client_id=client_id,
        signal_type=signal_type,
        payload=payload_str,
        created_at=datetime.utcnow(),
    )
    db.session.add(sig)
    db.session.commit()

    sig_dict = sig.to_dict()
    socketio.emit('call_signal', sig_dict, room=_get_call_room(call.id), include_self=False)
    socketio.emit('call_signal', sig_dict, room=_get_booking_room(booking_id), include_self=False)
    return {'success': True, 'signal_id': sig.id, 'call_id': call.id}
