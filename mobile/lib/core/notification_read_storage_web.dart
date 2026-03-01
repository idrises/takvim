import 'dart:convert';
import 'dart:html' as html;

import 'notification_read_storage.dart';

class _WebNotificationReadStorage implements NotificationReadStorage {
  String _key(String userKey) => 'notification_seen_ids::$userKey';

  @override
  Future<void> clearSeenIds(String userKey) async {
    html.window.localStorage.remove(_key(userKey));
  }

  @override
  Future<Set<String>> readSeenIds(String userKey) async {
    final raw = html.window.localStorage[_key(userKey)];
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
    html.window.localStorage[_key(userKey)] = jsonEncode(
      ids.toList(growable: false),
    );
  }
}

NotificationReadStorage createNotificationReadStorage() =>
    _WebNotificationReadStorage();
