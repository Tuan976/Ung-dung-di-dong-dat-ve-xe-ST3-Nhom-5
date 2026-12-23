import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:flutter_tts/flutter_tts.dart';
import 'package:speech_to_text/speech_to_text.dart';

/// Dịch vụ giọng nói dùng chung cho toàn ứng dụng TRIPLY:
/// 1. Speech-to-Text (vi_VN) cho Trợ lý Triply
/// 2. Text-to-Speech (vi-VN) đọc phản hồi AI & cảnh báo tài xế khi hành khách ở gần
class VoiceAssistantService {
  static final VoiceAssistantService instance = VoiceAssistantService._internal();
  factory VoiceAssistantService() => instance;
  VoiceAssistantService._internal();

  final FlutterTts _tts = FlutterTts();
  final SpeechToText _stt = SpeechToText();

  bool _ttsInitialized = false;
  bool _viVoiceBound = false;
  bool _sttInitialized = false;
  bool _isSpeaking = false;
  bool _isListening = false;
  String _viLocaleId = 'vi_VN';
  String? _selectedTtsVoiceName;

  // Anti-spam tracking for driver proximity voice alerts
  final Map<int, DateTime> _lastAnnouncedAt = {};
  final Map<int, double> _lastAnnouncedDistance = {};

  // Anti-spam tracking for passenger bus-approaching voice alerts
  final Map<int, DateTime> _lastBusAnnouncedAt = {};
  final Map<int, double> _lastBusAnnouncedDistance = {};

  bool get isSpeaking => _isSpeaking;
  bool get isListening => _isListening;
  bool get hasVietnameseTtsVoice => _viVoiceBound;
  String? get selectedTtsVoiceName => _selectedTtsVoiceName;

