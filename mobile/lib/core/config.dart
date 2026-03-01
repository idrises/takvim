import 'package:flutter/foundation.dart';

class AppConfig {
  static const String _envApiBaseUrl = String.fromEnvironment(
    'API_BASE_URL',
    defaultValue: '',
  );

  static String get apiBaseUrl {
    if (_envApiBaseUrl.trim().isNotEmpty) {
      return _envApiBaseUrl;
    }

    if (kIsWeb) {
      final host = Uri.base.host.toLowerCase();
      if (host == 'takvim.plastikcerrahiportal.net' ||
          host == 'www.takvim.plastikcerrahiportal.net') {
        return 'https://takvim-api.plastikcerrahiportal.net';
      }
      final isLocalHost =
          host.isEmpty || host == 'localhost' || host == '127.0.0.1';
      if (!isLocalHost) {
        return '${Uri.base.scheme}://$host:8000';
      }
    }

    return 'http://localhost:8000';
  }
}
