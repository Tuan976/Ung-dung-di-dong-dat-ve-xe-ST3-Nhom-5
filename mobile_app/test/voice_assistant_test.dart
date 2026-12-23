import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_app/screens/assistant/assistant_screen.dart';
import 'package:mobile_app/screens/operator/live_passenger_radar_screen.dart';
import 'package:mobile_app/screens/tickets/passenger_live_tracking_screen.dart';
import 'package:mobile_app/services/voice_assistant_service.dart';

void main() {
  test('cleanTextForSpeech strips markdown, URLs, and normalizes Vietnamese symbols', () {
    const raw = '**TP.HCM → Đà Lạt** giá 250.000₫ 🚌 xem tại https://vexekhach.aweb.io.vn';
    final cleaned = VoiceAssistantService.cleanTextForSpeech(raw);
    expect(cleaned, contains('TP.HCM đến Đà Lạt'));
    expect(cleaned, contains('250.000 đồng'));
    expect(cleaned, isNot(contains('**')));
    expect(cleaned, isNot(contains('https://')));
  });

  test('Assistant, Radar, and PassengerLiveTracking screens compile cleanly with voice features', () {
    expect(AssistantScreen, isNotNull);
    expect(LivePassengerRadarScreen, isNotNull);
    expect(PassengerLiveTrackingScreen, isNotNull);
  });
}
