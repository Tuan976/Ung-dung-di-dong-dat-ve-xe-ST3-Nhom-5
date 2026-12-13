import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:flutter_ringtone_player/flutter_ringtone_player.dart';
import 'package:flutter_webrtc/flutter_webrtc.dart';
import 'package:socket_io_client/socket_io_client.dart' as io;

import '../core/config/api_config.dart';
import '../core/network/api_client.dart';
import '../core/storage/secure_storage.dart';
import 'call_signaling_helpers.dart';

/// Chuẩn hóa trạng thái cuộc gọi WebRTC theo vòng đời thực tế.
enum CallStatus {
  idle,
  calling,
  ringing,
  connecting,
  connected,
  reconnecting,
  failed,
  ended,
  rejected,
}

typedef MediaStreamFactory = Future<MediaStream> Function(
  Map<String, dynamic> constraints,
);
typedef PeerConnectionFactory = Future<RTCPeerConnection> Function(
  Map<String, dynamic> configuration,
);

class CommunicationService extends ChangeNotifier {
  final ApiClient _apiClient;
  final SecureStorage _secureStorage;
  final MediaStreamFactory _getUserMediaFn;
  final PeerConnectionFactory _createPeerConnectionFn;

  CommunicationService(
    this._apiClient, {
    SecureStorage? secureStorage,
    MediaStreamFactory? getUserMediaFn,
    PeerConnectionFactory? createPeerConnectionFn,
  })  : _secureStorage = secureStorage ?? SecureStorage(),
        _getUserMediaFn =
            getUserMediaFn ?? ((c) => navigator.mediaDevices.getUserMedia(c)),
        _createPeerConnectionFn =
            createPeerConnectionFn ?? createPeerConnection;

  // Call states
  CallStatus _callStatus = CallStatus.idle;
  int? _activeBookingId;
  int? _activeCallId;
  String? _counterpartName;
  String? _counterpartRole;
  String? _myRole;
  String? _myClientId;
  String? _lastErrorMessage;
  String? _lastIceState;
  String? _selectedCandidateType;
  bool _hasTurnServer = false;
  int _callDurationSeconds = 0;

  Timer? _durationTimer;
  Timer? _pollTimer;
  Timer? _incomingCheckTimer;
  Timer? _connectTimeoutTimer;
  Timer? _reconnectTimer;
  Timer? _cleanupResetTimer;
  Timer? _candidateBatchTimer;

  final SignalDeduplicator _signalDeduplicator = SignalDeduplicator();
  final IceCandidateQueue<RTCIceCandidate> _iceQueue =
      IceCandidateQueue<RTCIceCandidate>();
  final Set<int> _handledIncomingCallIds = {};
  final List<Map<String, dynamic>> _pendingOutgoingCandidates = [];

  // Cached ICE/TURN config (pre-warmed on login so calls have 0ms TURN fetch delay)
  List<Map<String, dynamic>>? _cachedIceServers;
  DateTime? _iceServersCachedAt;

  bool _isMuted = false;
  bool _isSpeakerOn = true;
  bool _isRingtonePlaying = false;
  bool _isProcessingOffer = false;
  bool _isPollingStatus = false;
  bool _disposed = false;

  void _safeNotify() {
    if (!_disposed) {
      notifyListeners();
    }
  }

  // Monitoring parameters (prevents duplicate timers on widget rebuild)
  String? _monitorSignature;
  String? _monitorRole;
  int? _monitorUserId;
  int? _monitorCompanyId;
  String? _monitorPhone;
  int? _monitorTripId;

  // Socket.IO
  io.Socket? _socket;
  bool _socketConnected = false;

  // WebRTC
  RTCPeerConnection? _peerConnection;
  MediaStream? _localStream;
  MediaStream? _remoteStream;

  // Getters
  CallStatus get callStatus => _callStatus;
  int? get activeBookingId => _activeBookingId;
  int? get activeCallId => _activeCallId;
  String get counterpartName => _counterpartName ?? 'Đối phương';
  String get counterpartRole => _counterpartRole ?? '';
  String? get lastErrorMessage => _lastErrorMessage;
  String? get lastIceState => _lastIceState;
  String? get selectedCandidateType => _selectedCandidateType;
  bool get hasTurnServer => _hasTurnServer;
  bool get isSocketConnected => _socketConnected;
  String get connectionStageHint {
    if (_callStatus != CallStatus.connecting &&
        _callStatus != CallStatus.reconnecting) {
      return '';
    }
    final ice = (_lastIceState ?? 'new').replaceFirst('RTCIceConnectionState', '');
    final remote = _iceQueue.isRemoteDescriptionSet ? 'SDP OK' : 'Chờ SDP';
    final relay = _hasTurnServer ? 'STUN+TURN' : 'STUN';
    return '$remote • ICE: $ice • $relay';
  }
  int get callDurationSeconds => _callDurationSeconds;
  bool get isMuted => _isMuted;
  bool get isSpeakerOn => _isSpeakerOn;
  int get pendingIceCandidatesCount => _iceQueue.pendingCount;

  String get formattedDuration {
    final minutes = (_callDurationSeconds ~/ 60).toString().padLeft(2, '0');
    final seconds = (_callDurationSeconds % 60).toString().padLeft(2, '0');
    return '$minutes:$seconds';
  }

  void _logCall(String event, [Map<String, dynamic>? extra]) {
    final payload = <String, dynamic>{
      'event': event,
      'call_id': _activeCallId,
      'booking_id': _activeBookingId,
      'status': _callStatus.name,
      if (_lastIceState != null) 'ice_state': _lastIceState,
      if (extra != null) ...extra,
    };
    debugPrint('[TRIPLY_WEBRTC] $payload');
  }

  // --- 1. CHAT MESSAGING ---

  Future<Map<String, dynamic>?> getChatHistory(int bookingId) async {
    try {
      final res = await _apiClient.get('/communication/$bookingId/messages');
      if (res.statusCode == 200 && res.data is Map) {
        return Map<String, dynamic>.from(res.data);
      }
      return null;
    } catch (e) {
      debugPrint('Error getChatHistory: $e');
      return null;
    }
  }

