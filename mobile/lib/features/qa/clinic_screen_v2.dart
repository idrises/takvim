import 'dart:async';
import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter/services.dart';

import '../../core/file_exporter.dart';
import '../../core/image_picker_helper.dart';
import '../auth/auth_controller.dart';
import 'clinic_models.dart';
import 'clinic_service.dart';

const Duration _istanbulOffset = Duration(hours: 3);

DateTime _istanbulNow() {
  final utcNow = DateTime.now().toUtc().add(_istanbulOffset);
  return DateTime(
    utcNow.year,
    utcNow.month,
    utcNow.day,
    utcNow.hour,
    utcNow.minute,
    utcNow.second,
    utcNow.millisecond,
    utcNow.microsecond,
  );
}

List<String> _sortedOptions(List<String> values) {
  final sorted = List<String>.from(values);
  sorted.sort((a, b) => _sortKey(a).compareTo(_sortKey(b)));
  return sorted;
}

String _sortKey(String value) {
  return value
      .toLowerCase()
      .replaceAll('i̇', 'i')
      .replaceAll('ç', 'c')
      .replaceAll('ğ', 'g')
      .replaceAll('ı', 'i')
      .replaceAll('ö', 'o')
      .replaceAll('ş', 's')
      .replaceAll('ü', 'u');
}

DateTime _monthStart(DateTime value) => DateTime(value.year, value.month, 1);

bool _sameMonth(DateTime first, DateTime second) {
  return first.year == second.year && first.month == second.month;
}

String _shortCodeName(String value, {required int maxWords}) {
  final trimmed = value.trim();
  if (trimmed.isEmpty) {
    return trimmed;
  }
  final normalized = trimmed.toLowerCase();
  if (normalized == 'yok' || normalized == 'belirtilmedi') {
    return trimmed;
  }
  final words = trimmed.split(RegExp(r'\s+'));
  final takeCount = words.length < maxWords ? words.length : maxWords;
  return words.take(takeCount).join(' ');
}

String _shortHospitalName(String value) {
  final trimmed = value.trim();
  final key = _sortKey(trimmed);
  if (key.contains('orion')) {
    return 'Orion';
  }
  if (key.contains('avrasya')) {
    return 'Avrasya';
  }
  return _shortCodeName(trimmed, maxWords: 2);
}

String _shortAgencyName(String value) {
  final trimmed = value.trim();
  final key = _sortKey(trimmed);
  if (key.contains('comfort') && key.contains('surgery')) {
    return 'ComfortZone';
  }
  if (key == 'im klinik') {
    return 'ilker Manavbaşı';
  }
  if (key == 'reem masri') {
    return 'Reem Masri';
  }
  if (key == 'expert medical') {
    return 'Expert Medical';
  }
  return _shortCodeName(trimmed, maxWords: 2);
}

String _shortAdvisorName(String value) {
  final trimmed = value.trim();
  final key = _sortKey(trimmed);
  const mapping = <String, String>{
    'yasin sakrak': 'Yasin',
    'havva arslan': 'Havva',
    'ege cinar': 'Ege',
    'recep cangir': 'Recep',
    'riccardo': 'Riccardo',
    'eylem': 'Eylem',
    'ismail abi': 'İsmail Abi',
  };
  return mapping[key] ?? _shortCodeName(trimmed, maxWords: 1);
}

String _appointmentDisplayPatientName(Appointment item) {
  final rawName = item.patientName.trim();
  if (rawName.isEmpty) {
    return rawName;
  }
  // Keep cancellation as a visual marker only; do not mutate stored names.
  return rawName.replaceFirst(
    RegExp(r'^\s*[iIİı]ptal(?:[\s\.\-:]+)?', caseSensitive: false),
    '',
  ).trimLeft();
}

TextStyle? _cancelledAppointmentTextStyle(
  Appointment item, {
  TextStyle? base,
}) {
  if (item.status != 'cancelled') {
    return base;
  }
  final style = base ?? const TextStyle();
  return style.copyWith(
    decoration: TextDecoration.lineThrough,
    decorationStyle: TextDecorationStyle.solid,
    decorationColor: style.color,
  );
}

String _formatCurrencyValue(double value, {String currency = 'TRY'}) {
  final symbol = _currencySymbols[currency];
  final isNegative = value < 0;
  final absolute = value.abs();
  final fixed = absolute.toStringAsFixed(2);
  final parts = fixed.split('.');
  final integerPart = parts.first;
  final decimalPart = parts.last;
  final grouped = integerPart.replaceAllMapped(
    RegExp(r'\B(?=(\d{3})+(?!\d))'),
    (match) => '.',
  );
  final formatted = '$grouped,$decimalPart';

  if (symbol != null) {
    return '${isNegative ? '-' : ''}$symbol$formatted';
  }
  return '${isNegative ? '-' : ''}$formatted $currency';
}

const Map<String, String> _appointmentStatusLabels = {
  'planned': 'Planlandı',
  'completed': 'Tamamlandı',
  'cancelled': 'İptal',
};

const Map<String, String> _appointmentTypeLabels = {
  'operation': 'Ameliyat',
  'consultation': 'Muayene',
  'control': 'Kontrol',
  'filler_botox': 'Dolgu/Botoks',
  'local': 'Lokal',
  'transfer': 'Transfer',
  'note': 'Not',
  'task': 'Görev',
};

const Map<String, String> _noteVisibilityLabels = {
  'public': 'Genel',
  'private': 'Özel',
};

const List<String> _appointmentTypeOrder = [
  'operation',
  'consultation',
  'filler_botox',
  'control',
  'local',
  'transfer',
  'note',
  'task',
];

const Map<String, String> _paymentStatusLabels = {
  'paid': 'Ödendi',
  'pending': 'Bekliyor',
};

const Map<String, String> _userRoleLabels = {
  'SUPER_ADMIN': 'Super Admin',
  'ADMIN': 'Admin',
  'ADVISOR': 'Danışman',
  'DOCTOR': 'Doktor',
  'PATIENT': 'Kullanıcı',
};

const List<String> _userRoleOptions = [
  'SUPER_ADMIN',
  'ADMIN',
  'ADVISOR',
  'DOCTOR',
  'PATIENT',
];

const Map<String, String> _currencyLabels = {
  'TRY': 'TRY (₺)',
  'USD': 'USD (\$)',
  'EUR': 'EUR (€)',
  'GBP': 'GBP (£)',
};

const Map<String, String> _currencySymbols = {
  'TRY': '₺',
  'USD': '\$',
  'EUR': '€',
  'GBP': '£',
};

const List<String> _currencyOptions = ['TRY', 'USD', 'EUR', 'GBP'];
const int _appointmentImageLimit = 12;
const int _appointmentImageMaxBytes = 2 * 1024 * 1024;
const List<String> _calendarQuickFilterOptions = [
  'all',
  'today',
  'tomorrow',
  'week',
  'month',
  'year',
  'date',
];
const List<String> _reportQuickFilterOptions = [
  'all',
  'today',
  'tomorrow',
  'week',
  'month',
  'year',
  'range',
];
const String _directPatientAgencyFilterValue = '__direct_patient__';

class _PhoneCountryOption {
  final String code;
  final String dialCode;
  final int maxDigits;
  final List<int> grouping;
  final String hint;

  const _PhoneCountryOption({
    required this.code,
    required this.dialCode,
    required this.maxDigits,
    required this.grouping,
    required this.hint,
  });

  String get dialCodeDigits => dialCode.replaceAll('+', '');
}

const List<_PhoneCountryOption> _phoneCountryOptions = [
  _PhoneCountryOption(
    code: 'TR',
    dialCode: '+90',
    maxDigits: 10,
    grouping: [3, 3, 2, 2],
    hint: '555 123 45 67',
  ),
  _PhoneCountryOption(
    code: 'US',
    dialCode: '+1',
    maxDigits: 10,
    grouping: [3, 3, 4],
    hint: '555 123 4567',
  ),
  _PhoneCountryOption(
    code: 'GB',
    dialCode: '+44',
    maxDigits: 10,
    grouping: [4, 3, 3],
    hint: '7400 123 456',
  ),
  _PhoneCountryOption(
    code: 'DE',
    dialCode: '+49',
    maxDigits: 10,
    grouping: [3, 3, 4],
    hint: '151 123 4567',
  ),
  _PhoneCountryOption(
    code: 'FR',
    dialCode: '+33',
    maxDigits: 9,
    grouping: [1, 2, 2, 2, 2],
    hint: '6 12 34 56 78',
  ),
  _PhoneCountryOption(
    code: 'RU',
    dialCode: '+7',
    maxDigits: 10,
    grouping: [3, 3, 2, 2],
    hint: '912 345 67 89',
  ),
  _PhoneCountryOption(
    code: 'ES',
    dialCode: '+34',
    maxDigits: 9,
    grouping: [3, 3, 3],
    hint: '612 345 678',
  ),
  _PhoneCountryOption(
    code: 'AE',
    dialCode: '+971',
    maxDigits: 9,
    grouping: [2, 3, 4],
    hint: '50 123 4567',
  ),
];

bool _isDataImageUri(String value) => value.startsWith('data:image/');

String _digitsOnly(String value) => value.replaceAll(RegExp(r'[^0-9]'), '');

String _formatDigitsWithGroups(String digits, List<int> grouping) {
  if (digits.isEmpty) {
    return '';
  }
  final parts = <String>[];
  var index = 0;
  for (final count in grouping) {
    if (index >= digits.length) {
      break;
    }
    final end = (index + count).clamp(0, digits.length);
    parts.add(digits.substring(index, end));
    index = end;
  }
  if (index < digits.length) {
    parts.add(digits.substring(index));
  }
  return parts.join(' ');
}

class _PhoneNumberTextFormatter extends TextInputFormatter {
  final List<int> grouping;
  final int maxDigits;

  const _PhoneNumberTextFormatter({
    required this.grouping,
    required this.maxDigits,
  });

  @override
  TextEditingValue formatEditUpdate(
    TextEditingValue oldValue,
    TextEditingValue newValue,
  ) {
    var digits = _digitsOnly(newValue.text);
    if (digits.length > maxDigits) {
      digits = digits.substring(0, maxDigits);
    }
    final formatted = _formatDigitsWithGroups(digits, grouping);
    return TextEditingValue(
      text: formatted,
      selection: TextSelection.collapsed(offset: formatted.length),
    );
  }
}

String _normalizeImageMimeType({
  required String mimeType,
  required String fileName,
}) {
  final trimmedMime = mimeType.trim().toLowerCase();
  if (trimmedMime.startsWith('image/')) {
    return trimmedMime;
  }
  final normalizedName = fileName.trim().toLowerCase();
  if (normalizedName.endsWith('.jpg') || normalizedName.endsWith('.jpeg')) {
    return 'image/jpeg';
  }
  if (normalizedName.endsWith('.png')) {
    return 'image/png';
  }
  if (normalizedName.endsWith('.webp')) {
    return 'image/webp';
  }
  if (normalizedName.endsWith('.gif')) {
    return 'image/gif';
  }
  if (normalizedName.endsWith('.bmp')) {
    return 'image/bmp';
  }
  if (normalizedName.endsWith('.heic')) {
    return 'image/heic';
  }
  if (normalizedName.endsWith('.heif')) {
    return 'image/heif';
  }
  return 'image/jpeg';
}

String _buildDataImageUri({
  required Uint8List bytes,
  required String mimeType,
}) {
  return 'data:$mimeType;base64,${base64Encode(bytes)}';
}

Uint8List? _tryDecodeDataImage(String value) {
  if (!_isDataImageUri(value)) {
    return null;
  }
  final commaIndex = value.indexOf(',');
  if (commaIndex <= 0) {
    return null;
  }
  final metadata = value.substring(0, commaIndex);
  if (!metadata.contains(';base64')) {
    return null;
  }
  final payload = value.substring(commaIndex + 1);
  try {
    return base64Decode(payload);
  } catch (_) {
    return null;
  }
}

({Color background, Color text}) _appointmentTypeChipColors(String type) {
  switch (type) {
    case 'operation':
      return (
        background: Colors.green.shade100,
        text: Colors.green.shade800,
      );
    case 'consultation':
      return (
        background: Colors.blue.shade100,
        text: Colors.blue.shade800,
      );
    case 'control':
      return (
        background: Colors.orange.shade100,
        text: Colors.orange.shade800,
      );
    case 'note':
      return (
        background: Colors.indigo.shade100,
        text: Colors.indigo.shade800,
      );
    case 'task':
      return (
        background: Colors.brown.shade100,
        text: Colors.brown.shade800,
      );
    default:
      return (
        background: Colors.grey.shade200,
        text: Colors.grey.shade800,
      );
  }
}

const String _calIdComfortOperation =
    '83qlaqviquekf68l16cnaant68@group.calendar.google.com';
const String _calIdComfortControl =
    '3a0455e2d3fe0f976223e9ce9fef4a545758d49b93d8279255c2ca6cceeff3c3@group.calendar.google.com';
const String _calIdReemOperation =
    'r1qhp3tk4ristcomueu3f8364c@group.calendar.google.com';
const String _calIdReemFillerBotox =
    '3svpif2jmvvudghhp20qq88jpg@group.calendar.google.com';
const String _calIdReemControl =
    'u5q7br9l930psnqlev411s1fl4@group.calendar.google.com';
const String _calIdReemConsultation =
    '3i6cje9rjqu2569nn9n39t33oc@group.calendar.google.com';
const String _calIdImFillerBotox =
    'obbkbhjjead8kmrohukssjpahk@group.calendar.google.com';
const String _calIdImOperation =
    'd48162qu62i6u2at8imkvdi5n4@group.calendar.google.com';
const String _calIdImControl =
    'j1f696etdnvbki9lso9hmso89k@group.calendar.google.com';
const String _calIdImConsultation =
    '2jnc90cjk8baudvq0tn87kdh3c@group.calendar.google.com';
const String _calIdImRevision =
    '72fbdb2bcb8a36db9c4a33b6f62e11305fd7f62c2bda06cc7e327685e3122836@group.calendar.google.com';
const String _calIdImLocal =
    'c1bslfd1mb4kc9h55764th504o@group.calendar.google.com';
const String _calIdImRecepOperation =
    'ecqdoa2jbvoqq2br2jfkgiu1f0@group.calendar.google.com';
const String _calIdImRecepControl =
    '595bc09426c523e8dc4cdc59aba1b72125ff31e8f5c4cbc3721b7313e2cbcad2@group.calendar.google.com';

final Map<String, Color> _calendarBorderColorsById = {
  // ComfortZone (Google app screenshot palette)
  _calIdComfortOperation: const Color(0xFFFF3B4D),
  _calIdComfortControl: const Color(0xFFFF9BC8),
  // Reem Masri
  _calIdReemOperation: const Color(0xFFC84BFF),
  _calIdReemControl: const Color(0xFFA78BFA),
  _calIdReemConsultation: const Color(0xFF8B6DFF),
  _calIdReemFillerBotox: const Color(0xFF8DF07A),
  // IM Klinik / ilker Manavbaşı
  _calIdImOperation: const Color(0xFF2D7DFF),
  _calIdImRecepOperation: const Color(0xFFFF7A3D),
  _calIdImControl: const Color(0xFFBFD2FF),
  _calIdImRecepControl: const Color(0xFFF4CC52),
  _calIdImConsultation: const Color(0xFFA7B9D6),
  _calIdImFillerBotox: const Color(0xFF98F0E5),
  _calIdImLocal: const Color(0xFFFFD500),
  _calIdImRevision: const Color(0xFFFF6B5A),
};

String _normalizeCalendarColorKey(String value) {
  var s = value.trim().toLowerCase();
  const replacements = {
    'ı': 'i',
    'İ': 'i',
    'ğ': 'g',
    'Ğ': 'g',
    'ü': 'u',
    'Ü': 'u',
    'ş': 's',
    'Ş': 's',
    'ö': 'o',
    'Ö': 'o',
    'ç': 'c',
    'Ç': 'c',
  };
  replacements.forEach((src, dst) => s = s.replaceAll(src, dst));
  return s;
}

