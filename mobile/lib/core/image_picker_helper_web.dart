import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'dart:html' as html;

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

class _DecodedDataUrl {
  final String mimeType;
  final Uint8List bytes;

  const _DecodedDataUrl({required this.mimeType, required this.bytes});
}

Future<String?> _readAsDataUrl(html.File file) async {
  final reader = html.FileReader();
  final completer = Completer<String?>();
  reader.onLoad.listen((_) {
    if (!completer.isCompleted) {
      final result = reader.result;
      completer.complete(result is String ? result : null);
    }
  });
  reader.onError.listen((_) {
    if (!completer.isCompleted) {
      completer.complete(null);
    }
  });
  reader.readAsDataUrl(file);
  return completer.future;
}

_DecodedDataUrl? _decodeDataUrl(String value) {
  final commaIndex = value.indexOf(',');
  if (commaIndex <= 0) {
    return null;
  }
  final header = value.substring(0, commaIndex);
  if (!header.contains(';base64')) {
    return null;
  }
  final payload = value.substring(commaIndex + 1);
  final mimePart = header.startsWith('data:')
      ? header.substring(5).split(';').first.trim()
      : '';
  final mimeType = mimePart.isEmpty ? 'image/jpeg' : mimePart;
  try {
    return _DecodedDataUrl(mimeType: mimeType, bytes: base64Decode(payload));
  } catch (_) {
    return null;
  }
}

Future<List<PickedImageData>> pickImageFiles({
  bool allowMultiple = true,
}) async {
  final input = html.FileUploadInputElement()
    ..accept = 'image/*'
    ..multiple = allowMultiple;

  final completer = Completer<List<PickedImageData>>();

  input.onChange.listen((_) async {
    final files = input.files;
    if (files == null || files.isEmpty) {
      if (!completer.isCompleted) {
        completer.complete(const []);
      }
      return;
    }

    final picked = <PickedImageData>[];
    for (final file in files) {
      final dataUrl = await _readAsDataUrl(file);
      if (dataUrl == null || dataUrl.isEmpty) {
        continue;
      }
      final decoded = _decodeDataUrl(dataUrl);
      if (decoded == null || decoded.bytes.isEmpty) {
        continue;
      }
      final mimeType = file.type.trim().isNotEmpty
          ? file.type.trim()
          : decoded.mimeType;

      picked.add(
        PickedImageData(
          name: file.name,
          mimeType: mimeType,
          bytes: decoded.bytes,
        ),
      );
    }

    if (!completer.isCompleted) {
      completer.complete(picked);
    }
  });

  input.onError.listen((_) {
    if (!completer.isCompleted) {
      completer.complete(const []);
    }
  });

  input.click();
  return completer.future;
}
