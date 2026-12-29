/// LYRR Platform - Main Application Entry Point
/// 
/// Enterprise audiobook synchronization platform

import 'dart:io' show Platform;
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:audio_session/audio_session.dart';
import 'package:just_audio_media_kit/just_audio_media_kit.dart';
import 'data/services/auth_service.dart';
import 'providers/app_providers.dart';
import 'presentation/screens/splash_screen.dart';
import 'presentation/screens/auth/login_screen.dart';
import 'presentation/screens/home/home_screen.dart';
import 'presentation/theme/app_theme.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // just_audio has no native Linux/Windows implementation at all - without
  // this, AudioPlayer() throws MissingPluginException the moment it's used
  // on desktop. media_kit provides that missing backend. Android/iOS/macOS/
  // web keep just_audio's own native implementation (left as default false).
  JustAudioMediaKit.ensureInitialized(linux: true, windows: true);

  // Initialize shared preferences
  final prefs = await SharedPreferences.getInstance();

  // Configure the audio session for spoken-word/audiobook playback. Without
  // this, just_audio uses no session at all on some devices/OEM ROMs, which
  // can mean audio never actually reaches the speaker even though playback
  // "succeeds" with no error. Not supported on Linux/Windows desktop, so
  // skip it there rather than let it throw before the app can start.
  if (kIsWeb || !(Platform.isLinux || Platform.isWindows)) {
    final audioSession = await AudioSession.instance;
    await audioSession.configure(const AudioSessionConfiguration.speech());
  }
  
  // Set preferred orientations
  await SystemChrome.setPreferredOrientations([
    DeviceOrientation.portraitUp,
    DeviceOrientation.portraitDown,
  ]);
  
  // Set system UI overlay style
  SystemChrome.setSystemUIOverlayStyle(
    const SystemUiOverlayStyle(
      statusBarColor: Colors.transparent,
      statusBarIconBrightness: Brightness.dark,
      systemNavigationBarColor: Colors.white,
      systemNavigationBarIconBrightness: Brightness.dark,
    ),
  );

  runApp(
    ProviderScope(
      overrides: [
        sharedPreferencesProvider.overrideWithValue(prefs),
      ],
      child: const LYRRApp(),
    ),
  );
}

/// Main application widget
class LYRRApp extends ConsumerWidget {
  const LYRRApp({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return MaterialApp(
      title: 'LYRR',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.lightTheme,
      darkTheme: AppTheme.darkTheme,
      themeMode: ThemeMode.system,
      
      // Localization
      localizationsDelegates: const [
        GlobalMaterialLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
      ],
      supportedLocales: const [
        Locale('en'),
        Locale('es'),
        Locale('fr'),
        Locale('de'),
        Locale('it'),
        Locale('pt'),
        Locale('zh'),
        Locale('ja'),
        Locale('ko'),
        Locale('ar'),
      ],
      
      home: const AppNavigator(),
    );
  }
}

/// App navigator - handles routing based on auth state
class AppNavigator extends ConsumerStatefulWidget {
  const AppNavigator({super.key});

  @override
  ConsumerState<AppNavigator> createState() => _AppNavigatorState();
}

class _AppNavigatorState extends ConsumerState<AppNavigator> {
  bool _isLoading = true;
  bool _wasAuthenticated = false;

  @override
  void initState() {
    super.initState();
    _initialize();
  }

  Future<void> _initialize() async {
    // Give time for auth service and storage initialization
    await Future.delayed(const Duration(milliseconds: 500));
    
    if (mounted) {
      setState(() {
        _isLoading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    // The session can end while a book or another screen is open on top of
    // this one; close those so the login screen is visible.
    ref.listen<AuthService>(authServiceProvider, (_, auth) {
      if (_wasAuthenticated && !auth.isAuthenticated) {
        Navigator.of(context).popUntil((route) => route.isFirst);
      }
      _wasAuthenticated = auth.isAuthenticated;
    });
    _wasAuthenticated = ref.read(authServiceProvider).isAuthenticated;

    if (_isLoading) {
      return const SplashScreen();
    }

    final authService = ref.watch(authServiceProvider);
    
    // Show appropriate screen based on auth state
    if (!authService.isInitialized) {
      return const SplashScreen();
    }

    if (authService.isAuthenticated) {
      return const HomeScreen();
    }

    return const LoginScreen();
  }
}