Color _calendarBorderColorForAppointment(Appointment item) {
  final googleId = item.googleCalendarId.trim();
  if (googleId.isNotEmpty) {
    final direct = _calendarBorderColorsById[googleId];
    if (direct != null) {
      return direct;
    }
  }

  final agency = _normalizeCalendarColorKey(item.agency);
  final advisor = _normalizeCalendarColorKey(item.patientAdvisor);
  final type = item.appointmentType;
  final isRecep = advisor.contains('recep');

  if (agency.contains('comfort') && agency.contains('zone')) {
    return type == 'control'
        ? _calendarBorderColorsById[_calIdComfortControl]!
        : _calendarBorderColorsById[_calIdComfortOperation]!;
  }
  if (agency == 'reem masri') {
    switch (type) {
      case 'operation':
        return _calendarBorderColorsById[_calIdReemOperation]!;
      case 'control':
        return _calendarBorderColorsById[_calIdReemControl]!;
      case 'consultation':
        return _calendarBorderColorsById[_calIdReemConsultation]!;
      case 'filler_botox':
        return _calendarBorderColorsById[_calIdReemFillerBotox]!;
    }
  }
  if (agency == 'im klinik' || agency.contains('ilker manavbasi')) {
    switch (type) {
      case 'operation':
        return isRecep
            ? _calendarBorderColorsById[_calIdImRecepOperation]!
            : _calendarBorderColorsById[_calIdImOperation]!;
      case 'control':
        return isRecep
            ? _calendarBorderColorsById[_calIdImRecepControl]!
            : _calendarBorderColorsById[_calIdImControl]!;
      case 'consultation':
        return _calendarBorderColorsById[_calIdImConsultation]!;
      case 'filler_botox':
        return _calendarBorderColorsById[_calIdImFillerBotox]!;
      case 'local':
        return _calendarBorderColorsById[_calIdImLocal]!;
    }
  }

  final typeColors = _appointmentTypeChipColors(item.appointmentType);
  return typeColors.text;
}

final List<String> _operationOptions = _sortedOptions([
  'Rinoplasti (Burun estetiği)',
  'Revizyon rinoplasti',
  'Fonksiyonel rinoplasti',
  'Etnik rinoplasti',
  'Septorinoplasti',
  'Blefaroplasti (Alt / Üst göz kapağı estetiği)',
  'Badem göz estetiği',
  'Kaş kaldırma',
  'Deep plane facelift',
  'Mini facelift',
  'Boyun germe',
  'Orta yüz germe',
  'Endoskopik yüz germe',
  'Yağ enjeksiyonu (lipofilling)',
  'Bişektomi (yanak inceltme)',
  'Şakak germe',
  'Fox eyes',
  'Otoplasti (Kepçe kulak estetiği)',
  'Kulak memesi onarımı',
  'Meme büyütme (İmplant ile)',
  'Meme Protez',
  'Meme Protez Değişimi',
  'Yağ enjeksiyonu ile meme büyütme',
  'Meme küçültme',
  'Meme dikleştirme',
  'Tübüler meme düzeltme',
  'Meme asimetrisi düzeltme',
  'Liposuction',
  'Vaser liposuction',
  'High-definition liposuction',
  'Power-assisted liposuction',
  'Liposculpture',
  'J-Plasma',
  'Abdominoplasti',
  'Mini abdominoplasti',
  '360 body lift',
  'Diastazis onarımı',
  'Mommy makeover',
  'Brezilya Popo Estetiği (BBL)',
  'Kalça protezi',
  'Popo Germe',
  'Uyluk germe',
  'Bacak inceltme',
  'Baldır protezi',
  'Jinekomasti ameliyatı',
  'Erkek yüz germe',
  'Erkek rinoplasti',
  'Çene hattı belirginleştirme',
  'Six-pack liposuction',
  'Labioplasti',
  'Vajinoplasti',
  'Mons pubis liposuction',
  'Penis kalınlaştırma',
  'Skrotum estetiği',
  'Çene ucu estetiği (Genioplasti)',
  'Çene protezi',
  'Elmacık kemiği protezi',
  'Ortognatik cerrahi',
  'FUE saç ekimi',
  'DHI saç ekimi',
  'Kaş ekimi',
  'Sakal ekimi',
]);

final List<String> _liposuctionRegionOptions = _sortedOptions([
  'İç uyluk',
  'Dış uyluk',
  'Ön uyluk',
  'Basen',
  'Diz içi',
  'Diz üstü',
  'Baldır',
  'Karın',
  'Bel',
  'Bel yanları (Love handle)',
  'Sırt',
  'Gıdı',
  'Pubis',
  'Omuz',
]);

final List<String> _doctorOptions = _sortedOptions([
  'Dr.Yurdakul İlker Manavbaşı',
]);

final List<String> _hospitalOptions = _sortedOptions([
  'Yok',
  'Özel Orion Cerrahi Tıp merkezi',
  'Avrasya Hastanesi Gaziosmanpaşa',
]);

final List<String> _agencyOptions = _sortedOptions([
  'Yok',
  'IM Klinik',
  'Comfort Zone Surgery İstanbul',
  'Reem Masri',
  'Recep Cangır',
  'Expert Medical',
  'Medical Departures',
  'Bookimed',
  'Vaidam Health',
  'Experts Medical',
]);

final List<String> _patientAdvisorOptions = _sortedOptions([
  'Yok',
  'Recep Cangır',
  'Havva Arslan',
  'Yasin Şakrak',
  'Ege Çınar',
  'Riccardo',
  'Eylem',
  'İsmail Abi',
  'Leyla Akdemir',
  'Jasmin',
  'Suat Yıldız',
  'IAC-Yasin',
  'IAC-Ege',
  'IAC-Abdul',
  'IAC-Halil',
  'IAC-Hulya',
]);

const List<String> _nonSurgicalBotoxOptions = [
  'Alın çizgileri',
  'Kaş arası (glabella)',
  'Kaz ayağı',
  'Kaş kaldırma botoksu',
  'Bunny lines (burun üstü çizgileri)',
  'Dudak üstü çizgileri (smoker lines)',
  'Çene portakal görünümü',
  'Masseter botoks (çene inceltme)',
  'Bruksizm tedavisi',
  'Migren botoksu',
  'Aşırı terleme (koltuk altı, el, ayak)',
  'Diş sıkma tedavisi',
  'Boyun bantları (Nefertiti lift)',
  'Badem göz botoksu',
  'Fox eyes botoks',
  'Gummy smile düzeltme',
  'Lip flip',
  'PRP',
];

const List<String> _nonSurgicalFillerOptions = [
  'Dudak hacim artırma',
  'Dudak kontur belirginleştirme',
  'Russian lip tekniği',
  'Lip flip + dolgu kombinasyonu',
  'Burun kemeri kamuflaj',
  'Burun ucu kaldırma',
  'Asimetri düzeltme',
  'Elmacık kemiği dolgusu',
  'Çene ucu dolgusu',
  'Jawline dolgusu',
  'Şakak dolgusu',
  'Marionette çizgi dolgusu',
  'Nazolabial dolgu',
  'Işık dolgusu (tear trough)',
  'Göz altı çöküklük dolgusu',
  'Penis kalınlaştırma dolgusu',
  'Vajinal dolgu',
  'El üstü dolgusu',
  'Boyun dolgusu',
  'Dekolte dolgusu',
];

final List<String> _interpreterOptions = _sortedOptions([
  'Yok',
  'Dilek bardakçı (Fransızca)',
  'Ela kim (Rusça)',
  'Merve Aydoğdu (İspanyolca)',
  'Munya (Arapça)',
  'Nevin Aksaç (Almanca)',
]);

final List<String> _hotelOptions = _sortedOptions([
  'Yok',
  'Veyron Hotel & Spa İstanbul Esentepe',
  'Four Points by Sheraton Istanbul Kagithane',
  'Mari Suites Hotel Çağlayan',
]);

final List<String> _transferOptions = _sortedOptions([
  'Yok',
  'Ercan Altıntaş',
  'Ertaç Başyiğit',
]);

const List<Map<String, String>> _googleImportKnownCalendars = [
  {
    'id': 'r1qhp3tk4ristcomueu3f8364c@group.calendar.google.com',
    'summary': 'Reem Masri Ameliyat',
    'agency': 'Reem Masri',
  },
  {
    'id': '3svpif2jmvvudghhp20qq88jpg@group.calendar.google.com',
    'summary': 'Reem Masri Dolgu-Botox',
    'agency': 'Reem Masri',
  },
  {
    'id': 'u5q7br9l930psnqlev411s1fl4@group.calendar.google.com',
    'summary': 'Reem Masri Kontrol',
    'agency': 'Reem Masri',
  },
  {
    'id': '3i6cje9rjqu2569nn9n39t33oc@group.calendar.google.com',
    'summary': 'Reem Masri- Muayene',
    'agency': 'Reem Masri',
  },
  {
    'id': '3a0455e2d3fe0f976223e9ce9fef4a545758d49b93d8279255c2ca6cceeff3c3@group.calendar.google.com',
    'summary': 'Comfortzone- Kontrol',
    'agency': 'Comfort Zone Surgery İstanbul',
  },
  {
    'id': 'obbkbhjjead8kmrohukssjpahk@group.calendar.google.com',
    'summary': 'ilker Manavbasi-dolgu-botoks',
    'agency': 'IM Klinik',
  },
  {
    'id': 'd48162qu62i6u2at8imkvdi5n4@group.calendar.google.com',
    'summary': 'ilker Manavbasi-Ameliyat',
    'agency': 'IM Klinik',
  },
  {
    'id': 'j1f696etdnvbki9lso9hmso89k@group.calendar.google.com',
    'summary': 'ilker Manavbaşı-Kontrol',
    'agency': 'IM Klinik',
  },
  {
    'id': '2jnc90cjk8baudvq0tn87kdh3c@group.calendar.google.com',
    'summary': 'ilker manavbaşı-Muayene',
    'agency': 'IM Klinik',
  },
  {
    'id': '72fbdb2bcb8a36db9c4a33b6f62e11305fd7f62c2bda06cc7e327685e3122836@group.calendar.google.com',
    'summary': 'ilker Manavbaşı-Revizyon',
    'agency': 'IM Klinik',
  },
  {
    'id': 'c1bslfd1mb4kc9h55764th504o@group.calendar.google.com',
    'summary': 'KLINIK',
    'agency': 'IM Klinik',
  },
  {
    'id': 'ecqdoa2jbvoqq2br2jfkgiu1f0@group.calendar.google.com',
    'summary': 'Recep Cangır',
    'agency': 'IM Klinik',
  },
  {
    'id': '595bc09426c523e8dc4cdc59aba1b72125ff31e8f5c4cbc3721b7313e2cbcad2@group.calendar.google.com',
    'summary': 'Recep Cangır- Kontrol',
    'agency': 'IM Klinik',
  },
];

class ClinicScreen extends ConsumerStatefulWidget {
  const ClinicScreen({super.key});

  @override
  ConsumerState<ClinicScreen> createState() => _ClinicScreenState();
}

class _ClinicScreenState extends ConsumerState<ClinicScreen> {
  late final ClinicService _service;
  static const int _calendarListInitialDayBatch = 14;

  bool _loading = false;
  String? _error;
  List<Appointment> _appointments = const [];
  bool _logsLoading = false;
  String? _logsError;
  List<AuditLogEntry> _auditLogs = const [];
  bool _usersLoading = false;
  String? _usersError;
  List<ClinicUserAccount> _users = const [];

  String _typeFilter = 'all';
  DateTime? _dateFilter;
  String _searchQuery = '';
  String _quickFilter = 'month';
  String _calendarRangeMode = 'day';
  DateTime _calendarDate = DateTime.now();
  DateTime _reportMonth = _monthStart(DateTime.now());
  String _calendarViewMode = 'month';
  String? _lastScheduleAnchorDayKey;
  int _calendarListVisibleDayCount = _calendarListInitialDayBatch;
  String _agencyFilter = 'all';
  String _advisorFilter = 'all';
  String _statusFilter = 'all';
  DateTimeRange? _reportDateRange;
  String _reportQuickFilter = 'all';
  bool _notificationsLoading = false;
  bool _notificationsPollInFlight = false;
  bool _notificationsSheetOpen = false;
  String? _notificationsError;
  List<ClinicNotificationEvent> _notifications = const [];
  DateTime? _notificationsSeenAt;
  Timer? _notificationsPollTimer;

  @override
  void initState() {
    super.initState();
    _service = ClinicService(ref.read(authStorageProvider));
    Future.microtask(_refreshAll);
  }

  Future<void> _refreshAll() async {
    await _loadAppointments();
    await _loadAuditLogs(silent: true);
    await _loadUsers(silent: true);
  }

  List<String> get _agencyFilterOptions {
    final values = <String>{'all'};
    for (final option in _agencyOptions) {
      final trimmed = option.trim();
      if (trimmed.isNotEmpty && trimmed.toLowerCase() != 'yok') {
        values.add(trimmed);
      }
    }
    for (final item in _appointments) {
      final trimmed = item.agency.trim();
      if (trimmed.isNotEmpty && trimmed.toLowerCase() != 'yok') {
        values.add(trimmed);
      }
    }
    final rows = values.toList(growable: false)
      ..sort((a, b) {
        if (a == 'all') {
          return -1;
        }
        if (b == 'all') {
          return 1;
        }
        return _sortKey(a).compareTo(_sortKey(b));
      });
    return rows;
  }

  List<String> get _advisorFilterOptions {
    final values = <String>{'all'};
    for (final option in _patientAdvisorOptions) {
      final trimmed = option.trim();
      if (trimmed.isNotEmpty && trimmed.toLowerCase() != 'yok') {
        values.add(trimmed);
      }
    }
    for (final item in _appointments) {
      final trimmed = item.patientAdvisor.trim();
      final normalized = trimmed.toLowerCase();
      if (trimmed.isNotEmpty && normalized != 'yok' && normalized != 'belirtilmedi') {
        values.add(trimmed);
      }
    }
    final rows = values.toList(growable: false)
      ..sort((a, b) {
        if (a == 'all') {
          return -1;
        }
        if (b == 'all') {
          return 1;
        }
        return _sortKey(a).compareTo(_sortKey(b));
      });
    return rows;
  }

  void _syncReportPeriodSelectionWithAppointments() {
    if (_appointments.isEmpty) {
      return;
    }
    _reportMonth = _monthStart(_reportMonth);
  }

  bool _isAdvisorRestrictedCalendarView(AuthState authState, Appointment item) {
    if (!authState.isAdvisor) {
      return false;
    }
    final currentAdvisor = authState.advisorName.trim();
    if (currentAdvisor.isEmpty) {
      return false;
    }
    final itemAdvisor = item.patientAdvisor.trim();
    if (itemAdvisor.isEmpty || itemAdvisor.toLowerCase() == 'yok') {
      return false;
    }
    return _sortKey(itemAdvisor) != _sortKey(currentAdvisor);
  }

  void _scheduleNotificationVisibilityCheck() {}

  String _calendarQuickFilterLabel(String value) {
    switch (value) {
      case 'today':
        return 'Bugün';
      case 'week':
        return 'Bu Hafta';
      case 'month':
        return 'Bu Ay';
      default:
        return 'Tümü';
    }
  }

  Future<void> _handleCalendarQuickFilterChanged(String value) async {
    if (!mounted) {
      return;
    }
    setState(() {
      _quickFilter = value;
    });
  }

  String _calendarFilterSummary() {
    final parts = <String>[];
    if (_quickFilter != 'all') {
      parts.add(_calendarQuickFilterLabel(_quickFilter));
    }
    if (_typeFilter != 'all') {
      parts.add(_appointmentTypeLabels[_typeFilter] ?? _typeFilter);
    }
    if (_agencyFilter != 'all') {
      parts.add(_agencyFilter);
    }
    if (_advisorFilter != 'all') {
      parts.add(_advisorFilter);
    }
    return parts.isEmpty ? 'Filtre yok' : parts.join(' · ');
  }

  Future<void> _pickMonth({
    required DateTime initialValue,
    required ValueChanged<DateTime> onPicked,
  }) async {
    final picked = await showDatePicker(
      context: context,
      initialDate: _monthStart(initialValue),
      firstDate: DateTime(2010, 1, 1),
      lastDate: DateTime(2100, 12, 31),
      helpText: 'Rapor ayı seçin',
    );
    if (picked == null) {
      return;
    }
    onPicked(_monthStart(picked));
  }

