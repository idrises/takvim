class Appointment {
  final String id;
  final String patientName;
  final String phone;
  final String doctor;
  final String hospital;
  final String appointmentType;
  final String procedure;
  final String agency;
  final String patientAdvisor;
  final String interpreter;
  final String hotel;
  final String transfer;
  final DateTime scheduledAt;
  final bool timeUnknown;
  final double deposit;
  final String currency;
  final String status;
  final double revenue;
  final double cost;
  final String paymentStatus;
  final String googleSyncSource;
  final String googleCalendarId;
  final String googleEventId;
  final String noteVisibility;
  final String createdByName;
  final bool canViewFinance;
  final bool canEditNote;
  final bool canEditImages;
  final String note;
  final List<String> images;
  final DateTime createdAt;

  const Appointment({
    required this.id,
    required this.patientName,
    required this.phone,
    required this.doctor,
    required this.hospital,
    required this.appointmentType,
    required this.procedure,
    required this.agency,
    required this.patientAdvisor,
    required this.interpreter,
    required this.hotel,
    required this.transfer,
    required this.scheduledAt,
    required this.timeUnknown,
    required this.deposit,
    required this.currency,
    required this.status,
    required this.revenue,
    required this.cost,
    required this.paymentStatus,
    this.googleSyncSource = 'none',
    this.googleCalendarId = '',
    this.googleEventId = '',
    required this.noteVisibility,
    required this.createdByName,
    this.canViewFinance = true,
    this.canEditNote = false,
    this.canEditImages = false,
    required this.note,
    this.images = const [],
    required this.createdAt,
  });

  double get net => revenue - cost;

  factory Appointment.fromJson(Map<String, dynamic> json) {
    return Appointment(
      id: json['id'] as String,
      patientName: json['patient_name'] as String,
      phone: json['phone'] as String,
      doctor: json['doctor'] as String,
      hospital: (json['hospital'] as String?) ?? '',
      appointmentType: (json['appointment_type'] as String?) ?? 'consultation',
      procedure: json['procedure'] as String,
      agency: (json['agency'] as String?) ?? '',
      patientAdvisor: (json['patient_advisor'] as String?) ?? '',
      interpreter: (json['interpreter'] as String?) ?? '',
      hotel: (json['hotel'] as String?) ?? '',
      transfer: (json['transfer'] as String?) ?? '',
      scheduledAt: _parseClinicDateTime(json['scheduled_at']),
      timeUnknown: json['time_unknown'] == true,
      deposit: _asDouble(json['deposit']),
      currency: (json['currency'] as String?) ?? 'TRY',
      status: json['status'] as String,
      revenue: _asDouble(json['revenue']),
      cost: _asDouble(json['cost']),
      paymentStatus: (json['payment_status'] as String?) ?? 'paid',
      googleSyncSource: (json['google_sync_source'] as String?) ?? 'none',
      googleCalendarId: (json['google_calendar_id'] as String?) ?? '',
      googleEventId: (json['google_event_id'] as String?) ?? '',
      noteVisibility: (json['note_visibility'] as String?) ?? 'public',
      createdByName: (json['created_by_name'] as String?) ?? '',
      canViewFinance: (json['can_view_finance'] as bool?) ?? true,
      canEditNote: (json['can_edit_note'] as bool?) ?? false,
      canEditImages: (json['can_edit_images'] as bool?) ?? false,
      note: (json['note'] as String?) ?? '',
      images: _asStringList(json['images']),
      createdAt: _parseClinicDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class CalendarClosedDayEntry {
  final String id;
  final DateTime day;
  final String note;
  final String createdByUserId;
  final DateTime createdAt;

  const CalendarClosedDayEntry({
    required this.id,
    required this.day,
    required this.note,
    required this.createdByUserId,
    required this.createdAt,
  });

  factory CalendarClosedDayEntry.fromJson(Map<String, dynamic> json) {
    return CalendarClosedDayEntry(
      id: (json['id'] as String?) ?? '',
      day: _parseClinicDateTime(json['day'], dateOnly: true),
      note: (json['note'] as String?) ?? '',
      createdByUserId: (json['created_by_user_id'] as String?) ?? '',
      createdAt: _parseClinicDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class GoogleCalendarEvent {
  final String id;
  final String status;
  final String summary;
  final String? description;
  final String? location;
  final String start;
  final String? end;
  final bool allDay;
  final String? htmlLink;
  final String? recurringEventId;
  final String? organizerEmail;
  final String? creatorEmail;

  const GoogleCalendarEvent({
    required this.id,
    required this.status,
    required this.summary,
    required this.description,
    required this.location,
    required this.start,
    required this.end,
    required this.allDay,
    required this.htmlLink,
    required this.recurringEventId,
    required this.organizerEmail,
    required this.creatorEmail,
  });

  factory GoogleCalendarEvent.fromJson(Map<String, dynamic> json) {
    return GoogleCalendarEvent(
      id: (json['id'] as String?) ?? '',
      status: (json['status'] as String?) ?? '',
      summary: (json['summary'] as String?) ?? '',
      description: json['description'] as String?,
      location: json['location'] as String?,
      start: (json['start'] as String?) ?? '',
      end: json['end'] as String?,
      allDay: json['all_day'] == true,
      htmlLink: json['html_link'] as String?,
      recurringEventId: json['recurring_event_id'] as String?,
      organizerEmail: json['organizer_email'] as String?,
      creatorEmail: json['creator_email'] as String?,
    );
  }
}

class GoogleCalendarEventsResponse {
  final String calendarId;
  final String calendarSummary;
  final String timeZone;
  final String? nextSyncToken;
  final List<GoogleCalendarEvent> events;

  const GoogleCalendarEventsResponse({
    required this.calendarId,
    required this.calendarSummary,
    required this.timeZone,
    required this.nextSyncToken,
    required this.events,
  });

  factory GoogleCalendarEventsResponse.fromJson(Map<String, dynamic> json) {
    return GoogleCalendarEventsResponse(
      calendarId: (json['calendar_id'] as String?) ?? '',
      calendarSummary: (json['calendar_summary'] as String?) ?? '',
      timeZone: (json['time_zone'] as String?) ?? '',
      nextSyncToken: json['next_sync_token'] as String?,
      events: _asList(json['events']).map(GoogleCalendarEvent.fromJson).toList(),
    );
  }
}

class GoogleCalendarListItem {
  final String id;
  final String summary;
  final String timeZone;
  final String accessRole;
  final bool primary;
  final String agency;
  final String appointmentType;
  final bool configured;

  const GoogleCalendarListItem({
    required this.id,
    required this.summary,
    required this.timeZone,
    required this.accessRole,
    required this.primary,
    this.agency = '',
    this.appointmentType = '',
    this.configured = false,
  });

  factory GoogleCalendarListItem.fromJson(Map<String, dynamic> json) {
    return GoogleCalendarListItem(
      id: (json['id'] as String?) ?? '',
      summary: (json['summary'] as String?) ?? '',
      timeZone: (json['time_zone'] as String?) ?? '',
      accessRole: (json['access_role'] as String?) ?? '',
      primary: json['primary'] == true,
      agency: (json['agency'] as String?) ?? '',
      appointmentType: (json['appointment_type'] as String?) ?? '',
      configured: json['configured'] == true,
    );
  }
}

class GoogleCalendarListResponse {
  final List<GoogleCalendarListItem> calendars;

  const GoogleCalendarListResponse({
    required this.calendars,
  });

  factory GoogleCalendarListResponse.fromJson(Map<String, dynamic> json) {
    return GoogleCalendarListResponse(
      calendars: _asList(
        json['calendars'],
      ).map(GoogleCalendarListItem.fromJson).toList(),
    );
  }
}

class GoogleCalendarSyncSummary {
  final int scanned;
  final int importedNew;
  final int synced;
  final int updated;
  final int cancelled;
  final int unchanged;
  final int missing;
  final int skipped;
  final List<String> errors;

  const GoogleCalendarSyncSummary({
    required this.scanned,
    required this.importedNew,
    required this.synced,
    required this.updated,
    required this.cancelled,
    required this.unchanged,
    required this.missing,
    required this.skipped,
    required this.errors,
  });

  factory GoogleCalendarSyncSummary.fromJson(Map<String, dynamic> json) {
    return GoogleCalendarSyncSummary(
      scanned: (json['scanned'] as num?)?.toInt() ?? 0,
      importedNew: (json['imported_new'] as num?)?.toInt() ?? 0,
      synced: (json['synced'] as num?)?.toInt() ?? 0,
      updated: (json['updated'] as num?)?.toInt() ?? 0,
      cancelled: (json['cancelled'] as num?)?.toInt() ?? 0,
      unchanged: (json['unchanged'] as num?)?.toInt() ?? 0,
      missing: (json['missing'] as num?)?.toInt() ?? 0,
      skipped: (json['skipped'] as num?)?.toInt() ?? 0,
      errors: _asStringList(json['errors']),
    );
  }
}

class GoogleCalendarSyncJobStartResponse {
  final String jobId;
  final String status;
  final DateTime? createdAt;

  const GoogleCalendarSyncJobStartResponse({
    required this.jobId,
    required this.status,
    required this.createdAt,
  });

  factory GoogleCalendarSyncJobStartResponse.fromJson(
    Map<String, dynamic> json,
  ) {
    return GoogleCalendarSyncJobStartResponse(
      jobId: (json['job_id'] as String?) ?? '',
      status: (json['status'] as String?) ?? '',
      createdAt: _parseNullableDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class GoogleCalendarSyncJobStatusResponse {
  final String jobId;
  final String status;
  final DateTime? createdAt;
  final DateTime? startedAt;
  final DateTime? finishedAt;
  final String progressMessage;
  final int totalRanges;
  final int processedRanges;
  final String? error;
  final GoogleCalendarSyncSummary? result;

  const GoogleCalendarSyncJobStatusResponse({
    required this.jobId,
    required this.status,
    required this.createdAt,
    required this.startedAt,
    required this.finishedAt,
    required this.progressMessage,
    required this.totalRanges,
    required this.processedRanges,
    required this.error,
    required this.result,
  });

  bool get isFinished => status == 'completed' || status == 'failed';

  factory GoogleCalendarSyncJobStatusResponse.fromJson(
    Map<String, dynamic> json,
  ) {
    final resultRaw = json['result'];
    return GoogleCalendarSyncJobStatusResponse(
      jobId: (json['job_id'] as String?) ?? '',
      status: (json['status'] as String?) ?? '',
      createdAt: _parseNullableDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
      startedAt: _parseNullableDateTime(
        json['started_at'],
        assumeUtcIfNaive: true,
      ),
      finishedAt: _parseNullableDateTime(
        json['finished_at'],
        assumeUtcIfNaive: true,
      ),
      progressMessage: (json['progress_message'] as String?) ?? '',
      totalRanges: (json['total_ranges'] as num?)?.toInt() ?? 0,
      processedRanges: (json['processed_ranges'] as num?)?.toInt() ?? 0,
      error: (json['error'] as String?)?.trim().isEmpty == true
          ? null
          : json['error'] as String?,
      result: resultRaw is Map<String, dynamic>
          ? GoogleCalendarSyncSummary.fromJson(resultRaw)
          : (resultRaw is Map
                ? GoogleCalendarSyncSummary.fromJson(
                    Map<String, dynamic>.from(resultRaw),
                  )
                : null),
    );
  }
}

class ProcedureCatalogItem {
  final String id;
  final String name;
  final String normalizedName;
  final bool isActive;

  const ProcedureCatalogItem({
    required this.id,
    required this.name,
    required this.normalizedName,
    required this.isActive,
  });

  factory ProcedureCatalogItem.fromJson(Map<String, dynamic> json) {
    return ProcedureCatalogItem(
      id: (json['id'] as String?) ?? '',
      name: (json['name'] as String?) ?? '',
      normalizedName: (json['normalized_name'] as String?) ?? '',
      isActive: json['is_active'] != false,
    );
  }
}

class ProcedureAliasItem {
  final String id;
  final String rawProcedure;
  final String normalizedRawProcedure;
  final String canonicalProcedure;
  final bool isActive;
  final int seenCount;
  final String lastSourceCalendarId;
  final String lastSourceCalendarSummary;

  const ProcedureAliasItem({
    required this.id,
    required this.rawProcedure,
    required this.normalizedRawProcedure,
    required this.canonicalProcedure,
    required this.isActive,
    required this.seenCount,
    required this.lastSourceCalendarId,
    required this.lastSourceCalendarSummary,
  });

  bool get isPending => canonicalProcedure.trim().isEmpty;

  factory ProcedureAliasItem.fromJson(Map<String, dynamic> json) {
    return ProcedureAliasItem(
      id: (json['id'] as String?) ?? '',
      rawProcedure: (json['raw_procedure'] as String?) ?? '',
      normalizedRawProcedure:
          (json['normalized_raw_procedure'] as String?) ?? '',
      canonicalProcedure: (json['canonical_procedure'] as String?) ?? '',
      isActive: json['is_active'] != false,
      seenCount: (json['seen_count'] as num?)?.toInt() ?? 0,
      lastSourceCalendarId: (json['last_source_calendar_id'] as String?) ?? '',
      lastSourceCalendarSummary:
          (json['last_source_calendar_summary'] as String?) ?? '',
    );
  }
}

class AppointmentCreateInput {
  final String patientName;
  final String phone;
  final String doctor;
  final String hospital;
  final String appointmentType;
  final String procedure;
  final String agency;
  final String patientAdvisor;
  final String interpreter;
  final String hotel;
  final String transfer;
  final String googleSyncSource;
  final String googleCalendarId;
  final String googleEventId;
  final DateTime scheduledAt;
  final bool timeUnknown;
  final double deposit;
  final String currency;
  final String status;
  final double revenue;
  final double cost;
  final String paymentStatus;
  final String noteVisibility;
  final String note;
  final List<String> images;
  final bool skipControlHistoryCheck;
  final DateTime? importCreatedAt;

  const AppointmentCreateInput({
    required this.patientName,
    required this.phone,
    required this.doctor,
    required this.hospital,
    required this.appointmentType,
    required this.procedure,
    required this.agency,
    required this.patientAdvisor,
    required this.interpreter,
    required this.hotel,
    required this.transfer,
    this.googleSyncSource = 'none',
    this.googleCalendarId = '',
    this.googleEventId = '',
    required this.scheduledAt,
    this.timeUnknown = false,
    required this.deposit,
    this.currency = 'TRY',
    required this.status,
    required this.revenue,
    required this.cost,
    required this.paymentStatus,
    this.noteVisibility = 'public',
    required this.note,
    this.images = const [],
    this.skipControlHistoryCheck = false,
    this.importCreatedAt,
  });

  Map<String, dynamic> toJson() {
    return {
      'patient_name': patientName,
      'phone': phone,
      'doctor': doctor,
      'hospital': hospital,
      'appointment_type': appointmentType,
      'procedure': procedure,
      'agency': agency,
      'patient_advisor': patientAdvisor,
      'interpreter': interpreter,
      'hotel': hotel,
      'transfer': transfer,
      'google_sync_source': googleSyncSource,
      'google_calendar_id': googleCalendarId,
      'google_event_id': googleEventId,
      'scheduled_at': scheduledAt.toIso8601String(),
      'time_unknown': timeUnknown,
      'deposit': deposit,
      'currency': currency,
      'status': status,
      'revenue': revenue,
      'cost': cost,
      'payment_status': paymentStatus,
      'note_visibility': noteVisibility,
      'note': note,
      'images': images,
      'skip_control_history_check': skipControlHistoryCheck,
      if (importCreatedAt != null)
        'import_created_at': importCreatedAt!.toIso8601String(),
    };
  }
}

class AuditLogEntry {
  final String id;
  final String? actorUserId;
  final String actorEmail;
  final String actorRole;
  final String action;
  final String entityType;
  final String entityId;
  final String entityLabel;
  final Map<String, dynamic> details;
  final DateTime createdAt;

  const AuditLogEntry({
    required this.id,
    required this.actorUserId,
    required this.actorEmail,
    required this.actorRole,
    required this.action,
    required this.entityType,
    required this.entityId,
    required this.entityLabel,
    required this.details,
    required this.createdAt,
  });

  factory AuditLogEntry.fromJson(Map<String, dynamic> json) {
    return AuditLogEntry(
      id: json['id'] as String,
      actorUserId: json['actor_user_id'] as String?,
      actorEmail: (json['actor_email'] as String?) ?? '',
      actorRole: (json['actor_role'] as String?) ?? '',
      action: (json['action'] as String?) ?? '',
      entityType: (json['entity_type'] as String?) ?? '',
      entityId: (json['entity_id'] as String?) ?? '',
      entityLabel: (json['entity_label'] as String?) ?? '',
      details: _asMap(json['details']),
      createdAt: _parseClinicDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class ClinicNotificationEvent {
  final String id;
  final String event;
  final String entityId;
  final String entityLabel;
  final String actorEmail;
  final String actorRole;
  final String appointmentType;
  final String appointmentStatus;
  final DateTime createdAt;

  const ClinicNotificationEvent({
    required this.id,
    required this.event,
    required this.entityId,
    required this.entityLabel,
    required this.actorEmail,
    required this.actorRole,
    required this.appointmentType,
    required this.appointmentStatus,
    required this.createdAt,
  });

  factory ClinicNotificationEvent.fromJson(Map<String, dynamic> json) {
    return ClinicNotificationEvent(
      id: (json['id'] as String?) ?? '',
      event: (json['event'] as String?) ?? 'updated',
      entityId: (json['entity_id'] as String?) ?? '',
      entityLabel: (json['entity_label'] as String?) ?? '',
      actorEmail: (json['actor_email'] as String?) ?? '',
      actorRole: (json['actor_role'] as String?) ?? '',
      appointmentType: (json['appointment_type'] as String?) ?? '',
      appointmentStatus: (json['appointment_status'] as String?) ?? '',
      createdAt: _parseClinicDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class ClinicUserAccount {
  final String id;
  final String email;
  final String role;
  final String advisorName;
  final String doctorName;
  final String patientName;

  const ClinicUserAccount({
    required this.id,
    required this.email,
    required this.role,
    required this.advisorName,
    required this.doctorName,
    required this.patientName,
  });

  factory ClinicUserAccount.fromJson(Map<String, dynamic> json) {
    return ClinicUserAccount(
      id: json['id'] as String,
      email: (json['email'] as String?) ?? '',
      role: (json['role'] as String?) ?? '',
      advisorName: (json['advisor_name'] as String?) ?? '',
      doctorName: (json['doctor_name'] as String?) ?? '',
      patientName: (json['patient_name'] as String?) ?? '',
    );
  }
}

class ClinicUserCreateInput {
  final String email;
  final String password;
  final String role;
  final String advisorName;
  final String doctorName;
  final String patientName;

  const ClinicUserCreateInput({
    required this.email,
    required this.password,
    required this.role,
    this.advisorName = '',
    this.doctorName = '',
    this.patientName = '',
  });

  Map<String, dynamic> toJson() {
    final payload = <String, dynamic>{
      'email': email,
      'password': password,
      'role': role,
    };
    if (advisorName.trim().isNotEmpty) {
      payload['advisor_name'] = advisorName.trim();
    }
    if (doctorName.trim().isNotEmpty) {
      payload['doctor_name'] = doctorName.trim();
    }
    if (patientName.trim().isNotEmpty) {
      payload['patient_name'] = patientName.trim();
    }
    return payload;
  }
}

class ClinicUserUpdateInput {
  final String role;
  final String password;
  final String advisorName;
  final String doctorName;
  final String patientName;

  const ClinicUserUpdateInput({
    required this.role,
    this.password = '',
    this.advisorName = '',
    this.doctorName = '',
    this.patientName = '',
  });

  Map<String, dynamic> toJson() {
    final payload = <String, dynamic>{
      'role': role,
      'advisor_name': advisorName.trim(),
      'doctor_name': doctorName.trim(),
      'patient_name': patientName.trim(),
    };
    if (password.trim().isNotEmpty) {
      payload['password'] = password.trim();
    }
    return payload;
  }
}

class SurgeryRecord {
  final String id;
  final String patientName;
  final String surgeryType;
  final String surgeon;
  final DateTime surgeryDate;
  final double revenue;
  final double cost;
  final String paymentStatus;
  final String note;
  final DateTime createdAt;

  const SurgeryRecord({
    required this.id,
    required this.patientName,
    required this.surgeryType,
    required this.surgeon,
    required this.surgeryDate,
    required this.revenue,
    required this.cost,
    required this.paymentStatus,
    required this.note,
    required this.createdAt,
  });

  double get net => revenue - cost;

  factory SurgeryRecord.fromJson(Map<String, dynamic> json) {
    return SurgeryRecord(
      id: json['id'] as String,
      patientName: json['patient_name'] as String,
      surgeryType: json['surgery_type'] as String,
      surgeon: json['surgeon'] as String,
      surgeryDate: _parseClinicDateTime(json['surgery_date'], dateOnly: true),
      revenue: _asDouble(json['revenue']),
      cost: _asDouble(json['cost']),
      paymentStatus: json['payment_status'] as String,
      note: (json['note'] as String?) ?? '',
      createdAt: _parseClinicDateTime(
        json['created_at'],
        assumeUtcIfNaive: true,
      ),
    );
  }
}

class SurgeryCreateInput {
  final String patientName;
  final String surgeryType;
  final String surgeon;
  final DateTime surgeryDate;
  final double revenue;
  final double cost;
  final String paymentStatus;
  final String note;

  const SurgeryCreateInput({
    required this.patientName,
    required this.surgeryType,
    required this.surgeon,
    required this.surgeryDate,
    required this.revenue,
    required this.cost,
    required this.paymentStatus,
    required this.note,
  });

  Map<String, dynamic> toJson() {
    return {
      'patient_name': patientName,
      'surgery_type': surgeryType,
      'surgeon': surgeon,
      'surgery_date': _formatDate(surgeryDate),
      'revenue': revenue,
      'cost': cost,
      'payment_status': paymentStatus,
      'note': note,
    };
  }

  String _formatDate(DateTime date) {
    final month = date.month.toString().padLeft(2, '0');
    final day = date.day.toString().padLeft(2, '0');
    return '${date.year}-$month-$day';
  }
}

double _asDouble(dynamic value) {
  if (value is num) {
    return value.toDouble();
  }
  return double.tryParse(value.toString()) ?? 0;
}

Map<String, dynamic> _asMap(dynamic value) {
  if (value is Map<String, dynamic>) {
    return value;
  }
  if (value is Map) {
    return value.map((key, dynamic val) => MapEntry(key.toString(), val));
  }
  return const <String, dynamic>{};
}

List<Map<String, dynamic>> _asList(dynamic value) {
  if (value is! List) {
    return const [];
  }
  return value
      .map((item) => Map<String, dynamic>.from(item as Map))
      .toList(growable: false);
}

List<String> _asStringList(dynamic value) {
  if (value is! List) {
    return const [];
  }
  return value
      .map((item) => item?.toString().trim() ?? '')
      .where((item) => item.isNotEmpty)
      .toList(growable: false);
}

DateTime? _parseNullableDateTime(dynamic value, {bool assumeUtcIfNaive = false}) {
  final raw = value?.toString().trim() ?? '';
  if (raw.isEmpty) {
    return null;
  }
  try {
    return _parseClinicDateTime(raw, assumeUtcIfNaive: assumeUtcIfNaive);
  } catch (_) {
    return null;
  }
}

const Duration _istanbulOffset = Duration(hours: 3);

DateTime _parseClinicDateTime(
  dynamic value, {
  bool dateOnly = false,
  bool assumeUtcIfNaive = false,
}) {
  final raw = value?.toString().trim() ?? '';
  if (raw.isEmpty) {
    final now = DateTime.now().toUtc().add(_istanbulOffset);
    return DateTime(
      now.year,
      now.month,
      now.day,
      now.hour,
      now.minute,
      now.second,
      now.millisecond,
      now.microsecond,
    );
  }

  final dateOnlyMatch = RegExp(r'^(\d{4})-(\d{2})-(\d{2})$').firstMatch(raw);
  if (dateOnly || dateOnlyMatch != null) {
    final y = int.parse(dateOnlyMatch?.group(1) ?? raw.substring(0, 4));
    final m = int.parse(dateOnlyMatch?.group(2) ?? raw.substring(5, 7));
    final d = int.parse(dateOnlyMatch?.group(3) ?? raw.substring(8, 10));
    return DateTime(y, m, d);
  }

  final normalizedRaw = raw.contains(' ') ? raw.replaceFirst(' ', 'T') : raw;
  final hasExplicitZone = RegExp(r'(?:Z|[+-]\d{2}:\d{2})$').hasMatch(
    normalizedRaw,
  );
  final parsed = DateTime.parse(normalizedRaw);

  if (hasExplicitZone) {
    final istanbul = parsed.toUtc().add(_istanbulOffset);
    return DateTime(
      istanbul.year,
      istanbul.month,
      istanbul.day,
      istanbul.hour,
      istanbul.minute,
      istanbul.second,
      istanbul.millisecond,
      istanbul.microsecond,
    );
  }

  if (assumeUtcIfNaive) {
    final utcParsed = DateTime.parse('${normalizedRaw}Z');
    final istanbul = utcParsed.toUtc().add(_istanbulOffset);
    return DateTime(
      istanbul.year,
      istanbul.month,
      istanbul.day,
      istanbul.hour,
      istanbul.minute,
      istanbul.second,
      istanbul.millisecond,
      istanbul.microsecond,
    );
  }

  // Backend'den gelen timezone'suz scheduled_at gibi değerler klinik lokal saatidir.
  return DateTime(
    parsed.year,
    parsed.month,
    parsed.day,
    parsed.hour,
    parsed.minute,
    parsed.second,
    parsed.millisecond,
    parsed.microsecond,
  );
}