  Future<Map<String, dynamic>?> sendMessage({
    required int bookingId,
    required String message,
    required String senderRole,
    required String senderName,
    String messageType = 'TEXT',
  }) async {
    try {
      final res = await _apiClient.post(
        '/communication/$bookingId/send',
        data: {
          'message': message,
          'sender_role': senderRole,
          'sender_name': senderName,
          'message_type': messageType,
        },
      );
      if (res.statusCode == 200 && res.data is Map) {
        return Map<String, dynamic>.from(res.data);
      }
      return null;
    } catch (e) {
      debugPrint('Error sendMessage: $e');
      return null;
    }
  }

  Future<void> registerFcmToken(String? token) async {
    try {
      await _apiClient.post(
        '/communication/fcm-token',
        data: {'fcm_token': token},
        retryOnConnectionFailure: false,
      );
    } catch (e) {
      debugPrint('[TRIPLY_WEBRTC] registerFcmToken error: $e');
    }
  }

  // --- 2. SOCKET.IO REAL-TIME SIGNALING ---

  String _resolveSocketBaseUrl() {
    final base = ApiConfig.baseUrl.trim();
    if (base.endsWith('/api/v1')) {
      return base.substring(0, base.length - '/api/v1'.length);
    }
    if (base.endsWith('/api/v1/')) {
      return base.substring(0, base.length - '/api/v1/'.length);
    }
    final uri = Uri.tryParse(base);
    if (uri != null && uri.hasScheme && uri.host.isNotEmpty) {
      return '${uri.scheme}://${uri.host}${uri.hasPort ? ':${uri.port}' : ''}';
    }
    return base;
  }

  Future<void> _connectSocketIfNeeded() async {
    if (_socket != null && (_socket!.connected || _socketConnected)) return;
    final token = await _secureStorage.getToken();
    final url = _resolveSocketBaseUrl();

    try {
      _socket?.dispose();
      _socket = io.io(
        url,
        io.OptionBuilder()
            .setTransports(['websocket', 'polling'])
            .enableReconnection()
            .setReconnectionAttempts(999)
            .setReconnectionDelay(1500)
            .setAuth({if (token != null && token.isNotEmpty) 'token': token})
            .setQuery({if (token != null && token.isNotEmpty) 'token': token})
            .build(),
      );

      _socket!.onConnect((_) {
        _socketConnected = true;
        _logCall('socket_connected');
        if (_activeBookingId != null) {
          _joinCallRoom(_activeBookingId!, _activeCallId);
        }
      });

      _socket!.onDisconnect((_) {
        _socketConnected = false;
        _logCall('socket_disconnected');
      });

      _socket!.on('incoming_call', (data) {
        if (data is Map) {
          _onIncomingCallDetected(Map<String, dynamic>.from(data));
        }
      });

      _socket!.on('call_signal', (data) {
        if (data is Map) {
          _processIncomingSignal(Map<String, dynamic>.from(data));
        }
      });

      _socket!.on('call_action', (data) {
        if (data is Map) {
          _handleRemoteCallAction(Map<String, dynamic>.from(data));
        }
      });
    } catch (e) {
      _socketConnected = false;
      _logCall('socket_init_error', {'error': e.toString()});
    }
  }

  void _joinCallRoom(int bookingId, int? callId) {
    if (_socket != null && _socketConnected) {
      _socket!.emit('join_call', {
        'booking_id': bookingId,
        if (callId != null) 'call_id': callId,
      });
    }
  }

  void _leaveCallRoom(int? bookingId, int? callId) {
    if (_socket != null && _socketConnected && bookingId != null) {
      _socket!.emit('leave_call', {
        'booking_id': bookingId,
        if (callId != null) 'call_id': callId,
      });
    }
  }

  void _disconnectSocket() {
    try {
      _socket?.disconnect();
      _socket?.dispose();
    } catch (_) {}
    _socket = null;
    _socketConnected = false;
  }

  // --- 3. INCOMING CALL MONITORING & LIFECYCLE ---

  /// Bắt đầu lắng nghe cuộc gọi đến (chống reset timer trùng lặp khi widget rebuild).
  void startIncomingCallMonitoring({
    required String role,
    int? userId,
    int? companyId,
    String? phone,
    int? tripId,
  }) {
    final normalizedRole = role.toUpperCase();
    final sig = '$normalizedRole|$userId|$companyId|${phone ?? ''}|$tripId';
    if (_monitorSignature == sig && _incomingCheckTimer?.isActive == true) {
      return;
    }

    _monitorSignature = sig;
    _monitorRole = normalizedRole;
    _monitorUserId = userId;
    _monitorCompanyId = companyId;
    _monitorPhone = phone;
    _monitorTripId = tripId;

    _connectSocketIfNeeded();
    // Pre-warm STUN/TURN config so placing/answering a call has 0ms fetch latency
    unawaited(_fetchIceServers());

    _incomingCheckTimer?.cancel();
    _incomingCheckTimer = Timer.periodic(
      const Duration(seconds: 2),
      (_) => _pollIncomingCallOnce(),
    );
    // Kiểm tra ngay lập tức 1 lần
    _pollIncomingCallOnce();
  }

  void stopIncomingCallMonitoring() {
    _incomingCheckTimer?.cancel();
    _incomingCheckTimer = null;
    _monitorSignature = null;
    _monitorRole = null;
    _monitorUserId = null;
    _monitorCompanyId = null;
    _monitorPhone = null;
    _monitorTripId = null;
    _disconnectSocket();
  }

  /// Gọi khi ứng dụng quay lại từ background sang foreground để đồng bộ ngay cuộc gọi đến.
  Future<void> onAppResumed() async {
    if (_monitorRole == null) return;
    await _connectSocketIfNeeded();
    if (_callStatus == CallStatus.idle) {
      await _pollIncomingCallOnce();
    } else if (_activeBookingId != null && _myRole != null) {
      await _pollCallStatusOnce(_activeBookingId!, _myRole!);
    }
  }