  Future<void> _loadAppointments() async {
    if (mounted) {
      setState(() {
        _loading = true;
      });
    }
    try {
      final rows = await _service.listAppointments();
      if (!mounted) {
        return;
      }
      setState(() {
        _appointments = rows;
        _syncReportPeriodSelectionWithAppointments();
        if (_calendarViewMode == 'list') {
          _lastScheduleAnchorDayKey = null;
          _calendarListVisibleDayCount = _calendarListInitialDayBatch;
        }
        _error = null;
      });
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      if (!mounted) {
        return;
      }
      setState(() {
        _error = 'Oturum süresi doldu. Lütfen tekrar giriş yapın.';
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _error = 'Randevular yüklenemedi';
      });
    } finally {
      if (mounted) {
        setState(() {
          _loading = false;
        });
      }
    }
  }

  Future<void> _loadAuditLogs({bool silent = false}) async {
    final authState = ref.read(authControllerProvider);
    if (!authState.isSuperAdmin) {
      if (!mounted) {
        return;
      }
      setState(() {
        _auditLogs = const [];
        _logsError = null;
        _logsLoading = false;
      });
      return;
    }

    if (mounted && !silent) {
      setState(() {
        _logsLoading = true;
      });
    }
    try {
      final rows = await _service.listAuditLogs();
      if (!mounted) {
        return;
      }
      setState(() {
        _auditLogs = rows;
        _logsError = null;
      });
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      if (!mounted) {
        return;
      }
      setState(() {
        _logsError = 'Oturum süresi doldu. Lütfen tekrar giriş yapın.';
      });
    } on ForbiddenException {
      if (!mounted) {
        return;
      }
      setState(() {
        _logsError = 'Log sayfasına erişim yetkiniz yok';
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _logsError = 'Log kayıtları yüklenemedi';
      });
    } finally {
      if (mounted) {
        setState(() {
          _logsLoading = false;
        });
      }
    }
  }

  void _startNotificationsPolling() {
    _notificationsPollTimer?.cancel();
    _notificationsPollTimer = Timer.periodic(const Duration(seconds: 15), (_) {
      if (!mounted) {
        return;
      }
      final authState = ref.read(authControllerProvider);
      if (!authState.isAuthenticated) {
        return;
      }
      _loadNotifications(silent: true);
    });
  }

  int get _unreadNotificationsCount {
    final seenAt = _notificationsSeenAt;
    if (seenAt == null) {
      return _notifications.length;
    }
    return _notifications.where((n) => n.createdAt.isAfter(seenAt)).length;
  }

  String _notificationOptionalValue(String value) {
    final trimmed = value.trim();
    if (trimmed.isEmpty) {
      return '';
    }
    final lower = trimmed.toLowerCase();
    if (lower == 'yok' || lower == 'belirtilmedi') {
      return '';
    }
    return trimmed;
  }

