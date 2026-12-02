import 'package:go_router/go_router.dart';

import '../screens/splash/splash_screen.dart';
import '../screens/auth/login_screen.dart';
import '../screens/auth/register_screen.dart';
import '../screens/auth/forgot_password_screen.dart';
import '../screens/home/home_screen.dart';
import '../screens/assistant/assistant_screen.dart';
import '../screens/profile/profile_screen.dart';
import '../screens/profile/trip_history_screen.dart';
import '../screens/profile/terms_screen.dart';
import '../screens/notifications/notifications_screen.dart';
import '../screens/tickets/my_tickets_screen.dart';
import '../screens/tickets/ticket_detail_screen.dart';
import '../screens/trips/search_results_screen.dart';
import '../screens/trips/trip_detail_screen.dart';
import '../screens/seat_selection/seat_selection_screen.dart';
import '../screens/booking/passenger_info_screen.dart';
import '../screens/booking/booking_confirmation_screen.dart';
import '../screens/payment/payment_screen.dart';
import '../screens/sos/sos_screen.dart';
import '../screens/vision/vision_assistant_screen.dart';
import '../screens/map_booking/map_booking_screen.dart';
import '../screens/operator/operator_main_screen.dart';
import '../screens/operator/ticket_qr_scanner_screen.dart';
import '../screens/communication/trip_chat_screen.dart';
import '../screens/communication/in_app_call_screen.dart';
import '../models/trip.dart';
import '../models/booking.dart';
import '../models/map_station.dart';
import '../widgets/global_shake_listener.dart';

