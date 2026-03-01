import 'file_exporter_stub.dart'
    if (dart.library.html) 'file_exporter_web.dart'
    if (dart.library.io) 'file_exporter_io.dart' as impl;

Future<String?> exportTextFile({
  required String filename,
  required String content,
  required String mimeType,
}) {
  return impl.exportTextFile(
    filename: filename,
    content: content,
    mimeType: mimeType,
  );
}