  /// Xử lý payload cuộc gọi đến từ Push Notification (FCM / Notification tap).
  void handlePushIncomingCall(Map<String, dynamic> data) {
    final bId = int.tryParse('${data['booking_id'] ?? ''}');
    if (bId == null || bId <= 0) return;
    final cId = int.tryParse('${data['call_id'] ?? ''}');
    _onIncomingCallDetected({
      'id': cId,
      'call_id': cId,
      'booking_id': bId,
      'caller_name': data['caller_name'] ?? 'Đối phương',
      'caller_role': data['caller_role'] ?? 'PASSENGER',
    });
  }

  Future<void> _pollIncomingCallOnce() async {
    if (_callStatus != CallStatus.idle || _monitorRole == null) return;
    try {
      final query = <String, dynamic>{'role': _monitorRole};
      if (_monitorUserId != null) query['user_id'] = _monitorUserId;
      if (_monitorCompanyId != null) query['company_id'] = _monitorCompanyId;
      if (_monitorPhone != null && _monitorPhone!.isNotEmpty) {
        query['phone'] = _monitorPhone;
      }
      if (_monitorTripId != null) query['trip_id'] = _monitorTripId;

      final res = await _apiClient.get(
        '/communication/check-incoming',
        queryParameters: query,
      );

      if (res.statusCode == 200 && res.data is Map) {
        final data = res.data;
        if (data['has_incoming'] == true && data['call'] is Map) {
          _onIncomingCallDetected(Map<String, dynamic>.from(data['call']));
        }
      }
    } catch (_) {}
  }

  void _onIncomingCallDetected(Map<String, dynamic> call) {
    if (_callStatus != CallStatus.idle) return;

    final rawCallId = call['call_id'] ?? call['id'];
    final int? callId =
        rawCallId is int ? rawCallId : int.tryParse('${rawCallId ?? ''}');
    if (callId != null && _handledIncomingCallIds.contains(callId)) {
      return;
    }

    final callerRole = (call['caller_role'] ?? 'PASSENGER').toString().toUpperCase();
    // Không tự đổ chuông cuộc gọi do chính role của mình tạo ra
    if (_monitorRole != null && callerRole == _monitorRole) {
      return;
    }

    final bookingId = call['booking_id'] is int
        ? call['booking_id'] as int
        : int.tryParse('${call['booking_id'] ?? ''}');
    if (bookingId == null || bookingId <= 0) return;

    if (callId != null) {
      _handledIncomingCallIds.add(callId);
    }

    _cleanupResetTimer?.cancel();
    _signalDeduplicator.clear();
    _iceQueue.clear();
    _activeCallId = callId;
    _activeBookingId = bookingId;
    _lastErrorMessage = null;
    _lastIceState = null;
    _selectedCandidateType = null;
    _counterpartName = (call['caller_name'] ?? 'Đối phương').toString();
    _counterpartRole =
        callerRole == 'PASSENGER' ? 'Hành khách' : 'Tài xế / Nhà xe';
    _myRole = callerRole == 'PASSENGER' ? 'OPERATOR' : 'PASSENGER';
    _myClientId = '${_myRole}_${DateTime.now().microsecondsSinceEpoch}';
    _callStatus = CallStatus.ringing;
    _callDurationSeconds = 0;
    _isMuted = false;
    _isSpeakerOn = true;
    notifyListeners();

    _logCall('incoming_call_detected');
    _joinCallRoom(bookingId, callId);
    _playRingtone();
    _startCallStatusPolling(bookingId, _myRole!, fastMode: true);
  }

  // --- 4. CALL ACTIONS (INITIATE / ANSWER / REJECT / END) ---

  /// Khởi tạo cuộc gọi đi từ thiết bị hiện tại.
  Future<bool> initiateCall({
    required int bookingId,
    required String callerRole,
    required String callerName,
    required String receiverName,
  }) async {
    _cleanupResetTimer?.cancel();
    _stopRingtone();
    _signalDeduplicator.clear();
    _iceQueue.clear();

    final normalizedRole = callerRole.toUpperCase() == 'PASSENGER'
        ? 'PASSENGER'
        : 'OPERATOR';

    _activeBookingId = bookingId;
    _activeCallId = null;
    _counterpartName = receiverName;
    _counterpartRole =
        normalizedRole == 'PASSENGER' ? 'Tài xế / Nhà xe' : 'Hành khách';
    _myRole = normalizedRole;
    _myClientId = '${normalizedRole}_${DateTime.now().microsecondsSinceEpoch}';
    _lastErrorMessage = null;
    _lastIceState = null;
    _selectedCandidateType = null;
    _callStatus = CallStatus.calling;
    _callDurationSeconds = 0;
    _isMuted = false;
    _isSpeakerOn = true;
    notifyListeners();

    // 1. Chạy SONG SONG khởi tạo WebRTC/Micro + tạo CallSession trên Backend (tiết kiệm ~1-1.5s)
    bool mediaReady = false;
    int? createdCallId;
    String? serverError;

    await Future.wait([
      () async {
        mediaReady = await _initWebRTC();
      }(),
      () async {
        try {
          final res = await _apiClient.post(
            '/communication/call/start',
            data: {
              'booking_id': bookingId,
              'caller_role': normalizedRole,
              'caller_name': callerName,
            },
          );
          if (res.statusCode == 200 && res.data is Map) {
            final rawId = res.data['call_id'] ?? res.data['call']?['id'];
            createdCallId =
                rawId is int ? rawId : int.tryParse('${rawId ?? ''}');
          } else {
            serverError = 'Không thể khởi tạo phiên cuộc gọi trên máy chủ.';
          }
        } catch (e) {
          serverError = 'Không thể kết nối máy chủ cuộc gọi: $e';
        }
      }(),
    ]);

    _activeCallId = createdCallId;

    if (!mediaReady) {
      // Nếu micro lỗi nhưng server đã tạo call, đóng phiên call trên server ngay
      if (createdCallId != null) {
        unawaited(
          _apiClient
              .post(
                '/communication/call/action',
                data: {
                  'booking_id': bookingId,
                  'call_id': createdCallId,
                  'action': 'FAILED',
                  'failure_reason': 'MIC_PERMISSION_OR_HARDWARE_ERROR',
                },
                retryOnConnectionFailure: false,
              )
              .then((_) {}, onError: (_) {}),
        );
      }
      return false;
    }

    if (serverError != null || _activeCallId == null) {
      await _failCall(serverError ?? 'Không thể khởi tạo phiên cuộc gọi.');
      return false;
    }

    _logCall('call_initiated', {'has_turn': _hasTurnServer});
    unawaited(_connectSocketIfNeeded());
    _joinCallRoom(bookingId, _activeCallId);

    // 2. Tạo và gửi SDP Offer
    final offerOk = await _createOffer(bookingId, normalizedRole);
    if (!offerOk) {
      await _failCall('Không thể khởi tạo phiên thoại WebRTC (Offer).');
      return false;
    }

    // 3. Lắng nghe phản hồi & tín hiệu tốc độ cao (300ms khi bắt tay)
    _startCallStatusPolling(bookingId, normalizedRole, fastMode: true);
    return true;
  }

