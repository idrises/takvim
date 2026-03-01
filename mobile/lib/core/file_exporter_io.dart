import 'dart:io';

Future<String?> exportTextFile({
  required String filename,
  required String content,
  required String mimeType,
}) async {
  final target = File('${Directory.systemTemp.path}/$filename');
  await target.writeAsString(content);
  return target.path;
}
