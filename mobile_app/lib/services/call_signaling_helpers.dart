// Pure-Dart helpers for WebRTC signaling deduplication and ICE candidate queuing.
// Separated so they can be thoroughly unit-tested without native WebRTC channels.

class SignalDeduplicator {
  final Set<int> _seenIds = {};
  final Set<String> _seenFingerprints = {};
  int _lastSignalId = 0;

  int get lastSignalId => _lastSignalId;

  /// Returns true if this signal has NOT been processed before, and records it.
  /// Uses DB signal `id` when available, plus canonical payload fingerprint
  /// (never relies on timestamp alone, preventing same-millisecond collisions).
  bool markIfNew(Map<String, dynamic> signal) {
    final rawId = signal['id'];
    final int? id = rawId is int ? rawId : int.tryParse('${rawId ?? ''}');
    if (id != null && id > 0) {
      if (_seenIds.contains(id)) {
        return false;
      }
      _seenIds.add(id);
      if (id > _lastSignalId) {
        _lastSignalId = id;
      }
    }

    final fingerprint = _buildFingerprint(signal);
    if (fingerprint != null) {
      if (_seenFingerprints.contains(fingerprint)) {
        return false;
      }
      _seenFingerprints.add(fingerprint);
    }

    return true;
  }

  String? _buildFingerprint(Map<String, dynamic> signal) {
    final type = (signal['signal_type'] ?? '').toString().toLowerCase();
    final payload = signal['payload'];
    if (payload is Map) {
      if (type == 'candidate') {
        final cand = (payload['candidate'] ?? '').toString();
        final sdpMid = (payload['sdpMid'] ?? '').toString();
        final mLine = (payload['sdpMLineIndex'] ?? '').toString();
        if (cand.isNotEmpty) {
          return 'candidate|$cand|$sdpMid|$mLine';
        }
      } else if (type == 'offer' || type == 'answer') {
        final sdp = (payload['sdp'] ?? '').toString();
        if (sdp.isNotEmpty) {
          return '$type|${sdp.hashCode}|${sdp.length}';
        }
      }
    }
    return null;
  }

  void clear() {
    _seenIds.clear();
    _seenFingerprints.clear();
    _lastSignalId = 0;
  }
}

class IceCandidateQueue<T> {
  final List<T> _pending = [];
  final Set<String> _fingerprints = {};
  bool _remoteDescriptionSet = false;

  bool get isRemoteDescriptionSet => _remoteDescriptionSet;
  int get pendingCount => _pending.length;

  /// Enqueue a candidate if remote description is not yet set.
  /// Returns true if candidate should be applied immediately (remote description already set),
  /// false if it was queued or ignored as duplicate.
  bool enqueueOrReady(T candidate, String fingerprint) {
    if (_fingerprints.contains(fingerprint)) {
      return false;
    }
    _fingerprints.add(fingerprint);

    if (_remoteDescriptionSet) {
      return true;
    }
    _pending.add(candidate);
    return false;
  }

  /// Mark remote description as set and return all queued candidates in FIFO order.
  List<T> markRemoteDescriptionSetAndDrain() {
    _remoteDescriptionSet = true;
    if (_pending.isEmpty) return const [];
    final drained = List<T>.from(_pending);
    _pending.clear();
    return drained;
  }

  void clear() {
    _pending.clear();
    _fingerprints.clear();
    _remoteDescriptionSet = false;
  }
}

/// Extracts ICE candidate type (`host`, `srflx`, `prflx`, `relay`) from SDP candidate line.
String? extractIceCandidateType(String? candidateLine) {
  if (candidateLine == null || candidateLine.isEmpty) return null;
  final match = RegExp(r'\btyp\s+(host|srflx|prflx|relay)\b', caseSensitive: false)
      .firstMatch(candidateLine);
  return match?.group(1)?.toLowerCase();
}