  /// Chấp nhận nghe máy khi có cuộc gọi đến (tối ưu song song ACCEPT + WebRTC + nhận Offer ngay).
  Future<void> answerCall({required int bookingId, required String role}) async {
    _cleanupResetTimer?.cancel();
    // Dừng nhạc chuông TRƯỚC khi cấu hình AudioSession / WebRTC để tránh xung đột iOS AVAudioSession
    await _stopRingtoneAndYield();

    final normalizedRole =
        role.toUpperCase() == 'PASSENGER' ? 'PASSENGER' : 'OPERATOR';

    _activeBookingId = bookingId;
    _myRole = normalizedRole;
    _myClientId ??=
        '${normalizedRole}_${DateTime.now().microsecondsSinceEpoch}';
    _lastErrorMessage = null;
    _signalDeduplicator.clear();
    _iceQueue.clear();
    _callStatus = CallStatus.connecting;
    notifyListeners();

    // 1. Chạy SONG SONG: báo ACCEPT (lấy kèm Offer + ICE của người gọi) VÀ khởi tạo WebRTC/Micro
    bool acceptOk = false;
    bool mediaReady = false;
    List<dynamic> initialSignals = const [];

    await Future.wait([
      () async {
        try {
          final res = await _apiClient.post(
            '/communication/call/action',
            data: {
              'booking_id': bookingId,
              if (_activeCallId != null) 'call_id': _activeCallId,
              'action': 'ACCEPT',
              'client_id': _myClientId,
            },
            retryOnConnectionFailure: false,
          );
          if (res.statusCode == 200 && res.data is Map) {
            acceptOk = true;
            final rawId = res.data['call_id'];
            if (rawId != null) {
              _activeCallId = rawId is int ? rawId : int.tryParse('$rawId');
            }
            if (res.data['signals'] is List) {
              initialSignals = res.data['signals'] as List;
            }
          }
        } catch (_) {
          acceptOk = false;
        }
      }(),
      () async {
        mediaReady = await _initWebRTC();
      }(),
    ]);

    if (!acceptOk) {
      await _failCall('Cuộc gọi không còn khả dụng hoặc đã kết thúc.');
      return;
    }
    if (!mediaReady) {
      return;
    }

    unawaited(_connectSocketIfNeeded());
    _joinCallRoom(bookingId, _activeCallId);
    _startConnectTimeout();

    // 2. Xử lý ngay Offer + ICE trả kèm trong response ACCEPT (tiết kiệm 1 vòng HTTP GET!)
    if (initialSignals.isNotEmpty) {
      for (final raw in initialSignals) {
        if (raw is Map) {
          await _processIncomingSignal(Map<String, dynamic>.from(raw));
        }
      }
    } else {
      await _pollCallStatusOnce(bookingId, normalizedRole);
    }

    // 3. Tiếp tục đồng bộ nhanh 300ms trong lúc đang bắt tay ICE
    _startCallStatusPolling(bookingId, normalizedRole, fastMode: true);
  }

  Future<void> rejectCall({required int bookingId}) async {
    _stopRingtone();
    _callStatus = CallStatus.rejected;
    notifyListeners();

    try {
      await _apiClient.post(
        '/communication/call/action',
        data: {
          'booking_id': bookingId,
          if (_activeCallId != null) 'call_id': _activeCallId,
          'action': 'REJECT',
        },
        retryOnConnectionFailure: false,
      );
    } catch (_) {}

    await _cleanUpCall();
  }

  Future<void> endCall({int? bookingId}) async {
    final bId = bookingId ?? _activeBookingId;
    final cId = _activeCallId;
    _stopRingtone();

    if (bId != null) {
      try {
        await _apiClient.post(
          '/communication/call/action',
          data: {
            'booking_id': bId,
            if (cId != null) 'call_id': cId,
            'action': 'END',
            'duration_seconds': _callDurationSeconds,
            if (_lastIceState != null) 'ice_state': _lastIceState,
            if (_selectedCandidateType != null)
              'candidate_type': _selectedCandidateType,
          },
          retryOnConnectionFailure: false,
        );
      } catch (_) {}
    }

    _callStatus = CallStatus.ended;
    notifyListeners();
    await _cleanUpCall();
  }

  void toggleMute() {
    _isMuted = !_isMuted;
    final audioTrack = _localStream?.getAudioTracks().firstOrNull;
    if (audioTrack != null) {
      audioTrack.enabled = !_isMuted;
      try {
        Helper.setMicrophoneMute(_isMuted, audioTrack);
      } catch (_) {}
    }
    notifyListeners();
  }

  Future<void> toggleSpeaker() async {
    _isSpeakerOn = !_isSpeakerOn;
    await _applyAudioRoute();
    notifyListeners();
  }

  // --- 5. AUDIO CONFIGURATION (ANDROID & iOS) ---

