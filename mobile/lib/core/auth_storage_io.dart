import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'auth_storage.dart';

class _IoAuthStorage implements AuthStorage {
  static const _tokenKey = 'auth_token';
  static const _savedEmailKey = 'saved_login_email';
  static const _savedPasswordKey = 'saved_login_password';
  final FlutterSecureStorage _storage = const FlutterSecureStorage();

  @override
  Future<void> saveToken(String token) async {
    await _storage.write(key: _tokenKey, value: token);
  }

  @override
  Future<String?> readToken() async {
    return _storage.read(key: _tokenKey);
  }

  @override
  Future<void> clear() async {
    await _storage.delete(key: _tokenKey);
  }

  @override
  Future<void> saveRememberedCredentials({
    required String email,
    required String password,
  }) async {
    await _storage.write(key: _savedEmailKey, value: email);
    await _storage.write(key: _savedPasswordKey, value: password);
  }

  @override
  Future<SavedLoginCredentials?> readRememberedCredentials() async {
    final email = await _storage.read(key: _savedEmailKey);
    final password = await _storage.read(key: _savedPasswordKey);
    if ((email ?? '').isEmpty || (password ?? '').isEmpty) {
      return null;
    }
    return SavedLoginCredentials(email: email!, password: password!);
  }

  @override
  Future<void> clearRememberedCredentials() async {
    await _storage.delete(key: _savedEmailKey);
    await _storage.delete(key: _savedPasswordKey);
  }
}

AuthStorage createAuthStorage() => _IoAuthStorage();