  Future<void> _selectVietnameseVoice() async {
    try {
      // 1. Trên Android: ưu tiên Google Speech Services (Samsung/Xiaomi TTS thường thiếu tiếng Việt)
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.android) {
        try {
          final engines = await _tts.getEngines;
          if (engines is List) {
            final googleEngine = engines
                .map((e) => e.toString())
                .firstWhere(
                  (e) => e.toLowerCase().contains('google'),
                  orElse: () => '',
                );
            if (googleEngine.isNotEmpty) {
              await _tts.setEngine(googleEngine);
              // Đợi engine Android khởi tạo danh sách giọng
              await Future.delayed(const Duration(milliseconds: 120));
            }
          }
        } catch (e) {
          debugPrint('[VoiceAssistant] setEngine warn: $e');
        }
      }

      // 2. Chọn đúng mã ngôn ngữ tiếng Việt được máy hỗ trợ (vi-VN hoặc vi_VN)
      String chosenLang = 'vi-VN';
      try {
        final langs = await _tts.getLanguages;
        if (langs is List) {
          final viLang = langs
              .map((l) => l.toString())
              .firstWhere(
                (l) => l.toLowerCase().startsWith('vi'),
                orElse: () => '',
              );
          if (viLang.isNotEmpty) {
            chosenLang = viLang;
          }
        }
      } catch (_) {}
      await _tts.setLanguage(chosenLang);

      // 3. Quét danh sách giọng (getVoices) và gắn chính xác giọng tiếng Việt
      try {
        final voices = await _tts.getVoices;
        if (voices is List && voices.isNotEmpty) {
          Map<String, String>? bestVoice;
          for (final v in voices) {
            if (v is! Map) continue;
            final locale = (v['locale'] ?? '').toString();
            final name = (v['name'] ?? '').toString();
            final locLower = locale.toLowerCase();
            final nameLower = name.toLowerCase();
            final isVi = locLower.startsWith('vi') ||
                nameLower.contains('vietnam') ||
                nameLower.contains('linh') ||
                nameLower.contains('hoaimy') ||
                nameLower.contains('vi-vn');
            if (!isVi) continue;

            final candidate = {'name': name, 'locale': locale};
            // Ưu tiên giọng Việt chất lượng cao (local / Linh / vi-vn-x)
            if (bestVoice == null ||
                nameLower.contains('linh') ||
                nameLower.contains('local') ||
                nameLower.contains('network')) {
              bestVoice = candidate;
            }
          }

          if (bestVoice != null) {
            await _tts.setVoice(bestVoice);
            _viVoiceBound = true;
            _selectedTtsVoiceName = '${bestVoice['name']} (${bestVoice['locale']})';
            debugPrint('[VoiceAssistant] Bound Vietnamese voice: $_selectedTtsVoiceName');
            return;
          }
        }
      } catch (e) {
        debugPrint('[VoiceAssistant] getVoices warn: $e');
      }

      // Kiểm tra lại bằng isLanguageAvailable
      try {
        final avail = await _tts.isLanguageAvailable(chosenLang);
        _viVoiceBound = avail == true || avail == 1;
      } catch (_) {}
    } catch (e) {
      debugPrint('[VoiceAssistant] _selectVietnameseVoice error: $e');
    }
  }

  Future<void> _ensureTtsReady() async {
    if (_ttsInitialized) {
      // Trên Web/Android giọng có thể nạp chậm ở lần đầu, thử bind lại nếu chưa có giọng Việt
      if (!_viVoiceBound) {
        await _selectVietnameseVoice();
      }
      return;
    }
    _ttsInitialized = true;
    try {
      if (!kIsWeb && defaultTargetPlatform == TargetPlatform.iOS) {
        await _tts.setSharedInstance(true);
        // Dùng playback + defaultMode để vẫn phát loa rõ ngay cả khi iPhone gạt nút im lặng
        await _tts.setIosAudioCategory(
          IosTextToSpeechAudioCategory.playback,
          [
            IosTextToSpeechAudioCategoryOptions.duckOthers,
            IosTextToSpeechAudioCategoryOptions.allowBluetooth,
            IosTextToSpeechAudioCategoryOptions.defaultToSpeaker,
          ],
          IosTextToSpeechAudioMode.defaultMode,
        );
      }

      await _selectVietnameseVoice();

      await _tts.setSpeechRate(
        kIsWeb
            ? 1.0
            : (defaultTargetPlatform == TargetPlatform.iOS ? 0.50 : 0.52),
      );
      await _tts.setVolume(1.0);
      await _tts.setPitch(1.0);
      await _tts.awaitSpeakCompletion(false);

      _tts.setStartHandler(() => _isSpeaking = true);
      _tts.setCompletionHandler(() => _isSpeaking = false);
      _tts.setCancelHandler(() => _isSpeaking = false);
      _tts.setErrorHandler((msg) {
        _isSpeaking = false;
        debugPrint('[VoiceAssistant] TTS error callback: $msg');
      });
    } catch (e) {
      debugPrint('[VoiceAssistant] TTS init error: $e');
    }
  }

  /// Làm sạch câu trả lời AI (bỏ markdown, emoji, ký hiệu) để giọng đọc tự nhiên.
  static String cleanTextForSpeech(String raw) {
    var text = raw;
    text = text.replaceAll(RegExp(r'https?://\S+'), '');
    text = text.replaceAll('→', ' đến ');
    text = text.replaceAll('->', ' đến ');
    text = text.replaceAll('₫', ' đồng');
    text = text.replaceAll(RegExp(r'(\d)\s*đ\b', caseSensitive: false), r'$1 đồng');
    text = text.replaceAll(RegExp(r'[*_`#~•▪►]+'), ' ');
    text = text.replaceAll(
      RegExp(
        r'[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]',
        unicode: true,
      ),
      ' ',
    );
    text = text.replaceAll(RegExp(r'\s+'), ' ').trim();
    if (text.length > 420) {
      text = '${text.substring(0, 420)}...';
    }
    return text;
  }

  Future<void> speak(String text) async {
    final cleaned = cleanTextForSpeech(text);
    if (cleaned.isEmpty) return;

    await _ensureTtsReady();
    if (_isListening) {
      await stopListening();
    }
    try {
      await _tts.stop();
      if (!_viVoiceBound) {
        await _tts.setLanguage('vi-VN');
      }
      _isSpeaking = true;
      await _tts.speak(cleaned);
    } catch (e) {
      _isSpeaking = false;
      debugPrint('[VoiceAssistant] TTS speak error: $e');
    }
  }

  Future<void> stopSpeaking() async {
    try {
      await _tts.stop();
    } catch (_) {}
    _isSpeaking = false;
  }

  /// Khởi tạo Speech-to-Text và tìm đúng locale tiếng Việt trên thiết bị.
  Future<bool> _ensureSttReady({void Function(String)? onError}) async {
    if (_sttInitialized && _stt.isAvailable) return true;
    try {
      final available = await _stt.initialize(
        onError: (err) {
          _isListening = false;
          onError?.call(err.errorMsg);
        },
        onStatus: (status) {
          if (status == 'done' || status == 'notListening') {
            _isListening = false;
          }
        },
      );
      _sttInitialized = available;
      if (available) {
        final locales = await _stt.locales();
        final vi = locales.where(
          (l) => l.localeId.toLowerCase().startsWith('vi'),
        );
        if (vi.isNotEmpty) {
          _viLocaleId = vi.first.localeId;
        }
      }
      return available;
    } catch (e) {
      debugPrint('[VoiceAssistant] STT init error: $e');
      onError?.call(e.toString());
      return false;
    }
  }

  Future<bool> startListening({
    required void Function(String recognizedText, bool isFinal) onResult,
    VoidCallback? onDone,
    void Function(String error)? onError,
  }) async {
    await stopSpeaking();

    final ready = await _ensureSttReady(onError: onError);
    if (!ready) {
      onError?.call('Thiết bị chưa hỗ trợ hoặc chưa cấp quyền Micro / Nhận diện giọng nói.');
      return false;
    }

    try {
      _isListening = true;
      await _stt.listen(
        localeId: _viLocaleId,
        listenFor: const Duration(seconds: 25),
        pauseFor: const Duration(seconds: 3),
        listenOptions: SpeechListenOptions(
          partialResults: true,
          cancelOnError: true,
          listenMode: ListenMode.dictation,
        ),
        onResult: (result) {
          final words = result.recognizedWords.trim();
          onResult(words, result.finalResult);
          if (result.finalResult) {
            _isListening = false;
            onDone?.call();
          }
        },
      );
      return true;
    } catch (e) {
      _isListening = false;
      onError?.call('Không thể bắt đầu nghe giọng nói: $e');
      return false;
    }
  }

  Future<void> stopListening() async {
    _isListening = false;
    try {
      if (_stt.isListening) {
        await _stt.stop();
      }
    } catch (_) {}
  }

  /// Cảnh báo bằng giọng nói cho tài xế khi phát hiện hành khách ở gần trên Radar.
  Future<bool> announceNearbyPassenger({
    required int bookingId,
    required String passengerName,
    required String seat,
    required double distanceMeters,
    bool force = false,
  }) async {
    final now = DateTime.now();
    final lastTime = _lastAnnouncedAt[bookingId];
    final lastDist = _lastAnnouncedDistance[bookingId];

    if (!force && lastTime != null) {
      final elapsedSec = now.difference(lastTime).inSeconds;
      final movedMuchCloser =
          lastDist != null && (lastDist - distanceMeters) >= 200 && elapsedSec >= 20;
      if (elapsedSec < 60 && !movedMuchCloser) {
        return false;
      }
    }

    _lastAnnouncedAt[bookingId] = now;
    _lastAnnouncedDistance[bookingId] = distanceMeters;

    final roundedDist = distanceMeters < 50
        ? distanceMeters.round()
        : (distanceMeters / 10).round() * 10;
    final cleanName = passengerName.trim().isEmpty ? 'hành khách' : passengerName.trim();
    final seatPart = seat.trim().isEmpty ? '' : ', ghế ${seat.trim()}';

    final announcement = distanceMeters <= 150
        ? 'Chú ý! Hành khách $cleanName$seatPart đang ở rất gần, cách xe $roundedDist mét.'
        : 'Thông báo, hành khách $cleanName$seatPart đang ở gần điểm đón, cách xe $roundedDist mét.';

    await speak(announcement);
    return true;
  }

  void resetRadarAnnouncements() {
    _lastAnnouncedAt.clear();
    _lastAnnouncedDistance.clear();
  }

  /// Cảnh báo bằng giọng nói qua loa cho hành khách khi xe sắp tới điểm đón (≤ 1000m).
  Future<bool> announceBusApproaching({
    required int bookingId,
    required String licensePlate,
    required double distanceMeters,
    int? etaMinutes,
    bool force = false,
  }) async {
    final now = DateTime.now();
    final lastTime = _lastBusAnnouncedAt[bookingId];
    final lastDist = _lastBusAnnouncedDistance[bookingId];

    if (!force && lastTime != null) {
      final elapsedSec = now.difference(lastTime).inSeconds;
      final enteredUrgentZone =
          lastDist != null && lastDist > 150 && distanceMeters <= 150 && elapsedSec >= 12;
      final movedMuchCloser =
          lastDist != null && (lastDist - distanceMeters) >= 250 && elapsedSec >= 20;
      if (elapsedSec < 60 && !enteredUrgentZone && !movedMuchCloser) {
        return false;
      }
    }

    _lastBusAnnouncedAt[bookingId] = now;
    _lastBusAnnouncedDistance[bookingId] = distanceMeters;

    final roundedDist = distanceMeters < 50
        ? distanceMeters.round()
        : (distanceMeters / 10).round() * 10;
    final cleanPlate = licensePlate.trim();
    final platePart =
        (cleanPlate.isEmpty || cleanPlate.toLowerCase().contains('chưa'))
            ? ''
            : ' biển số $cleanPlate';
    final etaPart =
        (etaMinutes != null && etaMinutes > 0) ? ', dự kiến khoảng $etaMinutes phút nữa' : '';

    final announcement = distanceMeters <= 150
        ? 'Chú ý! Xe khách$platePart đang ở rất gần điểm đón của bạn, chỉ còn cách $roundedDist mét. Vui lòng chuẩn bị ra xe!'
        : 'Thông báo, xe khách$platePart sắp tới điểm đón, cách bạn khoảng $roundedDist mét$etaPart. Vui lòng chú ý chuẩn bị!';

    await speak(announcement);
    return true;
  }

  void resetBusApproachAnnouncements() {
    _lastBusAnnouncedAt.clear();
    _lastBusAnnouncedDistance.clear();
  }
}
