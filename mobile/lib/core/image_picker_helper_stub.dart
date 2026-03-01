import 'dart:typed_data';

class PickedImageData {
  final String name;
  final String mimeType;
  final Uint8List bytes;

  const PickedImageData({
    required this.name,
    required this.mimeType,
    required this.bytes,
  });
}

Future<List<PickedImageData>> pickImageFiles({
  bool allowMultiple = true,
}) async {
  return const [];
}
