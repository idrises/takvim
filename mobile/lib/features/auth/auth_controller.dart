import 'dart:convert';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:dio/dio.dart';
import '../../core/auth_storage.dart';
import '../../core/config.dart';

class AuthState {
  final bool isLoading;
  final bool isAuthenticated;
  final String email;
  final String role;
  final String advisorName;
  final String doctorName;
  final String patientName;
  final String? error;

  const AuthState({
    this.isLoading = false,
    this.isAuthenticated = false,
    this.email = '',
    this.role = 'ADVISOR',
    this.advisorName = '',
    this.doctorName = '',
    this.patientName = '',
    this.error,
  });

  String get roleKey => role.trim().toUpperCase();
  bool get isSuperAdmin => roleKey == 'SUPER_ADMIN';
  bool get isAdmin => roleKey == 'ADMIN';
  bool get isAdvisor => roleKey == 'ADVISOR' || roleKey == 'USER';
  bool get isDoctor => roleKey == 'DOCTOR';
  bool get isPatient => roleKey == 'PATIENT';
  bool get canManageAppointments => isSuperAdmin || isAdmin;

  AuthState copyWith({
    bool? isLoading,
    bool? isAuthenticated,
    String? email,
    String? role,
    String? advisorName,
    String? doctorName,
    String? patientName,
    String? error,
  }) {
    return AuthState(
      isLoading: isLoading ?? this.isLoading,
      isAuthenticated: isAuthenticated ?? this.isAuthenticated,
      email: email ?? this.email,
      role: role ?? this.role,
      advisorName: advisorName ?? this.advisorName,
      doctorName: doctorName ?? this.doctorName,
      patientName: patientName ?? this.patientName,
      error: error,
    );
  }
}

class AuthController extends StateNotifier<AuthState> {
  final AuthStorage storage;
  final Dio dio;

  AuthController(this.storage)
    : dio = Dio(BaseOptions(baseUrl: AppConfig.apiBaseUrl)),
      super(const AuthState());

  Future<void> checkSession() async {
    final token = await storage.readToken();
    if (token == null || token.isEmpty) {
      state = const AuthState();
      return;
    }
    final claims = _parseJwtClaims(token);
    state = state.copyWith(
      isAuthenticated: true,
      email: _stringClaim(claims, 'email') ?? '',
      role: _stringClaim(claims, 'role') ?? 'ADVISOR',
      advisorName: _stringClaim(claims, 'advisor_name') ?? '',
      doctorName: _stringClaim(claims, 'doctor_name') ?? '',
      patientName: _stringClaim(claims, 'patient_name') ?? '',
      error: null,
    );
  }

  Future<void> login(String email, String password) async {
    state = state.copyWith(isLoading: true, error: null);
    try {
      final Response res = await dio.post(
        '/auth/login',
        data: {'email': email, 'password': password},
      );
      final token = res.data['access_token'] as String?;
      if (token == null || token.isEmpty) {
        throw Exception('Token missing');
      }
      final responseUser = res.data['user'] as Map?;
      final claims = _parseJwtClaims(token);
      final role =
          (responseUser?['role'] as String?)?.trim() ??
          _stringClaim(claims, 'role') ??
          'ADVISOR';
      final advisorName =
          (responseUser?['advisor_name'] as String?)?.trim() ??
          _stringClaim(claims, 'advisor_name') ??
          '';
      final doctorName =
          (responseUser?['doctor_name'] as String?)?.trim() ??
          _stringClaim(claims, 'doctor_name') ??
          '';
      final patientName =
          (responseUser?['patient_name'] as String?)?.trim() ??
          _stringClaim(claims, 'patient_name') ??
          '';
      await storage.saveToken(token);
      await storage.saveRememberedCredentials(email: email, password: password);
      state = state.copyWith(
        isAuthenticated: true,
        isLoading: false,
        email:
            ((responseUser?['email'] as String?) ??
                    _stringClaim(claims, 'email') ??
                    '')
                .trim(),
        role: role,
        advisorName: advisorName,
        doctorName: doctorName,
        patientName: patientName,
      );
    } on DioException catch (e) {
      final status = e.response?.statusCode;
      String message = 'Giriş başarısız';
      if (status == 401) {
        message = 'Email veya şifre hatalı';
      } else if (status == 0 || e.type == DioExceptionType.connectionError) {
        message = 'Sunucuya bağlanılamadı (API kapalı olabilir)';
      } else if (e.type == DioExceptionType.connectionTimeout ||
          e.type == DioExceptionType.receiveTimeout ||
          e.type == DioExceptionType.sendTimeout) {
        message = 'Sunucu yanıt vermedi (timeout)';
      }
      state = state.copyWith(isLoading: false, error: message);
    } catch (_) {
      state = state.copyWith(isLoading: false, error: 'Giriş başarısız');
    }
  }

  Future<void> logout() async {
    await storage.clear();
    state = const AuthState();
  }

  Map<String, dynamic>? _parseJwtClaims(String token) {
    final parts = token.split('.');
    if (parts.length < 2) {
      return null;
    }
    try {
      final normalizedPayload = base64Url.normalize(parts[1]);
      final decoded = utf8.decode(base64Url.decode(normalizedPayload));
      final json = jsonDecode(decoded);
      if (json is Map<String, dynamic>) {
        return json;
      }
      if (json is Map) {
        return json.map((key, value) => MapEntry(key.toString(), value));
      }
    } catch (_) {
      return null;
    }
    return null;
  }

  String? _stringClaim(Map<String, dynamic>? claims, String key) {
    final value = claims?[key];
    if (value is String) {
      return value.trim();
    }
    return null;
  }
}

final authStorageProvider = Provider<AuthStorage>((ref) => AuthStorage());

final authControllerProvider = StateNotifierProvider<AuthController, AuthState>(
  (ref) {
    final storage = ref.read(authStorageProvider);
    return AuthController(storage);
  },
);
