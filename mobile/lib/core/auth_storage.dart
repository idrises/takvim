import 'auth_storage_io.dart'
    if (dart.library.html) 'auth_storage_web.dart'
    as impl;

class SavedLoginCredentials {
  final String email;
  final String password;

  const SavedLoginCredentials({required this.email, required this.password});
}

abstract class AuthStorage {
  Future<void> saveToken(String token);
  Future<String?> readToken();
  Future<void> clear();
  Future<void> saveRememberedCredentials({
    required String email,
    required String password,
  });
  Future<SavedLoginCredentials?> readRememberedCredentials();
  Future<void> clearRememberedCredentials();

  factory AuthStorage() => impl.createAuthStorage();
}
