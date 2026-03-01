Future<String?> exportTextFile({
  required String filename,
  required String content,
  required String mimeType,
}) {
  throw UnsupportedError('File export is not supported on this platform.');
}