  Future<void> _loadNotifications({bool silent = false}) async {
    if (_notificationsPollInFlight) {
      return;
    }
    _notificationsPollInFlight = true;
    if (mounted && !silent) {
      setState(() {
        _notificationsLoading = true;
      });
    }
    try {
      final rows = await _service.listNotifications(limit: 60);
      if (!mounted) {
        return;
      }
      setState(() {
        _notifications = rows;
        _notificationsError = null;
      });
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      if (!mounted) {
        return;
      }
      setState(() {
        _notificationsError = 'Oturum süresi doldu. Lütfen tekrar giriş yapın.';
      });
    } on ForbiddenException {
      if (!mounted) {
        return;
      }
      setState(() {
        _notificationsError = 'Bildirimlere erişim yetkiniz yok';
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      if (!silent) {
        setState(() {
          _notificationsError = 'Bildirimler yüklenemedi';
        });
      }
    } finally {
      _notificationsPollInFlight = false;
      if (mounted) {
        setState(() {
          _notificationsLoading = false;
        });
      }
    }
  }

  void _markNotificationsSeen() {
    if (_notifications.isEmpty) {
      return;
    }
    setState(() {
      _notificationsSeenAt = _notifications.first.createdAt;
    });
  }

  String _notificationEventLabel(ClinicNotificationEvent item) {
    switch (item.event) {
      case 'created':
        return 'Yeni';
      case 'cancelled':
        return 'İptal';
      case 'updated':
      default:
        return 'Güncellendi';
    }
  }

  Color _notificationEventColor(ClinicNotificationEvent item) {
    switch (item.event) {
      case 'created':
        return Colors.teal;
      case 'cancelled':
        return Colors.red;
      case 'updated':
      default:
        return Colors.blueGrey;
    }
  }

  String _notificationTitle(
    ClinicNotificationEvent item,
    AuthState authState,
  ) {
    Appointment? appointment;
    for (final row in _appointments) {
      if (row.id == item.entityId) {
        appointment = row;
        break;
      }
    }
    final typeLabel =
        _appointmentTypeLabels[appointment?.appointmentType ?? item.appointmentType] ??
        (appointment?.appointmentType ?? item.appointmentType);
    final restricted =
        appointment != null &&
        authState.isAdvisor &&
        _isAdvisorRestrictedCalendarView(authState, appointment);
    final patientLabel = appointment == null
        ? (item.entityLabel.trim().isEmpty ? 'Randevu' : item.entityLabel.trim())
        : (restricted ? '****' : _appointmentDisplayPatientName(appointment));
    return '$patientLabel · $typeLabel';
  }

  String _notificationSubtitle(
    ClinicNotificationEvent item,
    AuthState authState,
  ) {
    Appointment? appointment;
    for (final row in _appointments) {
      if (row.id == item.entityId) {
        appointment = row;
        break;
      }
    }
    if (appointment == null) {
      return '${_notificationEventLabel(item)} · ${_formatDateTime(item.createdAt)}';
    }
    final restricted =
        authState.isAdvisor &&
        _isAdvisorRestrictedCalendarView(authState, appointment);
    final left = restricted ? '****' : _notificationOptionalValue(appointment.agency);
    final hospital = _notificationOptionalValue(appointment.hospital);
    final scopeInfo = [
      if (left.isNotEmpty) left,
      if (hospital.isNotEmpty) hospital,
    ].join(' · ');
    final whenText = _formatDateTime(appointment.scheduledAt);
    return [
      _notificationEventLabel(item),
      if (scopeInfo.isNotEmpty) scopeInfo,
      whenText,
    ].join(' · ');
  }

  Future<void> _openNotificationsSheet() async {
    _markNotificationsSeen();
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
        showDragHandle: true,
        builder: (context) {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (!mounted || !_notificationsSheetOpen) {
              return;
            }
            _scheduleNotificationVisibilityCheck();
          });
          final authState = ref.read(authControllerProvider);
          return SafeArea(
          child: SizedBox(
            height: MediaQuery.of(context).size.height * 0.7,
            child: Column(
              children: [
                ListTile(
                  title: const Text(
                    'Bildirimler',
                    style: TextStyle(fontWeight: FontWeight.w700),
                  ),
                  trailing: IconButton(
                    tooltip: 'Yenile',
                    onPressed: _notificationsLoading
                        ? null
                        : () => _loadNotifications(),
                    icon: const Icon(Icons.refresh),
                  ),
                ),
                if (_notificationsError != null)
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
                    child: Align(
                      alignment: Alignment.centerLeft,
                      child: Text(
                        _notificationsError!,
                        style: TextStyle(color: Colors.red.shade700),
                      ),
                    ),
                  ),
                Expanded(
                  child: _notificationsLoading && _notifications.isEmpty
                      ? const Center(child: CircularProgressIndicator())
                      : _notifications.isEmpty
                      ? const Center(
                          child: Text('Henüz bildirim yok'),
                        )
                      : ListView.separated(
                          itemCount: _notifications.length,
                          separatorBuilder: (_, _) => const Divider(height: 1),
                          itemBuilder: (context, index) {
                            final item = _notifications[index];
                            final isUnread =
                                _notificationsSeenAt == null ||
                                item.createdAt.isAfter(_notificationsSeenAt!);
                            final color = _notificationEventColor(item);
                            return ListTile(
                              leading: Stack(
                                clipBehavior: Clip.none,
                                children: [
                                  Icon(Icons.notifications, color: color),
                                  if (isUnread)
                                    Positioned(
                                      right: -1,
                                      top: -1,
                                      child: Container(
                                        width: 8,
                                        height: 8,
                                        decoration: BoxDecoration(
                                          color: Colors.orange.shade700,
                                          shape: BoxShape.circle,
                                        ),
                                      ),
                                    ),
                                ],
                              ),
                              title: Text(_notificationTitle(item, authState)),
                              subtitle: Text(_notificationSubtitle(item, authState)),
                              trailing: Text(
                                _formatDateTime(item.createdAt),
                                style: Theme.of(context).textTheme.bodySmall,
                              ),
                            );
                          },
                        ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  Future<void> _loadUsers({bool silent = false}) async {
    final authState = ref.read(authControllerProvider);
    if (!authState.isSuperAdmin) {
      if (!mounted) {
        return;
      }
      setState(() {
        _users = const [];
        _usersError = null;
        _usersLoading = false;
      });
      return;
    }

    if (mounted && !silent) {
      setState(() {
        _usersLoading = true;
      });
    }

    try {
      final rows = await _service.listUsers();
      if (!mounted) {
        return;
      }
      rows.sort((a, b) => _sortKey(a.email).compareTo(_sortKey(b.email)));
      setState(() {
        _users = rows;
        _usersError = null;
      });
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      if (!mounted) {
        return;
      }
      setState(() {
        _usersError = 'Oturum süresi doldu. Lütfen tekrar giriş yapın.';
      });
    } on ForbiddenException {
      if (!mounted) {
        return;
      }
      setState(() {
        _usersError = 'Kullanıcı yönetimi için yetkiniz yok';
      });
    } catch (_) {
      if (!mounted) {
        return;
      }
      setState(() {
        _usersError = 'Kullanıcılar yüklenemedi';
      });
    } finally {
      if (mounted) {
        setState(() {
          _usersLoading = false;
        });
      }
    }
  }

  List<Appointment> get _filteredAppointments {
    final normalizedSearch = _searchQuery.trim().toLowerCase();
    final today = DateTime.now();
    final todayStart = DateTime(today.year, today.month, today.day);
    final tomorrowStart = todayStart.add(const Duration(days: 1));
    final weekStart = _startOfWeek(todayStart);
    final weekEnd = weekStart.add(const Duration(days: 7));
    final monthStart = DateTime(today.year, today.month, 1);
    final nextMonthStart =
        today.month == 12 ? DateTime(today.year + 1, 1, 1) : DateTime(today.year, today.month + 1, 1);
    final yearStart = DateTime(today.year, 1, 1);
    final nextYearStart = DateTime(today.year + 1, 1, 1);

    final filtered = _appointments.where((item) {
      if (_typeFilter != 'all' && item.appointmentType != _typeFilter) {
        return false;
      }
      if (normalizedSearch.isNotEmpty) {
        final haystack =
            '${item.patientName} ${item.phone} ${item.doctor} ${item.procedure}'.toLowerCase();
        if (!haystack.contains(normalizedSearch)) {
          return false;
        }
      }
      if (_quickFilter == 'today' && !_sameDate(item.scheduledAt, todayStart)) {
        return false;
      }
      if (_quickFilter == 'tomorrow' && !_sameDate(item.scheduledAt, tomorrowStart)) {
        return false;
      }
      if (_quickFilter == 'week' &&
          !(item.scheduledAt.isAtSameMomentAs(weekStart) ||
              (item.scheduledAt.isAfter(weekStart) && item.scheduledAt.isBefore(weekEnd)))) {
        return false;
      }
      if (_quickFilter == 'month' &&
          !(item.scheduledAt.isAtSameMomentAs(monthStart) ||
              (item.scheduledAt.isAfter(monthStart) && item.scheduledAt.isBefore(nextMonthStart)))) {
        return false;
      }
      if (_quickFilter == 'year' &&
          !(item.scheduledAt.isAtSameMomentAs(yearStart) ||
              (item.scheduledAt.isAfter(yearStart) && item.scheduledAt.isBefore(nextYearStart)))) {
        return false;
      }
      if (_dateFilter != null && !_sameDate(item.scheduledAt, _dateFilter!)) {
        return false;
      }
      return true;
    }).toList();
    filtered.sort((a, b) => b.scheduledAt.compareTo(a.scheduledAt));
    return filtered;
  }

  Future<void> _addAppointment() async {
    final payload = await showModalBottomSheet<AppointmentCreateInput>(
      context: context,
      isScrollControlled: true,
      builder: (_) => _AppointmentFormSheet(existingAppointments: _appointments),
    );
    if (payload == null) {
      return;
    }
    try {
      await _service.createAppointment(payload);
      await _loadAppointments();
      _showMessage('Takvime yeni randevu eklendi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } catch (_) {
      _showMessage('Randevu eklenemedi');
    }
  }

  Future<void> _editAppointment(Appointment item) async {
    final payload = await showModalBottomSheet<AppointmentCreateInput>(
      context: context,
      isScrollControlled: true,
      builder: (_) => _AppointmentFormSheet(
        existingAppointments: _appointments,
        initialAppointment: item,
      ),
    );
    if (payload == null) {
      return;
    }
    try {
      await _service.updateAppointment(item.id, payload.toJson());
      await _loadAppointments();
      _showMessage('Randevu güncellendi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } catch (_) {
      _showMessage('Randevu güncellenemedi');
    }
  }

  Future<void> _updateAppointmentStatus(Appointment item, String newStatus) async {
    try {
      await _service.updateAppointmentStatus(item.id, newStatus);
      await _loadAppointments();
      _showMessage('Randevu durumu güncellendi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } catch (_) {
      _showMessage('Randevu güncellenemedi');
    }
  }

  Future<void> _updateAppointmentPaymentStatus(Appointment item, String newStatus) async {
    try {
      await _service.updateAppointmentPayment(item.id, newStatus);
      await _loadAppointments();
      _showMessage('Ödeme durumu güncellendi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } catch (_) {
      _showMessage('Ödeme durumu güncellenemedi');
    }
  }

  Future<void> _deleteAppointment(Appointment item) async {
    final confirmed = await _confirmDelete(
      title: 'Randevuyu sil',
      message: '${item.patientName} için randevu silinsin mi?',
    );
    if (!confirmed) {
      return;
    }
    try {
      await _service.deleteAppointment(item.id);
      await _loadAppointments();
      _showMessage('Randevu silindi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } catch (_) {
      _showMessage('Randevu silinemedi');
    }
  }

  Future<void> _addUser() async {
    final payload = await showModalBottomSheet<ClinicUserCreateInput>(
      context: context,
      isScrollControlled: true,
      builder: (_) => const _UserCreateSheet(),
    );
    if (payload == null) {
      return;
    }
    try {
      await _service.createUser(payload);
      await _loadUsers();
      _showMessage('Kullanıcı oluşturuldu');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } on ForbiddenException {
      _showMessage('Kullanıcı oluşturma yetkiniz yok');
    } catch (_) {
      _showMessage('Kullanıcı oluşturulamadı');
    }
  }

  Future<void> _editUser(ClinicUserAccount userItem) async {
    final payload = await showModalBottomSheet<ClinicUserUpdateInput>(
      context: context,
      isScrollControlled: true,
      builder: (_) => _UserEditSheet(userItem: userItem),
    );
    if (payload == null) {
      return;
    }
    try {
      await _service.updateUser(userItem.id, payload);
      await _loadUsers();
      _showMessage('Kullanıcı yetkisi güncellendi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } on ForbiddenException {
      _showMessage('Kullanıcı güncelleme yetkiniz yok');
    } catch (_) {
      _showMessage('Kullanıcı güncellenemedi');
    }
  }

  Future<void> _deleteUser(ClinicUserAccount userItem) async {
    final confirmed = await _confirmDelete(
      title: 'Kullanıcıyı sil',
      message: '${userItem.email} silinsin mi?',
    );
    if (!confirmed) {
      return;
    }
    try {
      await _service.deleteUser(userItem.id);
      await _loadUsers();
      _showMessage('Kullanıcı silindi');
    } on UnauthorizedException {
      await ref.read(authControllerProvider.notifier).logout();
      _showMessage('Oturum süresi doldu. Lütfen tekrar giriş yapın');
    } on ForbiddenException {
      _showMessage('Kullanıcı silme yetkiniz yok');
    } catch (_) {
      _showMessage('Kullanıcı silinemedi');
    }
  }

  Future<bool> _pickFilterDate() async {
    final now = DateTime.now();
    final initial = _dateFilter ?? now;
    final picked = await showDatePicker(
      context: context,
      initialDate: initial,
      firstDate: DateTime(now.year - 3),
      lastDate: DateTime(now.year + 5),
    );
    if (picked == null || !mounted) {
      return false;
    }
    setState(() {
      _dateFilter = DateTime(picked.year, picked.month, picked.day);
    });
    return true;
  }

  Future<bool> _pickReportDateRange() async {
    final now = DateTime.now();
    final defaultStart = now.subtract(const Duration(days: 7));
    final initialRange =
        _reportDateRange ??
        DateTimeRange(
          start: DateTime(defaultStart.year, defaultStart.month, defaultStart.day),
          end: DateTime(now.year, now.month, now.day),
        );
    final picked = await showDateRangePicker(
      context: context,
      initialDateRange: initialRange,
      firstDate: DateTime(now.year - 5),
      lastDate: DateTime(now.year + 5),
      helpText: 'Tarih seç',
      cancelText: 'İptal',
      confirmText: 'Uygula',
    );
    if (picked == null || !mounted) {
      return false;
    }
    setState(() {
      _reportDateRange = DateTimeRange(
        start: DateTime(picked.start.year, picked.start.month, picked.start.day),
        end: DateTime(picked.end.year, picked.end.month, picked.end.day),
      );
      _reportQuickFilter = 'range';
    });
    return true;
  }

  void _moveCalendar(int direction) {
    setState(() {
      _calendarDate = _calendarRangeMode == 'day'
          ? _calendarDate.add(Duration(days: direction))
          : _calendarDate.add(Duration(days: 7 * direction));
    });
  }

  Future<void> _pickCalendarDate() async {
    final picked = await showDatePicker(
      context: context,
      initialDate: _calendarDate,
      firstDate: DateTime.now().subtract(const Duration(days: 365 * 3)),
      lastDate: DateTime.now().add(const Duration(days: 365 * 5)),
    );
    if (picked == null || !mounted) {
      return;
    }
    setState(() {
      _calendarDate = DateTime(picked.year, picked.month, picked.day);
    });
  }

  Future<void> _exportMonthlyCsv() async {
    final monthItems = _appointments.where((item) => _sameMonth(item.scheduledAt, _reportMonth)).toList();
    final filename = 'aylik-rapor-${_reportMonth.year}-${_reportMonth.month.toString().padLeft(2, '0')}.csv';
    final csv = _buildCsv(monthItems);
    await _runExport(filename: filename, content: csv, mimeType: 'text/csv;charset=utf-8', successLabel: 'CSV');
  }

  Future<void> _exportMonthlyExcel() async {
    final monthItems = _appointments.where((item) => _sameMonth(item.scheduledAt, _reportMonth)).toList();
    final filename = 'aylik-rapor-${_reportMonth.year}-${_reportMonth.month.toString().padLeft(2, '0')}.xls';
    final html = _buildExcelHtml(monthItems);
    await _runExport(
      filename: filename,
      content: html,
      mimeType: 'application/vnd.ms-excel;charset=utf-8',
      successLabel: 'Excel',
    );
  }

  Future<void> _runExport({
    required String filename,
    required String content,
    required String mimeType,
    required String successLabel,
  }) async {
    try {
      final path = await exportTextFile(
        filename: filename,
        content: content,
        mimeType: mimeType,
      );
      if (!mounted) {
        return;
      }
      if (path == null) {
        _showMessage('$successLabel dosyası indirildi');
      } else {
        _showMessage('$successLabel dosyası kaydedildi: $path');
      }
    } catch (_) {
      _showMessage('$successLabel dışa aktarma başarısız');
    }
  }

  String _buildCsv(List<Appointment> items) {
    final operations = items.where((item) => item.appointmentType == 'operation').toList();
    final totalRevenue = operations.fold<double>(0, (sum, item) => sum + item.revenue);
    final totalCost = operations.fold<double>(0, (sum, item) => sum + item.cost);
    final totalNet = totalRevenue - totalCost;

    final sorted = List<Appointment>.from(items)..sort((a, b) => a.scheduledAt.compareTo(b.scheduledAt));
    final buffer = StringBuffer();
    buffer.writeln('Rapor Ayı,${_formatMonth(_reportMonth)}');
    buffer.writeln('Toplam Randevu,${items.length}');
    buffer.writeln('Toplam Gelir,${totalRevenue.toStringAsFixed(2)}');
    buffer.writeln('Toplam Maliyet,${totalCost.toStringAsFixed(2)}');
    buffer.writeln('Net Kazanç,${totalNet.toStringAsFixed(2)}');
    buffer.writeln('');
    buffer.writeln('Ameliyat Tarihi,Hasta,Tur,Islem,Doktor,Hastane,Acenta,Hasta Danismani,Tercuman,Otel,Transfer,Durum,Odeme Durumu,Para Birimi,Kapora,Gelir,Maliyet,Net,Not');
    for (final item in sorted) {
      buffer.writeln([
        _csvCell(_formatDateTime(item.scheduledAt)),
        _csvCell(item.patientName),
        _csvCell(_appointmentTypeLabels[item.appointmentType] ?? item.appointmentType),
        _csvCell(item.procedure),
        _csvCell(item.doctor),
        _csvCell(item.hospital),
        _csvCell(item.agency),
        _csvCell(item.patientAdvisor),
        _csvCell(item.interpreter),
        _csvCell(item.hotel),
        _csvCell(item.transfer),
        _csvCell(_appointmentStatusLabels[item.status] ?? item.status),
        _csvCell(_paymentStatusLabels[item.paymentStatus] ?? item.paymentStatus),
        _csvCell(_currencyLabels[item.currency] ?? item.currency),
        item.deposit.toStringAsFixed(2),
        item.revenue.toStringAsFixed(2),
        item.cost.toStringAsFixed(2),
        item.net.toStringAsFixed(2),
        _csvCell(item.note),
      ].join(','));
    }
    return buffer.toString();
  }

  String _buildExcelHtml(List<Appointment> items) {
    final operations = items.where((item) => item.appointmentType == 'operation').toList();
    final totalRevenue = operations.fold<double>(0, (sum, item) => sum + item.revenue);
    final totalCost = operations.fold<double>(0, (sum, item) => sum + item.cost);
    final totalNet = totalRevenue - totalCost;
    final sorted = List<Appointment>.from(items)..sort((a, b) => a.scheduledAt.compareTo(b.scheduledAt));

    final rows = StringBuffer();
    for (final item in sorted) {
      rows.writeln('<tr>');
      rows.writeln('<td>${_htmlCell(_formatDateTime(item.scheduledAt))}</td>');
      rows.writeln('<td>${_htmlCell(item.patientName)}</td>');
      rows.writeln('<td>${_htmlCell(_appointmentTypeLabels[item.appointmentType] ?? item.appointmentType)}</td>');
      rows.writeln('<td>${_htmlCell(item.procedure)}</td>');
      rows.writeln('<td>${_htmlCell(item.doctor)}</td>');
      rows.writeln('<td>${_htmlCell(item.hospital)}</td>');
      rows.writeln('<td>${_htmlCell(item.agency)}</td>');
      rows.writeln('<td>${_htmlCell(item.patientAdvisor)}</td>');
      rows.writeln('<td>${_htmlCell(item.interpreter)}</td>');
      rows.writeln('<td>${_htmlCell(item.hotel)}</td>');
      rows.writeln('<td>${_htmlCell(item.transfer)}</td>');
      rows.writeln('<td>${_htmlCell(_appointmentStatusLabels[item.status] ?? item.status)}</td>');
      rows.writeln('<td>${_htmlCell(_paymentStatusLabels[item.paymentStatus] ?? item.paymentStatus)}</td>');
      rows.writeln('<td>${_htmlCell(_currencyLabels[item.currency] ?? item.currency)}</td>');
      rows.writeln('<td>${item.deposit.toStringAsFixed(2)}</td>');
      rows.writeln('<td>${item.revenue.toStringAsFixed(2)}</td>');
      rows.writeln('<td>${item.cost.toStringAsFixed(2)}</td>');
      rows.writeln('<td>${item.net.toStringAsFixed(2)}</td>');
      rows.writeln('<td>${_htmlCell(item.note)}</td>');
      rows.writeln('</tr>');
    }

    return '''
<html>
<head>
  <meta charset="utf-8" />
</head>
<body>
  <table border="1">
    <tr><th colspan="19">Rapor Ayı: ${_htmlCell(_formatMonth(_reportMonth))}</th></tr>
    <tr><td>Toplam Randevu</td><td colspan="18">${items.length}</td></tr>
    <tr><td>Toplam Gelir</td><td colspan="18">${totalRevenue.toStringAsFixed(2)}</td></tr>
    <tr><td>Toplam Maliyet</td><td colspan="18">${totalCost.toStringAsFixed(2)}</td></tr>
    <tr><td>Net Kazanç</td><td colspan="18">${totalNet.toStringAsFixed(2)}</td></tr>
    <tr>
      <th>Ameliyat Tarihi</th>
      <th>Hasta</th>
      <th>Tür</th>
      <th>İşlem</th>
      <th>Doktor</th>
      <th>Hastane</th>
      <th>Acenta</th>
      <th>Hasta Danışmanı</th>
      <th>Tercüman</th>
      <th>Otel</th>
      <th>Transfer</th>
      <th>Durum</th>
      <th>Ödeme Durumu</th>
      <th>Para Birimi</th>
      <th>Kapora</th>
      <th>Gelir</th>
      <th>Maliyet</th>
      <th>Net</th>
      <th>Not</th>
    </tr>
    ${rows.toString()}
  </table>
</body>
</html>
''';
  }

  String _csvCell(String value) {
    final escaped = value.replaceAll('"', '""');
    return '"$escaped"';
  }

  String _htmlCell(String value) {
    return value
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
  }

  Future<bool> _confirmDelete({required String title, required String message}) async {
    final result = await showDialog<bool>(
      context: context,
      builder: (context) {
        return AlertDialog(
          title: Text(title),
          content: Text(message),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(context).pop(false),
              child: const Text('Vazgeç'),
            ),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(true),
              child: const Text('Sil'),
            ),
          ],
        );
      },
    );
    return result ?? false;
  }

  void _showMessage(String message) {
    if (!mounted) {
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }

  @override
  Widget build(BuildContext context) {
    return DefaultTabController(
      length: 2,
      child: Scaffold(
        appBar: AppBar(
        title: const Text('İlker Manavbaşı Klinik'),
        actions: [
          IconButton(
            onPressed: _openNotificationsSheet,
            tooltip: 'Bildirimler',
            icon: Stack(
              clipBehavior: Clip.none,
              children: [
                const Icon(Icons.notifications_none),
                if (_unreadNotificationsCount > 0)
                  Positioned(
                    right: -2,
                    top: -2,
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 4,
                        vertical: 1,
                      ),
                      decoration: BoxDecoration(
                        color: Colors.red.shade700,
                        borderRadius: BorderRadius.circular(10),
                      ),
                      constraints: const BoxConstraints(
                        minWidth: 16,
                        minHeight: 14,
                      ),
                      child: Text(
                        _unreadNotificationsCount > 99
                            ? '99+'
                            : '$_unreadNotificationsCount',
                        textAlign: TextAlign.center,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 10,
                          fontWeight: FontWeight.w700,
                          height: 1.0,
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
          IconButton(
            onPressed: _refreshAll,
            icon: const Icon(Icons.refresh),
            tooltip: 'Yenile',
          ),
            IconButton(
              onPressed: () => ref.read(authControllerProvider.notifier).logout(),
              icon: const Icon(Icons.logout),
              tooltip: 'Çıkış',
            ),
          ],
          bottom: const TabBar(
            tabs: [
              Tab(text: 'Takvim'),
              Tab(text: 'Raporlar'),
            ],
          ),
        ),
        body: Column(
          children: [
            if (_error != null)
              MaterialBanner(
                content: Text(_error!),
                actions: [
                  TextButton(
                    onPressed: () {
                      setState(() {
                        _error = null;
                      });
                    },
                    child: const Text('Kapat'),
                  )
                ],
              ),
            Expanded(
              child: TabBarView(
                children: [
                  _buildCalendarTab(),
                  _buildReportsTab(),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildCalendarTab() {
    final items = _filteredAppointments;
    final agencyFilterOptions = _agencyFilterOptions;
    final advisorFilterOptions = _advisorFilterOptions;
    final agencyFilterValue = agencyFilterOptions.contains(_agencyFilter)
        ? _agencyFilter
        : 'all';
    final advisorFilterValue = advisorFilterOptions.contains(_advisorFilter)
        ? _advisorFilter
        : 'all';
    final calendarQuickFilterValue =
        _calendarQuickFilterOptions.contains(_quickFilter)
        ? _quickFilter
        : 'all';
    final calendarFilterSummary = _calendarFilterSummary();
    final hasActiveCalendarFilters = calendarFilterSummary != 'Filtre yok';
    return RefreshIndicator(
      onRefresh: _loadAppointments,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
        children: [
          TextField(
            decoration: const InputDecoration(
              labelText: 'Hasta ara (ad, telefon, doktor, işlem)',
              border: OutlineInputBorder(),
              prefixIcon: Icon(Icons.search),
            ),
            onChanged: (value) {
              setState(() {
                _searchQuery = value;
              });
            },
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              IntrinsicWidth(
                child: DropdownButtonFormField<String>(
                  value: _statusFilter,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Durum',
                    border: OutlineInputBorder(),
                    isDense: true,
                    contentPadding: EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 10,
                    ),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'all', child: Text('Tümü')),
                    DropdownMenuItem(value: 'planned', child: Text('Planlandı')),
                    DropdownMenuItem(value: 'completed', child: Text('Tamamlandı')),
                    DropdownMenuItem(value: 'cancelled', child: Text('İptal')),
                  ],
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _statusFilter = value;
                    });
                  },
                ),
              ),
              IntrinsicWidth(
                child: DropdownButtonFormField<String>(
                  value: _typeFilter,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Randevu türü',
                    border: OutlineInputBorder(),
                    isDense: true,
                    contentPadding: EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 10,
                    ),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'all', child: Text('Tümü')),
                    DropdownMenuItem(value: 'operation', child: Text('Ameliyat')),
                    DropdownMenuItem(value: 'consultation', child: Text('Muayene')),
                    DropdownMenuItem(value: 'control', child: Text('Kontrol')),
                  ],
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _typeFilter = value;
                    });
                  },
                ),
              ),
              IntrinsicWidth(
                child: DropdownButtonFormField<String>(
                  value: calendarQuickFilterValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Hızlı filtre',
                    border: OutlineInputBorder(),
                    isDense: true,
                    contentPadding: EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 10,
                    ),
                  ),
                  items: _calendarQuickFilterOptions
                      .map(
                        (value) => DropdownMenuItem(
                          value: value,
                          child: Text(_calendarQuickFilterLabel(value)),
                        ),
                      )
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    _handleCalendarQuickFilterChanged(value);
                  },
                ),
              ),
              IntrinsicWidth(
                child: DropdownButtonFormField<String>(
                  value: agencyFilterValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Acenta',
                    border: OutlineInputBorder(),
                    isDense: true,
                    contentPadding: EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 10,
                    ),
                  ),
                  items: agencyFilterOptions
                      .map(
                        (value) => DropdownMenuItem(
                          value: value,
                          child: Text(value == 'all' ? 'Tümü' : value),
                        ),
                      )
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _agencyFilter = value;
                    });
                  },
                ),
              ),
              IntrinsicWidth(
                child: DropdownButtonFormField<String>(
                  value: advisorFilterValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Danışman',
                    border: OutlineInputBorder(),
                    isDense: true,
                    contentPadding: EdgeInsets.symmetric(
                      horizontal: 10,
                      vertical: 10,
                    ),
                  ),
                  items: advisorFilterOptions
                      .map(
                        (value) => DropdownMenuItem(
                          value: value,
                          child: Text(value == 'all' ? 'Tümü' : value),
                        ),
                      )
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _advisorFilter = value;
                    });
                  },
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          SegmentedButton<String>(
            showSelectedIcon: false,
            segments: const [
              ButtonSegment(value: 'day', label: Text('Gün')),
              ButtonSegment(value: 'week', label: Text('Hafta')),
            ],
            selected: {_calendarRangeMode},
            onSelectionChanged: (value) {
              setState(() {
                _calendarRangeMode = value.first;
              });
            },
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              IconButton(
                onPressed: () => _moveCalendar(-1),
                icon: const Icon(Icons.chevron_left),
              ),
              Expanded(
                child: Center(
                  child: Text(
                    _calendarRangeMode == 'day'
                        ? _formatDate(_calendarDate)
                        : '${_formatDate(_startOfWeek(_calendarDate))} - ${_formatDate(_startOfWeek(_calendarDate).add(const Duration(days: 6)))}',
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                ),
              ),
              IconButton(
                onPressed: () => _moveCalendar(1),
                icon: const Icon(Icons.chevron_right),
              ),
              IconButton(
                onPressed: _pickCalendarDate,
                icon: const Icon(Icons.event),
              ),
            ],
          ),
          const SizedBox(height: 10),
          SizedBox(
            width: double.infinity,
            child: FilledButton.icon(
              onPressed: _addAppointment,
              icon: const Icon(Icons.add),
              label: const Text('Takvime Yeni Randevu'),
            ),
          ),
          const SizedBox(height: 16),
          if (_loading)
            const Center(child: CircularProgressIndicator())
          else if (items.isEmpty)
            const _EmptyState(message: 'Filtreye uygun randevu bulunamadı.')
          else
            _buildCalendarSchedule(items),
        ],
      ),
    );
  }

  Widget _buildCalendarSchedule(List<Appointment> items) {
    if (_calendarRangeMode == 'day') {
      final dayItems = items.where((item) => _sameDate(item.scheduledAt, _calendarDate)).toList()
        ..sort((a, b) => a.scheduledAt.compareTo(b.scheduledAt));
      if (dayItems.isEmpty) {
        return const _EmptyState(message: 'Seçili gün için randevu yok.');
      }
      return Column(
        children: dayItems
            .map(
              (item) => Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: _MiniCalendarCard(
                  key: ValueKey(item.id),
                  item: item,
                  onEdit: () => _editAppointment(item),
                  onDelete: () => _deleteAppointment(item),
                  onStatusChanged: (value) => _updateAppointmentStatus(item, value),
                  onPaymentChanged: (value) => _updateAppointmentPaymentStatus(item, value),
                ),
              ),
            )
            .toList(growable: false),
      );
    }

    final weekStart = _startOfWeek(_calendarDate);
    final weekDays = List<DateTime>.generate(
      7,
      (index) => weekStart.add(Duration(days: index)),
      growable: false,
    );
    final nonEmptyDays = weekDays
        .map((day) {
          final dayItems = items.where((item) => _sameDate(item.scheduledAt, day)).toList()
            ..sort((a, b) => a.scheduledAt.compareTo(b.scheduledAt));
          return MapEntry(day, dayItems);
        })
        .where((entry) => entry.value.isNotEmpty)
        .toList(growable: false);
    if (nonEmptyDays.isEmpty) {
      return const _EmptyState(message: 'Seçili hafta için randevu yok.');
    }

    return Column(
      children: nonEmptyDays.map((entry) {
        final day = entry.key;
        final dayItems = entry.value;
        return Card(
          margin: const EdgeInsets.only(bottom: 10),
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  _formatDate(day),
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 8),
                ...dayItems.map(
                  (item) => Padding(
                    padding: const EdgeInsets.only(bottom: 6),
                    child: _MiniCalendarCard(
                      key: ValueKey(item.id),
                      item: item,
                      onEdit: () => _editAppointment(item),
                      onDelete: () => _deleteAppointment(item),
                      onStatusChanged: (value) => _updateAppointmentStatus(item, value),
                      onPaymentChanged: (value) => _updateAppointmentPaymentStatus(item, value),
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
      }).toList(growable: false),
    );
  }

  Widget _buildReportsTab() {
    final appointmentsInMonth =
        _appointments.where((item) => _sameMonth(item.scheduledAt, _reportMonth)).toList();
    final operations =
        appointmentsInMonth.where((item) => item.appointmentType == 'operation').toList();

    final completedCount =
        appointmentsInMonth.where((item) => item.status == 'completed').length;
    final totalRevenue = operations.fold<double>(0, (sum, item) => sum + item.revenue);
    final totalCost = operations.fold<double>(0, (sum, item) => sum + item.cost);
    final netProfit = totalRevenue - totalCost;
    final pendingPayments = operations
        .where((item) => item.paymentStatus == 'pending')
        .fold<double>(0, (sum, item) => sum + item.revenue);
    final operationCurrencies = operations.map((item) => item.currency).toSet();
    final financialCurrencies = operationCurrencies.isEmpty
        ? const <String>['TRY']
        : operationCurrencies.toList(growable: false);
    final hospitalCostByName = <String, Map<String, double>>{};
    for (final item in operations) {
      final hospitalName = item.hospital.trim().isEmpty ? 'Belirtilmedi' : item.hospital.trim();
      final byCurrency = hospitalCostByName.putIfAbsent(
        hospitalName,
        () => <String, double>{},
      );
      byCurrency[item.currency] = (byCurrency[item.currency] ?? 0) + item.cost;
    }
    final hospitalNames = hospitalCostByName.keys.toList(growable: false)
      ..sort((a, b) => _sortKey(a).compareTo(_sortKey(b)));
    final reportCurrency = operationCurrencies.isEmpty ? 'TRY' : operationCurrencies.first;
    final hasMixedCurrencies = operationCurrencies.length > 1;
    final reportCurrencyLabel = hasMixedCurrencies
        ? 'Karma'
        : (_currencyLabels[reportCurrency] ?? reportCurrency);
    final agencyCounts = <String, int>{};
    final advisorCounts = <String, int>{};
    for (final item in appointmentsInMonth) {
      final agency = item.agency.trim();
      if (agency.isNotEmpty && agency != 'Yok') {
        agencyCounts[agency] = (agencyCounts[agency] ?? 0) + 1;
      }
      final advisor = item.patientAdvisor.trim();
      final advisorNormalized = advisor.toLowerCase();
      if (advisor.isNotEmpty &&
          advisorNormalized != 'yok' &&
          advisorNormalized != 'belirtilmedi') {
        advisorCounts[advisor] = (advisorCounts[advisor] ?? 0) + 1;
      }
    }
    String topLabel(Map<String, int> counts, String empty) {
      if (counts.isEmpty) {
        return empty;
      }
      final sorted = counts.entries.toList(growable: false)
        ..sort((a, b) => b.value.compareTo(a.value));
      final top = sorted.first;
      return '${top.key} (${top.value})';
    }
    final topAgency = topLabel(agencyCounts, 'Acenta verisi yok');
    final topAdvisor = topLabel(advisorCounts, 'Danışman verisi yok');

    operations.sort((a, b) => b.scheduledAt.compareTo(a.scheduledAt));

    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
      children: [
        OutlinedButton.icon(
          onPressed: () => _pickMonth(
            initialValue: _reportMonth,
            onPicked: (picked) {
              if (!mounted) {
                return;
              }
              setState(() {
                _reportMonth = picked;
              });
            },
          ),
          icon: const Icon(Icons.bar_chart),
          label: Text('Rapor ayı: ${_formatMonth(_reportMonth)}'),
        ),
        const SizedBox(height: 12),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            OutlinedButton.icon(
              onPressed: _exportMonthlyCsv,
              icon: const Icon(Icons.download),
              label: const Text('CSV Dışa Aktar'),
            ),
            OutlinedButton.icon(
              onPressed: _exportMonthlyExcel,
              icon: const Icon(Icons.table_chart),
              label: const Text('Excel Dışa Aktar'),
            ),
          ],
        ),
        const SizedBox(height: 12),
        Wrap(
          spacing: 10,
          runSpacing: 10,
          children: [
            _KpiCard(label: 'Randevu', value: appointmentsInMonth.length.toString()),
            _KpiCard(label: 'Tamamlanan', value: completedCount.toString()),
            _KpiCard(label: 'Ameliyat', value: operations.length.toString()),
            _KpiCard(
              label: 'Gelir ($reportCurrencyLabel)',
              value: _formatCurrency(totalRevenue, currency: reportCurrency),
            ),
            _KpiCard(
              label: 'Maliyet ($reportCurrencyLabel)',
              value: _formatCurrency(totalCost, currency: reportCurrency),
            ),
            _KpiCard(
              label: 'Net ($reportCurrencyLabel)',
              value: _formatCurrency(netProfit, currency: reportCurrency),
            ),
            _KpiCard(
              label: 'Bekleyen ($reportCurrencyLabel)',
              value: _formatCurrency(pendingPayments, currency: reportCurrency),
            ),
          ],
        ),
        if (hasMixedCurrencies) ...[
          const SizedBox(height: 8),
          const Text(
            'Not: Bu ay farklı para birimleri var. Toplamlar dönüştürme yapılmadan hesaplanır.',
            style: TextStyle(color: Colors.orange),
          ),
        ],
        const SizedBox(height: 12),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Acenta / Danışman Özeti',
                  style: TextStyle(fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 6),
                Text('En aktif acenta: $topAgency'),
                Text('En aktif danışman: $topAdvisor'),
              ],
            ),
          ),
        ),
        const SizedBox(height: 10),
        Card(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Hastane giderleri',
                  style: TextStyle(fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 6),
                if (hospitalNames.isEmpty)
                  Text(
                    'Hastane bazlı gider kaydı yok.',
                    style: TextStyle(color: Colors.grey.shade700),
                  )
                else
                  ...hospitalNames.map((hospitalName) {
                    final costsByCurrency = hospitalCostByName[hospitalName]!;
                    final parts = financialCurrencies
                        .where(
                          (currency) => (costsByCurrency[currency] ?? 0) != 0,
                        )
                        .map(
                          (currency) => _formatCurrency(
                            costsByCurrency[currency] ?? 0,
                            currency: currency,
                          ),
                        )
                        .toList(growable: false);
                    if (parts.isEmpty) {
                      return const SizedBox.shrink();
                    }
                    return Padding(
                      padding: const EdgeInsets.only(bottom: 4),
                      child: Text('$hospitalName: ${parts.join(' · ')}'),
                    );
                  }),
              ],
            ),
          ),
        ),
        const SizedBox(height: 16),
        const Text(
          'Ameliyat Finans Kayıtları',
          style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
        ),
        const SizedBox(height: 8),
        if (operations.isEmpty)
          const _EmptyState(message: 'Seçili ay için ameliyat kaydı yok.')
        else
          ...operations.map(
            (item) => Card(
              child: ListTile(
                isThreeLine: true,
                title: Text('${item.patientName} · ${item.procedure}'),
                subtitle: Text(
                  '${_formatDate(item.scheduledAt)} · ${item.doctor}\n'
                  'Hastane: ${item.hospital.isEmpty ? 'Yok' : item.hospital} · '
                  'Acenta: ${item.agency.isEmpty ? 'Yok' : item.agency} · '
                  'Danışman: ${item.patientAdvisor.isEmpty ? 'Belirtilmedi' : item.patientAdvisor}',
                ),
                trailing: Text(
                  _formatCurrency(item.net, currency: item.currency),
                  style: TextStyle(
                    fontWeight: FontWeight.w700,
                    color: item.net >= 0 ? Colors.teal.shade700 : Colors.red.shade700,
                  ),
                ),
              ),
            ),
          ),
      ],
    );
  }

  static bool _sameDate(DateTime first, DateTime second) {
    return first.year == second.year && first.month == second.month && first.day == second.day;
  }

  static DateTime _startOfWeek(DateTime date) {
    final normalized = DateTime(date.year, date.month, date.day);
    return normalized.subtract(Duration(days: normalized.weekday - 1));
  }

  String _formatDate(DateTime date) {
    final day = date.day.toString().padLeft(2, '0');
    final month = date.month.toString().padLeft(2, '0');
    return '$day.$month.${date.year}';
  }

  String _formatMonth(DateTime date) {
    final month = date.month.toString().padLeft(2, '0');
    return '$month/${date.year}';
  }

  String _formatDateTime(DateTime date) {
    final hour = date.hour.toString().padLeft(2, '0');
    final minute = date.minute.toString().padLeft(2, '0');
    return '${_formatDate(date)} $hour:$minute';
  }

  String _formatCurrency(double value, {String currency = 'TRY'}) {
    return _formatCurrencyValue(value, currency: currency);
  }
}

