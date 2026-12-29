import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:lyrr/core/constants.dart';
import 'package:lyrr/data/models/user_model.dart';
import 'package:lyrr/data/services/api_client.dart';
import 'package:lyrr/data/services/auth_service.dart';
import 'package:lyrr/main.dart';
import 'package:lyrr/presentation/screens/auth/login_screen.dart';
import 'package:lyrr/providers/app_providers.dart';
import 'package:shared_preferences/shared_preferences.dart';

Future<AuthService> signedIn({Duration age = Duration.zero}) async {
  SharedPreferences.setMockInitialValues({
    AppConstants.deviceIdKey: 'device',
    AppConstants.authTokenKey: jsonEncode({
      'access_token': 'old-access',
      'refresh_token': 'old-refresh',
      'expires_in': 1800,
      'obtained_at': DateTime.now().subtract(age).toIso8601String(),
    }),
    AppConstants.userKey: jsonEncode(
      UserModel.fromJson({
        'id': 'u',
        'email': 'reader@example.com',
        'created_at': '2026-01-01T00:00:00Z',
      }).toJson(),
    ),
  });
  final auth = AuthService(prefs: await SharedPreferences.getInstance());
  await pumpEventQueue();
  expect(auth.isAuthenticated, isTrue);
  return auth;
}

void main() {
  test('signs out when the server refuses the session', () async {
    var refreshes = 0;
    await http.runWithClient(() async {
      final auth = await signedIn();
      await expectLater(
        ApiClient(authService: auth).get<dynamic>('/users/me'),
        throwsA(isA<ApiException>().having((e) => e.statusCode, 'status', 401)),
      );
      await pumpEventQueue();
      expect(auth.isAuthenticated, isFalse);
      expect(auth.tokens, isNull);
      expect(refreshes, 1);
    }, () => MockClient((request) async {
      if (request.url.path.endsWith('/auth/refresh')) refreshes++;
      return http.Response('{"detail":"no"}', 401, request: request);
    }));
  });

  test('a refused refresh signs out once instead of looping', () async {
    var refreshes = 0;
    await http.runWithClient(() async {
      final auth = await signedIn(age: const Duration(minutes: 27));
      expect(await auth.getAccessToken(), isNull);
      expect(auth.isAuthenticated, isFalse);
      expect(refreshes, 1);
    }, () => MockClient((request) async {
      if (request.url.path.endsWith('/auth/refresh')) refreshes++;
      return http.Response('{"detail":"no"}', 401, request: request);
    }));
  });

  test('stays signed in offline, even with an expired token', () async {
    await http.runWithClient(() async {
      final auth = await signedIn(age: const Duration(hours: 5));
      expect(await auth.getAccessToken(), isNull);
      expect(auth.isAuthenticated, isTrue);
      expect(auth.tokens, isNotNull);
    }, () => MockClient((request) async => throw http.ClientException('offline')));
  });

  test('a late refresh does not revive a session after sign-out', () async {
    final answer = Completer<http.Response>();
    await http.runWithClient(() async {
      final auth = await signedIn();
      final rejected = auth.handleRejectedToken('old-access');
      await auth.logout();
      answer.complete(http.Response(
        '{"access_token":"a","refresh_token":"r","expires_in":1800}', 200));
      await rejected;
      expect(auth.tokens, isNull);
      expect(auth.isAuthenticated, isFalse);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString(AppConstants.authTokenKey), isNull);
    }, () => MockClient((request) async =>
        request.url.path.endsWith('/auth/refresh')
            ? await answer.future
            : http.Response('{}', 200)));
  });

  testWidgets('ending the session returns to the login screen', (tester) async {
    await http.runWithClient(() async {
      final auth = (await tester.runAsync(signedIn))!;
      await tester.pumpWidget(ProviderScope(
        overrides: [authServiceProvider.overrideWith((ref) => auth)],
        child: const MaterialApp(home: AppNavigator()),
      ));
      final navigator = tester.state<NavigatorState>(find.byType(Navigator).first);
      unawaited(navigator.push(MaterialPageRoute<void>(
          builder: (_) => const Text('open book'))));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 400));
      expect(find.text('open book'), findsOneWidget);
      await tester.runAsync(() => auth.handleRejectedToken('old-access'));
      await tester.pump();
      await tester.pump(const Duration(seconds: 1));
      await tester.pump(const Duration(seconds: 1));
      expect(find.text('open book'), findsNothing);
      expect(find.byType(LoginScreen), findsOneWidget);
    }, () => MockClient((request) async => http.Response('{}', 401, request: request)));
  });

  test('stays signed in when the refresh cannot reach the server', () async {
    await http.runWithClient(() async {
      final auth = await signedIn();
      await auth.handleRejectedToken('old-access');
      expect(auth.isAuthenticated, isTrue);
    }, () => MockClient((request) async => throw http.ClientException('offline')));
  });
}
