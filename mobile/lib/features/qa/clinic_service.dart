import 'package:dio/dio.dart';
import 'package:flutter/material.dart';

import '../../core/auth_storage.dart';
import '../../core/config.dart';
import 'clinic_models.dart';

class UnauthorizedException implements Exception {
  const UnauthorizedException();
}

class ForbiddenException implements Exception {
  const ForbiddenException();
}

class ClinicService {
  final AuthStorage storage;
  final Dio dio;

  ClinicService(this.storage)
      : dio = Dio(BaseOptions(baseUrl: AppConfig.apiBaseUrl));

  Future<T> _guard<T>(Future<T> Function() action) async {
    try {
      return await action();
    } on DioException catch (e) {
      if (e.response?.statusCode == 401) {
        throw const UnauthorizedException();
      }
      if (e.response?.statusCode == 403) {
        throw const ForbiddenException();
      }
      rethrow;
    }
  }

  Future<List<Appointment>> listAppointments() async {
    return _guard(() async {
      final Response res = await dio.get(
        '/clinic/appointments',
        options: await _authorizedOptions(),
      );
      return _asList(res.data).map(Appointment.fromJson).toList();
    });
  }

  Future<List<AuditLogEntry>> listAuditLogs({int limit = 300}) async {
    return _guard(() async {
      final Response res = await dio.get(
        '/clinic/audit-logs',
        queryParameters: {'limit': limit},
        options: await _authorizedOptions(),
      );
      return _asList(res.data).map(AuditLogEntry.fromJson).toList();
    });
  }

  Future<List<ClinicNotificationEvent>> listNotifications({
    int limit = 50,
  }) async {
    return _guard(() async {
      final Response res = await dio.get(
        '/clinic/notifications',
        queryParameters: {'limit': limit},
        options: await _authorizedOptions(),
      );
      return _asList(res.data).map(ClinicNotificationEvent.fromJson).toList();
    });
  }

  Future<List<CalendarClosedDayEntry>> listClosedDays({
    String? month,
  }) async {
    return _guard(() async {
      final query = <String, dynamic>{};
      if (month != null && month.trim().isNotEmpty) {
        query['month'] = month.trim();
      }
      final Response res = await dio.get(
        '/clinic/closed-days',
        queryParameters: query.isEmpty ? null : query,
        options: await _authorizedOptions(),
      );
      return _asList(res.data).map(CalendarClosedDayEntry.fromJson).toList();
    });
  }

  Future<CalendarClosedDayEntry> closeDayForAppointments(
    DateTime day, {
    String note = '',
  }) async {
    return _guard(() async {
      final Response res = await dio.post(
        '/clinic/closed-days',
        data: {'day': _toDateOnly(day), 'note': note},
        options: await _authorizedOptions(),
      );
      return CalendarClosedDayEntry.fromJson(
        Map<String, dynamic>.from(res.data as Map),
      );
    });
  }

  Future<void> openDayForAppointments(DateTime day) async {
    await _guard(() async {
      await dio.delete(
        '/clinic/closed-days/${_toDateOnly(day)}',
        options: await _authorizedOptions(),
      );
    });
  }

  Future<List<ClinicUserAccount>> listUsers() async {
    return _guard(() async {
      final Response res = await dio.get(
        '/admin/users',
        options: await _authorizedOptions(),
      );
      return _asList(res.data).map(ClinicUserAccount.fromJson).toList();
    });
  }

  Future<ClinicUserAccount> createUser(ClinicUserCreateInput payload) async {
    return _guard(() async {
      final Response res = await dio.post(
        '/admin/users',
        data: payload.toJson(),
        options: await _authorizedOptions(),
      );
      return ClinicUserAccount.fromJson(Map<String, dynamic>.from(res.data as Map));
    });
  }