class _GoogleSummaryParse {
  final String patientName;
  final String procedure;

  const _GoogleSummaryParse({
    required this.patientName,
    required this.procedure,
  });
}

class _GoogleOperationProcedureParse {
  final String procedure;
  final List<String> unknownFragments;

  const _GoogleOperationProcedureParse({
    required this.procedure,
    required this.unknownFragments,
  });
}

class _GoogleImportCandidate {
  final GoogleCalendarEvent sourceEvent;
  final String sourceCalendarId;
  final String sourceCalendarSummary;
  final AppointmentCreateInput payload;
  final String patientName;
  final String procedure;
  final DateTime scheduledAt;
  final bool duplicate;

  const _GoogleImportCandidate({
    required this.sourceEvent,
    required this.sourceCalendarId,
    required this.sourceCalendarSummary,
    required this.payload,
    required this.patientName,
    required this.procedure,
    required this.scheduledAt,
    required this.duplicate,
  });
}

class _GoogleImportDateSelection {
  final Set<int> years;
  final Set<int> months;
  final DateTimeRange? customRange;
  final List<DateTimeRange> ranges;

  const _GoogleImportDateSelection({
    required this.years,
    required this.months,
    this.customRange,
    this.ranges = const [],
  });
}

class _MiniCalendarCard extends StatefulWidget {
  final Appointment item;
  final VoidCallback onEdit;
  final VoidCallback onDelete;
  final ValueChanged<String> onStatusChanged;
  final ValueChanged<String> onPaymentChanged;

  const _MiniCalendarCard({
    super.key,
    required this.item,
    required this.onEdit,
    required this.onDelete,
    required this.onStatusChanged,
    required this.onPaymentChanged,
  });

  @override
  State<_MiniCalendarCard> createState() => _MiniCalendarCardState();
}

class _MiniCalendarCardState extends State<_MiniCalendarCard> {
  bool _showDetails = false;