  void _playRingtone() {
    if (_isRingtonePlaying || kIsWeb) return;
    try {
      _isRingtonePlaying = true;
      FlutterRingtonePlayer().play(
        fromAsset: null,
        android: AndroidSounds.ringtone,
        ios: IosSounds.glass,
        looping: true,
        volume: 1.0,
      );
    } catch (e) {
      _isRingtonePlaying = false;
      _logCall('ringtone_play_error', {'error': e.toString()});
    }
  }

  void _stopRingtone() {
    if (!_isRingtonePlaying || kIsWeb) return;
    _isRingtonePlaying = false;
    try {
      FlutterRingtonePlayer().stop().catchError((_) {});
    } catch (_) {}
  }

  Future<void> _stopRingtoneAndYield() async {
    final wasPlaying = _isRingtonePlaying;
    _stopRingtone();
    if (!kIsWeb && wasPlaying) {
      // Đợi ngắn 50ms để iOS/Android giải phóng luồng phát chuông trước khi mở VoiceChat
      await Future.delayed(const Duration(milliseconds: 50));
    }
  }

  Future<void> _configureAudioSession() async {
    if (kIsWeb) return;
    try {
      if (defaultTargetPlatform == TargetPlatform.iOS) {
        await Helper.setAppleAudioConfiguration(
          AppleAudioConfiguration(
            appleAudioCategory: AppleAudioCategory.playAndRecord,
            appleAudioCategoryOptions: {
              AppleAudioCategoryOption.allowBluetooth,
              if (_isSpeakerOn) AppleAudioCategoryOption.defaultToSpeaker,
            },
            appleAudioMode: AppleAudioMode.voiceChat,
          ),
        );
        await Helper.ensureAudioSession();
      } else if (defaultTargetPlatform == TargetPlatform.android) {
        await Helper.setAndroidAudioConfiguration(
          AndroidAudioConfiguration.communication,
        );
      }
    } catch (e) {
      _logCall('audio_session_config_warn', {'error': e.toString()});
    }
  }

  Future<void> _applyAudioRoute() async {
    if (kIsWeb) return;
    try {
      await Helper.setSpeakerphoneOn(_isSpeakerOn);
      if (defaultTargetPlatform == TargetPlatform.iOS) {
        await Helper.setAppleAudioIOMode(
          AppleAudioIOMode.localAndRemote,
          preferSpeakerOutput: _isSpeakerOn,
        );
      }
    } catch (e) {
      _logCall('audio_route_warn', {'error': e.toString()});
    }
  }

  // --- 6. WebRTC CORE + TURN + ICE QUEUE ---

  Future<List<Map<String, dynamic>>> _fetchIceServers({bool forceRefresh = false}) async {
    const fallbackStun = <Map<String, dynamic>>[
      {'urls': 'stun:stun.l.google.com:19302'},
      {'urls': 'stun:stun.cloudflare.com:3478'},
    ];
    if (!forceRefresh &&
        _cachedIceServers != null &&
        _iceServersCachedAt != null &&
        DateTime.now().difference(_iceServersCachedAt!) <
            const Duration(minutes: 20)) {
      return _cachedIceServers!;
    }
    try {
      final res = await _apiClient.get('/communication/turn-config');
      if (res.statusCode == 200 && res.data is Map) {
        final rawServers = res.data['iceServers'];
        _hasTurnServer = res.data['has_turn'] == true;
        if (rawServers is List && rawServers.isNotEmpty) {
          final parsed = rawServers
              .whereType<Map>()
              .map((m) => Map<String, dynamic>.from(m))
              .toList();
          _cachedIceServers = parsed;
          _iceServersCachedAt = DateTime.now();
          return parsed;
        }
      }
    } catch (e) {
      _logCall('turn_config_fetch_fallback', {'error': e.toString()});
    }
    _hasTurnServer = false;
    return fallbackStun;
  }

