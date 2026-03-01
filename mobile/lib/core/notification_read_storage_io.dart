import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'notification_read_storage.dart';

class _IoNotificationReadStorage implements NotificationReadStorage {
  final FlutterSecureStorage _storage = const FlutterSecureStorage();

  String _key(String userKey) => 'notification_seen_ids::$userKey';

  @override
  Future<void> clearSeenIds(String userKey) async {
    await _storage.delete(key: _key(userKey));
  }

  @override
  Future<Set<String>> readSeenIds(String userKey) async {
    final raw = await _storage.read(key: _key(userKey));
    if (raw == null || raw.trim().isEmpty) {
      return <String>{};
    }
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) {
        return decoded
            .map((e) => e?.toString() ?? '')
            .where((e) => e.trim().isNotEmpty)
            .toSet();
      }
    } catch (_) {
      return <String>{};
    }
    return <String>{};
  }

  @override
  Future<void> saveSeenIds(String userKey, Set<String> ids) async {
    await _storage.write(
      key: _key(userKey),
      value: jsonEncode(ids.toList(growable: false)),
    );
  }
}

NotificationReadStorage createNotificationReadStorage() =>
    _IoNotificationReadStorage();