  @override
  Widget build(BuildContext context) {
    final item = widget.item;
    final typeLabel = _appointmentTypeLabels[item.appointmentType] ?? item.appointmentType;
    final paymentLabel = _paymentStatusLabels[item.paymentStatus] ?? item.paymentStatus;
    final agencyLabel = _optionalValue(item.agency);
    final advisorLabel = _optionalValue(item.patientAdvisor);
    final hospitalLabel = _optionalValue(item.hospital);
    final summaryAgencyLabel = agencyLabel == null
        ? null
        : _shortAgencyName(agencyLabel);
    final summaryAdvisorLabel = advisorLabel == null
        ? null
        : _shortAdvisorName(advisorLabel);
    final isPublicNote =
        item.appointmentType == 'note' && item.noteVisibility == 'public';
    final createdByLabel = item.createdByName.trim();
    final summaryParts = item.appointmentType == 'note'
        ? <String>[
            item.patientName,
            if (isPublicNote && createdByLabel.isNotEmpty) createdByLabel,
          ]
        : <String>[
            item.patientName,
            if (summaryAgencyLabel != null) summaryAgencyLabel,
            if (summaryAdvisorLabel != null) summaryAdvisorLabel,
          ];
    final advisorAgencyDetailParts = <String>[
      if (agencyLabel != null) agencyLabel,
      if (advisorLabel != null) advisorLabel,
    ];
    final hour = item.scheduledAt.hour.toString().padLeft(2, '0');
    final minute = item.scheduledAt.minute.toString().padLeft(2, '0');
    final timeLabel = (item.appointmentType == 'operation' && item.timeUnknown)
        ? 'Belli değil'
        : '$hour:$minute';
    final surgeryDateLabel = (item.appointmentType == 'operation' && item.timeUnknown)
        ? '${_formatDate(item.scheduledAt)} · Ameliyat saati belli değil'
        : _formatDateTime(item.scheduledAt);

    return Container(
      width: double.infinity,
      decoration: BoxDecoration(
        border: Border.all(color: Colors.grey.shade300),
        borderRadius: BorderRadius.circular(10),
      ),
      padding: const EdgeInsets.all(10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Text(
                timeLabel,
                style: const TextStyle(fontWeight: FontWeight.w700),
              ),
              const SizedBox(width: 8),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                decoration: BoxDecoration(
                  color: Colors.grey.shade200,
                  borderRadius: BorderRadius.circular(999),
                ),
                child: Text(typeLabel),
              ),
              const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          summaryParts.join(' · '),
                          overflow: TextOverflow.ellipsis,
                          style: _cancelledAppointmentTextStyle(
                            item,
                            base: const TextStyle(fontWeight: FontWeight.w600),
                          ),
                        ),
                      ),
            ],
          ),
                  if (hospitalLabel != null) ...[
                    const SizedBox(height: 4),
                    Text(
                      hospitalLabel,
                      style: _cancelledAppointmentTextStyle(item),
                    ),
                  ],
                  Text(
                    item.procedure,
                    style: _cancelledAppointmentTextStyle(item),
                  ),
          Text('Kayıt tarihi: ${_formatDateTime(item.createdAt)}'),
          const SizedBox(height: 4),
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              onPressed: () {
                setState(() {
                  _showDetails = !_showDetails;
                });
              },
              icon: Icon(_showDetails ? Icons.expand_less : Icons.expand_more),
              label: Text(_showDetails ? 'Detayı Gizle' : 'Detay'),
            ),
          ),
          AnimatedCrossFade(
            firstChild: const SizedBox.shrink(),
            secondChild: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Divider(height: 12),
                Text('Telefon: ${item.phone}'),
                Text('Doktor: ${item.doctor}'),
                if (hospitalLabel != null) Text(hospitalLabel),
                if (advisorAgencyDetailParts.isNotEmpty) Text(advisorAgencyDetailParts.join(' · ')),
                Text(
                  'Tercüman: ${item.interpreter.isEmpty ? 'Yok' : item.interpreter} · Otel: ${item.hotel.isEmpty ? 'Yok' : item.hotel} · Transfer: ${item.transfer.isEmpty ? 'Yok' : item.transfer}',
                ),
                Text('Ameliyat tarihi: $surgeryDateLabel'),
                if (item.appointmentType == 'operation') ...[
                  Text('Kapora: ${_formatCurrencyValue(item.deposit, currency: item.currency)}'),
                  Text('Gelir: ${_formatCurrencyValue(item.revenue, currency: item.currency)}'),
                  Text('Maliyet: ${_formatCurrencyValue(item.cost, currency: item.currency)}'),
                  Text('Net: ${_formatCurrencyValue(item.net, currency: item.currency)}'),
                  Text('Ödeme: $paymentLabel'),
                ],
                if (item.note.isNotEmpty) ...[
                  const SizedBox(height: 4),
                  Text('Not: ${item.note}'),
                ],
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: item.status,
                  decoration: const InputDecoration(
                    labelText: 'Durum',
                    border: OutlineInputBorder(),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'planned', child: Text('Planlandı')),
                    DropdownMenuItem(value: 'completed', child: Text('Tamamlandı')),
                    DropdownMenuItem(value: 'cancelled', child: Text('İptal')),
                  ],
                  onChanged: (value) {
                    if (value == null || value == item.status) {
                      return;
                    }
                    widget.onStatusChanged(value);
                  },
                ),
                if (item.appointmentType == 'operation') ...[
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    value: item.paymentStatus,
                    decoration: const InputDecoration(
                      labelText: 'Ödeme durumu',
                      border: OutlineInputBorder(),
                    ),
                    items: const [
                      DropdownMenuItem(value: 'paid', child: Text('Ödendi')),
                      DropdownMenuItem(value: 'pending', child: Text('Bekliyor')),
                    ],
                    onChanged: (value) {
                      if (value == null || value == item.paymentStatus) {
                        return;
                      }
                      widget.onPaymentChanged(value);
                    },
                  ),
                ],
                const SizedBox(height: 8),
                Row(
                  children: [
                    OutlinedButton.icon(
                      onPressed: widget.onEdit,
                      icon: const Icon(Icons.edit_outlined),
                      label: const Text('Düzenle'),
                    ),
                    const SizedBox(width: 8),
                    TextButton.icon(
                      onPressed: widget.onDelete,
                      icon: const Icon(Icons.delete_outline),
                      label: const Text('Sil'),
                    ),
                  ],
                ),
              ],
            ),
            crossFadeState: _showDetails ? CrossFadeState.showSecond : CrossFadeState.showFirst,
            duration: const Duration(milliseconds: 180),
          ),
        ],
      ),
    );
  }

  String _formatDate(DateTime date) {
    final day = date.day.toString().padLeft(2, '0');
    final month = date.month.toString().padLeft(2, '0');
    return '$day.$month.${date.year}';
  }

  String _formatDateTime(DateTime date) {
    final hour = date.hour.toString().padLeft(2, '0');
    final minute = date.minute.toString().padLeft(2, '0');
    return '${_formatDate(date)} $hour:$minute';
  }

  String? _optionalValue(String value) {
    final trimmed = value.trim();
    if (trimmed.isEmpty) {
      return null;
    }
    final normalized = trimmed.toLowerCase();
    if (normalized == 'yok' || normalized == 'belirtilmedi') {
      return null;
    }
    return trimmed;
  }
}

class _AppointmentImagesSheet extends StatefulWidget {
  final String patientName;
  final List<String> initialImages;
  final bool canEdit;

  const _AppointmentImagesSheet({
    required this.patientName,
    required this.initialImages,
    required this.canEdit,
  });

  @override
  State<_AppointmentImagesSheet> createState() => _AppointmentImagesSheetState();
}

class _AppointmentImagesSheetState extends State<_AppointmentImagesSheet> {
  final TextEditingController _urlController = TextEditingController();
  late List<String> _images;

  @override
  void initState() {
    super.initState();
    _images = _normalizeImages(widget.initialImages);
  }

  @override
  void dispose() {
    _urlController.dispose();
    super.dispose();
  }

  List<String> _normalizeImages(List<String> values) {
    final unique = <String>{};
    final normalized = <String>[];
    for (final value in values) {
      final text = value.trim();
      if (text.isEmpty || unique.contains(text)) {
        continue;
      }
      unique.add(text);
      normalized.add(text);
    }
    return normalized;
  }

  bool _isValidImageUrl(String value) {
    return value.startsWith('http://') ||
        value.startsWith('https://') ||
        value.startsWith('data:image/');
  }

  bool _isNetworkImage(String value) {
    return value.startsWith('http://') || value.startsWith('https://');
  }

  String _shortUrl(String value) {
    const maxLength = 70;
    if (value.length <= maxLength) {
      return value;
    }
    return '${value.substring(0, maxLength - 3)}...';
  }

