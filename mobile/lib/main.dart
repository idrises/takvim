import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'features/auth/auth_controller.dart';
import 'features/auth/login_screen.dart';
import 'features/qa/clinic_screen_v2.dart';

void main() {
  runApp(const ProviderScope(child: DocQaApp()));
}

class DocQaApp extends ConsumerStatefulWidget {
  const DocQaApp({super.key});

  @override
  ConsumerState<DocQaApp> createState() => _DocQaAppState();
}

class _DocQaAppState extends ConsumerState<DocQaApp> {
  @override
  void initState() {
    super.initState();
    Future.microtask(() async {
      final auth = ref.read(authControllerProvider.notifier);
      final forceLogin = Uri.base.queryParameters['login'] == '1';
      if (forceLogin) {
        await auth.logout();
      } else {
        await auth.checkSession();
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final auth = ref.watch(authControllerProvider);
    final baseTheme = ThemeData(
      useMaterial3: true,
      colorScheme: ColorScheme.fromSeed(
        seedColor: const Color(0xFF136F63),
        brightness: Brightness.light,
      ),
    );
    const glassFill = Color(0xFFF6FAF9);
    const glassBorder = Color(0xFFC5D6D2);
    const glassFocused = Color(0xFF1B8073);
    const glassLabel = Color(0xFF4E6763);

    final compactTheme = baseTheme.copyWith(
      visualDensity: VisualDensity.compact,
      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
      inputDecorationTheme: InputDecorationTheme(
        isDense: false,
        filled: true,
        fillColor: glassFill,
        contentPadding: const EdgeInsets.symmetric(
          horizontal: 16,
          vertical: 14,
        ),
        constraints: const BoxConstraints(minHeight: 54),
        labelStyle: const TextStyle(fontSize: 14, color: glassLabel),
        floatingLabelStyle: const TextStyle(
          fontSize: 14,
          fontWeight: FontWeight.w600,
          color: glassFocused,
        ),
        hintStyle: const TextStyle(fontSize: 14, color: Color(0xFF8BA09C)),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(22),
          borderSide: const BorderSide(color: glassBorder, width: 1.2),
        ),
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(22),
          borderSide: const BorderSide(color: glassBorder, width: 1.2),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(22),
          borderSide: const BorderSide(color: glassFocused, width: 2.0),
        ),
        errorBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(22),
          borderSide: const BorderSide(color: Color(0xFFCC4451), width: 1.2),
        ),
        focusedErrorBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(22),
          borderSide: const BorderSide(color: Color(0xFFCC4451), width: 2.0),
        ),
        prefixIconConstraints: const BoxConstraints(
          minWidth: 36,
          minHeight: 36,
        ),
      ),
      chipTheme: baseTheme.chipTheme.copyWith(
        labelStyle: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 0),
      ),
    );

    return MaterialApp(
      title: 'Klinik Yönetimi',
      theme: compactTheme,
      home: auth.isAuthenticated ? const ClinicScreen() : const LoginScreen(),
    );
  }
}
