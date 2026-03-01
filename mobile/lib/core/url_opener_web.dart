import 'dart:html' as html;

Future<void> openExternalUrl(String url) async {
  if (url.trim().isEmpty) return;
  html.window.open(url, '_blank');
}