class AppRouter {
  static final router = GoRouter(
    initialLocation: '/splash',
    routes: [
      ShellRoute(
        builder: (context, state, child) => GlobalShakeListener(child: child),
        routes: [
          GoRoute(
            path: '/splash',
            builder: (context, state) => const SplashScreen(),
          ),
          GoRoute(path: '/login', builder: (context, state) => const LoginScreen()),
          GoRoute(path: '/operator', builder: (context, state) => const OperatorMainScreen()),
          GoRoute(path: '/operator/qr-scan', builder: (context, state) => const TicketQrScannerScreen()),
          GoRoute(
            path: '/sos',
            builder: (context, state) => SosScreen(autoStart: state.uri.queryParameters['auto'] == '1'),
          ),
          GoRoute(path: '/vision', builder: (context, state) => const VisionAssistantScreen()),
          GoRoute(
            path: '/map_booking',
            builder: (context, state) {
              final routeId = state.uri.queryParameters['route_id'];
              final direction = state.uri.queryParameters['direction'];
              final from = state.uri.queryParameters['from'];
              final to = state.uri.queryParameters['to'];
              final date = state.uri.queryParameters['date'];
              final passengers = int.tryParse(state.uri.queryParameters['passengers'] ?? '1');
              final caller = state.uri.queryParameters['caller'];
              return MapBookingScreen(
                routeId: routeId,
                initialDirection: direction,
                initialFrom: from,
                initialTo: to,
                initialDate: date,
                initialPassengerCount: passengers,
                caller: caller,
              );
            },
          ),
          GoRoute(
            path: '/register',
            builder: (context, state) => const RegisterScreen(),
          ),
          GoRoute(
            path: '/forgot_password',
            builder: (context, state) => const ForgotPasswordScreen(),
          ),
          GoRoute(path: '/home', builder: (context, state) => const HomeScreen()),
          GoRoute(
            path: '/assistant',
            builder: (context, state) => const AssistantScreen(),
          ),
          GoRoute(
            path: '/profile',
            builder: (context, state) => const ProfileScreen(),
          ),
          GoRoute(
            path: '/trip-history',
            builder: (context, state) => const TripHistoryScreen(),
          ),
          GoRoute(
            path: '/terms',
            builder: (context, state) => const TermsScreen(),
          ),
          GoRoute(
            path: '/notifications',
            builder: (context, state) => const NotificationsScreen(),
          ),
          GoRoute(
            path: '/tickets',
            builder: (context, state) => const MyTicketsScreen(),
          ),
          GoRoute(
            path: '/tickets/:id',
            builder: (context, state) {
              final id = int.parse(state.pathParameters['id']!);
              return TicketDetailScreen(bookingId: id);
            },
          ),
          GoRoute(
            path: '/search_results',
            builder: (context, state) {
              final extra = state.extra as Map<String, dynamic>?;
              final qFrom = state.uri.queryParameters['from'];
              final qTo = state.uri.queryParameters['to'];
              final qDate = state.uri.queryParameters['date'];

              final from = (qFrom != null && qFrom.isNotEmpty) ? qFrom : (extra?['from'] as String? ?? '');
              final to = (qTo != null && qTo.isNotEmpty) ? qTo : (extra?['to'] as String? ?? '');
              final date = (qDate != null && qDate.isNotEmpty) ? qDate : (extra?['date'] as String? ?? '');

              return SearchResultsScreen(
                from: from,
                to: to,
                date: date,
                pickupStop: extra?['pickup_stop'] as MapStation?,
                dropoffStop: extra?['dropoff_stop'] as MapStation?,
              );
            },
          ),
          GoRoute(
            path: '/trip/:id',
            builder: (context, state) {
              final id = int.parse(state.pathParameters['id']!);
              final extra = state.extra as Map<String, dynamic>?;
              return TripDetailScreen(
                tripId: id,
                pickupStop: extra?['pickup_stop'] as MapStation?,
                dropoffStop: extra?['dropoff_stop'] as MapStation?,
              );
            },
          ),
          GoRoute(
            path: '/seat_selection',
            builder: (context, state) {
              Trip? trip;
              String? initialPickup;
              String? initialDropoff;
              String? pickupStationId;
              String? dropoffStationId;

              if (state.extra is Trip) {
                trip = state.extra as Trip;
              } else if (state.extra is Map<String, dynamic>) {
                final map = state.extra as Map<String, dynamic>;
                trip = map['trip'] as Trip?;
                initialPickup = map['pickup'] as String?;
                initialDropoff = map['dropoff'] as String?;
                pickupStationId = map['pickup_station_id'] as String?;
                dropoffStationId = map['dropoff_station_id'] as String?;
              }

              if (trip == null) return const HomeScreen();
              return SeatSelectionScreen(
                initialTrip: trip,
                initialPickup: initialPickup,
                initialDropoff: initialDropoff,
                pickupStationId: pickupStationId,
                dropoffStationId: dropoffStationId,
              );
            },
          ),
          GoRoute(
            path: '/passenger_info',
            builder: (context, state) {
              final extra = state.extra as Map<String, dynamic>?;
              if (extra == null) return const HomeScreen();
              final trip = extra['trip'] as Trip;
              final rawSeats = extra['seats'];
              final seats = rawSeats is List && rawSeats.isNotEmpty
                  ? rawSeats.map((e) => e.toString()).toList()
                  : [if (extra['seat'] != null) extra['seat'].toString()];
              if (seats.isEmpty) return const HomeScreen();
              final pickup = extra['pickup'] as String?;
              final dropoff = extra['dropoff'] as String?;
              final pickupStationId = extra['pickup_station_id'] as String?;
              final dropoffStationId = extra['dropoff_station_id'] as String?;
              return PassengerInfoScreen(
                trip: trip,
                seats: seats,
                initialPickup: pickup,
                initialDropoff: dropoff,
                pickupStationId: pickupStationId,
                dropoffStationId: dropoffStationId,
              );
            },
          ),
          GoRoute(
            path: '/booking_confirmation',
            builder: (context, state) {
              final extra = state.extra as Map<String, dynamic>?;
              if (extra == null) return const HomeScreen();
              final rawBookings = extra['bookings'];
              final bookings = rawBookings is List<Booking> && rawBookings.isNotEmpty
                  ? rawBookings
                  : [if (extra['booking'] is Booking) extra['booking'] as Booking];
              if (bookings.isEmpty) return const HomeScreen();
              final trip = extra['trip'] as Trip;
              return BookingConfirmationScreen(
                booking: bookings.first,
                bookings: bookings,
                trip: trip,
              );
            },
          ),
          GoRoute(
            path: '/payment',
            builder: (context, state) {
              final extra = state.extra as Map<String, dynamic>?;
              if (extra == null) return const HomeScreen();
              final rawBookings = extra['bookings'];
              final bookings = rawBookings is List<Booking> && rawBookings.isNotEmpty
                  ? rawBookings
                  : [if (extra['booking'] is Booking) extra['booking'] as Booking];
              if (bookings.isEmpty) return const HomeScreen();
              final trip = extra['trip'] as Trip;
              return PaymentScreen(
                booking: bookings.first,
                bookings: bookings,
                trip: trip,
              );
            },
          ),
          GoRoute(
            path: '/chat/:bookingId',
            builder: (context, state) {
              final bookingId = int.parse(state.pathParameters['bookingId']!);
              final extra = state.extra as Map<String, dynamic>?;
              return TripChatScreen(
                bookingId: bookingId,
                counterpartName: extra?['name'] as String?,
                counterpartRole: extra?['role'] as String?,
              );
            },
          ),
          GoRoute(
            path: '/call/:bookingId',
            builder: (context, state) {
              final bookingId = int.parse(state.pathParameters['bookingId']!);
              final extra = state.extra as Map<String, dynamic>?;
              return InAppCallScreen(
                bookingId: bookingId,
                counterpartName: extra?['name'] as String? ?? 'Đối phương',
                counterpartRole: extra?['role'] as String? ?? '',
                isIncoming: extra?['is_incoming'] as bool? ?? false,
              );
            },
          ),
        ],
      ),
    ],
  );
}
