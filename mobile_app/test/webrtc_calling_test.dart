import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_app/core/network/api_client.dart';
import 'package:mobile_app/services/call_signaling_helpers.dart';
import 'package:mobile_app/services/communication_service.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('SignalDeduplicator', () {
    test('does not drop distinct ICE candidates sharing the same timestamp', () {
      final dedup = SignalDeduplicator();
      const sameTs = '2026-12-13T08:00:00.000000';

      final c1 = {
        'id': 10,
        'signal_type': 'candidate',
        'timestamp': sameTs,
        'payload': {
          'candidate': 'candidate:1 1 udp 2122260223 192.168.1.2 50001 typ host',
          'sdpMid': '0',
          'sdpMLineIndex': 0,
        },
      };
      final c2 = {
        'id': 11,
        'signal_type': 'candidate',
        'timestamp': sameTs,
        'payload': {
          'candidate': 'candidate:2 1 udp 1686052607 14.161.1.2 50002 typ srflx',
          'sdpMid': '0',
          'sdpMLineIndex': 0,
        },
      };

      expect(dedup.markIfNew(c1), isTrue);
      expect(dedup.markIfNew(c2), isTrue);
      expect(dedup.lastSignalId, 11);
    });

    test('drops duplicate signal IDs and identical candidate payloads', () {
      final dedup = SignalDeduplicator();
      final c1 = {
        'id': 20,
        'signal_type': 'candidate',
        'payload': {
          'candidate': 'candidate:1 1 udp 2122260223 10.0.0.2 50001 typ host',
          'sdpMid': '0',
          'sdpMLineIndex': 0,
        },
      };
      final c1DupDifferentId = {
        'id': 21,
        'signal_type': 'candidate',
        'payload': {
          'candidate': 'candidate:1 1 udp 2122260223 10.0.0.2 50001 typ host',
          'sdpMid': '0',
          'sdpMLineIndex': 0,
        },
      };

      expect(dedup.markIfNew(c1), isTrue);
      expect(dedup.markIfNew(c1), isFalse);
      expect(dedup.markIfNew(c1DupDifferentId), isFalse);
    });
  });

  group('IceCandidateQueue', () {
    test('queues candidates before remote description and drains FIFO after', () {
      final queue = IceCandidateQueue<String>();
      expect(queue.isRemoteDescriptionSet, isFalse);

      // Arriving before remote description -> queued (returns false)
      expect(queue.enqueueOrReady('cand_1', 'fp_1'), isFalse);
      expect(queue.enqueueOrReady('cand_2', 'fp_2'), isFalse);
      // Duplicate candidate -> ignored
      expect(queue.enqueueOrReady('cand_1', 'fp_1'), isFalse);
      expect(queue.pendingCount, 2);

      final drained = queue.markRemoteDescriptionSetAndDrain();
      expect(drained, ['cand_1', 'cand_2']);
      expect(queue.pendingCount, 0);
      expect(queue.isRemoteDescriptionSet, isTrue);

      // Arriving after remote description -> ready immediately (returns true)
      expect(queue.enqueueOrReady('cand_3', 'fp_3'), isTrue);
      // Duplicate after remote description -> still rejected
      expect(queue.enqueueOrReady('cand_3', 'fp_3'), isFalse);
    });

    test('extractIceCandidateType parses host, srflx, and relay', () {
      expect(
        extractIceCandidateType('candidate:1 1 udp 2122260223 192.168.1.2 50001 typ host'),
        'host',
      );
      expect(
        extractIceCandidateType('candidate:2 1 udp 1686052607 14.161.1.2 50002 typ srflx raddr 192.168.1.2'),
        'srflx',
      );
      expect(
        extractIceCandidateType('candidate:3 1 udp 41885439 34.80.1.2 58200 typ relay raddr 14.161.1.2'),
        'relay',
      );
    });
  });

  group('CommunicationService media failure & cleanup', () {
    test('does not swallow getUserMedia error and transitions to failed', () async {
      final service = CommunicationService(
        ApiClient(),
        createPeerConnectionFn: (_) async {
          throw Exception('Simulated createPeerConnection should not hang');
        },
        getUserMediaFn: (_) async {
          throw Exception('Microphone permission denied');
        },
      );

      final ok = await service.initiateCall(
        bookingId: 999,
        callerRole: 'PASSENGER',
        callerName: 'Test User',
        receiverName: 'Tài xế',
      );

      expect(ok, isFalse);
      expect(service.callStatus, CallStatus.failed);
      expect(service.lastErrorMessage, isNotNull);
      expect(service.lastErrorMessage, isNotEmpty);

      service.dispose();
    });
  });
}
