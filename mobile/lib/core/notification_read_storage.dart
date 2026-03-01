import 'notification_read_storage_io.dart'
    if (dart.library.html) 'notification_read_storage_web.dart'
    as impl;

abstract class NotificationReadStorage {
  Future<Set<String>> readSeenIds(String userKey);
  Future<void> saveSeenIds(String userKey, Set<String> ids);
  Future<void> clearSeenIds(String userKey);

  factory NotificationReadStorage() => impl.createNotificationReadStorage();
}