  Future<ClinicUserAccount> updateUser(
    String userId,
    ClinicUserUpdateInput payload,
  ) async {
    return _guard(() async {
      final Response res = await dio.patch(
        '/admin/users/$userId',
        data: payload.toJson(),
        options: await _authorizedOptions(),
      );
      return ClinicUserAccount.fromJson(Map<String, dynamic>.from(res.data as Map));
    });
  }

  Future<void> deleteUser(String userId) async {
    await _guard(() async {
      await dio.delete(
        '/admin/users/$userId',
        options: await _authorizedOptions(),
      );
    });
  }

  Future<Appointment> createAppointment(AppointmentCreateInput payload) async {
    return _guard(() async {
      final Response res = await dio.post(
        '/clinic/appointments',
        data: payload.toJson(),
        options: await _authorizedOptions(),
      );
      return Appointment.fromJson(Map<String, dynamic>.from(res.data as Map));
    });
  }

  Future<Appointment> updateAppointmentStatus(String appointmentId, String status) async {
    return updateAppointment(appointmentId, {'status': status});
  }

  Future<Appointment> updateAppointmentPayment(String appointmentId, String paymentStatus) async {
    return updateAppointment(appointmentId, {'payment_status': paymentStatus});
  }

  Future<Appointment> updateAppointment(
    String appointmentId,
    Map<String, dynamic> payload,
  ) async {
    return _guard(() async {
      final Response res = await dio.patch(
        '/clinic/appointments/$appointmentId',
        data: payload,
        options: await _authorizedOptions(),
      );
      return Appointment.fromJson(Map<String, dynamic>.from(res.data as Map));
    });
  }

  Future<Appointment> updateAppointmentNote(String appointmentId, String note) async {
    return _guard(() async {
      final Response res = await dio.patch(
        '/clinic/appointments/$appointmentId/note',
        data: {'note': note},
        options: await _authorizedOptions(),
      );
      return Appointment.fromJson(Map<String, dynamic>.from(res.data as Map));
    });
  }

  Future<void> deleteAppointment(String appointmentId) async {
    await _guard(() async {
      await dio.delete(
        '/clinic/appointments/$appointmentId',
        options: await _authorizedOptions(),
      );
    });
  }

  Future<List<SurgeryRecord>> listSurgeries() async {
    final Response res = await dio.get(
      '/clinic/surgeries',
      options: await _authorizedOptions(),
    );
    return _asList(res.data).map(SurgeryRecord.fromJson).toList();
  }

  Future<SurgeryRecord> createSurgery(SurgeryCreateInput payload) async {
    final Response res = await dio.post(
      '/clinic/surgeries',
      data: payload.toJson(),
      options: await _authorizedOptions(),
    );
    return SurgeryRecord.fromJson(Map<String, dynamic>.from(res.data as Map));
  }

  Future<SurgeryRecord> updateSurgeryPayment(String surgeryId, String paymentStatus) async {
    final Response res = await dio.patch(
      '/clinic/surgeries/$surgeryId',
      data: {'payment_status': paymentStatus},
      options: await _authorizedOptions(),
    );
    return SurgeryRecord.fromJson(Map<String, dynamic>.from(res.data as Map));
  }

  Future<void> deleteSurgery(String surgeryId) async {
    await dio.delete(
      '/clinic/surgeries/$surgeryId',
      options: await _authorizedOptions(),
    );
  }

  Future<Options> _authorizedOptions() async {
    final token = await storage.readToken();
    return Options(headers: {'Authorization': 'Bearer $token'});
  }

  List<Map<String, dynamic>> _asList(dynamic data) {
    final rows = data as List<dynamic>;
    return rows
        .map((item) => Map<String, dynamic>.from(item as Map))
        .toList(growable: false);
  }

  String _toDateOnly(DateTime value) {
    final year = value.year.toString().padLeft(4, '0');
    final month = value.month.toString().padLeft(2, '0');
    final day = value.day.toString().padLeft(2, '0');
    return '$year-$month-$day';
  }
}
