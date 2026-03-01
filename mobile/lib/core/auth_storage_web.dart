import 'dart:html' as html;
import 'auth_storage.dart';

class _WebAuthStorage implements AuthStorage {
  static const _tokenKey = 'auth_token';
  static const _savedEmailKey = 'saved_login_email';
  static const _savedPasswordKey = 'saved_login_password';

  @override
  Future<void> saveToken(String token) async {
    html.window.localStorage[_tokenKey] = token;
  }

  @override
  Future<String?> readToken() async {
    return html.window.localStorage[_tokenKey];
  }

  @override
  Future<void> clear() async {
    html.window.localStorage.remove(_tokenKey);
  }

  @override
  Future<void> saveRememberedCredentials({
    required String email,
    required String password,
  }) async {
    html.window.localStorage[_savedEmailKey] = email;
    html.window.localStorage[_savedPasswordKey] = password;
  }

  @override
  Future<SavedLoginCredentials?> readRememberedCredentials() async {
    final email = html.window.localStorage[_savedEmailKey];
    final password = html.window.localStorage[_savedPasswordKey];
    if ((email ?? '').isEmpty || (password ?? '').isEmpty) {
      return null;
    }
    return SavedLoginCredentials(email: email!, password: password!);
  }

  @override
  Future<void> clearRememberedCredentials() async {
    html.window.localStorage.remove(_savedEmailKey);
    html.window.localStorage.remove(_savedPasswordKey);
  }
}

AuthStorage createAuthStorage() => _WebAuthStorage();