  Future<bool> _initWebRTC() async {
    try {
      await _configureAudioSession();
      final iceServers = await _fetchIceServers();

      final configuration = <String, dynamic>{
        'iceServers': iceServers,
        'sdpSemantics': 'unified-plan',
        'bundlePolicy': 'max-bundle',
        'rtcpMuxPolicy': 'require',
        'iceCandidatePoolSize': 2,
      };

      _peerConnection = await _createPeerConnectionFn(configuration);

      final mediaConstraints = <String, dynamic>{
        'audio': {
          'echoCancellation': true,
          'noiseSuppression': true,
          'autoGainControl': true,
        },
        'video': false,
      };

      try {
        _localStream = await _getUserMediaFn(mediaConstraints);
      } catch (micErr) {
        _logCall('mic_init_failed', {'error': micErr.toString()});
        await _failCall(
          'Không thể truy cập Micro. Vui lòng cấp quyền Micro trong Cài đặt thiết bị rồi thử lại.',
          failureCode: 'MIC_PERMISSION_OR_HARDWARE_ERROR',
        );
        return false;
      }

      for (final track in _localStream!.getTracks()) {
        track.enabled = !_isMuted;
        await _peerConnection!.addTrack(track, _localStream!);
      }

      _peerConnection!.onTrack = (RTCTrackEvent event) {
        if (event.track.kind == 'audio') {
          event.track.enabled = true;
        }
        if (event.streams.isNotEmpty) {
          _remoteStream = event.streams[0];
          for (final track in _remoteStream!.getAudioTracks()) {
            track.enabled = true;
          }
          // Trên iOS không gọi lại setAppleAudioIOMode ở đây để tránh CoreAudio restart gây trễ tiếng
          if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
            unawaited(_applyAudioRoute());
          }
          _safeNotify();
        }
      };

      _peerConnection!.onIceCandidate = (RTCIceCandidate candidate) {
        final candStr = candidate.candidate;
        if (_activeBookingId != null && candStr != null && candStr.isNotEmpty) {
          final candType = extractIceCandidateType(candStr);
          if (candType == 'relay' || _selectedCandidateType == null) {
            _selectedCandidateType = candType;
          }
          _queueOutgoingIceCandidate(candidate.toMap());
        }
      };

      _peerConnection!.onSignalingState = (RTCSignalingState state) {
        _logCall('signaling_state', {'signaling_state': state.name});
      };

      _peerConnection!.onIceConnectionState = (RTCIceConnectionState state) {
        _onIceConnectionStateChanged(state);
      };

      _peerConnection!.onConnectionState = (RTCPeerConnectionState state) {
        _onPeerConnectionStateChanged(state);
      };

      // Android cần setSpeakerphoneOn ban đầu; iOS đã set defaultToSpeaker trong _configureAudioSession
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        await _applyAudioRoute();
      }
      return true;
    } catch (e) {
      _logCall('webrtc_init_failed', {'error': e.toString()});
      await _failCall(
        'Lỗi khởi tạo kết nối âm thanh WebRTC.',
        failureCode: 'WEBRTC_INIT_ERROR',
      );
      return false;
    }
  }

  void _onIceConnectionStateChanged(RTCIceConnectionState state) {
    _lastIceState = state.name;
    _logCall('ice_connection_state_changed', {'ice_state': state.name});

    if (_callStatus == CallStatus.ended ||
        _callStatus == CallStatus.rejected ||
        _callStatus == CallStatus.idle) {
      return;
    }

    switch (state) {
      case RTCIceConnectionState.RTCIceConnectionStateChecking:
        if (_callStatus != CallStatus.connected) {
          _callStatus = CallStatus.connecting;
          notifyListeners();
        }
        break;
      case RTCIceConnectionState.RTCIceConnectionStateConnected:
      case RTCIceConnectionState.RTCIceConnectionStateCompleted:
        _markWebRtcConnected();
        break;
      case RTCIceConnectionState.RTCIceConnectionStateDisconnected:
        if (_callStatus == CallStatus.connected ||
            _callStatus == CallStatus.connecting) {
          _callStatus = CallStatus.reconnecting;
          notifyListeners();
          _scheduleReconnectRecovery();
        }
        break;
      case RTCIceConnectionState.RTCIceConnectionStateFailed:
        _failCall(
          _hasTurnServer
              ? 'Kết nối mạng không ổn định, không thể duy trì cuộc gọi.'
              : 'Không thể kết nối xuyên mạng (thiếu TURN Relay server).',
          failureCode: 'ICE_CONNECTION_FAILED',
        );
        break;
      case RTCIceConnectionState.RTCIceConnectionStateClosed:
      case RTCIceConnectionState.RTCIceConnectionStateNew:
      case RTCIceConnectionState.RTCIceConnectionStateCount:
        break;
    }
  }

  void _onPeerConnectionStateChanged(RTCPeerConnectionState state) {
    _logCall('peer_connection_state_changed', {'peer_state': state.name});
    if (_callStatus == CallStatus.ended ||
        _callStatus == CallStatus.rejected ||
        _callStatus == CallStatus.idle) {
      return;
    }
    if (state == RTCPeerConnectionState.RTCPeerConnectionStateConnected) {
      _markWebRtcConnected();
    } else if (state == RTCPeerConnectionState.RTCPeerConnectionStateFailed) {
      _failCall(
        'Kết nối cuộc gọi bị gián đoạn.',
        failureCode: 'PEER_CONNECTION_FAILED',
      );
    }
  }

  void _markWebRtcConnected() {
    _connectTimeoutTimer?.cancel();
    _reconnectTimer?.cancel();
    _stopRingtone();

    final wasAlreadyConnected = _callStatus == CallStatus.connected;
    _callStatus = CallStatus.connected;
    if (!wasAlreadyConnected && _durationTimer == null) {
      _startDurationTimer();
    }
    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
      unawaited(_applyAudioRoute());
    }
    _safeNotify();

    // Giảm tần suất polling dự phòng khi đã kết nối ổn định
    if (_activeBookingId != null && _myRole != null) {
      _startCallStatusPolling(_activeBookingId!, _myRole!, fastMode: false);
    }

    if (!wasAlreadyConnected && _activeBookingId != null) {
      unawaited(
        _apiClient
            .post(
              '/communication/call/action',
              data: {
                'booking_id': _activeBookingId,
                if (_activeCallId != null) 'call_id': _activeCallId,
                'action': 'CONNECTED',
                if (_lastIceState != null) 'ice_state': _lastIceState,
                if (_selectedCandidateType != null)
                  'candidate_type': _selectedCandidateType,
              },
              retryOnConnectionFailure: false,
            )
            .then((_) {}, onError: (_) {}),
      );
    }
  }

  void _startConnectTimeout() {
    _connectTimeoutTimer?.cancel();
    _connectTimeoutTimer = Timer(const Duration(seconds: 25), () {
      if (_callStatus == CallStatus.connecting ||
          _callStatus == CallStatus.reconnecting) {
        _failCall(
          'Hết thời gian kết nối âm thanh. Vui lòng kiểm tra mạng và thử lại.',
          failureCode: 'WEBRTC_CONNECT_TIMEOUT',
        );
      }
    });
  }

  void _scheduleReconnectRecovery() {
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(const Duration(seconds: 12), () {
      if (_callStatus == CallStatus.reconnecting) {
        _failCall(
          'Mất kết nối mạng quá lâu. Cuộc gọi đã kết thúc.',
          failureCode: 'ICE_RECONNECT_TIMEOUT',
        );
      }
    });
  }

  Future<void> _failCall(String userMessage, {String? failureCode}) async {
    _connectTimeoutTimer?.cancel();
    _reconnectTimer?.cancel();
    _stopRingtone();
    _lastErrorMessage = userMessage;
    _callStatus = CallStatus.failed;
    notifyListeners();

    final bId = _activeBookingId;
    final cId = _activeCallId;
    if (bId != null && cId != null) {
      try {
        await _apiClient.post(
          '/communication/call/action',
          data: {
            'booking_id': bId,
            'call_id': cId,
            'action': 'FAILED',
            'duration_seconds': _callDurationSeconds,
            'failure_reason': failureCode ?? 'CALL_FAILED',
            if (_lastIceState != null) 'ice_state': _lastIceState,
          },
          retryOnConnectionFailure: false,
        );
      } catch (_) {}
    }

    await _cleanUpCall(resetDelay: const Duration(seconds: 3));
  }

  Future<bool> _createOffer(int bookingId, String role) async {
    if (_peerConnection == null) return false;
    try {
      final description = await _peerConnection!.createOffer({
        'offerToReceiveAudio': true,
        'offerToReceiveVideo': false,
      });
      await _peerConnection!.setLocalDescription(description);
      await _sendSignal(
        bookingId,
        'offer',
        description.toMap(),
        senderRole: role,
        clientId: _myClientId,
      );
      return true;
    } catch (e) {
      _logCall('create_offer_error', {'error': e.toString()});
      return false;
    }
  }

  Future<void> _sendSignal(
    int bookingId,
    String type,
    Map<String, dynamic> payload, {
    String? senderRole,
    String? clientId,
  }) async {
    final data = <String, dynamic>{
      'booking_id': bookingId,
      if (_activeCallId != null) 'call_id': _activeCallId,
      'signal_type': type,
      'payload': payload,
      'sender_role': senderRole ?? _myRole ?? 'PASSENGER',
      'client_id':
          clientId ?? _myClientId ?? 'client_${DateTime.now().microsecondsSinceEpoch}',
    };

    // Offer/Answer LUÔN gửi qua HTTP POST để đảm bảo lưu chắc chắn vào DB
    // (tránh mất gói khi shared hosting cPanel không giữ ổn định WebSocket Socket.IO).
    // Server sẽ tự lưu DB và broadcast lại qua Socket.IO room.
    final isCriticalSdp = type == 'offer' || type == 'answer';
    if (!isCriticalSdp && _socket != null && _socketConnected) {
      try {
        _socket!.emit('call_signal', data);
        return;
      } catch (_) {}
    }

    try {
      await _apiClient.post(
        '/communication/call/signal',
        data: data,
      );
    } catch (e) {
      _logCall('send_signal_error', {'type': type, 'error': e.toString()});
    }
  }

  void _queueOutgoingIceCandidate(Map<String, dynamic> candidatePayload) {
    final bId = _activeBookingId;
    if (bId == null) return;

    // Luôn gom batch 80ms gửi qua HTTP /signals-batch để lưu chắc chắn vào DB
    // (server sẽ đồng thời emit qua Socket.IO room, tránh mất candidate trên cPanel multi-worker).
    _pendingOutgoingCandidates.add({
      'signal_type': 'candidate',
      'payload': candidatePayload,
    });
    _candidateBatchTimer ??= Timer(const Duration(milliseconds: 80), () {
      _candidateBatchTimer = null;
      unawaited(_flushOutgoingCandidatesBatch());
    });
  }

  Future<void> _flushOutgoingCandidatesBatch() async {
    final bId = _activeBookingId;
    if (bId == null || _pendingOutgoingCandidates.isEmpty) return;

    final batch = List<Map<String, dynamic>>.from(_pendingOutgoingCandidates);
    _pendingOutgoingCandidates.clear();

    try {
      await _apiClient.post(
        '/communication/call/signals-batch',
        data: {
          'booking_id': bId,
          if (_activeCallId != null) 'call_id': _activeCallId,
          'sender_role': _myRole ?? 'PASSENGER',
          'client_id': _myClientId ?? 'client',
          'signals': batch,
        },
        retryOnConnectionFailure: false,
      );
    } catch (_) {
      // Fallback tương thích ngược nếu server chưa cập nhật /signals-batch
      for (final item in batch) {
        await _sendSignal(
          bId,
          item['signal_type'].toString(),
          Map<String, dynamic>.from(item['payload'] as Map),
          senderRole: _myRole,
          clientId: _myClientId,
        );
      }
    }
  }

  // --- 7. SIGNAL PROCESSING & POLLING FALLBACK ---

  void _startCallStatusPolling(
    int bookingId,
    String role, {
    bool fastMode = true,
  }) {
    _pollTimer?.cancel();
    final interval = fastMode
        ? const Duration(milliseconds: 300)
        : const Duration(seconds: 3);
    _pollTimer = Timer.periodic(interval, (timer) async {
      if (_callStatus == CallStatus.ended ||
          _callStatus == CallStatus.rejected ||
          _callStatus == CallStatus.failed ||
          _callStatus == CallStatus.idle) {
        timer.cancel();
        return;
      }
      if (_isPollingStatus) return;
      _isPollingStatus = true;
      try {
        await _pollCallStatusOnce(bookingId, role);
      } finally {
        _isPollingStatus = false;
      }
    });
  }

  Future<void> _pollCallStatusOnce(int bookingId, String role) async {
    try {
      final res = await _apiClient.get(
        '/communication/$bookingId/call-status',
        queryParameters: {
          'role': role,
          if (_myClientId != null) 'client_id': _myClientId,
          if (_activeCallId != null) 'call_id': _activeCallId,
          'after_id': _signalDeduplicator.lastSignalId,
        },
      );

      if (res.statusCode == 200 && res.data is Map) {
        final data = Map<String, dynamic>.from(res.data);
        final status = (data['status'] ?? '').toString().toUpperCase();

        if (status == 'CONNECTING' && _callStatus == CallStatus.calling) {
          _stopRingtone();
          _callStatus = CallStatus.connecting;
          _startConnectTimeout();
          notifyListeners();
        } else if (status == 'REJECTED' ||
            status == 'ENDED' ||
            status == 'MISSED' ||
            status == 'FAILED') {
          _handleRemoteCallAction({'status': status});
          return;
        }

        final signals = data['signals'] as List?;
        if (signals != null) {
          for (final raw in signals) {
            if (raw is Map) {
              await _processIncomingSignal(Map<String, dynamic>.from(raw));
            }
          }
        }
      }
    } catch (_) {}
  }

  void _handleRemoteCallAction(Map<String, dynamic> data) {
    final remoteCallId = data['call_id'];
    if (_activeCallId != null &&
        remoteCallId != null &&
        int.tryParse('$remoteCallId') != _activeCallId) {
      return;
    }

    final status = (data['status'] ?? '').toString().toUpperCase();
    if (status == 'CONNECTING' && _callStatus == CallStatus.calling) {
      _stopRingtone();
      _callStatus = CallStatus.connecting;
      _startConnectTimeout();
      notifyListeners();
    } else if (status == 'REJECTED') {
      if (_callStatus != CallStatus.rejected && _callStatus != CallStatus.idle) {
        _stopRingtone();
        _callStatus = CallStatus.rejected;
        notifyListeners();
        _cleanUpCall();
      }
    } else if (status == 'ENDED' || status == 'MISSED') {
      if (_callStatus != CallStatus.ended && _callStatus != CallStatus.idle) {
        _stopRingtone();
        _callStatus = CallStatus.ended;
        notifyListeners();
        _cleanUpCall();
      }
    } else if (status == 'FAILED') {
      if (_callStatus != CallStatus.failed && _callStatus != CallStatus.idle) {
        _stopRingtone();
        _lastErrorMessage = 'Đối phương gặp sự cố kết nối âm thanh.';
        _callStatus = CallStatus.failed;
        notifyListeners();
        _cleanUpCall();
      }
    }
  }

  Future<void> _processIncomingSignal(Map<String, dynamic> signal) async {
    // Bỏ qua tín hiệu từ chính client này hoặc khác call_id
    if (signal['client_id'] != null && signal['client_id'] == _myClientId) {
      return;
    }
    final sigCallId = signal['call_id'];
    if (_activeCallId != null &&
        sigCallId != null &&
        int.tryParse('$sigCallId') != _activeCallId) {
      return;
    }

    final type = (signal['signal_type'] ?? '').toString().toLowerCase();
    final payload = signal['payload'];
    if (_peerConnection == null || payload is! Map) return;
    if (!_signalDeduplicator.markIfNew(signal)) return;

    try {
      if (type == 'answer') {
        await _peerConnection!.setRemoteDescription(
          RTCSessionDescription(
            payload['sdp']?.toString(),
            payload['type']?.toString(),
          ),
        );
        await _flushPendingIceCandidates();
      } else if (type == 'offer') {
        if (_isProcessingOffer) return;
        _isProcessingOffer = true;
        try {
          await _peerConnection!.setRemoteDescription(
            RTCSessionDescription(
              payload['sdp']?.toString(),
              payload['type']?.toString(),
            ),
          );
          await _flushPendingIceCandidates();

          final answer = await _peerConnection!.createAnswer({
            'offerToReceiveAudio': true,
            'offerToReceiveVideo': false,
          });
          await _peerConnection!.setLocalDescription(answer);
          if (_activeBookingId != null) {
            await _sendSignal(
              _activeBookingId!,
              'answer',
              answer.toMap(),
              senderRole: _myRole,
              clientId: _myClientId,
            );
          }
        } finally {
          _isProcessingOffer = false;
        }
      } else if (type == 'candidate') {
        final candStr = payload['candidate']?.toString();
        if (candStr == null || candStr.isEmpty) return;
        final sdpMid = payload['sdpMid']?.toString();
        final mLineRaw = payload['sdpMLineIndex'];
        final int? mLine =
            mLineRaw is int ? mLineRaw : int.tryParse('${mLineRaw ?? ''}');

        final candidate = RTCIceCandidate(candStr, sdpMid, mLine);
        final fingerprint = '$candStr|${sdpMid ?? ''}|${mLine ?? ''}';
        final readyNow = _iceQueue.enqueueOrReady(candidate, fingerprint);
        if (readyNow) {
          await _peerConnection!.addCandidate(candidate);
        }
      }
    } catch (e) {
      _logCall('signal_process_error', {'type': type, 'error': e.toString()});
    }
  }

  Future<void> _flushPendingIceCandidates() async {
    final drained = _iceQueue.markRemoteDescriptionSetAndDrain();
    if (_peerConnection == null) return;
    for (final candidate in drained) {
      try {
        await _peerConnection!.addCandidate(candidate);
      } catch (e) {
        _logCall('ice_flush_error', {'error': e.toString()});
      }
    }
  }

  void _startDurationTimer() {
    _durationTimer?.cancel();
    _callDurationSeconds = 0;
    _durationTimer = Timer.periodic(const Duration(seconds: 1), (_) {
      _callDurationSeconds++;
      notifyListeners();
    });
  }

  Future<void> _cleanUpCall({
    Duration resetDelay = const Duration(seconds: 2),
  }) async {
    _durationTimer?.cancel();
    _durationTimer = null;
    _pollTimer?.cancel();
    _pollTimer = null;
    _connectTimeoutTimer?.cancel();
    _connectTimeoutTimer = null;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _candidateBatchTimer?.cancel();
    _candidateBatchTimer = null;
    _pendingOutgoingCandidates.clear();
    _isPollingStatus = false;
    _stopRingtone();

    _leaveCallRoom(_activeBookingId, _activeCallId);
    _iceQueue.clear();
    _signalDeduplicator.clear();
    _isProcessingOffer = false;

    try {
      _localStream?.getTracks().forEach((t) => t.stop());
      await _localStream?.dispose();
    } catch (_) {}
    _localStream = null;

    try {
      await _remoteStream?.dispose();
    } catch (_) {}
    _remoteStream = null;

    try {
      await _peerConnection?.close();
      await _peerConnection?.dispose();
    } catch (_) {}
    _peerConnection = null;

    if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
      try {
        await Helper.clearAndroidCommunicationDevice();
      } catch (_) {}
    }

    _cleanupResetTimer?.cancel();
    if (!_disposed && resetDelay > Duration.zero) {
      _cleanupResetTimer = Timer(resetDelay, () {
        if (!_disposed &&
            (_callStatus == CallStatus.ended ||
                _callStatus == CallStatus.rejected ||
                _callStatus == CallStatus.failed)) {
          _callStatus = CallStatus.idle;
          _activeBookingId = null;
          _activeCallId = null;
          _lastErrorMessage = null;
          _safeNotify();
        }
      });
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _incomingCheckTimer?.cancel();
    _cleanupResetTimer?.cancel();
    _disconnectSocket();
    _cleanUpCall(resetDelay: Duration.zero);
    super.dispose();
  }
}