  void _addImage() {
    final value = _urlController.text.trim();
    if (value.isEmpty) {
      return;
    }
    if (!_isValidImageUrl(value)) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Görsel URL http://, https:// veya data:image/ ile başlamalı',
          ),
        ),
      );
      return;
    }
    if (_images.contains(value)) {
      _urlController.clear();
      return;
    }
    if (_images.length >= 12) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('En fazla 12 görsel ekleyebilirsiniz')));
      return;
    }
    setState(() {
      _images = <String>[..._images, value];
      _urlController.clear();
    });
  }

  void _removeImage(String image) {
    setState(() {
      _images = _images.where((item) => item != image).toList(growable: false);
    });
  }

  @override
  Widget build(BuildContext context) {
    final insets = MediaQuery.of(context).viewInsets.bottom;
    final maxListHeight = MediaQuery.of(context).size.height * 0.45;
    final title = _images.isEmpty ? 'Görsel ekle' : 'Görseller';

    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + insets),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '${widget.patientName} · $title',
              style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
            ),
            if (widget.canEdit) ...[
              const SizedBox(height: 4),
              Text(
                'Kaydetmeden çıkarsanız görsel eklenmez',
                style: TextStyle(color: Colors.grey.shade700, fontSize: 12),
              ),
            ],
            const SizedBox(height: 10),
            if (_images.isEmpty)
              Text(
                'Henüz görsel yok',
                style: TextStyle(color: Colors.grey.shade700),
              )
            else
              ConstrainedBox(
                constraints: BoxConstraints(maxHeight: maxListHeight),
                child: ListView.separated(
                  shrinkWrap: true,
                  itemCount: _images.length,
                  separatorBuilder: (_, _) => const SizedBox(height: 8),
                  itemBuilder: (context, index) {
                    final image = _images[index];
                    return Container(
                      decoration: BoxDecoration(
                        border: Border.all(color: Colors.grey.shade300),
                        borderRadius: BorderRadius.circular(10),
                      ),
                      padding: const EdgeInsets.all(8),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          if (_isNetworkImage(image))
                            ClipRRect(
                              borderRadius: BorderRadius.circular(8),
                              child: Image.network(
                                image,
                                height: 120,
                                width: double.infinity,
                                fit: BoxFit.cover,
                                errorBuilder: (_, _, _) => Container(
                                  height: 120,
                                  width: double.infinity,
                                  alignment: Alignment.center,
                                  color: Colors.grey.shade100,
                                  child: const Text('Görsel önizlemesi yok'),
                                ),
                              ),
                            ),
                          if (_isNetworkImage(image)) const SizedBox(height: 8),
                          Row(
                            children: [
                              Expanded(
                                child: Text(
                                  _shortUrl(image),
                                  maxLines: 2,
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              if (widget.canEdit)
                                IconButton(
                                  onPressed: () => _removeImage(image),
                                  icon: const Icon(Icons.delete_outline),
                                  tooltip: 'Kaldır',
                                ),
                            ],
                          ),
                        ],
                      ),
                    );
                  },
                ),
              ),
            if (widget.canEdit) ...[
              const SizedBox(height: 12),
              TextField(
                controller: _urlController,
                decoration: const InputDecoration(
                  labelText: 'Görsel URL',
                  hintText: 'https://...',
                  border: OutlineInputBorder(),
                ),
                onSubmitted: (_) => _addImage(),
              ),
              const SizedBox(height: 8),
              Align(
                alignment: Alignment.centerRight,
                child: FilledButton.tonalIcon(
                  onPressed: _images.length >= 12 ? null : _addImage,
                  icon: const Icon(Icons.add_photo_alternate_outlined),
                  label: const Text('Görsel ekle'),
                ),
              ),
            ],
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton(
                    onPressed: () => Navigator.of(context).pop(),
                    child: Text(widget.canEdit ? 'Vazgeç' : 'Kapat'),
                  ),
                ),
                if (widget.canEdit) ...[
                  const SizedBox(width: 10),
                  Expanded(
                    child: FilledButton(
                      onPressed: () =>
                          Navigator.of(context).pop(_normalizeImages(_images)),
                      child: const Text('Kaydet'),
                    ),
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class _AppointmentNotesSheet extends StatefulWidget {
  final String patientName;
  final String initialNote;
  final bool canEdit;

  const _AppointmentNotesSheet({
    required this.patientName,
    required this.initialNote,
    required this.canEdit,
  });

  @override
  State<_AppointmentNotesSheet> createState() => _AppointmentNotesSheetState();
}

class _AppointmentNotesSheetState extends State<_AppointmentNotesSheet> {
  late final TextEditingController _controller;

  @override
  void initState() {
    super.initState();
    _controller = TextEditingController(text: widget.initialNote);
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final insets = MediaQuery.of(context).viewInsets.bottom;
    final noteText = _controller.text.trim();
    final actionLabel = widget.initialNote.trim().isEmpty
        ? 'Not ekle'
        : 'Notu güncelle';

    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + insets),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '${widget.patientName} · Notlar',
              style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 10),
            Text(
              noteText.isEmpty ? 'Henüz not yok' : noteText,
              style: TextStyle(
                color: noteText.isEmpty
                    ? Colors.grey.shade700
                    : Theme.of(context).textTheme.bodyMedium?.color,
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _controller,
              readOnly: !widget.canEdit,
              minLines: 3,
              maxLines: 5,
              decoration: InputDecoration(
                labelText: widget.canEdit ? 'Not metni' : 'Not (salt okunur)',
                border: const OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 12),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton(
                    onPressed: () => Navigator.of(context).pop(),
                    child: Text(widget.canEdit ? 'Vazgeç' : 'Kapat'),
                  ),
                ),
                if (widget.canEdit) ...[
                  const SizedBox(width: 10),
                  Expanded(
                    child: FilledButton(
                      onPressed: () =>
                          Navigator.of(context).pop(_controller.text.trim()),
                      child: Text(actionLabel),
                    ),
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class _UserCreateSheet extends StatefulWidget {
  const _UserCreateSheet();

  @override
  State<_UserCreateSheet> createState() => _UserCreateSheetState();
}

class _UserCreateSheetState extends State<_UserCreateSheet> {
  final _formKey = GlobalKey<FormState>();
  final _email = TextEditingController();
  final _password = TextEditingController();
  final _advisorName = TextEditingController();
  final _doctorName = TextEditingController();
  final _patientName = TextEditingController();
  String _role = 'ADVISOR';

  bool get _showAdvisorName => _role == 'ADVISOR' || _role == 'ADMIN';
  bool get _showDoctorName => _role == 'DOCTOR';
  bool get _showPatientName => _role == 'PATIENT';

  @override
  void dispose() {
    _email.dispose();
    _password.dispose();
    _advisorName.dispose();
    _doctorName.dispose();
    _patientName.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + bottomInset),
        child: SingleChildScrollView(
          child: Form(
            key: _formKey,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Yeni kullanıcı oluştur',
                  style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 12),
                TextFormField(
                  controller: _email,
                  decoration: const InputDecoration(
                    labelText: 'E-posta',
                    border: OutlineInputBorder(),
                  ),
                  keyboardType: TextInputType.emailAddress,
                  validator: (value) {
                    final trimmed = (value ?? '').trim();
                    if (trimmed.isEmpty) {
                      return 'E-posta zorunlu';
                    }
                    if (!trimmed.contains('@')) {
                      return 'Geçerli bir e-posta girin';
                    }
                    return null;
                  },
                ),
                const SizedBox(height: 10),
                TextFormField(
                  controller: _password,
                  decoration: const InputDecoration(
                    labelText: 'Şifre',
                    border: OutlineInputBorder(),
                  ),
                  obscureText: true,
                  validator: (value) {
                    final trimmed = (value ?? '').trim();
                    if (trimmed.isEmpty) {
                      return 'Şifre zorunlu';
                    }
                    if (trimmed.length < 6) {
                      return 'En az 6 karakter olmalı';
                    }
                    return null;
                  },
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: _role,
                  decoration: const InputDecoration(
                    labelText: 'Rol',
                    border: OutlineInputBorder(),
                  ),
                  items: _userRoleOptions
                      .map(
                        (item) => DropdownMenuItem(
                          value: item,
                          child: Text(_userRoleLabels[item] ?? item),
                        ),
                      )
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _role = value;
                    });
                  },
                ),
                if (_showAdvisorName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _advisorName,
                    decoration: const InputDecoration(
                      labelText: 'Danışman adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                if (_showDoctorName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _doctorName,
                    decoration: const InputDecoration(
                      labelText: 'Doktor adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                if (_showPatientName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _patientName,
                    decoration: const InputDecoration(
                      labelText: 'Hasta adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                const SizedBox(height: 14),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.of(context).pop(),
                        child: const Text('İptal'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: FilledButton(
                        onPressed: () {
                          if (!_formKey.currentState!.validate()) {
                            return;
                          }
                          Navigator.of(context).pop(
                            ClinicUserCreateInput(
                              email: _email.text.trim(),
                              password: _password.text.trim(),
                              role: _role,
                              advisorName: _advisorName.text.trim(),
                              doctorName: _doctorName.text.trim(),
                              patientName: _patientName.text.trim(),
                            ),
                          );
                        },
                        child: const Text('Oluştur'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _UserEditSheet extends StatefulWidget {
  final ClinicUserAccount userItem;

  const _UserEditSheet({required this.userItem});

  @override
  State<_UserEditSheet> createState() => _UserEditSheetState();
}

class _UserEditSheetState extends State<_UserEditSheet> {
  final _formKey = GlobalKey<FormState>();
  final _password = TextEditingController();
  late final TextEditingController _advisorName;
  late final TextEditingController _doctorName;
  late final TextEditingController _patientName;
  late String _role;

  bool get _showAdvisorName => _role == 'ADVISOR' || _role == 'ADMIN';
  bool get _showDoctorName => _role == 'DOCTOR';
  bool get _showPatientName => _role == 'PATIENT';

  @override
  void initState() {
    super.initState();
    _role = widget.userItem.role.trim().isEmpty ? 'ADVISOR' : widget.userItem.role;
    _advisorName = TextEditingController(text: widget.userItem.advisorName);
    _doctorName = TextEditingController(text: widget.userItem.doctorName);
    _patientName = TextEditingController(text: widget.userItem.patientName);
  }

  @override
  void dispose() {
    _password.dispose();
    _advisorName.dispose();
    _doctorName.dispose();
    _patientName.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + bottomInset),
        child: SingleChildScrollView(
          child: Form(
            key: _formKey,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Kullanıcı yetkisini düzenle',
                  style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 12),
                TextFormField(
                  initialValue: widget.userItem.email,
                  readOnly: true,
                  enabled: false,
                  decoration: const InputDecoration(
                    labelText: 'E-posta',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: _role,
                  decoration: const InputDecoration(
                    labelText: 'Rol',
                    border: OutlineInputBorder(),
                  ),
                  items: _userRoleOptions
                      .map(
                        (item) => DropdownMenuItem(
                          value: item,
                          child: Text(_userRoleLabels[item] ?? item),
                        ),
                      )
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _role = value;
                    });
                  },
                ),
                const SizedBox(height: 10),
                TextFormField(
                  controller: _password,
                  decoration: const InputDecoration(
                    labelText: 'Yeni şifre (opsiyonel)',
                    border: OutlineInputBorder(),
                  ),
                  obscureText: true,
                  validator: (value) {
                    final trimmed = (value ?? '').trim();
                    if (trimmed.isNotEmpty && trimmed.length < 6) {
                      return 'En az 6 karakter olmalı';
                    }
                    return null;
                  },
                ),
                if (_showAdvisorName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _advisorName,
                    decoration: const InputDecoration(
                      labelText: 'Danışman adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                if (_showDoctorName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _doctorName,
                    decoration: const InputDecoration(
                      labelText: 'Doktor adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                if (_showPatientName) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _patientName,
                    decoration: const InputDecoration(
                      labelText: 'Hasta adı',
                      border: OutlineInputBorder(),
                    ),
                  ),
                ],
                const SizedBox(height: 14),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.of(context).pop(),
                        child: const Text('Vazgeç'),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: FilledButton(
                        onPressed: () {
                          if (!_formKey.currentState!.validate()) {
                            return;
                          }
                          Navigator.of(context).pop(
                            ClinicUserUpdateInput(
                              role: _role,
                              password: _password.text.trim(),
                              advisorName: _advisorName.text.trim(),
                              doctorName: _doctorName.text.trim(),
                              patientName: _patientName.text.trim(),
                            ),
                          );
                        },
                        child: const Text('Kaydet'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _MainTabItem {
  final String label;
  final IconData icon;
  final Widget view;

  const _MainTabItem({
    required this.label,
    required this.icon,
    required this.view,
  });
}

class _KpiCard extends StatelessWidget {
  final String label;
  final String value;

  const _KpiCard({required this.label, required this.value});

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: 160,
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(label, style: const TextStyle(fontSize: 12)),
              const SizedBox(height: 4),
              Text(
                value,
                style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _EmptyState extends StatelessWidget {
  final String message;

  const _EmptyState({required this.message});

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Row(
          children: [
            const Icon(Icons.info_outline),
            const SizedBox(width: 8),
            Expanded(child: Text(message)),
          ],
        ),
      ),
    );
  }
}

class _AppointmentFormSheet extends StatefulWidget {
  final List<Appointment> existingAppointments;
  final Appointment? initialAppointment;
  final String? forcedPatientAdvisor;

  const _AppointmentFormSheet({
    required this.existingAppointments,
    this.initialAppointment,
    this.forcedPatientAdvisor,
  });

  @override
  State<_AppointmentFormSheet> createState() => _AppointmentFormSheetState();
}

class _AppointmentFormSheetState extends State<_AppointmentFormSheet> {
  final _formKey = GlobalKey<FormState>();
  final _patientNameFocus = FocusNode();
  final _patientName = TextEditingController();
  final _phone = TextEditingController();
  final _procedure = TextEditingController();
  final _deposit = TextEditingController();
  final _revenue = TextEditingController();
  final _cost = TextEditingController();
  final _note = TextEditingController();
  final _imageUrl = TextEditingController();
  final Set<String> _selectedNonSurgicalProcedures = <String>{};

  DateTime _scheduledAt = DateUtils.dateOnly(DateTime.now());
  final Set<String> _selectedOperations = <String>{};
  final Set<String> _selectedLiposuctionRegions = <String>{};
  List<String> _images = const [];
  String _doctor = _doctorOptions.first;
  String _hospital = 'Yok';
  String _agency = 'Yok';
  String _patientAdvisor = 'Yok';
  String _interpreter = 'Yok';
  String _hotel = 'Yok';
  String _transfer = 'Yok';
  String _appointmentType = 'consultation';
  String _status = 'planned';
  String _paymentStatus = 'paid';
  String _currency = 'TRY';
  String _noteVisibility = 'public';
  bool _timeUnknown = false;

  @override
  void initState() {
    super.initState();
    _hydrateFromInitialAppointment();
  }

  void _hydrateFromInitialAppointment() {
    final item = widget.initialAppointment;
    if (item == null) {
      return;
    }
    _patientName.text = item.patientName;
    _phone.text = item.phone;
    _procedure.text = item.procedure;
    _deposit.text = _formatNumberInput(item.deposit);
    _revenue.text = _formatNumberInput(item.revenue);
    _cost.text = _formatNumberInput(item.cost);
    _note.text = item.note;
    _images = _normalizeImageList(item.images);

    _scheduledAt = item.scheduledAt;
    _doctor = _doctorOptions.contains(item.doctor) ? item.doctor : _doctorOptions.first;
    _hospital = _hospitalOptions.contains(item.hospital)
        ? item.hospital
        : (_hospitalOptions.contains('Yok') ? 'Yok' : _hospitalOptions.first);
    _appointmentType = item.appointmentType;
    _agency = _agencyOptions.contains(item.agency)
        ? item.agency
        : (_agencyOptions.contains('Yok') ? 'Yok' : _agencyOptions.first);
    _patientAdvisor = _patientAdvisorOptions.contains(item.patientAdvisor)
        ? item.patientAdvisor
        : (_patientAdvisorOptions.contains('Yok')
              ? 'Yok'
              : _patientAdvisorOptions.first);
    _interpreter = _interpreterOptions.contains(item.interpreter)
        ? item.interpreter
        : (_interpreterOptions.contains('Yok') ? 'Yok' : _interpreterOptions.first);
    _hotel = _hotelOptions.contains(item.hotel)
        ? item.hotel
        : (_hotelOptions.contains('Yok') ? 'Yok' : _hotelOptions.first);
    _transfer = _transferOptions.contains(item.transfer)
        ? item.transfer
        : (_transferOptions.contains('Yok') ? 'Yok' : _transferOptions.first);
    _status = item.status;
    _paymentStatus = item.paymentStatus;
    _currency = _currencyOptions.contains(item.currency) ? item.currency : 'TRY';
    _noteVisibility = item.noteVisibility.trim().isEmpty ? 'public' : item.noteVisibility;
    _timeUnknown = item.timeUnknown;

    if (_appointmentType == 'operation') {
      _hydrateOperationSelection(item.procedure);
    } else if (_appointmentType == 'filler_botox') {
      _hydrateNonSurgicalProcedureSelection(item.procedure);
    }
  }

  void _hydrateOperationSelection(String value) {
    final procedure = value.trim();
    if (procedure.isEmpty) {
      return;
    }

    _selectedOperations.clear();
    _selectedLiposuctionRegions.clear();

    for (final option in _operationOptions) {
      if (option == 'Liposuction') {
        continue;
      }
      final matcher = RegExp('(^|, )${RegExp.escape(option)}(, |\$)');
      if (matcher.hasMatch(procedure)) {
        _selectedOperations.add(option);
      }
    }

    final liposuctionWithRegions = RegExp(r'Liposuction \(([^)]*)\)').firstMatch(procedure);
    if (liposuctionWithRegions != null) {
      _selectedOperations.add('Liposuction');
      final rawRegions = liposuctionWithRegions.group(1) ?? '';
      for (final region in _liposuctionRegionOptions) {
        if (rawRegions.contains(region)) {
          _selectedLiposuctionRegions.add(region);
        }
      }
    } else {
      final liposuctionOnly = RegExp(r'(^|, )Liposuction(, |$)');
      if (liposuctionOnly.hasMatch(procedure)) {
        _selectedOperations.add('Liposuction');
      }
    }
  }

  void _hydrateNonSurgicalProcedureSelection(String value) {
    final procedure = value.trim();
    _selectedNonSurgicalProcedures.clear();
    if (procedure.isEmpty) {
      return;
    }
    for (final option in _allNonSurgicalProcedureOptions) {
      final matcher = RegExp(
        '(^|, )${RegExp.escape(option)}(, |' + r'$' + ')',
        caseSensitive: false,
      );
      if (matcher.hasMatch(procedure)) {
        _selectedNonSurgicalProcedures.add(option);
      }
    }
  }

  String _formatNumberInput(double value) {
    final normalized = value.roundToDouble();
    if ((value - normalized).abs() < 0.0000001) {
      return normalized.toStringAsFixed(0);
    }
    return value.toStringAsFixed(2);
  }

  bool get _isEditing => widget.initialAppointment != null;
  bool get _isControl => _appointmentType == 'control';
  bool get _isNote => _appointmentType == 'note';
  String get noteVisibilityValue => _noteVisibility;

  String get timeButtonLabel {
    final day = _scheduledAt.day.toString().padLeft(2, '0');
    final month = _scheduledAt.month.toString().padLeft(2, '0');
    final year = _scheduledAt.year.toString().padLeft(4, '0');
    final hour = _scheduledAt.hour.toString().padLeft(2, '0');
    final minute = _scheduledAt.minute.toString().padLeft(2, '0');
    if (_timeUnknown) {
      return 'Tarih: $day.$month.$year · Saat: belirsiz';
    }
    return 'Tarih: $day.$month.$year · Saat: $hour:$minute';
  }

  List<String> get _allNonSurgicalProcedureOptions {
    final seen = <String>{};
    final ordered = <String>[];
    for (final item in [..._nonSurgicalBotoxOptions, ..._nonSurgicalFillerOptions]) {
      final key = _sortKey(item);
      if (key.isEmpty || seen.contains(key)) {
        continue;
      }
      seen.add(key);
      ordered.add(item);
    }
    return ordered;
  }

  List<String> _normalizeImageList(List<String> values) {
    final unique = <String>{};
    final normalized = <String>[];
    for (final value in values) {
      final text = value.trim();
      if (text.isEmpty || unique.contains(text)) {
        continue;
      }
      unique.add(text);
      normalized.add(text);
    }
    return normalized;
  }

  bool _isValidImageInput(String value) {
    return value.startsWith('http://') ||
        value.startsWith('https://') ||
        value.startsWith('data:image/');
  }

  String _shortImageUrl(String value) {
    const maxLength = 46;
    if (value.length <= maxLength) {
      return value;
    }
    return '${value.substring(0, maxLength - 3)}...';
  }

  void _addImageFromInput() {
    final value = _imageUrl.text.trim();
    if (value.isEmpty) {
      return;
    }
    if (!_isValidImageInput(value)) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Görsel URL http://, https:// veya data:image/ ile başlamalı',
          ),
        ),
      );
      return;
    }
    if (_images.contains(value)) {
      _imageUrl.clear();
      return;
    }
    if (_images.length >= 12) {
      ScaffoldMessenger.of(
        context,
      ).showSnackBar(const SnackBar(content: Text('En fazla 12 görsel eklenebilir')));
      return;
    }
    setState(() {
      _images = [..._images, value];
      _imageUrl.clear();
    });
  }

  void _removeImage(String image) {
    setState(() {
      _images = _images.where((item) => item != image).toList(growable: false);
    });
  }

  String _composeStoredPhone() {
    return _phone.text.trim();
  }

  @override
  void dispose() {
    _patientNameFocus.dispose();
    _patientName.dispose();
    _phone.dispose();
    _procedure.dispose();
    _deposit.dispose();
    _revenue.dispose();
    _cost.dispose();
    _note.dispose();
    _imageUrl.dispose();
    super.dispose();
  }

  bool get _isOperation => _appointmentType == 'operation';
  bool get _isConsultation => _appointmentType == 'consultation';
  bool get _hasLiposuction => _selectedOperations.contains('Liposuction');

  Appointment? _findRecentOperationForControl() {
    if (!_isControl) {
      return null;
    }
    final patientKey = _patientName.text.trim().toLowerCase();
    if (patientKey.isEmpty) {
      return null;
    }

    final candidates = widget.existingAppointments
        .where(
          (item) =>
              item.appointmentType == 'operation' &&
              item.patientName.trim().toLowerCase() == patientKey &&
              !item.scheduledAt.isAfter(_scheduledAt),
        )
        .toList(growable: false)
      ..sort((a, b) => b.scheduledAt.compareTo(a.scheduledAt));

    if (candidates.isEmpty) {
      return null;
    }

    final latestOperation = candidates.first;
    final difference = _scheduledAt.difference(latestOperation.scheduledAt);
    if (difference <= const Duration(days: 10)) {
      return latestOperation;
    }
    return null;
  }

  Future<void> _pickDateTime() async {
    final date = await showDatePicker(
      context: context,
      initialDate: _scheduledAt,
      firstDate: DateTime.now().subtract(const Duration(days: 365)),
      lastDate: DateTime.now().add(const Duration(days: 365 * 5)),
    );
    if (date == null || !mounted) {
      return;
    }
    if (_isOperation && _timeUnknown) {
      setState(() {
        _scheduledAt = DateTime(date.year, date.month, date.day);
      });
      return;
    }
    final time = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(_scheduledAt),
      helpText: _isOperation ? 'Ameliyat saati' : 'Saat seç',
      cancelText: 'İptal',
      confirmText: 'Tamam',
    );
    if (time == null || !mounted) {
      return;
    }
    setState(() {
      _scheduledAt = DateTime(date.year, date.month, date.day, time.hour, time.minute);
    });
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    final agencyValue = _agencyOptions.contains(_agency)
        ? _agency
        : (_agencyOptions.contains('Yok') ? 'Yok' : _agencyOptions.first);
    final patientAdvisorValue = _patientAdvisorOptions.contains(_patientAdvisor)
        ? _patientAdvisor
        : (_patientAdvisorOptions.contains('Yok')
              ? 'Yok'
              : _patientAdvisorOptions.first);
    final doctorValue = _doctorOptions.contains(_doctor) ? _doctor : _doctorOptions.first;
    final hospitalValue = _hospitalOptions.contains(_hospital)
        ? _hospital
        : (_hospitalOptions.contains('Yok') ? 'Yok' : _hospitalOptions.first);
    final interpreterValue = _interpreterOptions.contains(_interpreter)
        ? _interpreter
        : (_interpreterOptions.contains('Yok') ? 'Yok' : _interpreterOptions.first);
    final recentControlOperation = _findRecentOperationForControl();
    final controlHotel = (recentControlOperation == null || recentControlOperation.hotel.isEmpty)
        ? 'Yok'
        : recentControlOperation.hotel;
    final hotelValue = _hotelOptions.contains(_hotel)
        ? _hotel
        : (_hotelOptions.contains('Yok') ? 'Yok' : _hotelOptions.first);
    final transferValue = _transferOptions.contains(_transfer)
        ? _transfer
        : (_transferOptions.contains('Yok') ? 'Yok' : _transferOptions.first);
    final currencyValue = _currencyOptions.contains(_currency) ? _currency : _currencyOptions.first;
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + bottomInset),
        child: SingleChildScrollView(
          child: Form(
            key: _formKey,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  _isEditing ? 'Randevuyu Düzenle' : 'Takvime Yeni Randevu',
                  style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700),
                ),
                const SizedBox(height: 12),
                TextFormField(
                  controller: _patientName,
                  decoration: const InputDecoration(
                    labelText: 'Hasta adı',
                    border: OutlineInputBorder(),
                  ),
                  onChanged: (_) {
                    if (_appointmentType == 'control') {
                      setState(() {});
                    }
                  },
                  validator: (value) =>
                      (value == null || value.trim().isEmpty) ? 'Bu alan zorunlu' : null,
                ),
                const SizedBox(height: 10),
                TextFormField(
                  controller: _phone,
                  decoration: const InputDecoration(
                    labelText: 'Telefon',
                    border: OutlineInputBorder(),
                  ),
                  keyboardType: TextInputType.phone,
                  validator: (value) =>
                      (value == null || value.trim().isEmpty) ? 'Bu alan zorunlu' : null,
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: doctorValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Doktor',
                    border: OutlineInputBorder(),
                  ),
                  items: _doctorOptions
                      .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _doctor = value;
                    });
                  },
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: hospitalValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Hastane',
                    border: OutlineInputBorder(),
                  ),
                  items: _hospitalOptions
                      .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _hospital = value;
                    });
                  },
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: _appointmentType,
                  decoration: const InputDecoration(
                    labelText: 'Randevu türü',
                    border: OutlineInputBorder(),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'operation', child: Text('Ameliyat')),
                    DropdownMenuItem(value: 'consultation', child: Text('Muayene')),
                    DropdownMenuItem(value: 'control', child: Text('Kontrol')),
                  ],
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _appointmentType = value;
                      if (_appointmentType == 'consultation') {
                        _hotel = 'Yok';
                        _transfer = 'Yok';
                        _currency = 'TRY';
                        _timeUnknown = false;
                      }
                      if (_appointmentType == 'control' &&
                          _findRecentOperationForControl() == null) {
                        _hotel = 'Yok';
                        _transfer = 'Yok';
                        _currency = 'TRY';
                        _timeUnknown = false;
                      }
                    });
                  },
                ),
                const SizedBox(height: 10),
                if (_isOperation)
                  InputDecorator(
                    decoration: const InputDecoration(
                      labelText: 'Ameliyat seçimi (çoklu)',
                      helperText: 'Birden fazla ameliyat seçebilirsiniz',
                      border: OutlineInputBorder(),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Wrap(
                          spacing: 8,
                          runSpacing: 8,
                          children: _operationOptions
                              .map(
                                (item) => FilterChip(
                                  label: Text(item),
                                  selected: _selectedOperations.contains(item),
                                  onSelected: (selected) {
                                    setState(() {
                                      if (selected) {
                                        _selectedOperations.add(item);
                                      } else {
                                        _selectedOperations.remove(item);
                                        if (item == 'Liposuction') {
                                          _selectedLiposuctionRegions.clear();
                                        }
                                      }
                                    });
                                  },
                                ),
                              )
                              .toList(growable: false),
                        ),
                        const SizedBox(height: 8),
                        Text(
                          _selectedOperations.isEmpty
                              ? 'Seçilen ameliyat yok'
                              : 'Seçilen: ${_operationOptions.where(_selectedOperations.contains).join(', ')}',
                        ),
                        if (_hasLiposuction) ...[
                          const SizedBox(height: 10),
                          const Text(
                            'Liposuction bölgeleri',
                            style: TextStyle(fontWeight: FontWeight.w600),
                          ),
                          const SizedBox(height: 6),
                          Wrap(
                            spacing: 8,
                            runSpacing: 8,
                            children: _liposuctionRegionOptions
                                .map(
                                  (region) => FilterChip(
                                    label: Text(region),
                                    selected: _selectedLiposuctionRegions.contains(region),
                                    onSelected: (selected) {
                                      setState(() {
                                        if (selected) {
                                          _selectedLiposuctionRegions.add(region);
                                        } else {
                                          _selectedLiposuctionRegions.remove(region);
                                        }
                                      });
                                    },
                                  ),
                                )
                                .toList(growable: false),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            _selectedLiposuctionRegions.isEmpty
                                ? 'Liposuction için bölge seçilmedi'
                                : 'Bölgeler: ${_liposuctionRegionOptions.where(_selectedLiposuctionRegions.contains).join(', ')}',
                          ),
                        ],
                      ],
                    ),
                  )
                else
                  TextFormField(
                    controller: _procedure,
                    decoration: const InputDecoration(
                      labelText: 'Muayene/Kontrol nedeni',
                      border: OutlineInputBorder(),
                    ),
                    validator: (value) {
                      if (_isOperation) {
                        return null;
                      }
                      return (value == null || value.trim().isEmpty)
                          ? 'Bu alan zorunlu'
                          : null;
                    },
                  ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: agencyValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Acenta',
                    border: OutlineInputBorder(),
                  ),
                  items: _agencyOptions
                      .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _agency = value;
                    });
                  },
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: patientAdvisorValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Hasta danışmanı',
                    border: OutlineInputBorder(),
                  ),
                  items: _patientAdvisorOptions
                      .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _patientAdvisor = value;
                    });
                  },
                ),
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: interpreterValue,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Tercüman',
                    border: OutlineInputBorder(),
                  ),
                  items: _interpreterOptions
                      .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                      .toList(growable: false),
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _interpreter = value;
                    });
                  },
                ),
                if (!_isConsultation) ...[
                  if (_isOperation) ...[
                    const SizedBox(height: 10),
                    DropdownButtonFormField<String>(
                      value: hotelValue,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Otel',
                        border: OutlineInputBorder(),
                      ),
                      items: _hotelOptions
                          .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                          .toList(growable: false),
                      onChanged: (value) {
                        if (value == null) {
                          return;
                        }
                        setState(() {
                          _hotel = value;
                        });
                      },
                    ),
                    const SizedBox(height: 10),
                    DropdownButtonFormField<String>(
                      value: transferValue,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Transfer',
                        border: OutlineInputBorder(),
                      ),
                      items: _transferOptions
                          .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                          .toList(growable: false),
                      onChanged: (value) {
                        if (value == null) {
                          return;
                        }
                        setState(() {
                          _transfer = value;
                        });
                      },
                    ),
                  ],
                  if (_appointmentType == 'control' && recentControlOperation != null) ...[
                    const SizedBox(height: 10),
                    TextFormField(
                      initialValue: controlHotel,
                      readOnly: true,
                      enabled: false,
                      decoration: const InputDecoration(
                        labelText: 'Otel (ameliyat randevusundan otomatik)',
                        border: OutlineInputBorder(),
                      ),
                    ),
                    const SizedBox(height: 10),
                    DropdownButtonFormField<String>(
                      value: transferValue,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Transfer',
                        border: OutlineInputBorder(),
                      ),
                      items: _transferOptions
                          .map((item) => DropdownMenuItem(value: item, child: Text(item)))
                          .toList(growable: false),
                      onChanged: (value) {
                        if (value == null) {
                          return;
                        }
                        setState(() {
                          _transfer = value;
                        });
                      },
                    ),
                  ],
                  if (_appointmentType == 'control' && recentControlOperation == null) ...[
                    const SizedBox(height: 10),
                    const Text(
                      'Bu kontrol ameliyattan 10 gün içinde olmadığı için otel ve transfer gösterilmiyor.',
                    ),
                  ],
                ],
                const SizedBox(height: 10),
                OutlinedButton.icon(
                  onPressed: _pickDateTime,
                  icon: const Icon(Icons.schedule),
                  label: Text(timeButtonLabel),
                ),
                if (_isNote) ...[
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    value: noteVisibilityValue,
                    decoration: const InputDecoration(
                      labelText: 'Not türü',
                      border: OutlineInputBorder(),
                    ),
                    items: const [
                      DropdownMenuItem(value: 'public', child: Text('Genel')),
                      DropdownMenuItem(value: 'private', child: Text('Özel')),
                    ],
                    onChanged: (value) {
                      if (value == null) {
                        return;
                      }
                      setState(() {
                        _noteVisibility = value;
                      });
                    },
                  ),
                ],
                if (_isOperation) ...[
                  const SizedBox(height: 6),
                  CheckboxListTile(
                    contentPadding: EdgeInsets.zero,
                    controlAffinity: ListTileControlAffinity.leading,
                    title: const Text('Ameliyat saati belli değil'),
                    value: _timeUnknown,
                    onChanged: (value) {
                      if (value == null) {
                        return;
                      }
                      setState(() {
                        _timeUnknown = value;
                        if (_timeUnknown) {
                          _scheduledAt = DateTime(
                            _scheduledAt.year,
                            _scheduledAt.month,
                            _scheduledAt.day,
                          );
                        }
                      });
                    },
                  ),
                ],
                if (_isOperation) ...[
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    value: currencyValue,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: 'Para birimi',
                      border: OutlineInputBorder(),
                    ),
                    items: _currencyOptions
                        .map(
                          (item) => DropdownMenuItem(
                            value: item,
                            child: Text(_currencyLabels[item] ?? item),
                          ),
                        )
                        .toList(growable: false),
                    onChanged: (value) {
                      if (value == null) {
                        return;
                      }
                      setState(() {
                        _currency = value;
                      });
                    },
                  ),
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _deposit,
                    decoration: const InputDecoration(
                      labelText: 'Kapora',
                      border: OutlineInputBorder(),
                    ),
                    keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  ),
                ],
                const SizedBox(height: 10),
                DropdownButtonFormField<String>(
                  value: _status,
                  decoration: const InputDecoration(
                    labelText: 'Durum',
                    border: OutlineInputBorder(),
                  ),
                  items: const [
                    DropdownMenuItem(value: 'planned', child: Text('Planlandı')),
                    DropdownMenuItem(value: 'completed', child: Text('Tamamlandı')),
                    DropdownMenuItem(value: 'cancelled', child: Text('İptal')),
                  ],
                  onChanged: (value) {
                    if (value == null) {
                      return;
                    }
                    setState(() {
                      _status = value;
                    });
                  },
                ),
                if (_isOperation) ...[
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _revenue,
                    decoration: const InputDecoration(
                      labelText: 'Gelir',
                      border: OutlineInputBorder(),
                    ),
                    keyboardType: const TextInputType.numberWithOptions(decimal: true),
                    validator: (value) {
                      if (!_isOperation) {
                        return null;
                      }
                      return (value == null || value.trim().isEmpty)
                          ? 'Ameliyat için zorunlu'
                          : null;
                    },
                  ),
                  const SizedBox(height: 10),
                  TextFormField(
                    controller: _cost,
                    decoration: const InputDecoration(
                      labelText: 'Maliyet',
                      border: OutlineInputBorder(),
                    ),
                    keyboardType: const TextInputType.numberWithOptions(decimal: true),
                    validator: (value) {
                      if (!_isOperation) {
                        return null;
                      }
                      return (value == null || value.trim().isEmpty)
                          ? 'Ameliyat için zorunlu'
                          : null;
                    },
                  ),
                  const SizedBox(height: 10),
                  DropdownButtonFormField<String>(
                    value: _paymentStatus,
                    decoration: const InputDecoration(
                      labelText: 'Ödeme durumu',
                      border: OutlineInputBorder(),
                    ),
                    items: const [
                      DropdownMenuItem(value: 'paid', child: Text('Ödendi')),
                      DropdownMenuItem(value: 'pending', child: Text('Bekliyor')),
                    ],
                    onChanged: (value) {
                      if (value == null) {
                        return;
                      }
                      setState(() {
                        _paymentStatus = value;
                      });
                    },
                  ),
                ],
                const SizedBox(height: 10),
                TextFormField(
                  controller: _note,
                  decoration: const InputDecoration(
                    labelText: 'Not',
                    border: OutlineInputBorder(),
                  ),
                  minLines: 2,
                  maxLines: 3,
                ),
                const SizedBox(height: 14),
                SizedBox(
                  width: double.infinity,
                  child: FilledButton(
                    onPressed: () {
                      if (!_formKey.currentState!.validate()) {
                        return;
                      }
                      if (_isOperation &&
                          _selectedOperations.isEmpty &&
                          _procedure.text.trim().isEmpty) {
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(
                            content: Text('Ameliyat randevusu için en az bir ameliyat seçin'),
                          ),
                        );
                        return;
                      }
                      if (_isOperation && _hasLiposuction && _selectedLiposuctionRegions.isEmpty) {
                        ScaffoldMessenger.of(context).showSnackBar(
                          const SnackBar(
                            content: Text('Liposuction için en az bir bölge seçin'),
                          ),
                        );
                        return;
                      }
                      final double deposit = _isOperation
                          ? (double.tryParse(_deposit.text.trim().replaceAll(',', '.')) ?? 0.0)
                          : 0.0;
                      final double revenue = _isOperation
                          ? (double.tryParse(_revenue.text.trim().replaceAll(',', '.')) ?? 0.0)
                          : 0.0;
                      final double cost = _isOperation
                          ? (double.tryParse(_cost.text.trim().replaceAll(',', '.')) ?? 0.0)
                          : 0.0;
                      final liposuctionRegions = _liposuctionRegionOptions
                          .where(_selectedLiposuctionRegions.contains)
                          .toList(growable: false);
                      final procedure = _isOperation
                          ? (_selectedOperations.isEmpty
                                ? _procedure.text.trim()
                                : _operationOptions
                                      .where(_selectedOperations.contains)
                                      .map((operation) {
                                        if (operation == 'Liposuction' && liposuctionRegions.isNotEmpty) {
                                          return 'Liposuction (${liposuctionRegions.join(', ')})';
                                        }
                                        return operation;
                                      })
                                      .join(', '))
                          : _procedure.text.trim();
                      final controlOperation = _findRecentOperationForControl();
                      final hotel = _isOperation
                          ? _hotel
                          : (controlOperation == null
                                ? 'Yok'
                                : (controlOperation.hotel.isEmpty ? 'Yok' : controlOperation.hotel));
                      final transfer = _isOperation
                          ? _transfer
                          : (controlOperation == null ? 'Yok' : _transfer);

                      Navigator.of(context).pop(
                        AppointmentCreateInput(
                              patientName: _patientName.text.trim(),
                              phone: _composeStoredPhone(),
                          doctor: _doctor,
                          hospital: _hospital,
                          appointmentType: _appointmentType,
                          procedure: procedure,
                          agency: _agency,
                          patientAdvisor: _patientAdvisor,
                          interpreter: _interpreter,
                          hotel: hotel,
                          transfer: transfer,
                          scheduledAt: _scheduledAt,
                          timeUnknown: _isOperation ? _timeUnknown : false,
                          deposit: deposit,
                          currency: _isOperation ? _currency : 'TRY',
                          status: _status,
                          revenue: revenue,
                          cost: cost,
                          paymentStatus: _isOperation ? _paymentStatus : 'paid',
                          noteVisibility: _isNote ? _noteVisibility : 'public',
                          note: _note.text.trim(),
                        ),
                      );
                    },
                    child: Text(_isEditing ? 'Güncelle' : 'Kaydet'),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  String _formatDateTime(DateTime date) {
    final day = date.day.toString().padLeft(2, '0');
    final month = date.month.toString().padLeft(2, '0');
    final hour = date.hour.toString().padLeft(2, '0');
    final minute = date.minute.toString().padLeft(2, '0');
    return '$day.$month.${date.year} $hour:$minute';
  }

  String _formatDate(DateTime date) {
    final day = date.day.toString().padLeft(2, '0');
    final month = date.month.toString().padLeft(2, '0');
    return '$day.$month.${date.year}';
  }
}
