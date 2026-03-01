import base64
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import re
import threading
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse
from pathlib import Path
from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ...core.config import settings
from ...core.google_calendar_registry import (
    GoogleCalendarRegistryItem,
    import_enabled_registry_items,
    registry_items,
    registry_item_by_id,
    resolve_export_calendar_id,
)
from ...core.google_sync_execution import google_sync_execution_lock
from ...core.deps import (
    get_current_user,
    get_db,
    require_admin,
    require_super_admin,
)
from ...db.session import SessionLocal
from ...models.audit_log import AuditLog
from ...models.appointment import Appointment
from ...models.calendar_closed_day import CalendarClosedDay
from ...models.patient_card import PatientCard
from ...models.procedure_alias import ProcedureAlias
from ...models.procedure_catalog_item import ProcedureCatalogItem
from ...models.surgery import Surgery
from ...models.user import User, UserRole
from ...schemas.clinic import (
    AuditLogOut,
    ClinicNotificationOut,
    CalendarClosedDayCreate,
    CalendarClosedDayOut,
    AppointmentCreate,
    AppointmentImagesUpdate,
    AppointmentNoteUpdate,
    AppointmentOut,
    PatientCardOut,
    AppointmentStatus,
    AppointmentType,
    AppointmentUpdate,
    GoogleCalendarEventOut,
    GoogleCalendarExportOut,
    GoogleCalendarListItemOut,
    GoogleCalendarListOut,
    GoogleCalendarEventsOut,
    GoogleCalendarSyncJobOut,
    GoogleCalendarSyncJobStartIn,
    GoogleCalendarSyncJobStartOut,
    GoogleCalendarSyncOut,
    ProcedureAliasOut,
    ProcedureAliasRegisterRequest,
    ProcedureAliasResolveRequest,
    ProcedureCatalogItemCreate,
    ProcedureCatalogItemOut,
    PaymentStatus,
    SurgeryCreate,
    SurgeryOut,
    SurgeryUpdate,
)

router = APIRouter(prefix="/clinic", tags=["clinic"])

_AUDIT_APPOINTMENT_FIELDS = (
    "patient_name",
    "phone",
    "doctor",
    "hospital",
    "appointment_type",
    "procedure",
    "agency",
    "patient_advisor",
    "interpreter",
    "hotel",
    "transfer",
    "google_sync_source",
    "google_calendar_id",
    "google_event_id",
    "google_ical_uid",
    "google_original_start",
    "scheduled_at",
    "time_unknown",
    "deposit",
    "currency",
    "status",
    "revenue",
    "cost",
    "payment_status",
    "note_visibility",
    "created_by_name",
    "note",
    "images",
)

_AUDIT_SURGERY_FIELDS = (
    "patient_name",
    "surgery_type",
    "surgeon",
    "surgery_date",
    "revenue",
    "cost",
    "payment_status",
    "note",
)

_MAX_APPOINTMENT_IMAGES = 12
_MAX_IMAGE_URL_LENGTH = 2000
_MAX_IMAGE_DATA_URI_LENGTH = 3_000_000

_GOOGLE_EXPORT_AGENCY_SUPPRESS_FIELDS = {
    "comfort zone surgery istanbul",
    "reem masri",
}

_GOOGLE_EVENT_URL_RE = re.compile(
    r"https://www\.google\.com/calendar/event\?[^\s]*",
    flags=re.IGNORECASE,
)

_GOOGLE_SYNC_JOB_LOCK = threading.Lock()
_GOOGLE_SYNC_JOBS: dict[str, dict[str, Any]] = {}
_GOOGLE_SYNC_JOB_MAX_ITEMS = 32
_GOOGLE_HOSPITAL_SWITCH_DATE = date(2024, 8, 12)
_GOOGLE_DEFAULT_HOSPITAL_BEFORE_SWITCH = "İstanbul Aesthetic Center"
_GOOGLE_DEFAULT_HOSPITAL_AFTER_SWITCH = "Özel Orion Cerrahi Tıp merkezi"
_GOOGLE_NEXT_DAY_CALL_NOTE_LABEL = "Bir sonraki Günün Ameliyat Hastaları Aranacak"


def _role_name(user: User) -> str:
    role = user.role
    return role.value if hasattr(role, "value") else str(role)


def _normalize_audit_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return round(value, 2)
    return value


def _iter_chunks(values: list[str], chunk_size: int):
    safe_chunk_size = max(int(chunk_size), 1)
    for start in range(0, len(values), safe_chunk_size):
        yield values[start : start + safe_chunk_size]


def _utc_now_naive() -> datetime:
    return datetime.utcnow().replace(tzinfo=None)


def _default_google_import_hospital(scheduled_at: datetime | None) -> str:
    if scheduled_at is None:
        return _GOOGLE_DEFAULT_HOSPITAL_AFTER_SWITCH
    if scheduled_at.date() < _GOOGLE_HOSPITAL_SWITCH_DATE:
        return _GOOGLE_DEFAULT_HOSPITAL_BEFORE_SWITCH
    return _GOOGLE_DEFAULT_HOSPITAL_AFTER_SWITCH


def _is_google_next_day_call_note(
    summary: str | None,
    description: str | None = None,
    location: str | None = None,
) -> bool:
    def _matches(value: str | None) -> bool:
        normalized = _normalize_google_summary_key(value)
        if not normalized:
            return False
        return (
            "bir sonraki gunun ameliyat hastalari aranacak" in normalized
            or "bir sonraki gun ameliyat hastalari aranacak" in normalized
        )

    return _matches(summary) or _matches(description) or _matches(location)


def _register_pending_procedure_alias_if_needed(
    db: Session,
    *,
    raw_procedure: str | None,
    resolved_procedure: str | None,
    source_calendar_id: str,
    source_calendar_summary: str,
) -> None:
    raw = " ".join((raw_procedure or "").strip().split())
    if not raw:
        return
    raw_key = _normalize_procedure_key(raw)
    if not raw_key:
        return
    resolved = " ".join((resolved_procedure or "").strip().split())
    resolved_key = _normalize_procedure_key(resolved)

    # Keep noisy placeholders out of alias backlog.
    if raw_key in {
        "belirtilmedi",
        "google takvim hastasi",
        "bir sonraki gunun ameliyat hastalari aranacak",
    }:
        return

    catalog_match = (
        db.query(ProcedureCatalogItem.id)
        .filter(
            ProcedureCatalogItem.is_active == True,  # noqa: E712
            ProcedureCatalogItem.normalized_name == raw_key,
        )
        .first()
    )
    if catalog_match is not None:
        return

    row = (
        db.query(ProcedureAlias)
        .filter(ProcedureAlias.normalized_raw_procedure == raw_key)
        .first()
    )
    now = datetime.utcnow()
    if row is None:
        # If parsing already resolved to the same canonical text,
        # no alias backlog row is needed.
        if resolved_key and resolved_key == raw_key:
            return
        row = ProcedureAlias(
            raw_procedure=raw,
            normalized_raw_procedure=raw_key,
            canonical_procedure=resolved if resolved_key else "",
            is_active=True,
            seen_count=1,
            last_seen_at=now,
            last_source_calendar_id=(source_calendar_id or "").strip(),
            last_source_calendar_summary=(source_calendar_summary or "").strip(),
        )
        db.add(row)
        return

    row.raw_procedure = raw
    row.seen_count = max(0, row.seen_count or 0) + 1
    row.last_seen_at = now
    row.last_source_calendar_id = (source_calendar_id or "").strip()
    row.last_source_calendar_summary = (source_calendar_summary or "").strip()
    if resolved_key and not (row.canonical_procedure or "").strip():
        row.canonical_procedure = resolved
    db.add(row)


def _google_sync_job_public_payload(job: dict[str, Any]) -> GoogleCalendarSyncJobOut:
    result_payload = job.get("result")
    result_obj: GoogleCalendarSyncOut | None = None
    if isinstance(result_payload, GoogleCalendarSyncOut):
        result_obj = result_payload
    elif isinstance(result_payload, dict):
        try:
            result_obj = GoogleCalendarSyncOut(**result_payload)
        except Exception:
            result_obj = None
    return GoogleCalendarSyncJobOut(
        job_id=str(job.get("job_id") or ""),
        status=str(job.get("status") or "failed"),  # type: ignore[arg-type]
        created_at=job.get("created_at") or _utc_now_naive(),
        started_at=job.get("started_at"),
        finished_at=job.get("finished_at"),
        progress_message=str(job.get("progress_message") or ""),
        total_ranges=int(job.get("total_ranges") or 0),
        processed_ranges=int(job.get("processed_ranges") or 0),
        result=result_obj,
        error=(str(job.get("error")) if job.get("error") else None),
    )


def _google_sync_job_store(job: dict[str, Any]) -> None:
    with _GOOGLE_SYNC_JOB_LOCK:
        _GOOGLE_SYNC_JOBS[job["job_id"]] = job
        if len(_GOOGLE_SYNC_JOBS) <= _GOOGLE_SYNC_JOB_MAX_ITEMS:
            return
        removable = sorted(
            _GOOGLE_SYNC_JOBS.values(),
            key=lambda item: item.get("created_at") or datetime.min,
        )
        overflow = len(_GOOGLE_SYNC_JOBS) - _GOOGLE_SYNC_JOB_MAX_ITEMS
        removed = 0
        for item in removable:
            if removed >= overflow:
                break
            status_value = str(item.get("status") or "")
            if status_value in {"running", "queued"}:
                continue
            _GOOGLE_SYNC_JOBS.pop(item.get("job_id"), None)
            removed += 1


def _google_sync_job_update(job_id: str, **updates: Any) -> None:
    with _GOOGLE_SYNC_JOB_LOCK:
        job = _GOOGLE_SYNC_JOBS.get(job_id)
        if job is None:
            return
        job.update(updates)


def _google_sync_job_get(job_id: str) -> dict[str, Any] | None:
    with _GOOGLE_SYNC_JOB_LOCK:
        job = _GOOGLE_SYNC_JOBS.get(job_id)
        if job is None:
            return None
        return dict(job)


def _parse_appointment_images_json(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    images: list[str] = []
    for item in parsed:
        text_value = str(item).strip() if item is not None else ""
        if text_value:
            images.append(text_value)
    return images


def _normalize_appointment_images(values: list[str] | None) -> list[str]:
    if not values:
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        text_value = (item or "").strip()
        if not text_value:
            continue
        if text_value.startswith("data:image/"):
            if ";base64," not in text_value:
                raise HTTPException(
                    status_code=400, detail="Görsel verisi base64 formatında olmalı"
                )
            if len(text_value) > _MAX_IMAGE_DATA_URI_LENGTH:
                raise HTTPException(
                    status_code=400,
                    detail="Görsel dosyası çok büyük. En fazla 2 MB olmalı",
                )
        elif text_value.startswith("http://") or text_value.startswith("https://"):
            if len(text_value) > _MAX_IMAGE_URL_LENGTH:
                raise HTTPException(status_code=400, detail="Görsel linki çok uzun")
        else:
            raise HTTPException(
                status_code=400,
                detail="Görsel linki http/https olmalı veya dosya görseli seçilmeli",
            )
        if text_value in seen:
            continue
        seen.add(text_value)
        normalized.append(text_value)
    if len(normalized) > _MAX_APPOINTMENT_IMAGES:
        raise HTTPException(
            status_code=400,
            detail=f"En fazla {_MAX_APPOINTMENT_IMAGES} görsel eklenebilir",
        )
    return normalized


def _images_to_json(images: list[str]) -> str:
    return json.dumps(images, ensure_ascii=False)


def _audit_image_value(value: str) -> str:
    if value.startswith("data:image/"):
        header, _, _ = value.partition(",")
        mime_type = "image"
        if header.startswith("data:"):
            mime_type = header.split(";", 1)[0].replace("data:", "", 1) or "image"
        return f"<{mime_type} dosya ({len(value)} karakter)>"
    return value


def _is_empty_audit_value(value: Any) -> bool:
    return value in (None, "", [], {}, False)


def _build_changes(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    omit_empty: bool = False,
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for field in sorted(set(before.keys()) | set(after.keys())):
        before_value = _normalize_audit_value(before.get(field))
        after_value = _normalize_audit_value(after.get(field))
        if before_value == after_value:
            continue
        if omit_empty and _is_empty_audit_value(before_value) and _is_empty_audit_value(
            after_value
        ):
            continue
        changes.append(
            {
                "field": field,
                "before": before_value,
                "after": after_value,
            }
        )
    return changes


def _appointment_snapshot(item: Appointment) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    for field in _AUDIT_APPOINTMENT_FIELDS:
        if field == "images":
            snapshot[field] = [
                _audit_image_value(image)
                for image in _parse_appointment_images_json(item.images_json)
            ]
            continue
        snapshot[field] = _normalize_audit_value(getattr(item, field))
    return snapshot


def _surgery_snapshot(item: Surgery) -> dict[str, Any]:
    return {
        field: _normalize_audit_value(getattr(item, field))
        for field in _AUDIT_SURGERY_FIELDS
    }


def _record_audit_log(
    db: Session,
    *,
    actor: User,
    action: str,
    entity_type: str,
    entity_id: str,
    entity_label: str,
    details: dict[str, Any],
) -> None:
    db.add(
        AuditLog(
            actor_user_id=actor.id,
            actor_email=actor.email,
            actor_role=_role_name(actor),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_label=entity_label,
            details_json=json.dumps(details, ensure_ascii=False, default=str),
        )
    )


def _parse_audit_details(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _audit_detail_changes(details: dict[str, Any]) -> list[dict[str, Any]]:
    changes = details.get("changes")
    if not isinstance(changes, list):
        return []
    result: list[dict[str, Any]] = []
    for item in changes:
        if isinstance(item, dict):
            result.append(item)
    return result


def _audit_change_value(details: dict[str, Any], field_name: str, key: str) -> Any:
    for change in _audit_detail_changes(details):
        if change.get("field") == field_name:
            return change.get(key)
    return None


def _parse_audit_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _status_text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "value"):
        try:
            value = value.value
        except Exception:
            value = str(value)
    text = str(value).strip().lower()
    if "." in text:
        text = text.split(".")[-1]
    return text


def _naive_dt(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _restore_pre_cancel_scheduled_at_if_applicable(
    db: Session,
    *,
    item: Appointment,
    next_status: str,
    data: dict[str, Any],
) -> None:
    # Only auto-restore when the user is changing status back from cancelled
    # without explicitly selecting a new date/time in the same request.
    if _status_text(item.status) != "cancelled" or _status_text(next_status) == "cancelled":
        return
    if "scheduled_at" in data:
        return

    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "appointment",
            AuditLog.entity_id == item.id,
            AuditLog.action == "appointment.updated",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(20)
        .all()
    )

    for row in rows:
        details = _parse_audit_details(row.details_json)
        status_before = _audit_change_value(details, "status", "before")
        status_after = _audit_change_value(details, "status", "after")
        if _status_text(status_after) != "cancelled" or _status_text(status_before) == "cancelled":
            continue

        scheduled_before = _parse_audit_datetime(
            _audit_change_value(details, "scheduled_at", "before")
        )
        scheduled_after = _parse_audit_datetime(
            _audit_change_value(details, "scheduled_at", "after")
        )
        if scheduled_before is None or scheduled_after is None:
            continue

        # Restore only if the appointment is still sitting on the auto-moved
        # cancelled datetime. If it was changed manually later, leave it alone.
        if _naive_dt(item.scheduled_at) != _naive_dt(scheduled_after):
            continue

        data["scheduled_at"] = scheduled_before
        return


def _audit_notification_event(row: AuditLog, details: dict[str, Any]) -> str | None:
    if row.action == "appointment.created":
        return "created"
    if row.action not in {"appointment.updated", "appointment.google_synced"}:
        return None
    status_after = _audit_change_value(details, "status", "after")
    status_before = _audit_change_value(details, "status", "before")
    if status_after == "cancelled" and status_before != "cancelled":
        return "cancelled"
    return "updated"


def _can_view_notification_for_audit(user: User, row: AuditLog, db: Session) -> tuple[bool, Appointment | None]:
    item = db.query(Appointment).filter(Appointment.id == row.entity_id).first()
    if item is not None:
        return _can_view_appointment_record(user, item), item
    # Deleted/missing appointments: allow only admin-like and advisors (generic event visibility).
    return (_is_admin_like(user) or _is_advisor(user), None)


def _serialize_notification(
    row: AuditLog,
    details: dict[str, Any],
    *,
    item: Appointment | None,
) -> ClinicNotificationOut:
    return ClinicNotificationOut(
        id=row.id,
        event=_audit_notification_event(row, details) or "updated",
        entity_id=row.entity_id,
        entity_label=row.entity_label or "",
        actor_email=row.actor_email,
        actor_role=row.actor_role,
        appointment_type=(item.appointment_type if item is not None else str(_audit_change_value(details, "appointment_type", "after") or "")),
        appointment_status=(item.status if item is not None else str(_audit_change_value(details, "status", "after") or "")),
        created_at=row.created_at,
    )


def _serialize_audit_log(row: AuditLog) -> AuditLogOut:
    return AuditLogOut(
        id=row.id,
        actor_user_id=row.actor_user_id,
        actor_email=row.actor_email,
        actor_role=row.actor_role,
        action=row.action,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        entity_label=row.entity_label,
        details=_parse_audit_details(row.details_json),
        created_at=row.created_at,
    )


def _month_range(month_value: str) -> tuple[date, date]:
    try:
        start = datetime.strptime(month_value, "%Y-%m").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="month must be YYYY-MM") from exc

    if start.month == 12:
        end = date(start.year + 1, 1, 1)
    else:
        end = date(start.year, start.month + 1, 1)
    return start, end


def _is_super_admin(user: User) -> bool:
    return user.role == UserRole.SUPER_ADMIN


def _is_admin(user: User) -> bool:
    return user.role == UserRole.ADMIN


def _is_advisor(user: User) -> bool:
    return user.role in {UserRole.ADVISOR, UserRole.USER}


def _is_doctor(user: User) -> bool:
    return user.role == UserRole.DOCTOR


def _is_patient(user: User) -> bool:
    return user.role == UserRole.PATIENT


def _is_admin_like(user: User) -> bool:
    return _is_super_admin(user) or _is_admin(user)


def _normalize_note_visibility(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    if normalized == "private":
        return "private"
    return "public"


def _actor_display_name(user: User) -> str:
    for value in (user.advisor_name, user.doctor_name, user.patient_name):
        name = (value or "").strip()
        if name:
            return name
    email = (user.email or "").strip()
    if not email:
        return "Bilinmiyor"
    username = email.split("@", 1)[0].strip()
    return username or email


def _normalize_agency_value(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    key = _normalize_export_key(raw)
    if key in {"recep cangir", "recep cangır"}:
        return "IM Klinik"
    if key in {"expert medical", "experts medical"}:
        return "Experts Medical"
    return raw


def _normalize_scope_value(value: str | None) -> str:
    trimmed = (value or "").strip()
    if not trimmed:
        return ""
    normalized = trimmed.casefold()
    if normalized in {"yok", "belirtilmedi"}:
        return ""
    return normalized


def _normalize_patient_name(value: str | None) -> str:
    compact = " ".join((value or "").strip().split())
    return compact.casefold()


def _normalize_procedure_key(value: str | None) -> str:
    compact = " ".join((value or "").strip().split())
    return compact.casefold()


def _should_sync_patient_card(appointment_type: str | None) -> bool:
    return appointment_type in {
        "operation",
        "consultation",
        "filler_botox",
        "control",
        "local",
        "transfer",
    }


def _upsert_patient_card(
    db: Session,
    *,
    actor: User,
    patient_name: str,
    phone: str | None,
) -> None:
    compact_name = " ".join((patient_name or "").strip().split())
    normalized_name = _normalize_patient_name(compact_name)
    if not normalized_name:
        return

    normalized_phone = (phone or "").strip()
    card = (
        db.query(PatientCard)
        .filter(PatientCard.normalized_name == normalized_name)
        .first()
    )
    if not card:
        db.add(
            PatientCard(
                full_name=compact_name,
                normalized_name=normalized_name,
                phone=normalized_phone,
                created_by_user_id=actor.id,
            )
        )
        return

    updated = False
    if compact_name and card.full_name != compact_name:
        card.full_name = compact_name
        updated = True
    if normalized_phone and card.phone != normalized_phone:
        card.phone = normalized_phone
        updated = True
    if updated:
        db.add(card)


def _has_prior_operation(
    db: Session,
    *,
    patient_name: str,
    scheduled_at: datetime,
    exclude_appointment_id: str | None = None,
) -> bool:
    patient_key = _normalize_patient_name(patient_name)
    if not patient_key:
        return False
    query = db.query(Appointment).filter(
        Appointment.appointment_type == "operation",
        Appointment.scheduled_at <= scheduled_at,
    )
    if exclude_appointment_id:
        query = query.filter(Appointment.id != exclude_appointment_id)
    rows = query.all()
    for row in rows:
        if _normalize_patient_name(row.patient_name) == patient_key:
            return True
    return False


def _ensure_control_has_operation_history(
    db: Session,
    *,
    patient_name: str,
    scheduled_at: datetime,
    exclude_appointment_id: str | None = None,
) -> None:
    if _has_prior_operation(
        db,
        patient_name=patient_name,
        scheduled_at=scheduled_at,
        exclude_appointment_id=exclude_appointment_id,
    ):
        return
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Kontrol randevusu için önce ameliyat kaydı olmalı",
    )


def _can_view_appointment_record(user: User, item: Appointment) -> bool:
    if item.appointment_type == "note":
        if _normalize_note_visibility(item.note_visibility) == "public":
            return True
        return item.user_id == user.id

    if _is_admin_like(user) or _is_advisor(user):
        return True
    if _is_doctor(user):
        return _normalize_scope_value(user.doctor_name) == _normalize_scope_value(
            item.doctor
        )
    if _is_patient(user):
        return _normalize_scope_value(user.patient_name) == _normalize_scope_value(
            item.patient_name
        )
    return False


def _can_view_operation_finance(user: User, item: Appointment) -> bool:
    if _is_super_admin(user):
        return True
    if _is_admin(user) or _is_advisor(user):
        user_advisor = _normalize_scope_value(user.advisor_name)
        if not user_advisor:
            return False
        return user_advisor == _normalize_scope_value(item.patient_advisor)
    if _is_doctor(user):
        user_doctor = _normalize_scope_value(user.doctor_name)
        if not user_doctor:
            return False
        return user_doctor == _normalize_scope_value(item.doctor)
    if _is_patient(user):
        user_patient = _normalize_scope_value(user.patient_name)
        if not user_patient:
            return False
        return user_patient == _normalize_scope_value(item.patient_name)
    return False


def _can_edit_appointment_note(user: User, item: Appointment) -> bool:
    if item.appointment_type == "note":
        return item.user_id == user.id
    if _is_admin_like(user):
        return True
    if not _is_advisor(user):
        return False
    user_advisor = _normalize_scope_value(user.advisor_name)
    if not user_advisor:
        return False
    return user_advisor == _normalize_scope_value(item.patient_advisor)


def _can_edit_appointment_images(user: User, item: Appointment) -> bool:
    return _can_edit_appointment_note(user, item)


def _serialize_appointment_for_user(user: User, item: Appointment) -> AppointmentOut:
    can_view_finance = item.appointment_type != "operation" or _can_view_operation_finance(
        user, item
    )
    can_edit_note = _can_edit_appointment_note(user, item)
    can_edit_images = _can_edit_appointment_images(user, item)
    images = _parse_appointment_images_json(item.images_json)
    payload = AppointmentOut.model_validate(item).model_dump()
    payload["can_view_finance"] = can_view_finance
    payload["can_edit_note"] = can_edit_note
    payload["can_edit_images"] = can_edit_images
    payload["images"] = images
    if item.appointment_type == "operation" and not can_view_finance:
        payload["deposit"] = 0.0
        payload["revenue"] = 0.0
        payload["cost"] = 0.0
    return AppointmentOut.model_validate(payload)


def _get_appointment_or_404(db: Session, appointment_id: str) -> Appointment:
    item = db.query(Appointment).filter(Appointment.id == appointment_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Appointment not found")
    return item


def _get_surgery_or_404(db: Session, user: User, surgery_id: str) -> Surgery:
    item = db.query(Surgery).filter(Surgery.id == surgery_id, Surgery.user_id == user.id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Surgery not found")
    return item


def _is_calendar_day_closed(db: Session, value: date) -> bool:
    return (
        db.query(CalendarClosedDay)
        .filter(CalendarClosedDay.day == value)
        .first()
        is not None
    )


def _ensure_appointment_day_open(db: Session, value: date) -> None:
    if _is_calendar_day_closed(db, value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bu gün randevuya kapalı",
        )


def _requires_open_day(appointment_type: str) -> bool:
    return appointment_type in {
        "operation",
        "consultation",
        "filler_botox",
        "local",
    }


def _move_cancelled_to_week_sunday(value: datetime) -> datetime:
    # Monday=0 ... Sunday=6. Cancelled items are parked on the same week's Sunday.
    days_until_sunday = 6 - value.weekday()
    if days_until_sunday <= 0:
        return value
    return value + timedelta(days=days_until_sunday)


def _normalize_export_key(value: str | None) -> str:
    text = " ".join((value or "").strip().split()).casefold()
    # Casefold may produce combining marks (e.g. Turkish İ -> i̇). Strip them so
    # comparison keys match human-entered variants consistently.
    text = "".join(
        ch
        for ch in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(ch)
    )
    return (
        text.replace("ı", "i")
        .replace("ş", "s")
        .replace("ğ", "g")
        .replace("ü", "u")
        .replace("ö", "o")
        .replace("ç", "c")
    )


def _effective_creator_name(item: Appointment, actor: User) -> str:
    name = (item.created_by_name or "").strip()
    if name:
        return name
    return _actor_display_name(actor)


def _format_google_export_short_dt(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        # App stores naive local timestamps; treat them as local calendar timezone.
        value = value.replace(tzinfo=timezone(timedelta(hours=3)))
    return value.astimezone(timezone(timedelta(hours=3))).strftime("%Y.%m.%d:%H:%M")


def _google_export_summary(item: Appointment) -> str:
    prefix = {
        "operation": "Op.",
        "consultation": "Muayene.",
        "filler_botox": "Dolgu/Botoks.",
        "control": "Kontrol.",
        "local": "Lokal.",
        "transfer": "Transfer.",
        "note": "Not.",
        "task": "Görev.",
    }.get(item.appointment_type, "")
    parts: list[str] = []
    if item.status == "cancelled":
        parts.append("İptal.")
    if prefix:
        parts.append(prefix)
    patient_name = (item.patient_name or "").strip()
    if patient_name:
        parts.append(patient_name + ".")
    procedure = (item.procedure or "").strip()
    if procedure:
        parts.append(procedure)
    return " ".join(parts).strip()


def _google_export_end_datetime(item: Appointment) -> datetime:
    start = item.scheduled_at
    if item.appointment_type == "operation":
        delta = timedelta(hours=1)
    elif item.appointment_type in {"consultation", "control", "filler_botox"}:
        delta = timedelta(minutes=30)
    else:
        delta = timedelta(minutes=20)
    return start + delta


def _is_reem_agency(value: str | None) -> bool:
    return _normalize_export_key(value) == "reem masri"


def _is_comfort_agency(value: str | None) -> bool:
    key = _normalize_export_key(value)
    return "comfort" in key


def _is_im_klinik_agency(value: str | None) -> bool:
    key = _normalize_export_key(value)
    return key in {"im klinik", "recep cangir"} or "im klinik" in key


def _is_recep_advisor(value: str | None) -> bool:
    key = _normalize_export_key(value)
    return "recep" in key and "cangir" in key


def _google_export_short_agency(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    key = _normalize_export_key(raw)
    if "comfort" in key:
        return "ComfortZone"
    if key == "reem masri":
        return "Reem Masri"
    if "im klinik" in key:
        return "ilker Manavbaşı"
    if key in {"expert medical", "experts medical"}:
        return "Experts Medical"
    return raw


def _google_export_short_advisor(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    key = _normalize_export_key(raw)
    mapping = {
        "yasin sakrak": "Yasin",
        "havva arslan": "Havva",
        "ege cinar": "Ege",
        "recep cangir": "Recep",
        "riccardo": "Riccardo",
        "eylem": "Eylem",
        "ismail abi": "İsmail Abi",
        "leyla akdemir": "Leyla",
        "jasmin": "Jasmin",
        "suat yildiz": "Suat",
        "iac yasin": "IAC-Yasin",
        "iac ege": "IAC-Ege",
        "iac abdul": "IAC-Abdul",
        "iac halil": "IAC-Halil",
        "iac hulya": "IAC-Hulya",
    }
    return mapping.get(key, raw)


def _google_export_short_hospital(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    key = _normalize_export_key(raw)
    if "orion" in key:
        return "Orion"
    if "avrasya" in key:
        return "Avrasya"
    return raw


def _resolve_google_calendar_id_for_export(item: Appointment) -> str:
    try:
        return resolve_export_calendar_id(
            agency=item.agency,
            hospital=item.hospital,
            procedure=item.procedure,
            transfer=item.transfer,
            appointment_type=item.appointment_type,
            patient_advisor=item.patient_advisor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _google_export_location(item: Appointment, *, suppress_advisor: bool) -> str:
    parts: list[str] = []
    agency = _google_export_short_agency(item.agency)
    advisor = _google_export_short_advisor(item.patient_advisor)
    hospital = _google_export_short_hospital(item.hospital)
    if agency:
        parts.append(agency)
    if advisor and not suppress_advisor:
        parts.append(advisor)
    if hospital:
        parts.append(hospital)
    return " | ".join(parts)


def _google_export_description(item: Appointment, *, actor: User) -> str:
    suppress_agency_fields = _normalize_export_key(item.agency) in _GOOGLE_EXPORT_AGENCY_SUPPRESS_FIELDS
    creator_name = _effective_creator_name(item, actor)
    lines: list[str] = []

    def add_line(label: str, value: Any, *, allow_empty: bool = False) -> None:
        text = "" if value is None else str(value).strip()
        if not text and not allow_empty:
            return
        lines.append(f"{label}: {text}")

    add_line("Hasta", item.patient_name)
    add_line("Telefon", item.phone)
    add_line("Randevu Türü", item.appointment_type)
    add_line("İşlem", item.procedure)
    add_line("Hastane", item.hospital)
    add_line("Acenta", item.agency)
    if not suppress_agency_fields:
        add_line("Hasta Danışmanı", item.patient_advisor)
        add_line("Tercüman", item.interpreter)
        add_line("Otel", item.hotel)
        add_line("Transfer", item.transfer)
    add_line("Randevu Tarihi", _format_google_export_short_dt(item.scheduled_at))
    add_line("Kapora", int(item.deposit) if float(item.deposit).is_integer() else item.deposit)
    add_line("Durum", item.status)
    add_line("Maliyet", int(item.cost) if float(item.cost).is_integer() else item.cost)
    add_line("Ödeme Durumu", item.payment_status)
    add_line("Oluşturan", creator_name)
    add_line("Kayıt Tarihi", _format_google_export_short_dt(item.created_at))
    note = (item.note or "").strip()
    if note and suppress_agency_fields:
        hidden_line_prefixes = (
            "hasta danismani",
            "tercuman",
            "otel",
            "transfer",
        )
        kept_lines: list[str] = []
        for raw_line in note.splitlines():
            line = (raw_line or "").strip()
            if not line:
                kept_lines.append(raw_line)
                continue
            normalized_line = _normalize_export_key(line)
            if any(normalized_line.startswith(prefix) for prefix in hidden_line_prefixes):
                continue
            kept_lines.append(raw_line)
        note = "\n".join(kept_lines).strip()
    if note:
        add_line("Not", note)
    return "\n".join(lines)


def _google_export_private_metadata(item: Appointment, *, actor: User) -> dict[str, str]:
    suppress_agency_fields = _normalize_export_key(item.agency) in _GOOGLE_EXPORT_AGENCY_SUPPRESS_FIELDS
    creator_name = _effective_creator_name(item, actor)
    return {
        "patient_name": (item.patient_name or "").strip(),
        "phone": (item.phone or "").strip(),
        "hospital": (item.hospital or "").strip(),
        "appointment_type": (item.appointment_type or "").strip(),
        "procedure": (item.procedure or "").strip(),
        "agency": (item.agency or "").strip(),
        "patient_advisor": "" if suppress_agency_fields else (item.patient_advisor or "").strip(),
        "interpreter": "" if suppress_agency_fields else (item.interpreter or "").strip(),
        "hotel": "" if suppress_agency_fields else (item.hotel or "").strip(),
        "transfer": "" if suppress_agency_fields else (item.transfer or "").strip(),
        "scheduled_at": _to_google_dt(item.scheduled_at),
        "deposit": str(item.deposit),
        "status": (item.status or "").strip(),
        "cost": str(item.cost),
        "payment_status": (item.payment_status or "").strip(),
        "created_by_name": creator_name,
        "created_at": _to_google_dt(item.created_at),
        "local_appointment_id": item.id,
        "google_sync_source": "google_app_created",
    }


def _google_export_body(item: Appointment, *, actor: User) -> dict[str, Any]:
    suppress_agency_fields = _normalize_export_key(item.agency) in _GOOGLE_EXPORT_AGENCY_SUPPRESS_FIELDS
    start = item.scheduled_at
    end = _google_export_end_datetime(item)
    timezone_name = (settings.google_calendar_timezone or "Europe/Istanbul").strip() or "Europe/Istanbul"
    return {
        "summary": _google_export_summary(item),
        "location": _google_export_location(item, suppress_advisor=suppress_agency_fields) or None,
        "description": _google_export_description(item, actor=actor),
        "start": {"dateTime": _to_google_dt(start), "timeZone": timezone_name},
        "end": {"dateTime": _to_google_dt(end), "timeZone": timezone_name},
        "extendedProperties": {
            "private": _google_export_private_metadata(item, actor=actor),
        },
    }


def _google_calendar_service(*, read_only: bool = True):
    key_path_raw = (settings.google_calendar_service_account_json_path or "").strip()
    if not key_path_raw:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Google Calendar service account yolu ayarlı değil",
        )
    key_path = Path(key_path_raw).expanduser()
    if not key_path.exists():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Google Calendar service account dosyası bulunamadı",
        )
    try:
        import httplib2
        from google_auth_httplib2 import AuthorizedHttp
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                "Google Calendar paketleri kurulu değil "
                "(google-auth, google-api-python-client, google-auth-httplib2)"
            ),
        ) from exc

    scopes = [
        "https://www.googleapis.com/auth/calendar.readonly"
        if read_only
        else "https://www.googleapis.com/auth/calendar"
    ]
    creds = service_account.Credentials.from_service_account_file(str(key_path), scopes=scopes)
    authorized_http = AuthorizedHttp(creds, http=httplib2.Http(timeout=12))
    return build("calendar", "v3", http=authorized_http, cache_discovery=False)


def _google_local_writes_enabled() -> bool:
    return bool(getattr(settings, "google_calendar_local_writes_enabled", False))


def _to_google_dt(value: datetime) -> str:
    if value.tzinfo is None:
        # App stores naive timestamps as local clinic time (Europe/Istanbul).
        value = value.replace(tzinfo=timezone(timedelta(hours=3)))
    return value.isoformat()


def _google_event_start_to_local_naive(start_obj: Any) -> datetime | None:
    if not isinstance(start_obj, dict):
        return None
    raw_datetime = str(start_obj.get("dateTime") or "").strip()
    if raw_datetime:
        try:
            parsed = datetime.fromisoformat(raw_datetime.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone(timedelta(hours=3))).replace(
                tzinfo=None
            )
        return parsed
    raw_date = str(start_obj.get("date") or "").strip()
    if raw_date:
        try:
            parsed_date = date.fromisoformat(raw_date)
        except ValueError:
            return None
        return datetime.combine(parsed_date, time.min)
    return None


def _google_event_ical_uid(event: dict[str, Any]) -> str:
    return str(event.get("iCalUID") or "").strip()


def _google_event_original_start_key(event: dict[str, Any]) -> str:
    original_start = _google_event_start_to_local_naive(event.get("originalStartTime"))
    if original_start is not None:
        return original_start.isoformat()
    start_value = _google_event_start_to_local_naive(event.get("start"))
    if start_value is not None:
        return start_value.isoformat()
    return ""


def _google_identity_key(ical_uid: str, original_start_key: str) -> str:
    uid = (ical_uid or "").strip().casefold()
    if not uid:
        return ""
    start_key = (original_start_key or "").strip()
    if start_key:
        return f"{uid}|{start_key}"
    return uid


def _google_event_signature(event: dict[str, Any]) -> str:
    signature_payload = {
        "status": str(event.get("status") or ""),
        "summary": str(event.get("summary") or ""),
        "description": str(event.get("description") or ""),
        "location": str(event.get("location") or ""),
        "updated": str(event.get("updated") or ""),
        "start": event.get("start") or {},
        "end": event.get("end") or {},
    }
    raw = json.dumps(signature_payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _parse_google_datetime(value: str) -> datetime | None:
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _expand_google_calendar_id(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    if raw.endswith("@g"):
        return f"{raw[:-2]}@group.calendar.google.com"
    if raw.endswith("@m"):
        return f"{raw[:-2]}@gmail.com"
    return raw


def _extract_google_ref_from_note(note: str) -> tuple[str, str] | None:
    match = _GOOGLE_EVENT_URL_RE.search(note or "")
    if not match:
        return None
    url = match.group(0).strip()
    try:
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        eid_values = query.get("eid") or []
        if not eid_values:
            return None
        eid = unquote(str(eid_values[0]))
        padded = eid + ("=" * (-len(eid) % 4))
        decoded = base64.urlsafe_b64decode(padded.encode("utf-8")).decode(
            "utf-8",
            errors="ignore",
        )
        parts = decoded.split(" ", 1)
        if len(parts) != 2:
            return None
        event_id = parts[0].strip()
        calendar_id = _expand_google_calendar_id(parts[1].strip())
        if not event_id or not calendar_id:
            return None
        return calendar_id, event_id
    except Exception:
        return None


def _normalize_google_summary_key(value: str | None) -> str:
    key = _normalize_export_key(value)
    key = re.sub(r"[^a-z0-9]+", " ", key).strip()
    return " ".join(key.split())


def _google_starts_with_short_type_code(value: str | None, code: str) -> bool:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return False
    normalized_code = (code or "").strip().lower()
    if normalized_code == "m":
        token_pattern = r"m(?:[234])?"
    elif normalized_code in {"u", "k"}:
        token_pattern = re.escape(normalized_code)
    else:
        token_pattern = re.escape(normalized_code)
    return (
        re.match(
            rf"^(?:\d{{1,2}}\s+\d{{2}}\s+)?{token_pattern}(?: |$)",
            normalized,
            flags=re.IGNORECASE,
        )
        is not None
    )


def _strip_google_short_type_code(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return re.sub(
        r"^(?:m(?:[234])?|u|k)(?:(?=[\s\-.:]|$))[\s\-.:]*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()


def _google_has_flight_code(value: str | None) -> bool:
    raw = (value or "").strip().upper()
    if not raw:
        return False
    return (
        re.search(
            r"(?:^|[^A-Z0-9])(?:TK|PC|VF|XQ|AJ)\s*\d{2,4}(?:[^A-Z0-9]|$)",
            raw,
        )
        is not None
    )


def _google_extract_phone_from_text(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    for match in re.finditer(r"\+?\d[\d\s()\-]{6,}\d", raw):
        candidate = " ".join((match.group(0) or "").split())
        if _looks_like_google_phone(candidate):
            return candidate
    return ""


def _google_collect_liposuction_regions(value: str | None) -> list[str]:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return []

    region_patterns: list[tuple[str, str]] = [
        ("Tek Meme", r"\btek\s*meme\b"),
        ("Tüm Bacak", r"\btum\s*bacak\b|\btumbacak\b"),
        ("Üst Bacak", r"\bust\s*bacak\b|\bustbacak\b|\bbacakustu\b|\buylukustu\b"),
        ("Ön Bacak", r"\bon\s*bacak\b|\bonbacak\b"),
        ("Uyluk Çevresi", r"\buyluk\s*cevresi\b|\buylukcevresi\b"),
        ("Uyluk Arkası", r"\buyluk\s*arkasi\b|\buylukarkasi\b"),
        ("Uyluk İçi", r"\buyluk\s*ici\b|\buylukici\b"),
        ("Bacak İçi", r"\bbacak\s*ici\b|\bbacakici\b"),
        ("Diz İçi", r"\bdiz\s*ici\b|\bdizici\b|\bdizci\b"),
        ("Baldır", r"\bbaldir\b"),
        ("Karın", r"\bkarin\b"),
        ("Bel", r"\bbel\b"),
        ("Sırt", r"\bsirt\b"),
        ("Kol", r"\bkol\b|\bkollar\b"),
        ("Basen", r"\bbasen\b"),
        ("Uyluk", r"\buyluk\b"),
        ("Meme", r"(?<!tek )\bmeme\b"),
        ("Popo", r"\bpopo\b"),
        ("Pubis", r"\bpubis\b"),
        ("Gıdı", r"\bgidi\b"),
        ("Jinekomasti", r"\bjinekomasti\b"),
    ]

    hits: list[tuple[int, str]] = []
    for label, pattern in region_patterns:
        match = re.search(pattern, normalized, flags=re.IGNORECASE)
        if match is None:
            continue
        hits.append((match.start(), label))

    hits.sort(key=lambda item: item[0])
    regions: list[str] = []
    seen: set[str] = set()
    for _, label in hits:
        key = _normalize_google_summary_key(label)
        if key in seen:
            continue
        seen.add(key)
        regions.append(label)
    return regions


def _google_infer_liposuction_label(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw:
        return None

    normalized = _normalize_google_summary_key(raw)
    is_lipo_style = (
        "yag alinmasi" in normalized
        or "liposuction" in normalized
        or re.search(r"(^| )lipo( |$)", normalized) is not None
    )
    if not is_lipo_style:
        return None

    regions: list[str] = []
    seen_regions: set[str] = set()
    for chunk in re.findall(r"\(([^)]*)\)", raw):
        for region in _google_collect_liposuction_regions(chunk):
            key = _normalize_google_summary_key(region)
            if key in seen_regions:
                continue
            seen_regions.add(key)
            regions.append(region)

    if not regions:
        for region in _google_collect_liposuction_regions(raw):
            key = _normalize_google_summary_key(region)
            if key in seen_regions:
                continue
            seen_regions.add(key)
            regions.append(region)

    area_match = re.search(
        r"yag\s*alinmasi(?:\s*rev\.?)?\s*(\d+\s*alan|tek\s*alan)\b",
        normalized,
        flags=re.IGNORECASE,
    )
    area_label = ""
    if area_match is not None:
        token = _normalize_google_summary_key(area_match.group(1))
        if token:
            if token.startswith("tek"):
                area_label = "Tek Alan"
            else:
                token_parts = token.split()
                if token_parts and token_parts[0].isdigit():
                    area_label = f"{token_parts[0]} Alan"

    is_revision = (
        re.search(r"(^| )rev(izyon)?( |$)", normalized, flags=re.IGNORECASE) is not None
        or "revision" in normalized
    )

    if len(regions) == 1 and _normalize_google_summary_key(regions[0]) == "jinekomasti":
        return "Jinekomasti(Gynecomasty)"

    label = "Liposuction"
    if regions:
        label += f" ({', '.join(regions)})"
    elif area_label:
        label += f" ({area_label})"
    if is_revision:
        label += " (Revizyon)"
    return label


def _google_collect_inferred_procedures(value: str | None) -> list[str]:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return []

    results: list[str] = []
    seen: set[str] = set()

    def add_if(condition: bool, label: str) -> None:
        if not condition:
            return
        key = _normalize_google_summary_key(label)
        if not key or key in seen:
            return
        seen.add(key)
        results.append(label)

    inferred_liposuction = _google_infer_liposuction_label(value)
    has_explicit_liposuction = bool(inferred_liposuction)
    if inferred_liposuction:
        add_if(True, inferred_liposuction)

    add_if(
        normalized in {"sac ekimi", "sac ekim", "hair transplant", "fue", "dhi"}
        or normalized.startswith("fue sac")
        or normalized.startswith("dhi sac"),
        "Saç Ekimi",
    )
    add_if(
        "tipplasty" in normalized
        or "tip plasty" in normalized
        or ("burun ucu" in normalized and ("estetik" in normalized or "estetigi" in normalized)),
        "Burun Ucu Estetiği(Tipplasty)",
    )
    has_rhinoplasty_token = (
        "rhinoplasty" in normalized
        or "rinoplasti" in normalized
        or "rhino" in normalized
        or "rino" in normalized
        or re.search(r"(^| )rhi( |$)", normalized) is not None
        or "burun kanat" in normalized
    )
    has_rhinoplasty_revision = has_rhinoplasty_token and (
        " rev" in normalized
        or "revizyon" in normalized
        or "revision" in normalized
        or "seconder" in normalized
        or "secondary" in normalized
    )
    add_if(has_rhinoplasty_revision, "Rinoplasti(Burun Estetiği) (Revizyon)")
    add_if(
        has_rhinoplasty_token and not has_rhinoplasty_revision,
        "Rinoplasti(Burun Estetiği)",
    )
    add_if(
        "septoplasty" in normalized or "septoplasti" in normalized,
        "Septoplasty",
    )
    add_if(
        "abdominoplasti" in normalized
        or "abdominoplasty" in normalized
        or "tummy tuck" in normalized
        or "karin germe" in normalized
        or re.search(r"(^| )karin g( |$)", normalized) is not None
        or re.search(r"(^| )k germe( |$)", normalized) is not None,
        "Abdominoplasti",
    )
    add_if(
        "boyun germe" in normalized
        or re.search(r"(^| )boyun g( |$)", normalized) is not None,
        "Boyun germe",
    )
    add_if(
        "kol germe" in normalized
        or "brakioplasti" in normalized
        or "brachioplasty" in normalized,
        "Brakioplasti (Kol germe)",
    )
    add_if(
        "sirt germe" in normalized
        or "torsoplasty" in normalized
        or re.search(r"(^| )torso( |$)", normalized) is not None,
        "Sırt Germe(Torsoplasty)",
    )
    add_if(
        "orta yuz" in normalized
        or "midface" in normalized,
        "Orta yüz germe",
    )
    has_single_side_temple_lift = "tek tarafli sakak germe" in normalized
    add_if(has_single_side_temple_lift, "Tek Taraflı Şakak Germe")
    add_if(
        (
            "sakak germe" in normalized
            or re.search(r"(^| )saka g( |$)", normalized) is not None
            or "temporal lift" in normalized
        )
        and not has_single_side_temple_lift,
        "Şakak germe",
    )
    add_if(
        (
            "mastopexy" in normalized
            or "mastopeksi" in normalized
            or "masto" in normalized
            or ("diklestirme" in normalized and "meme" in normalized)
        )
        and "popo" not in normalized,
        "Meme Dikleştirme(Mastopexy)",
    )
    add_if(
        "meme protez" in normalized
        or re.search(r"(^| )meme prt( |$)", normalized) is not None
        or ("meme" in normalized and "implant" in normalized),
        "Meme Protez",
    )
    add_if(
        ("masto" in normalized or "mastopeksi" in normalized or "mastopexy" in normalized)
        and ("protez" in normalized or "implant" in normalized),
        "Meme Protez",
    )
    add_if(
        not has_explicit_liposuction
        and (
            "jinekomasti" in normalized
            or "gynecomastia" in normalized
            or "gynecomasty" in normalized
            or "ginocomastia" in normalized
        ),
        "Jinekomasti(Gynecomasty)",
    )
    add_if(
        "j plasma" in normalized
        or "jplasma" in normalized
        or "j plazma" in normalized
        or "jplazma" in normalized
        or "jpasma" in normalized,
        "J-Plasma",
    )
    add_if("seroma" in normalized and "bosalt" in normalized, "Seroma Boşaltılması")
    add_if("hematom" in normalized and "bosalt" in normalized, "Hematom Boşaltılması")
    add_if("radyofrekans" in normalized, "Radyofrekans")
    add_if("konka" in normalized and "koter" in normalized, "Konka Koterizasyon")
    add_if("buruna dikis" in normalized, "Buruna Dikiş Atılması")
    add_if("boyuna dikis" in normalized, "Boyuna Dikiş Atılması")
    add_if("memeye dikis" in normalized, "Memeye Dikiş Atılması")
    add_if(
        "aqua peeling" in normalized and "bosalt" in normalized,
        "Aqua Peeling Boşaltılması",
    )
    add_if(
        "popoya aquapeeling" in normalized
        or ("popo" in normalized and "aquapeeling" in normalized),
        "Popoya Aquapeeling",
    )
    add_if("bacak protez" in normalized and "cikar" in normalized, "Bacak Protez Çıkarılması")
    add_if(
        "karinda skar rev" in normalized or "karin skar rev" in normalized,
        "Skar revizyon(Karın)",
    )
    add_if(
        "uylukta skar rev" in normalized or "uyluk skar rev" in normalized,
        "Skar revizyon(Uyluk)",
    )
    add_if(
        "ab etching" in normalized
        or "abdominal etching" in normalized
        or "six pack" in normalized,
        "Six-pack liposuction",
    )
    add_if(re.search(r"(^| )prp( |$)", normalized) is not None, "PRP")
    add_if("jawline" in normalized, "Jawline dolgusu")
    add_if("seconder popoya yag enj" in normalized, "Brezilya Popo Estetiği (BBL)")
    add_if(
        "yuze yag enj" in normalized
        or "yuz yag enj" in normalized
        or "yuz yag enjeksiyonu" in normalized
        or "yuze yag enjeksiyonu" in normalized,
        "Yüze Yağ Enjeksiyonu",
    )
    add_if(
        ("yag enjeksiyon" in normalized or "yag enj" in normalized)
        and "popo" not in normalized
        and "yuz" not in normalized
        and "yuze" not in normalized
        and "meme" not in normalized,
        "Yağ enjeksiyonu",
    )
    add_if(
        "otoplasti" in normalized
        or "otoplasty" in normalized
        or "kepce kulak" in normalized,
        "Otoplasti (Kepçe kulak estetiği)",
    )
    add_if(
        "bbl" in normalized
        or (
            not has_explicit_liposuction
            and "popo" in normalized
            and "yag" in normalized
        ),
        "Brezilya Popo Estetiği (BBL)",
    )
    add_if(
        "popo diklestirme" in normalized
        or "popo germe" in normalized
        or "butt lift" in normalized,
        "Popo Germe",
    )
    has_submental_lipo = (
        ("gidi" in normalized and ("lipo" in normalized or "liposuction" in normalized))
        or ("submental" in normalized and "lipo" in normalized)
    )
    add_if(has_submental_lipo and not has_explicit_liposuction, "Liposuction (Gıdı)")
    add_if(
        ("lipo" in normalized or "liposuction" in normalized)
        and not has_submental_lipo
        and not has_explicit_liposuction,
        "Liposuction",
    )

    return results


def _split_google_procedure_items(value: str | None) -> list[str]:
    return [
        part.strip()
        for part in re.split(r"[,;/\n]+", (value or "").strip())
        if part.strip()
    ]


def _merge_google_procedure_values(primary: str | None, secondary: str | None) -> str:
    merged: list[str] = []
    seen: set[str] = set()
    for part in _split_google_procedure_items(primary) + _split_google_procedure_items(
        secondary
    ):
        key = _normalize_google_summary_key(part)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(part)
    return ", ".join(merged).strip()


def _google_transfer_procedure_label(*texts: str | None) -> str:
    normalized = " ".join(_normalize_google_summary_key(item) for item in texts if item)
    if "gelis" in normalized:
        return "Transfer (Geliş)"
    if "gidis" in normalized:
        return "Transfer (Gidiş)"
    return "Transfer"


def _google_transfer_note_lines(*, summary: str | None, location: str | None) -> list[str]:
    combined = " ".join(part for part in [summary or "", location or ""] if part).strip()
    if not combined:
        return []
    normalized = _normalize_google_summary_key(combined)
    if "transfer" not in normalized and not _google_has_flight_code(combined):
        return []

    lines: list[str] = []
    if "gelis" in normalized:
        lines.append("Transfer türü: Geliş")
    elif "gidis" in normalized:
        lines.append("Transfer türü: Gidiş")

    flight_codes = [
        "".join((m.group(0) or "").split())
        for m in re.finditer(
            r"(?:^|[^A-Za-z0-9])((?:TK|PC|VF|XQ|AJ)\s*\d{2,4})(?:[^A-Za-z0-9]|$)",
            combined,
            flags=re.IGNORECASE,
        )
    ]
    if flight_codes:
        deduped: list[str] = []
        seen_codes: set[str] = set()
        for code in flight_codes:
            upper = code.upper()
            if upper in seen_codes:
                continue
            seen_codes.add(upper)
            deduped.append(upper)
        lines.append(f"Uçuş: {', '.join(deduped)}")

    time_match = re.search(r"\b([01]?\d|2[0-3])[:.][0-5]\d\b", combined)
    if time_match is not None:
        lines.append(f"Saat: {(time_match.group(0) or '').replace('.', ':')}")

    cleaned_summary = re.sub(
        r"^\d{1,2}[.:]\d{2}\s*[-–]\s*",
        "",
        (summary or "").strip(),
        flags=re.IGNORECASE,
    )
    tail_match = re.match(
        r"^transfer(?:\s*\((?:geli[sş]|gidi[sş])\))?[\s\.\-:]*",
        cleaned_summary,
        flags=re.IGNORECASE,
    )
    if tail_match is not None:
        tail = cleaned_summary[tail_match.end() :].strip(" .,-")
        if tail:
            lines.append(f"Transfer detay: {tail}")

    return lines


def _google_summary_prefix_looks_like_appointment_label(prefix: str) -> bool:
    normalized = _normalize_google_summary_key(prefix)
    if not normalized:
        return False
    exact_labels = {
        "op",
        "kontrol",
        "muayene",
        "pansuman",
        "lokal",
        "dolgu",
        "botox",
        "dolgu botoks",
        "ameliyat oncesi muayene",
        "ameliyat sonrasi muayene",
        "transfer",
        "m",
        "u",
        "k",
    }
    if normalized in exact_labels:
        return True
    if re.match(r"^(?:m(?:[234])?|u|k)(?: |$)", normalized, flags=re.IGNORECASE):
        return True
    for label in (
        "op",
        "kontrol",
        "muayene",
        "pansuman",
        "lokal",
        "dolgu",
        "botox",
        "ameliyat oncesi muayene",
        "ameliyat sonrasi muayene",
        "transfer",
    ):
        if normalized.startswith(f"{label} "):
            return True
    return False


def _google_summary_has_operation_prefix(value: str | None) -> bool:
    raw = " ".join((value or "").split()).strip()
    if not raw:
        return False
    raw = _strip_google_cancelled_prefix(raw)
    raw = re.sub(r"^\d{1,2}[.:]\d{2}\s*[-–]\s*", "", raw, flags=re.IGNORECASE).strip()
    if not raw:
        return False
    return re.match(r"^op(?:[\s\.\-]|$)", raw, flags=re.IGNORECASE) is not None


def _is_liv_hospital_registry_item(
    registry_item: GoogleCalendarRegistryItem | None,
) -> bool:
    if registry_item is None:
        return False
    summary_key = _normalize_google_summary_key(registry_item.summary or "")
    hospital_key = _normalize_google_hospital_compare_key(
        registry_item.default_hospital or ""
    )
    return "liv hospital" in summary_key or "liv hospital" in hospital_key


def _strip_google_cancelled_prefix(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"^[iIİı]ptal(?:[\s\.\-:]+)?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"^\d{1,2}\.\d{1,2}\.\d{2,4}\.?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"^[\s\.\-:]+", "", text)
    return text.strip()


def _looks_like_google_phone(value: str | None) -> bool:
    candidate = (value or "").strip()
    if not candidate:
        return False
    if re.match(r"^\+?[0-9][0-9\s()\-]{6,}$", candidate) is None:
        return False
    digits_only = re.sub(r"\D", "", candidate)
    return len(digits_only) >= 7


def _extract_google_labeled_value(line: str, *, labels: tuple[str, ...]) -> str | None:
    escaped_labels = "|".join(re.escape(label) for label in labels)
    match = re.match(
        rf"^\s*(?:{escaped_labels})\s*[\.:\-]?\s*(.+?)\s*$",
        line or "",
        flags=re.IGNORECASE,
    )
    value = (match.group(1).strip() if match else "")
    return value or None


def _normalize_google_hospital_compare_key(value: str | None) -> str:
    key = _normalize_export_key(value)
    if "orion" in key:
        return "orion"
    if "avrasya" in key:
        return "avrasya"
    return key


def _replace_google_labeled_value(
    description: str | None,
    *,
    labels: tuple[str, ...],
    canonical_label: str,
    value: str | None,
) -> tuple[str, bool]:
    text = (description or "").strip()
    next_value = (value or "").strip()
    if not text or not next_value:
        return text, False

    lines = text.splitlines()
    hospital_label = "hastane" in {_normalize_export_key(label) for label in labels}
    for idx, raw_line in enumerate(lines):
        current_value = _extract_google_labeled_value(raw_line, labels=labels)
        if current_value is None:
            continue
        if hospital_label:
            current_key = _normalize_google_hospital_compare_key(current_value)
            next_key = _normalize_google_hospital_compare_key(next_value)
        else:
            current_key = _normalize_export_key(current_value)
            next_key = _normalize_export_key(next_value)
        if current_key == next_key:
            return text, False
        lines[idx] = f"{canonical_label}: {next_value}"
        return "\n".join(lines).strip(), True

    return text, False


def _google_parse_description_labels(description: str | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    text = (description or "").strip()
    if not text:
        return parsed

    for raw_line in re.split(r"[\r\n]+", text):
        line = (raw_line or "").strip()
        if not line:
            continue

        if "patient_name" not in parsed:
            value = _extract_google_labeled_value(line, labels=("hasta",))
            if value:
                parsed["patient_name"] = value
                continue
        if "phone" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=("telefon", "phone", "tel"),
            )
            if value and _looks_like_google_phone(value):
                parsed["phone"] = " ".join(value.split())
                continue
        if "appointment_type" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=("randevu türü", "randevu turu", "tur", "tür"),
            )
            if value:
                parsed["appointment_type"] = value
                continue
        if "procedure" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=("işlem", "islem", "ameliyat", "procedure", "prosedur"),
            )
            if value:
                parsed["procedure"] = value
                continue
        if "hospital" not in parsed:
            value = _extract_google_labeled_value(line, labels=("hastane",))
            if value:
                parsed["hospital"] = value
                continue
        if "agency" not in parsed:
            value = _extract_google_labeled_value(line, labels=("acenta", "agency"))
            if value:
                parsed["agency"] = value
                continue
        if "patient_advisor" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=(
                    "hasta danışmanı",
                    "hasta danismani",
                    "danışman",
                    "danisman",
                ),
            )
            if value:
                parsed["patient_advisor"] = value
                continue
        if "interpreter" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=("tercüman", "tercuman"),
            )
            if value:
                parsed["interpreter"] = value
                continue
        if "hotel" not in parsed:
            value = _extract_google_labeled_value(line, labels=("otel", "hotel"))
            if value:
                parsed["hotel"] = value
                continue
        if "transfer" not in parsed:
            value = _extract_google_labeled_value(line, labels=("transfer",))
            if value:
                parsed["transfer"] = value
                continue
        if "status" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=("durum", "status"),
            )
            if value:
                parsed["status"] = value
                continue

    if "procedure" not in parsed:
        inferred = _google_collect_inferred_procedures(text)
        if inferred:
            parsed["procedure"] = ", ".join(inferred)

    return parsed


def _google_location_extra_note_lines(location: str | None) -> list[str]:
    raw = (location or "").strip()
    if not raw:
        return []

    known_tokens = (
        "orion",
        "avrasya",
        "balat",
        "istanbul estetik merkezi",
        "istanbul aesthetic center",
        "liv hospital",
        "comfortzone",
        "comfort zone",
        "reem masri",
        "im klinik",
        "ilker manavbasi",
        "dr expert",
        "expert medical",
        "experts medical",
        "esra gulhan",
        "gokhan bircan",
        "melike ocal",
        "spectra",
        "recep",
        "havva",
        "yasin",
        "ege",
        "riccardo",
        "eylem",
        "ismail abi",
        "yasemin",
        "transfer",
        "gelis",
        "gidis",
    )

    lines: list[str] = []
    seen: set[str] = set()
    chunks = [part.strip() for part in re.split(r"[,;/\n]+", raw) if part.strip()]
    for chunk in chunks:
        normalized = _normalize_google_summary_key(chunk)
        if not normalized:
            continue
        if len(normalized) < 3:
            continue
        if _looks_like_google_phone(chunk):
            continue
        if _google_has_flight_code(chunk):
            continue
        if _google_starts_with_short_type_code(chunk, "m"):
            continue
        if _google_starts_with_short_type_code(chunk, "u"):
            continue
        if _google_starts_with_short_type_code(chunk, "k"):
            continue
        if _google_collect_inferred_procedures(chunk):
            continue
        if any(token in normalized for token in known_tokens):
            continue
        if normalized in {"yok", "none", "n a"}:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        lines.append(f"Konum notu: {chunk}")
    return lines


def _google_parse_location_fields(location: str | None) -> dict[str, str]:
    raw = (location or "").strip()
    if not raw:
        return {}

    normalized = _normalize_google_summary_key(raw)
    if not normalized:
        return {}

    parsed: dict[str, str] = {}

    if (
        "dr expert" in normalized
        or "drexpert" in normalized
        or "expert medical" in normalized
        or "experts medical" in normalized
    ):
        parsed["agency"] = "Experts Medical"
    elif "reem masri" in normalized:
        parsed["agency"] = "Reem Masri"
    elif re.search(r"(^| )reem( |$)", normalized):
        parsed["agency"] = "Reem Masri"
    elif re.search(r"(^| )engin( |$)", normalized):
        parsed["agency"] = "Comfort Zone Surgery İstanbul"
    elif "comfortzone" in normalized or "comfort zone" in normalized:
        parsed["agency"] = "Comfort Zone Surgery İstanbul"
    elif (
        "im klinik" in normalized
        or normalized == "klinik"
        or "ilker manavbasi" in normalized
        or re.search(r"(^| )im( |$)", normalized)
    ):
        parsed["agency"] = "IM Klinik"
    elif "recep cangir" in normalized:
        parsed["agency"] = "IM Klinik"
    elif "esra gulhan" in normalized:
        parsed["agency"] = "Esra Gülhan"
    elif "gokhan bircan" in normalized:
        parsed["agency"] = "Gökhan Bircan"
    elif "melike ocal" in normalized:
        parsed["agency"] = "Melike Ocal"
    elif "spectra" in normalized:
        parsed["agency"] = "Spectra"

    if re.search(r"(^| )recep( |$)", normalized):
        parsed["patient_advisor"] = "Recep Cangır"
    elif re.search(r"(^| )havva( |$)", normalized):
        parsed["patient_advisor"] = "Havva Arslan"
    elif re.search(r"(^| )yasin( |$)", normalized):
        parsed["patient_advisor"] = "Yasin Şakrak"
    elif re.search(r"(^| )ege( |$)", normalized):
        parsed["patient_advisor"] = "Ege Çınar"
    elif re.search(r"(^| )riccardo( |$)", normalized):
        parsed["patient_advisor"] = "Riccardo"
    elif re.search(r"(^| )eylem( |$)", normalized):
        parsed["patient_advisor"] = "Eylem"
    elif "ismail abi" in normalized:
        parsed["patient_advisor"] = "İsmail Abi"
    elif re.search(r"(^| )yasemin( |$)", normalized):
        parsed["patient_advisor"] = "Yasemin"
    elif re.search(r"(^| )ym( |$)", normalized):
        parsed["patient_advisor"] = "Yasemin"
    elif "leyla akdemir" in normalized:
        parsed["patient_advisor"] = "Leyla Akdemir"
    elif re.search(r"(^| )jasmin( |$)", normalized):
        parsed["patient_advisor"] = "Jasmin"
    elif "suat yildiz" in normalized:
        parsed["patient_advisor"] = "Suat Yıldız"
    elif "iac yasin" in normalized:
        parsed["patient_advisor"] = "IAC-Yasin"
    elif "iac ege" in normalized:
        parsed["patient_advisor"] = "IAC-Ege"
    elif "iac abdul" in normalized:
        parsed["patient_advisor"] = "IAC-Abdul"
    elif "iac halil" in normalized:
        parsed["patient_advisor"] = "IAC-Halil"
    elif "iac hulya" in normalized:
        parsed["patient_advisor"] = "IAC-Hulya"

    if "orion" in normalized:
        parsed["hospital"] = "Özel Orion Cerrahi Tıp merkezi"
    elif "avrasya" in normalized:
        parsed["hospital"] = "Avrasya Hastanesi Gaziosmanpaşa"
    elif "balat h" in normalized or "balat hastanesi" in normalized:
        parsed["hospital"] = "Balat Hastanesi"
    elif "istanbul estetik merkezi" in normalized or "istanbul aesthetic center" in normalized:
        parsed["hospital"] = "İstanbul Aesthetic Center"
    elif re.search(r"(^| )iac( |$)", normalized):
        parsed["hospital"] = "İstanbul Aesthetic Center"
    elif "liv hospital" in normalized:
        parsed["hospital"] = "Liv Hospital"

    if (
        "transfer" in normalized
        or "gelis" in normalized
        or "gidis" in normalized
        or _google_has_flight_code(raw)
    ):
        parsed["transfer"] = "Transfer Takvimi"
        parsed["appointment_type"] = "transfer"

    phone = _google_extract_phone_from_text(raw)
    if phone:
        parsed["phone"] = phone

    inferred_procedure_list = _google_collect_inferred_procedures(raw)
    if inferred_procedure_list:
        parsed["procedure"] = ", ".join(inferred_procedure_list)

    return parsed


def _default_doctor_for_google_import(db: Session) -> str:
    latest_appointment = (
        db.query(Appointment.doctor)
        .filter(Appointment.doctor != "")
        .order_by(Appointment.created_at.desc())
        .first()
    )
    if latest_appointment:
        value = (latest_appointment[0] or "").strip()
        if value:
            return value

    doctor_user = (
        db.query(User.doctor_name)
        .filter(User.doctor_name != "")
        .order_by(User.id.asc())
        .first()
    )
    if doctor_user:
        value = (doctor_user[0] or "").strip()
        if value:
            return value

    return "Dr.Yurdakul İlker Manavbaşı"


def _google_import_note_from_event(
    event: dict[str, Any],
    *,
    extra_lines: list[str] | None = None,
) -> str:
    lines: list[str] = ["Google Calendar import"]
    location = str(event.get("location") or "").strip()
    if location:
        lines.append(f"Konum: {location}")
    html_link = str(event.get("htmlLink") or "").strip()
    if html_link:
        lines.append(f"Kaynak: {html_link}")
    description = str(event.get("description") or "").strip()
    if description:
        lines.append("")
        lines.append(description)
    if extra_lines:
        cleaned = [line.strip() for line in extra_lines if (line or "").strip()]
        if cleaned:
            lines.append("")
            lines.extend(cleaned)
    return "\n".join(lines).strip()


def _normalize_google_appointment_type(
    value: str | None,
    *,
    fallback: str,
) -> str:
    normalized = _normalize_google_summary_key(value)
    if normalized in {"operation", "consultation", "control", "local", "transfer", "note", "task"}:
        return normalized
    if normalized in {"filler botox", "filler_botox"}:
        return "filler_botox"
    if _google_has_flight_code(value):
        return "transfer"
    if _google_starts_with_short_type_code(value, "m"):
        return "consultation"
    if _google_starts_with_short_type_code(value, "u"):
        return "filler_botox"
    if _google_starts_with_short_type_code(value, "k"):
        return "control"
    no_time = re.sub(r"^\d{1,2}\s+\d{2}\s+", "", normalized).strip()
    if re.search(r"(^| )lokal( |$)", no_time) is not None:
        return "local"
    if (
        no_time.startswith("transfer")
        or " transfer " in f" {no_time} "
        or "gelis" in no_time
        or "gidis" in no_time
    ):
        return "transfer"
    if (
        no_time == "dolgu"
        or no_time.startswith("dolgu ")
        or no_time == "botox"
        or no_time.startswith("botox ")
        or no_time == "dolgu botoks"
        or no_time.startswith("dolgu botoks ")
    ):
        return "filler_botox"
    if " op " in f" {normalized} " or normalized.startswith("op "):
        return "operation"
    if normalized.startswith("op.") or " op." in normalized:
        return "operation"
    if no_time.startswith("kontrol") or no_time.startswith("pansuman"):
        return "control"
    if no_time.startswith("ameliyat oncesi muayene") or no_time.startswith(
        "ameliyat sonrasi muayene"
    ):
        return "consultation"
    if no_time.startswith("muayene"):
        return "consultation"
    if no_time.startswith("transfer"):
        return "transfer"
    if no_time.startswith("lokal"):
        return "local"
    if no_time.startswith("dolgu") or no_time.startswith("botox"):
        return "filler_botox"
    if fallback in {
        "operation",
        "consultation",
        "filler_botox",
        "control",
        "local",
        "transfer",
        "note",
        "task",
    }:
        return fallback
    return "operation"


def _google_extract_patient_name_from_short_code_payload(value: str | None) -> str:
    text = " ".join((value or "").split()).strip()
    if not text:
        return ""
    text = re.sub(r"\+?\d[\d\s()\-]{6,}\d.*$", "", text).strip()
    text = re.sub(
        r"\b(?:saat\s*ver|rand(?:evu)?\.?\s*ver|aranacak|cagir|çağır)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    text = re.sub(r"[!.,;:\-]+$", "", text).strip()
    return " ".join(text.split())


def _normalize_google_status(value: str | None, *, fallback: str) -> str:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return fallback
    if normalized in {"cancelled", "iptal", "iptal edildi"}:
        return "cancelled"
    if normalized in {"completed", "tamamlandi", "tamamlandi."}:
        return "completed"
    if normalized in {"planned", "planlandi", "planlandi.", "beklemede"}:
        return "planned"
    return fallback


def _google_parse_summary_fields(
    summary: str | None,
    *,
    fallback_appointment_type: str,
) -> dict[str, Any]:
    raw = " ".join((summary or "").split()).strip()
    if not raw:
        return {
            "appointment_type": fallback_appointment_type or "operation",
            "patient_name": "",
            "procedure": "",
            "summary_hour": None,
            "summary_minute": None,
        }

    summary_hour: int | None = None
    summary_minute: int | None = None
    time_match = re.match(
        r"^(\d{1,2})[.:](\d{2})\s*[-–]\s*(.+)$",
        raw,
        flags=re.IGNORECASE,
    )
    if time_match:
        hour = int(time_match.group(1))
        minute = int(time_match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            summary_hour = hour
            summary_minute = minute
            raw = (time_match.group(3) or "").strip()

    raw = _strip_google_cancelled_prefix(raw)
    had_short_type_code_prefix = (
        re.match(
            r"^[muk](?:\d+)?(?:(?=[\s\-.:]|$))",
            raw,
            flags=re.IGNORECASE,
        )
        is not None
    )
    appointment_type = _normalize_google_appointment_type(
        raw,
        fallback=fallback_appointment_type or "operation",
    )
    raw = _strip_google_short_type_code(raw)

    patient_name = ""
    procedure = ""
    agency = ""
    parts = [
        _strip_google_cancelled_prefix(part.strip())
        for part in raw.split(".")
        if _strip_google_cancelled_prefix(part.strip())
    ]
    if (
        len(parts) >= 3
        and _google_summary_prefix_looks_like_appointment_label(parts[0])
    ):
        patient_name = parts[1].strip()
        procedure = ". ".join(parts[2:]).strip()
        if appointment_type == "operation":
            normalized_patient = _normalize_google_summary_key(patient_name)
            if normalized_patient == "reem":
                patient_name = ""
                agency = "Reem Masri"
                procedure = re.sub(
                    r"^\s*reem(?:[\s\.\-_:]+)?",
                    "",
                    procedure,
                    flags=re.IGNORECASE,
                ).strip()
            elif normalized_patient in {"engin", "engin bey"}:
                patient_name = ""
                agency = "Comfort Zone Surgery İstanbul"
            elif (
                re.match(
                    r"^aku(?:\s*\+?\s*ozon)?\d*(?: |$)",
                    normalized_patient,
                    flags=re.IGNORECASE,
                )
                is not None
            ):
                patient_name = ""
                procedure = re.sub(
                    r"^\s*reem(?:[\s\.\-_:]+)?",
                    "",
                    procedure,
                    flags=re.IGNORECASE,
                ).strip()
    elif appointment_type == "operation":
        op_match = re.match(
            r"^(?:op[\.\-]?\s*)([^\.]+?)\.\s*(.+)$",
            raw,
            flags=re.IGNORECASE,
        )
        if op_match:
            patient_name_raw = _strip_google_cancelled_prefix(op_match.group(1) or "")
            procedure_raw = _strip_google_cancelled_prefix(op_match.group(2) or "")
            normalized_patient = _normalize_google_summary_key(patient_name_raw)
            if normalized_patient == "reem":
                patient_name = ""
                agency = "Reem Masri"
                procedure = re.sub(
                    r"^\s*reem(?:[\s\.\-_:]+)?",
                    "",
                    procedure_raw,
                    flags=re.IGNORECASE,
                ).strip()
            elif normalized_patient in {"engin", "engin bey"}:
                patient_name = ""
                agency = "Comfort Zone Surgery İstanbul"
                procedure = re.sub(
                    r"^\s*engin(?:\s*bey)?(?:[\s\.\-_:]+)?",
                    "",
                    procedure_raw,
                    flags=re.IGNORECASE,
                ).strip()
            elif (
                re.match(
                    r"^aku(?:\s*\+?\s*ozon)?\d*(?: |$)",
                    normalized_patient,
                    flags=re.IGNORECASE,
                )
                is not None
            ):
                patient_name = ""
                procedure = re.sub(
                    r"^\s*reem(?:[\s\.\-_:]+)?",
                    "",
                    procedure_raw,
                    flags=re.IGNORECASE,
                ).strip()
            else:
                patient_name = patient_name_raw
                procedure = procedure_raw
        else:
            op_prefix = re.match(r"^op[\.\-]?\s*", raw, flags=re.IGNORECASE)
            if op_prefix:
                tail = _strip_google_cancelled_prefix(raw[op_prefix.end():].strip())
                normalized_tail = _normalize_google_summary_key(tail)
                if normalized_tail.startswith("reem ") or normalized_tail == "reem":
                    patient_name = ""
                    agency = "Reem Masri"
                    procedure = re.sub(
                        r"^\s*reem(?:[\s\.\-_:]+)?",
                        "",
                        tail,
                        flags=re.IGNORECASE,
                    ).strip()
                elif normalized_tail.startswith("engin ") or normalized_tail == "engin":
                    patient_name = ""
                    agency = "Comfort Zone Surgery İstanbul"
                    procedure = re.sub(
                        r"^\s*engin(?:\s*bey)?(?:[\s\.\-_:]+)?",
                        "",
                        tail,
                        flags=re.IGNORECASE,
                    ).strip()
                elif (
                    re.match(
                        r"^aku(?:\s*\+?\s*ozon)?\d*(?: |$)",
                        normalized_tail,
                        flags=re.IGNORECASE,
                    )
                    is not None
                ):
                    patient_name = ""
                    procedure = re.sub(
                        r"^\s*aku(?:\s*\+?\s*ozon)?\d*(?:[\s\.\-_:]+)?",
                        "",
                        tail,
                        flags=re.IGNORECASE,
                    ).strip()
                    procedure = re.sub(
                        r"^\s*reem(?:[\s\.\-_:]+)?",
                        "",
                        procedure,
                        flags=re.IGNORECASE,
                    ).strip()
                dot_index = tail.find(".")
                if not procedure and dot_index > 0:
                    patient_name = tail[:dot_index].strip()
                    procedure = tail[dot_index + 1 :].strip()
                else:
                    if not procedure:
                        patient_name = tail
            if not procedure:
                procedure = raw
    else:
        if (
            len(parts) >= 2
            and _google_summary_prefix_looks_like_appointment_label(parts[0])
        ):
            patient_name = parts[1].strip()
            procedure = ". ".join(parts[2:]).strip() if len(parts) >= 3 else raw
        elif had_short_type_code_prefix:
            if len(parts) >= 2:
                patient_name = parts[0].strip()
                procedure = ". ".join(parts[1:]).strip()
            else:
                patient_name = _google_extract_patient_name_from_short_code_payload(raw)
                if patient_name:
                    remainder = raw[len(patient_name) :].strip(" .,-:;")
                    procedure = remainder or raw
                else:
                    procedure = raw
        else:
            procedure = raw

    return {
        "appointment_type": appointment_type,
        "patient_name": _strip_google_cancelled_prefix(patient_name),
        "procedure": _strip_google_cancelled_prefix(procedure),
        "agency": agency,
        "summary_hour": summary_hour,
        "summary_minute": summary_minute,
    }


def _normalize_google_import_procedure(
    value: str | None,
    *,
    appointment_type: str | None = None,
) -> str:
    raw = " ".join((value or "").split()).strip()
    if not raw:
        return ""
    if appointment_type == "transfer":
        return _google_transfer_procedure_label(raw)

    inferred = _google_collect_inferred_procedures(raw)
    if inferred:
        return ", ".join(inferred).strip()

    normalized = _normalize_google_summary_key(raw)
    if appointment_type == "filler_botox" and normalized in {
        "botox",
        "dolgu",
        "dolgu botoks",
    }:
        # Generic labels should stay empty if target area is not provided.
        return ""
    if normalized in {
        "sac ekimi",
        "sac ekim",
        "hair transplant",
        "fue",
        "dhi",
        "fue sac ekimi",
        "dhi sac ekimi",
    }:
        return "Saç Ekimi"
    return raw


def _google_event_is_cancelled(event: dict[str, Any]) -> bool:
    status_value = str(event.get("status") or "").strip().lower()
    if status_value == "cancelled":
        return True
    summary = str(event.get("summary") or "").strip()
    if not summary:
        return False
    normalized_summary = _normalize_export_key(summary)
    if normalized_summary.startswith("iptal"):
        return True
    return (
        re.match(
            r"^\d{1,2}[.:]\d{2}\s*[-–]\s*iptal\b",
            summary,
            flags=re.IGNORECASE,
        )
        is not None
    )


def _google_error_to_http(exc: Exception) -> HTTPException:
    http_status = getattr(getattr(exc, "resp", None), "status", None)
    if http_status == 404:
        return HTTPException(
            status_code=404,
            detail="Google Calendar bulunamadı veya bu servis hesabı erişemiyor",
        )
    if http_status == 403:
        return HTTPException(
            status_code=403,
            detail="Google Calendar erişimi reddedildi (takvimi service account ile paylaşın)",
        )
    return HTTPException(
        status_code=502,
        detail=f"Google Calendar isteği başarısız ({http_status or 'unknown'})",
    )


@router.get("/appointments", response_model=list[AppointmentOut])
def list_appointments(
    appointment_status: AppointmentStatus | None = Query(default=None, alias="status"),
    appointment_date: date | None = Query(default=None, alias="date"),
    appointment_type: AppointmentType | None = Query(default=None),
    month: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(Appointment)

    if appointment_status:
        query = query.filter(Appointment.status == appointment_status)
    if appointment_type:
        query = query.filter(Appointment.appointment_type == appointment_type)
    if appointment_date:
        start_dt = datetime.combine(appointment_date, time.min)
        end_dt = start_dt + timedelta(days=1)
        query = query.filter(Appointment.scheduled_at >= start_dt, Appointment.scheduled_at < end_dt)
    if month:
        start_date, end_date = _month_range(month)
        start_dt = datetime.combine(start_date, time.min)
        end_dt = datetime.combine(end_date, time.min)
        query = query.filter(Appointment.scheduled_at >= start_dt, Appointment.scheduled_at < end_dt)

    rows = query.order_by(Appointment.scheduled_at.asc()).all()
    visible_rows = [item for item in rows if _can_view_appointment_record(user, item)]
    return [_serialize_appointment_for_user(user, item) for item in visible_rows]


@router.get("/patients", response_model=list[PatientCardOut])
def list_patient_cards(
    operation_only: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    all_rows = db.query(Appointment).order_by(Appointment.scheduled_at.asc()).all()
    visible_patient_keys: set[str] = set()
    operation_stats: dict[str, dict[str, Any]] = {}

    for row in all_rows:
        if not _can_view_appointment_record(user, row):
            continue
        patient_key = _normalize_patient_name(row.patient_name)
        if not patient_key:
            continue
        visible_patient_keys.add(patient_key)
        if row.appointment_type != "operation":
            continue
        stats = operation_stats.get(patient_key)
        if stats is None:
            stats = {"count": 0, "last_operation_at": None}
            operation_stats[patient_key] = stats
        stats["count"] = int(stats["count"]) + 1
        if (
            stats["last_operation_at"] is None
            or row.scheduled_at > stats["last_operation_at"]
        ):
            stats["last_operation_at"] = row.scheduled_at

    cards = db.query(PatientCard).order_by(PatientCard.full_name.asc()).all()
    result: list[PatientCardOut] = []
    for card in cards:
        if card.normalized_name not in visible_patient_keys:
            continue
        stats = operation_stats.get(card.normalized_name) or {
            "count": 0,
            "last_operation_at": None,
        }
        operation_count = int(stats["count"])
        if operation_only and operation_count <= 0:
            continue
        result.append(
            PatientCardOut(
                id=card.id,
                full_name=card.full_name,
                phone=card.phone,
                operation_count=operation_count,
                last_operation_at=stats["last_operation_at"],
                created_at=card.created_at,
                updated_at=card.updated_at,
            )
        )
    return result


@router.get("/closed-days", response_model=list[CalendarClosedDayOut])
def list_closed_days(
    month: str | None = Query(default=None),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(CalendarClosedDay)
    if month:
        start_date, end_date = _month_range(month)
        query = query.filter(CalendarClosedDay.day >= start_date, CalendarClosedDay.day < end_date)
    rows = query.order_by(CalendarClosedDay.day.asc()).all()
    return rows


@router.get("/google-calendar/events", response_model=GoogleCalendarEventsOut)
def list_google_calendar_events(
    calendar_id: str | None = Query(default=None),
    time_min: datetime | None = Query(default=None),
    time_max: datetime | None = Query(default=None),
    max_results: int = Query(default=2500, ge=1, le=2500),
    q: str | None = Query(default=None),
    user: User = Depends(get_current_user),
):
    if not _is_admin_like(user):
        raise HTTPException(status_code=403, detail="Google Takvim içe aktarma sadece admin yetkisinde")
    selected_calendar_id = (
        (calendar_id or "").strip()
        or (settings.google_calendar_default_calendar_id or "").strip()
    )
    if not selected_calendar_id:
        raise HTTPException(
            status_code=400,
            detail="calendar_id gerekli (veya GOOGLE_CALENDAR_DEFAULT_CALENDAR_ID ayarlayın)",
        )

    if time_min and time_max and time_max < time_min:
        raise HTTPException(status_code=400, detail="time_max time_min'den küçük olamaz")

    api = _google_calendar_service()
    api_write = None
    api_write = None
    effective_time_zone = (settings.google_calendar_timezone or "").strip() or "Europe/Istanbul"

    list_kwargs: dict[str, Any] = {
        "calendarId": selected_calendar_id,
        "maxResults": max_results,
        "singleEvents": True,
        "orderBy": "startTime",
        "timeZone": effective_time_zone,
    }
    list_kwargs["timeMin"] = _to_google_dt(time_min or datetime.now(timezone.utc))
    if time_max:
        list_kwargs["timeMax"] = _to_google_dt(time_max)
    if q and q.strip():
        list_kwargs["q"] = q.strip()

    try:
        calendar_meta = api.calendars().get(calendarId=selected_calendar_id).execute()
        events_payload = api.events().list(**list_kwargs).execute()
    except Exception as exc:
        raise _google_error_to_http(exc) from exc

    events: list[GoogleCalendarEventOut] = []
    for item in events_payload.get("items", []):
        start_obj = item.get("start") or {}
        end_obj = item.get("end") or {}
        start_value = start_obj.get("dateTime") or start_obj.get("date")
        if not start_value:
            continue
        end_value = end_obj.get("dateTime") or end_obj.get("date")
        events.append(
            GoogleCalendarEventOut(
                id=str(item.get("id") or ""),
                status=str(item.get("status") or ""),
                summary=str(item.get("summary") or ""),
                description=item.get("description"),
                location=item.get("location"),
                start=str(start_value),
                end=str(end_value) if end_value else None,
                all_day="date" in start_obj and "dateTime" not in start_obj,
                html_link=item.get("htmlLink"),
                recurring_event_id=item.get("recurringEventId"),
                organizer_email=(item.get("organizer") or {}).get("email"),
                creator_email=(item.get("creator") or {}).get("email"),
            )
        )

    return GoogleCalendarEventsOut(
        calendar_id=selected_calendar_id,
        calendar_summary=calendar_meta.get("summary"),
        time_zone=events_payload.get("timeZone") or calendar_meta.get("timeZone"),
        next_sync_token=events_payload.get("nextSyncToken"),
        events=events,
    )


@router.get("/google-calendar/calendars", response_model=GoogleCalendarListOut)
def list_google_calendars(
    user: User = Depends(get_current_user),
):
    if not _is_admin_like(user):
        raise HTTPException(status_code=403, detail="Google Takvim içe aktarma sadece admin yetkisinde")
    api = _google_calendar_service()
    api_items_by_id: dict[str, GoogleCalendarListItemOut] = {}
    configured_by_id = {
        item.id: item for item in registry_items() if item.id.strip()
    }

    try:
        page_token: str | None = None
        while True:
            payload = api.calendarList().list(pageToken=page_token).execute()
            for item in payload.get("items", []):
                calendar_id = str(item.get("id") or "").strip()
                if not calendar_id:
                    continue
                reg = configured_by_id.get(calendar_id) or registry_item_by_id(calendar_id)
                api_items_by_id[calendar_id] = GoogleCalendarListItemOut(
                    id=calendar_id,
                    summary=str(item.get("summary") or (reg.summary if reg else "")),
                    time_zone=item.get("timeZone"),
                    access_role=item.get("accessRole"),
                    primary=bool(item.get("primary")),
                    agency=reg.agency if reg else None,
                    appointment_type=reg.appointment_type if reg else None,
                    configured=reg is not None,
                )
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:
        raise _google_error_to_http(exc) from exc

    merged_by_id = dict(api_items_by_id)
    for calendar_id, reg in configured_by_id.items():
        existing = merged_by_id.get(calendar_id)
        if existing is None:
            merged_by_id[calendar_id] = GoogleCalendarListItemOut(
                id=reg.id,
                summary=reg.summary,
                time_zone=None,
                access_role=None,
                primary=False,
                agency=reg.agency,
                appointment_type=reg.appointment_type,
                configured=True,
            )
            continue
        # API summary may be blank if service account calendarList is odd; fill from registry.
        if not (existing.summary or "").strip():
            existing.summary = reg.summary
        existing.agency = reg.agency
        existing.appointment_type = reg.appointment_type
        existing.configured = True

    # Keep a final fallback to configured default if user config points to a calendar
    # that isn't in the registry and calendarList() returned empty.
    default_calendar_id = (settings.google_calendar_default_calendar_id or "").strip()
    if default_calendar_id and default_calendar_id not in merged_by_id:
        try:
            default_meta = api.calendars().get(calendarId=default_calendar_id).execute()
            merged_by_id[default_calendar_id] = GoogleCalendarListItemOut(
                id=default_calendar_id,
                summary=str(default_meta.get("summary") or default_calendar_id),
                time_zone=default_meta.get("timeZone"),
                access_role="reader",
                primary=False,
                agency=None,
                appointment_type=None,
                configured=False,
            )
        except Exception:
            pass

    calendars = list(merged_by_id.values())
    calendars.sort(key=lambda item: (item.summary or "").lower())
    return GoogleCalendarListOut(calendars=calendars)


@router.post("/google-calendar/sync", response_model=GoogleCalendarSyncOut)
def sync_google_calendar_changes(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    days_back: int = Query(default=180, ge=0, le=36500),
    days_forward: int = Query(default=365, ge=0, le=3650),
    # 0 means unlimited.
    max_appointments: int = Query(default=0, ge=0),
    auto_import_new: bool = Query(default=False),
    calendar_ids: list[str] = Query(default=[]),
    window_start_date: date | None = Query(default=None),
    window_end_date: date | None = Query(default=None),
):
    now_local = datetime.now()
    if window_start_date is not None:
        window_start = datetime(
            window_start_date.year,
            window_start_date.month,
            window_start_date.day,
        )
    else:
        window_start = max(
            datetime(2018, 1, 1),
            now_local - timedelta(days=days_back),
        )
    if window_end_date is not None:
        window_end = datetime(
            window_end_date.year,
            window_end_date.month,
            window_end_date.day,
            23,
            59,
            59,
        )
    else:
        window_end = now_local + timedelta(days=days_forward)
    if window_end < window_start:
        raise HTTPException(
            status_code=400,
            detail="window_end_date, window_start_date değerinden küçük olamaz",
        )

    # Legacy mobile polling used this endpoint with auto_import_new=false every
    # few seconds. That creates heavy concurrent writes and can lock SQLite.
    # Keep endpoint compatible but make passive polling a no-op; real imports
    # continue via sync jobs / server auto-sync (auto_import_new=true).
    if not auto_import_new:
        return GoogleCalendarSyncOut()

    commit_batch_size = 50
    pending_write_count = 0

    rows_query = (
        db.query(Appointment)
        .filter(
            Appointment.scheduled_at >= window_start,
            Appointment.scheduled_at <= window_end,
            or_(
                Appointment.google_event_id != "",
                Appointment.note.ilike("%google.com/calendar/event?eid=%"),
            ),
        )
        .order_by(Appointment.scheduled_at.desc())
    )
    if max_appointments > 0:
        rows_query = rows_query.limit(max_appointments)
    rows = rows_query.all()
    appointment_ids = [row.id for row in rows]
    row_id_set = set(appointment_ids)
    latest_signature_by_appointment: dict[str, str] = {}
    if appointment_ids:
        for appointment_id_chunk in _iter_chunks(appointment_ids, 800):
            previous_sync_logs = (
                db.query(AuditLog)
                .filter(
                    AuditLog.entity_type == "appointment",
                    AuditLog.action.in_(
                        ["appointment.google_synced", "appointment.google_sync_seed"]
                    ),
                    AuditLog.entity_id.in_(appointment_id_chunk),
                )
                .order_by(AuditLog.entity_id.asc(), AuditLog.created_at.desc())
                .all()
            )
            for row in previous_sync_logs:
                if row.entity_id in latest_signature_by_appointment:
                    continue
                details = _parse_audit_details(row.details_json)
                signature = str(details.get("google_signature") or "").strip()
                if signature:
                    latest_signature_by_appointment[row.entity_id] = signature

    if not rows and not auto_import_new:
        return GoogleCalendarSyncOut()

    api = _google_calendar_service()
    api_write = None
    imported_new = 0
    auto_import_errors: list[str] = []

    registry_items = import_enabled_registry_items() if auto_import_new else []
    if registry_items and calendar_ids:
        selected_calendar_ids = {
            _expand_google_calendar_id(value or "")
            for value in calendar_ids
            if (value or "").strip()
        }
        if selected_calendar_ids:
            registry_items = [
                item
                for item in registry_items
                if _expand_google_calendar_id(item.id or "") in selected_calendar_ids
            ]
    if registry_items:
        registry_ids = [item.id for item in registry_items if item.id.strip()]
        existing_google_pairs: set[tuple[str, str]] = set()
        existing_google_rows_by_pair: dict[tuple[str, str], Appointment] = {}
        if registry_ids:
            existing_google_rows = (
                db.query(Appointment)
                .filter(
                    Appointment.google_calendar_id.in_(registry_ids),
                    Appointment.google_event_id != "",
                )
                .all()
            )
            for row in existing_google_rows:
                calendar_key = _expand_google_calendar_id(row.google_calendar_id or "")
                event_key = (row.google_event_id or "").strip()
                if calendar_key and event_key:
                    pair = (calendar_key, event_key)
                    existing_google_pairs.add(pair)
                    existing_google_rows_by_pair[pair] = row

        identity_to_existing: dict[str, Appointment] = {}
        identity_candidates = (
            db.query(Appointment)
            .filter(Appointment.google_ical_uid != "")
            .order_by(Appointment.created_at.desc())
            .all()
        )
        for candidate in identity_candidates:
            identity_key = _google_identity_key(
                candidate.google_ical_uid,
                candidate.google_original_start,
            )
            if not identity_key:
                continue
            existing_candidate = identity_to_existing.get(identity_key)
            if existing_candidate is None:
                identity_to_existing[identity_key] = candidate
                continue
            if (
                _status_text(existing_candidate.status) == "cancelled"
                and _status_text(candidate.status) != "cancelled"
            ):
                identity_to_existing[identity_key] = candidate

        doctor_name_for_import = _default_doctor_for_google_import(db)
        for registry_item in registry_items:
            calendar_id = _expand_google_calendar_id(registry_item.id or "")
            if not calendar_id:
                continue
            page_token = ""
            seen_page_tokens: set[str] = set()
            while True:
                list_kwargs: dict[str, Any] = {
                    "calendarId": calendar_id,
                    "singleEvents": True,
                    "orderBy": "startTime",
                    "maxResults": 2500,
                    "showDeleted": True,
                    "timeMin": _to_google_dt(window_start.replace(tzinfo=timezone.utc)),
                    "timeMax": _to_google_dt(window_end.replace(tzinfo=timezone.utc)),
                }
                if page_token:
                    list_kwargs["pageToken"] = page_token
                effective_time_zone = (settings.google_calendar_timezone or "").strip()
                if effective_time_zone:
                    list_kwargs["timeZone"] = effective_time_zone
                try:
                    events_payload = api.events().list(**list_kwargs).execute()
                except Exception as exc:
                    http_status = getattr(getattr(exc, "resp", None), "status", None)
                    if len(auto_import_errors) < 20:
                        auto_import_errors.append(
                            f"{calendar_id} için Google listeleme hatası ({http_status or 'unknown'})"
                        )
                    break

                events = events_payload.get("items") or []
                # Pass-1: For already linked events, backfill iCal/originalStart so
                # title edits that recreate event ids can still match in this cycle.
                for event in events:
                    event_id = str(event.get("id") or "").strip()
                    if not event_id:
                        continue
                    pair = (calendar_id, event_id)
                    existing_item = existing_google_rows_by_pair.get(pair)
                    if existing_item is None:
                        continue
                    event_ical_uid = _google_event_ical_uid(event)
                    event_original_start_key = _google_event_original_start_key(event)
                    event_identity_key = _google_identity_key(
                        event_ical_uid,
                        event_original_start_key,
                    )
                    has_identity_changes = False
                    if (existing_item.google_ical_uid or "").strip() != event_ical_uid:
                        existing_item.google_ical_uid = event_ical_uid
                        has_identity_changes = True
                    if (
                        (existing_item.google_original_start or "").strip()
                        != event_original_start_key
                    ):
                        existing_item.google_original_start = event_original_start_key
                        has_identity_changes = True
                    if has_identity_changes:
                        db.add(existing_item)
                    if event_identity_key:
                        mapped = identity_to_existing.get(event_identity_key)
                        if (
                            mapped is None
                            or _status_text(mapped.status) == "cancelled"
                            and _status_text(existing_item.status) != "cancelled"
                        ):
                            identity_to_existing[event_identity_key] = existing_item
                for event in events:
                    event_id = str(event.get("id") or "").strip()
                    if not event_id:
                        continue
                    google_pair = (calendar_id, event_id)
                    event_ical_uid = _google_event_ical_uid(event)
                    event_original_start_key = _google_event_original_start_key(event)
                    event_identity_key = _google_identity_key(
                        event_ical_uid,
                        event_original_start_key,
                    )
                    if google_pair in existing_google_pairs:
                        continue
                    if event_identity_key:
                        identity_match = identity_to_existing.get(event_identity_key)
                        if identity_match is not None:
                            has_identity_changes = False
                            if (
                                _expand_google_calendar_id(identity_match.google_calendar_id or "")
                                != calendar_id
                            ):
                                identity_match.google_calendar_id = calendar_id
                                has_identity_changes = True
                            if (identity_match.google_event_id or "").strip() != event_id:
                                identity_match.google_event_id = event_id
                                has_identity_changes = True
                            if (
                                (identity_match.google_sync_source or "").strip().lower()
                                in {"", "none"}
                            ):
                                identity_match.google_sync_source = "google_import"
                                has_identity_changes = True
                            if (
                                (identity_match.google_ical_uid or "").strip()
                                != event_ical_uid
                            ):
                                identity_match.google_ical_uid = event_ical_uid
                                has_identity_changes = True
                            if (
                                (identity_match.google_original_start or "").strip()
                                != event_original_start_key
                            ):
                                identity_match.google_original_start = (
                                    event_original_start_key
                                )
                                has_identity_changes = True
                            if has_identity_changes:
                                db.add(identity_match)
                            if identity_match.id not in row_id_set:
                                rows.append(identity_match)
                                row_id_set.add(identity_match.id)
                            existing_google_pairs.add(google_pair)
                            continue

                    summary_value = str(event.get("summary") or "")
                    description_value = str(event.get("description") or "")
                    location_value = str(event.get("location") or "")
                    is_next_day_call_note = _is_google_next_day_call_note(
                        summary_value,
                        description_value,
                        location_value,
                    )
                    event_is_cancelled = _google_event_is_cancelled(event)
                    if (
                        is_next_day_call_note
                        and _is_liv_hospital_registry_item(registry_item)
                    ):
                        existing_google_pairs.add(google_pair)
                        continue
                    fallback_type = registry_item.appointment_type
                    summary_fields = _google_parse_summary_fields(
                        summary_value,
                        fallback_appointment_type=fallback_type,
                    )
                    description_fields = _google_parse_description_labels(description_value)
                    location_fields = _google_parse_location_fields(location_value)

                    google_start = _google_event_start_to_local_naive(event.get("start"))
                    if google_start is None:
                        continue
                    summary_hour = summary_fields.get("summary_hour")
                    summary_minute = summary_fields.get("summary_minute")
                    if isinstance(summary_hour, int) and isinstance(summary_minute, int):
                        scheduled_at = datetime.combine(
                            google_start.date(),
                            time(hour=summary_hour, minute=summary_minute),
                        )
                    else:
                        scheduled_at = google_start
                    if is_next_day_call_note:
                        scheduled_at = datetime.combine(scheduled_at.date(), time.min)

                    appointment_type = _normalize_google_appointment_type(
                        description_fields.get("appointment_type")
                        or (location_fields.get("appointment_type") or "").strip()
                        or str(summary_fields.get("appointment_type") or "")
                        or fallback_type,
                        fallback=fallback_type,
                    )
                    if is_next_day_call_note:
                        appointment_type = "note"
                    patient_name = _strip_google_cancelled_prefix(
                        description_fields.get("patient_name")
                        or str(summary_fields.get("patient_name") or "")
                    )
                    if not patient_name:
                        patient_name = "Google Takvim Hastası"
                    if is_next_day_call_note:
                        patient_name = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
                    procedure_raw = _merge_google_procedure_values(
                        _strip_google_cancelled_prefix(
                            description_fields.get("procedure")
                            or str(summary_fields.get("procedure") or "")
                        ),
                        _strip_google_cancelled_prefix(
                            location_fields.get("procedure") or ""
                        ),
                    )
                    procedure = _normalize_google_import_procedure(
                        procedure_raw,
                        appointment_type=appointment_type,
                    )
                    if appointment_type == "transfer":
                        procedure = procedure or _google_transfer_procedure_label(
                            summary_value,
                            location_value,
                        )
                    if not procedure:
                        procedure = _normalize_google_import_procedure(
                            summary_value.strip() or "Belirtilmedi",
                            appointment_type=appointment_type,
                        )
                    if not procedure and registry_item.default_procedure:
                        procedure = registry_item.default_procedure.strip()
                    if is_next_day_call_note:
                        procedure = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
                    phone_value = (
                        (description_fields.get("phone") or "").strip()
                        or (location_fields.get("phone") or "").strip()
                    )
                    phone = (
                        " ".join(phone_value.split())
                        if _looks_like_google_phone(phone_value)
                        else ""
                    )
                    hospital = (
                        (location_fields.get("hospital") or "").strip()
                        or (description_fields.get("hospital") or "").strip()
                    )
                    if not hospital and registry_item.default_hospital:
                        hospital = registry_item.default_hospital.strip()
                    if not hospital:
                        hospital = _default_google_import_hospital(scheduled_at)
                    if is_next_day_call_note:
                        hospital = ""
                    is_liv_calendar = _is_liv_hospital_registry_item(registry_item)
                    if is_liv_calendar and not is_next_day_call_note:
                        hospital = "Liv Hospital"
                    agency = (
                        (location_fields.get("agency") or "").strip()
                        or (description_fields.get("agency") or "").strip()
                        or (summary_fields.get("agency") or "").strip()
                        or (registry_item.agency or "").strip()
                    )
                    agency = _normalize_agency_value(agency)
                    if is_liv_calendar and not agency:
                        agency = "IM Klinik"
                    if is_next_day_call_note:
                        agency = ""
                    suppress_agency_fields = _is_reem_agency(agency) or _is_comfort_agency(
                        agency
                    )
                    advisor = (
                        (location_fields.get("patient_advisor") or "").strip()
                        or (description_fields.get("patient_advisor") or "").strip()
                    )
                    if suppress_agency_fields:
                        advisor = ""
                        interpreter = ""
                        hotel = ""
                        transfer = ""
                    else:
                        if not advisor and registry_item.default_patient_advisor:
                            advisor = registry_item.default_patient_advisor.strip()
                        interpreter = (description_fields.get("interpreter") or "").strip()
                        if not interpreter and registry_item.default_interpreter:
                            interpreter = registry_item.default_interpreter.strip()
                        hotel = (description_fields.get("hotel") or "").strip()
                        if not hotel and registry_item.default_hotel:
                            hotel = registry_item.default_hotel.strip()
                        transfer = (
                            (description_fields.get("transfer") or "").strip()
                            or (location_fields.get("transfer") or "").strip()
                        )
                        if not transfer and registry_item.default_transfer:
                            transfer = registry_item.default_transfer.strip()
                    if appointment_type == "transfer" and not transfer:
                        transfer = "Transfer Takvimi"
                    if is_next_day_call_note:
                        advisor = ""
                        interpreter = ""
                        hotel = ""
                        transfer = ""
                        phone = ""

                    if appointment_type == "operation":
                        _register_pending_procedure_alias_if_needed(
                            db,
                            raw_procedure=procedure_raw,
                            resolved_procedure=procedure,
                            source_calendar_id=calendar_id,
                            source_calendar_summary=registry_item.summary or calendar_id,
                        )

                    if is_next_day_call_note:
                        day_start = datetime.combine(scheduled_at.date(), time.min)
                        day_end = day_start + timedelta(days=1)
                        existing_special = (
                            db.query(Appointment.id)
                            .filter(
                                Appointment.scheduled_at >= day_start,
                                Appointment.scheduled_at < day_end,
                                Appointment.appointment_type == "note",
                                Appointment.patient_name == _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL,
                            )
                            .first()
                        )
                        if existing_special is not None:
                            existing_google_pairs.add(google_pair)
                            continue

                    if is_next_day_call_note:
                        status_value = "planned"
                    elif event_is_cancelled:
                        status_value = "cancelled"
                        scheduled_at = _move_cancelled_to_week_sunday(scheduled_at)
                    else:
                        status_value = _normalize_google_status(
                            description_fields.get("status"),
                            fallback="planned",
                        )
                    created_dt = _parse_google_datetime(str(event.get("created") or ""))
                    created_at = (
                        created_dt.astimezone(timezone.utc).replace(tzinfo=None)
                        if created_dt is not None
                        else datetime.utcnow()
                    )
                    note_extra_lines: list[str] = []
                    if appointment_type == "transfer":
                        note_extra_lines.extend(
                            _google_transfer_note_lines(
                                summary=summary_value,
                                location=location_value,
                            )
                        )
                    note_extra_lines.extend(
                        _google_location_extra_note_lines(location_value)
                    )
                    if is_next_day_call_note:
                        note_extra_lines.append("Özel not kuralı: sonraki gün arama listesi")

                    item = Appointment(
                        user_id=user.id,
                        patient_name=" ".join(patient_name.split()),
                        phone=phone,
                        doctor=doctor_name_for_import,
                        hospital=hospital,
                        appointment_type=appointment_type,
                        procedure=" ".join(procedure.split()),
                        agency=agency,
                        patient_advisor=advisor,
                        interpreter=interpreter,
                        hotel=hotel,
                        transfer=transfer,
                        google_sync_source="google_import",
                        google_calendar_id=calendar_id,
                        google_event_id=event_id,
                        google_ical_uid=event_ical_uid,
                        google_original_start=event_original_start_key,
                        scheduled_at=scheduled_at,
                        time_unknown=False,
                        deposit=0.0,
                        currency="TRY",
                        status=status_value,
                        revenue=0.0,
                        cost=0.0,
                        payment_status=(
                            "pending" if appointment_type == "operation" else "paid"
                        ),
                        created_by_name=_actor_display_name(user),
                        note=_google_import_note_from_event(
                            event,
                            extra_lines=note_extra_lines,
                        ),
                        created_at=created_at,
                    )
                    db.add(item)
                    if _should_sync_patient_card(item.appointment_type):
                        _upsert_patient_card(
                            db,
                            actor=user,
                            patient_name=item.patient_name,
                            phone=item.phone,
                        )
                    db.flush()
                    created_changes = _build_changes(
                        {},
                        _appointment_snapshot(item),
                        omit_empty=True,
                    )
                    _record_audit_log(
                        db,
                        actor=user,
                        action="appointment.created",
                        entity_type="appointment",
                        entity_id=item.id,
                        entity_label=item.patient_name,
                        details={
                            "source": "google_sync_auto_import",
                            "calendar_id": calendar_id,
                            "google_event_id": event_id,
                            "changes": created_changes,
                        },
                    )
                    rows.append(item)
                    row_id_set.add(item.id)
                    existing_google_pairs.add(google_pair)
                    if event_identity_key:
                        identity_to_existing[event_identity_key] = item
                    imported_new += 1
                    pending_write_count += 1
                    if pending_write_count >= commit_batch_size:
                        db.commit()
                        pending_write_count = 0

                next_page_token = str(events_payload.get("nextPageToken") or "").strip()
                if not next_page_token or next_page_token in seen_page_tokens:
                    break
                seen_page_tokens.add(next_page_token)
                page_token = next_page_token

    if not rows and imported_new == 0:
        return GoogleCalendarSyncOut()

    scanned = len(rows)
    synced = 0
    updated = 0
    cancelled = 0
    unchanged = 0
    missing = 0
    skipped = 0
    errors: list[str] = list(auto_import_errors)
    has_changes = imported_new > 0

    for item in rows:
        calendar_id = _expand_google_calendar_id(item.google_calendar_id or "")
        event_id = (item.google_event_id or "").strip()
        if not calendar_id or not event_id:
            extracted = _extract_google_ref_from_note(item.note or "")
            if extracted is None:
                skipped += 1
                continue
            extracted_calendar_id, extracted_event_id = extracted
            if not calendar_id:
                calendar_id = extracted_calendar_id
                item.google_calendar_id = extracted_calendar_id
            if not event_id:
                event_id = extracted_event_id
                item.google_event_id = extracted_event_id
            if (item.google_sync_source or "").strip().lower() in {"", "none"}:
                item.google_sync_source = "google_import"
            db.add(item)
        elif calendar_id != (item.google_calendar_id or "").strip():
            item.google_calendar_id = calendar_id
            db.add(item)

        try:
            event = api.events().get(calendarId=calendar_id, eventId=event_id).execute()
        except Exception as exc:
            http_status = getattr(getattr(exc, "resp", None), "status", None)
            if http_status == 404:
                missing += 1
                continue
            if len(errors) < 20:
                errors.append(
                    f"{item.id}: {calendar_id}/{event_id} için Google okuma hatası ({http_status or 'unknown'})"
                )
            continue

        signature = _google_event_signature(event)
        previous_signature = latest_signature_by_appointment.get(item.id)
        signature_matches_previous = bool(
            signature and previous_signature == signature
        )

        before_snapshot = _appointment_snapshot(item)
        calendar_registry_item = registry_item_by_id(calendar_id)
        fallback_type = (
            calendar_registry_item.appointment_type
            if calendar_registry_item is not None
            else item.appointment_type
        )
        summary_value = str(event.get("summary") or "")
        description_value = str(event.get("description") or "")
        location_value = str(event.get("location") or "")
        event_ical_uid = _google_event_ical_uid(event)
        event_original_start_key = _google_event_original_start_key(event)
        if (item.google_ical_uid or "").strip() != event_ical_uid:
            item.google_ical_uid = event_ical_uid
        if (item.google_original_start or "").strip() != event_original_start_key:
            item.google_original_start = event_original_start_key
        is_next_day_call_note = _is_google_next_day_call_note(
            summary_value,
            description_value,
            location_value,
        )
        if (
            is_next_day_call_note
            and _is_liv_hospital_registry_item(calendar_registry_item)
        ):
            skipped += 1
            continue
        summary_fields = _google_parse_summary_fields(
            summary_value,
            fallback_appointment_type=fallback_type,
        )
        description_fields = _google_parse_description_labels(description_value)
        location_fields = _google_parse_location_fields(location_value)

        google_start = _google_event_start_to_local_naive(event.get("start"))
        if google_start is not None:
            summary_hour = summary_fields.get("summary_hour")
            summary_minute = summary_fields.get("summary_minute")
            if isinstance(summary_hour, int) and isinstance(summary_minute, int):
                item.scheduled_at = datetime.combine(
                    google_start.date(),
                    time(hour=summary_hour, minute=summary_minute),
                )
            else:
                item.scheduled_at = google_start
            if is_next_day_call_note:
                item.scheduled_at = datetime.combine(item.scheduled_at.date(), time.min)

        item.appointment_type = _normalize_google_appointment_type(
            description_fields.get("appointment_type")
            or (location_fields.get("appointment_type") or "").strip()
            or str(summary_fields.get("appointment_type") or "")
            or fallback_type,
            fallback=fallback_type,
        )
        if is_next_day_call_note:
            item.appointment_type = "note"

        patient_name_value = _strip_google_cancelled_prefix(
            description_fields.get("patient_name")
            or str(summary_fields.get("patient_name") or "")
        )
        if is_next_day_call_note:
            item.patient_name = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
        elif patient_name_value:
            item.patient_name = " ".join(patient_name_value.split())

        procedure_raw_value = _merge_google_procedure_values(
            _strip_google_cancelled_prefix(
                description_fields.get("procedure")
                or str(summary_fields.get("procedure") or "")
            ),
            _strip_google_cancelled_prefix(location_fields.get("procedure") or ""),
        )
        procedure_value = _normalize_google_import_procedure(
            procedure_raw_value,
            appointment_type=item.appointment_type,
        )
        if item.appointment_type == "transfer":
            procedure_value = procedure_value or _google_transfer_procedure_label(
                summary_value,
                location_value,
            )
        if not procedure_value:
            procedure_value = _normalize_google_import_procedure(
                summary_value.strip(),
                appointment_type=item.appointment_type,
        )
        if not procedure_value and calendar_registry_item is not None:
            procedure_value = (calendar_registry_item.default_procedure or "").strip()
        if is_next_day_call_note:
            item.procedure = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
        elif procedure_value:
            item.procedure = " ".join(procedure_value.split())

        phone_value = (
            (description_fields.get("phone") or "").strip()
            or (location_fields.get("phone") or "").strip()
        )
        if is_next_day_call_note:
            item.phone = ""
        elif _looks_like_google_phone(phone_value):
            item.phone = " ".join(phone_value.split())

        hospital_value = (
            (location_fields.get("hospital") or "").strip()
            or (description_fields.get("hospital") or "").strip()
        )
        if is_next_day_call_note:
            item.hospital = ""
        else:
            is_liv_calendar = _is_liv_hospital_registry_item(calendar_registry_item)
            if not hospital_value and calendar_registry_item is not None:
                hospital_value = (calendar_registry_item.default_hospital or "").strip()
            if not hospital_value and not (item.hospital or "").strip():
                hospital_value = _default_google_import_hospital(item.scheduled_at)
            if is_liv_calendar:
                hospital_value = "Liv Hospital"
            if hospital_value:
                item.hospital = hospital_value

        agency_value = (
            (location_fields.get("agency") or "").strip()
            or (description_fields.get("agency") or "").strip()
            or (summary_fields.get("agency") or "").strip()
            or (
                (calendar_registry_item.agency or "").strip()
                if calendar_registry_item is not None
                else ""
            )
        )
        agency_value = _normalize_agency_value(agency_value)
        is_liv_calendar = _is_liv_hospital_registry_item(calendar_registry_item)
        if is_liv_calendar and not agency_value:
            agency_value = "IM Klinik"
        if is_next_day_call_note:
            item.agency = ""
        elif agency_value:
            item.agency = agency_value
        suppress_agency_fields = _is_reem_agency(item.agency) or _is_comfort_agency(
            item.agency
        )
        advisor_value = (
            (location_fields.get("patient_advisor") or "").strip()
            or (description_fields.get("patient_advisor") or "").strip()
        )
        if is_next_day_call_note:
            item.patient_advisor = ""
            item.interpreter = ""
            item.hotel = ""
            item.transfer = ""
        elif suppress_agency_fields:
            item.patient_advisor = ""
            item.interpreter = ""
            item.hotel = ""
            item.transfer = ""
        else:
            if not advisor_value and calendar_registry_item is not None:
                advisor_value = (
                    (calendar_registry_item.default_patient_advisor or "").strip()
                )
            if advisor_value:
                item.patient_advisor = advisor_value

            interpreter_value = (description_fields.get("interpreter") or "").strip()
            if not interpreter_value and calendar_registry_item is not None:
                interpreter_value = (
                    (calendar_registry_item.default_interpreter or "").strip()
                )
            if interpreter_value:
                item.interpreter = interpreter_value

            hotel_value = (description_fields.get("hotel") or "").strip()
            if not hotel_value and calendar_registry_item is not None:
                hotel_value = (calendar_registry_item.default_hotel or "").strip()
            if hotel_value:
                item.hotel = hotel_value

            transfer_value = (
                (description_fields.get("transfer") or "").strip()
                or (location_fields.get("transfer") or "").strip()
            )
            if not transfer_value and calendar_registry_item is not None:
                transfer_value = (calendar_registry_item.default_transfer or "").strip()
            if transfer_value:
                item.transfer = transfer_value
        if item.appointment_type == "transfer" and not (item.transfer or "").strip():
            item.transfer = "Transfer Takvimi"
        if is_next_day_call_note:
            item.transfer = ""
            item.hotel = ""
            item.interpreter = ""
            item.patient_advisor = ""

        note_extra_lines: list[str] = []
        if item.appointment_type == "transfer":
            note_extra_lines.extend(
                _google_transfer_note_lines(
                    summary=summary_value,
                    location=location_value,
                )
            )
        note_extra_lines.extend(_google_location_extra_note_lines(location_value))
        if is_next_day_call_note:
            note_extra_lines.append("Özel not kuralı: sonraki gün arama listesi")

        should_refresh_google_note = (
            (item.google_sync_source or "").strip().lower() == "google_import"
            or not (item.note or "").strip()
            or (item.note or "").strip().lower().startswith("google calendar import")
        )
        if should_refresh_google_note:
            item.note = _google_import_note_from_event(
                event,
                extra_lines=note_extra_lines,
            )

        if item.appointment_type == "operation":
            _register_pending_procedure_alias_if_needed(
                db,
                raw_procedure=procedure_raw_value,
                resolved_procedure=procedure_value or item.procedure,
                source_calendar_id=calendar_id,
                source_calendar_summary=(
                    calendar_registry_item.summary
                    if calendar_registry_item is not None
                    else calendar_id
                ),
            )

        if is_next_day_call_note:
            if _status_text(item.status) != "planned":
                item.status = "planned"
        elif _google_event_is_cancelled(event):
            if _status_text(item.status) != "cancelled":
                item.status = "cancelled"
                cancelled += 1
            item.scheduled_at = _move_cancelled_to_week_sunday(item.scheduled_at)
        else:
            status_from_description = _normalize_google_status(
                description_fields.get("status"),
                fallback=item.status,
            )
            if status_from_description != item.status:
                item.status = status_from_description
            elif _status_text(item.status) == "cancelled":
                item.status = "planned"

        if _should_sync_patient_card(item.appointment_type):
            _upsert_patient_card(
                db,
                actor=user,
                patient_name=item.patient_name,
                phone=item.phone,
            )

        db.add(item)
        after_snapshot = _appointment_snapshot(item)
        changes = _build_changes(before_snapshot, after_snapshot)

        google_description_reconciled = False
        expected_hospital = (
            (item.hospital or "").strip() if _google_local_writes_enabled() else ""
        )
        if expected_hospital:
            patched_description, description_changed = _replace_google_labeled_value(
                description_value,
                labels=("hastane",),
                canonical_label="Hastane",
                value=expected_hospital,
            )
            if description_changed:
                try:
                    if api_write is None:
                        api_write = _google_calendar_service(read_only=False)
                    patched_event = None
                    last_exc: Exception | None = None
                    for attempt in range(2):
                        try:
                            if attempt == 1:
                                api_write = _google_calendar_service(read_only=False)
                            patched_event = (
                                api_write.events()
                                .patch(
                                    calendarId=calendar_id,
                                    eventId=event_id,
                                    sendUpdates="none",
                                    body={"description": patched_description},
                                )
                                .execute()
                            )
                            break
                        except Exception as retry_exc:
                            last_exc = retry_exc
                    if patched_event is None and last_exc is not None:
                        raise last_exc
                    signature = _google_event_signature(patched_event)
                    google_description_reconciled = True
                except Exception as exc:
                    http_status = getattr(getattr(exc, "resp", None), "status", None)
                    if len(errors) < 20:
                        errors.append(
                            f"{item.id}: {calendar_id}/{event_id} için Google not güncelleme hatası ({http_status or 'unknown'}) - {type(exc).__name__}: {str(exc)[:220]}"
                        )

        if signature_matches_previous and not changes and not google_description_reconciled:
            unchanged += 1
            continue

        google_updated_dt = _parse_google_datetime(str(event.get("updated") or ""))
        google_changed_after_local_create = False
        if google_updated_dt is not None and item.created_at is not None:
            google_updated_utc = google_updated_dt.astimezone(timezone.utc).replace(
                tzinfo=None
            )
            google_changed_after_local_create = google_updated_utc > (
                item.created_at + timedelta(seconds=30)
            )

        if (
            previous_signature is None
            and not changes
            and not google_changed_after_local_create
            and not google_description_reconciled
        ):
            _record_audit_log(
                db,
                actor=user,
                action="appointment.google_sync_seed",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": calendar_id,
                    "google_event_id": event_id,
                    "google_signature": signature,
                },
            )
            unchanged += 1
            pending_write_count += 1
        else:
            if changes:
                updated += 1
            synced += 1
            _record_audit_log(
                db,
                actor=user,
                action="appointment.google_synced",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": calendar_id,
                    "google_event_id": event_id,
                    "google_status": str(event.get("status") or ""),
                    "google_summary": str(event.get("summary") or ""),
                    "google_updated": str(event.get("updated") or ""),
                    "google_signature": signature,
                    "metadata_changed_only": not bool(changes),
                    "google_description_reconciled": google_description_reconciled,
                    "changes": changes,
                },
            )
            pending_write_count += 1
        has_changes = True

        if pending_write_count >= commit_batch_size:
            db.commit()
            pending_write_count = 0

    if has_changes or pending_write_count > 0:
        db.commit()

    return GoogleCalendarSyncOut(
        scanned=scanned,
        imported_new=imported_new,
        synced=synced,
        updated=updated,
        cancelled=cancelled,
        unchanged=unchanged,
        missing=missing,
        skipped=skipped,
        errors=errors,
    )


def _run_google_sync_job(
    *,
    job_id: str,
    actor_user_id: str,
    ranges: list[tuple[datetime, datetime]],
    calendar_ids: list[str],
    max_appointments: int,
    auto_import_new: bool,
) -> None:
    _google_sync_job_update(
        job_id,
        status="running",
        started_at=_utc_now_naive(),
        progress_message="Google senkronizasyonu başlatıldı",
        total_ranges=len(ranges),
        processed_ranges=0,
    )
    db = SessionLocal()
    try:
        actor = db.query(User).filter(User.id == actor_user_id).first()
        if actor is None:
            actor = (
                db.query(User)
                .filter(User.role.in_([UserRole.SUPER_ADMIN, UserRole.ADMIN]))
                .order_by(User.id.asc())
                .first()
            )
        if actor is None:
            raise RuntimeError("Google senkronizasyonu için admin kullanıcı bulunamadı")

        aggregate = GoogleCalendarSyncOut()
        total = len(ranges)
        for index, (range_start, range_end) in enumerate(ranges, start=1):
            _google_sync_job_update(
                job_id,
                progress_message=(
                    f"Aralık işleniyor ({index}/{total}): "
                    f"{range_start.date().isoformat()} - {range_end.date().isoformat()}"
                ),
                total_ranges=total,
                processed_ranges=index - 1,
            )
            with google_sync_execution_lock(timeout_seconds=300) as acquired:
                if not acquired:
                    raise RuntimeError(
                        "Google sync meşgul (başka bir işlem çalışıyor), lütfen tekrar deneyin"
                    )
                result = sync_google_calendar_changes(
                    user=actor,
                    db=db,
                    days_back=0,
                    days_forward=0,
                    max_appointments=max_appointments,
                    auto_import_new=auto_import_new,
                    calendar_ids=calendar_ids,
                    window_start_date=range_start.date(),
                    window_end_date=range_end.date(),
                )
            aggregate = GoogleCalendarSyncOut(
                scanned=aggregate.scanned + result.scanned,
                imported_new=aggregate.imported_new + result.imported_new,
                synced=aggregate.synced + result.synced,
                updated=aggregate.updated + result.updated,
                cancelled=aggregate.cancelled + result.cancelled,
                unchanged=aggregate.unchanged + result.unchanged,
                missing=aggregate.missing + result.missing,
                skipped=aggregate.skipped + result.skipped,
                errors=[*aggregate.errors, *result.errors][:80],
            )
            _google_sync_job_update(
                job_id,
                total_ranges=total,
                processed_ranges=index,
            )

        _google_sync_job_update(
            job_id,
            status="completed",
            finished_at=_utc_now_naive(),
            progress_message="Google senkronizasyonu tamamlandı",
            result=aggregate.model_dump(),
            error=None,
        )
    except Exception as exc:
        _google_sync_job_update(
            job_id,
            status="failed",
            finished_at=_utc_now_naive(),
            progress_message="Google senkronizasyonu hata ile sonlandı",
            error=str(exc),
        )
    finally:
        db.close()


@router.post(
    "/google-calendar/sync/jobs/start",
    response_model=GoogleCalendarSyncJobStartOut,
)
def start_google_calendar_sync_job(
    payload: GoogleCalendarSyncJobStartIn,
    admin_user: User = Depends(require_admin),
):
    ranges_payload = payload.ranges or []
    ranges: list[tuple[datetime, datetime]] = []
    if ranges_payload:
        for item in ranges_payload:
            start_dt = datetime(item.start.year, item.start.month, item.start.day)
            end_dt = datetime(item.end.year, item.end.month, item.end.day)
            if end_dt < start_dt:
                raise HTTPException(
                    status_code=400,
                    detail="Tarih aralığında bitiş tarihi başlangıçtan küçük olamaz",
                )
            ranges.append((start_dt, end_dt))
    else:
        now_local = datetime.now()
        ranges.append((max(datetime(2018, 1, 1), now_local - timedelta(days=180)), now_local + timedelta(days=365)))

    running_job_exists = False
    with _GOOGLE_SYNC_JOB_LOCK:
        running_job_exists = any(
            str(item.get("status") or "") in {"queued", "running"}
            for item in _GOOGLE_SYNC_JOBS.values()
        )
    if running_job_exists:
        raise HTTPException(
            status_code=409,
            detail="Zaten çalışan bir Google senkronizasyon işi var",
        )

    created_at = _utc_now_naive()
    job_id = uuid.uuid4().hex
    job = {
        "job_id": job_id,
        "status": "queued",
        "created_at": created_at,
        "started_at": None,
        "finished_at": None,
        "progress_message": "Sıraya alındı",
        "total_ranges": len(ranges),
        "processed_ranges": 0,
        "result": None,
        "error": None,
    }
    _google_sync_job_store(job)

    thread = threading.Thread(
        target=_run_google_sync_job,
        kwargs={
            "job_id": job_id,
            "actor_user_id": admin_user.id,
            "ranges": ranges,
            "calendar_ids": [value.strip() for value in payload.calendar_ids if value.strip()],
            "max_appointments": payload.max_appointments,
            "auto_import_new": bool(payload.auto_import_new),
        },
        daemon=True,
        name=f"google-sync-job-{job_id[:8]}",
    )
    thread.start()
    return GoogleCalendarSyncJobStartOut(
        job_id=job_id,
        status="queued",
        created_at=created_at,
    )


@router.get(
    "/google-calendar/sync/jobs/{job_id}",
    response_model=GoogleCalendarSyncJobOut,
)
def get_google_calendar_sync_job_status(
    job_id: str,
    _admin_user: User = Depends(require_admin),
):
    job = _google_sync_job_get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Senkronizasyon işi bulunamadı")
    return _google_sync_job_public_payload(job)


@router.post("/google-calendar/export/{appointment_id}", response_model=GoogleCalendarExportOut)
def export_appointment_to_google_calendar(
    appointment_id: str,
    send_updates: str = Query(default="none"),
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not _google_local_writes_enabled():
        raise HTTPException(
            status_code=409,
            detail="Lokalden Google Takvim'e yazma geçici olarak kapalı",
        )

    send_updates_value = (send_updates or "").strip() or "none"
    if send_updates_value not in {"none", "externalOnly", "all"}:
        raise HTTPException(
            status_code=400,
            detail="send_updates yalnızca none, externalOnly veya all olabilir",
        )

    item = _get_appointment_or_404(db, appointment_id)
    if item.appointment_type in {"note", "task"}:
        raise HTTPException(
            status_code=400,
            detail="Bu randevu tipi Google Calendar'a gönderilemez",
        )
    if (item.google_event_id or "").strip():
        raise HTTPException(
            status_code=409,
            detail="Bu randevu için Google event zaten kayıtlı",
        )

    target_calendar_id = _resolve_google_calendar_id_for_export(item)
    body = _google_export_body(item, actor=admin_user)
    api = _google_calendar_service(read_only=False)

    try:
        created = (
            api.events()
            .insert(
                calendarId=target_calendar_id,
                body=body,
                sendUpdates=send_updates_value,
            )
            .execute()
        )
    except Exception as exc:
        raise _google_error_to_http(exc) from exc

    calendar_summary: str | None
    try:
        meta = api.calendars().get(calendarId=target_calendar_id).execute()
        calendar_summary = str(meta.get("summary") or target_calendar_id)
    except Exception:
        calendar_summary = target_calendar_id

    before_snapshot = _appointment_snapshot(item)
    item.google_sync_source = "google_app_created"
    item.google_calendar_id = target_calendar_id
    item.google_event_id = str(created.get("id") or "").strip()
    item.google_ical_uid = _google_event_ical_uid(created)
    item.google_original_start = _google_event_original_start_key(created)
    db.add(item)
    after_snapshot = _appointment_snapshot(item)
    changes = _build_changes(before_snapshot, after_snapshot)
    _record_audit_log(
        db,
        actor=admin_user,
        action="appointment.google_exported",
        entity_type="appointment",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={
            "calendar_id": target_calendar_id,
            "calendar_summary": calendar_summary,
            "google_event_id": item.google_event_id,
            "changes": changes,
        },
    )
    db.commit()
    db.refresh(item)

    start_obj = created.get("start") or {}
    end_obj = created.get("end") or {}
    return GoogleCalendarExportOut(
        appointment_id=item.id,
        calendar_id=target_calendar_id,
        calendar_summary=calendar_summary,
        google_event_id=item.google_event_id,
        html_link=(str(created.get("htmlLink") or "") or None),
        summary=str(created.get("summary") or body.get("summary") or ""),
        location=(str(created.get("location") or "") or None),
        description=(str(created.get("description") or "") or None),
        start=str(start_obj.get("dateTime") or start_obj.get("date") or ""),
        end=(str(end_obj.get("dateTime") or end_obj.get("date") or "") or None),
    )


@router.get("/procedure-catalog/custom", response_model=list[ProcedureCatalogItemOut])
def list_custom_procedure_catalog(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ProcedureCatalogItem)
        .filter(ProcedureCatalogItem.is_active == True)  # noqa: E712
        .order_by(ProcedureCatalogItem.name.asc())
        .all()
    )
    return rows


@router.post(
    "/procedure-catalog/custom",
    response_model=ProcedureCatalogItemOut,
    status_code=status.HTTP_201_CREATED,
)
def create_custom_procedure_catalog_item(
    payload: ProcedureCatalogItemCreate,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    name = " ".join((payload.name or "").strip().split())
    if not name:
        raise HTTPException(status_code=400, detail="Ameliyat adı gerekli")
    normalized = _normalize_procedure_key(name)
    existing = (
        db.query(ProcedureCatalogItem)
        .filter(ProcedureCatalogItem.normalized_name == normalized)
        .first()
    )
    if existing:
        if not existing.is_active:
            existing.is_active = True
            existing.name = name
            db.add(existing)
            db.commit()
            db.refresh(existing)
        return existing
    row = ProcedureCatalogItem(
        name=name,
        normalized_name=normalized,
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    _record_audit_log(
        db,
        actor=admin_user,
        action="procedure_catalog_item.created",
        entity_type="procedure_catalog_item",
        entity_id=row.id,
        entity_label=row.name,
        details={},
    )
    db.commit()
    return row


@router.get("/procedure-aliases", response_model=list[ProcedureAliasOut])
def list_procedure_aliases(
    status_filter: str = Query(default="all", alias="status"),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    normalized_status = (status_filter or "all").strip().lower()
    query = db.query(ProcedureAlias).filter(ProcedureAlias.is_active == True)  # noqa: E712
    if normalized_status == "pending":
        query = query.filter(ProcedureAlias.canonical_procedure == "")
    elif normalized_status == "mapped":
        query = query.filter(ProcedureAlias.canonical_procedure != "")
    rows = query.order_by(
        ProcedureAlias.canonical_procedure.asc(),
        ProcedureAlias.seen_count.desc(),
        ProcedureAlias.raw_procedure.asc(),
    ).all()
    return rows


@router.post("/procedure-aliases/register-seen", response_model=list[ProcedureAliasOut])
def register_seen_procedure_aliases(
    payload: ProcedureAliasRegisterRequest,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = datetime.utcnow()
    touched: list[ProcedureAlias] = []
    for item in payload.items:
        raw = " ".join((item.raw_procedure or "").strip().split())
        if not raw:
            continue
        normalized = _normalize_procedure_key(raw)
        row = (
            db.query(ProcedureAlias)
            .filter(ProcedureAlias.normalized_raw_procedure == normalized)
            .first()
        )
        if row is None:
            row = ProcedureAlias(
                raw_procedure=raw,
                normalized_raw_procedure=normalized,
                canonical_procedure="",
                is_active=True,
                seen_count=1,
                last_seen_at=now,
                last_source_calendar_id=(item.source_calendar_id or "").strip(),
                last_source_calendar_summary=(item.source_calendar_summary or "").strip(),
            )
            db.add(row)
            touched.append(row)
            continue
        row.raw_procedure = raw
        row.seen_count = max(0, row.seen_count or 0) + 1
        row.last_seen_at = now
        if item.source_calendar_id is not None:
            row.last_source_calendar_id = (item.source_calendar_id or "").strip()
        if item.source_calendar_summary is not None:
            row.last_source_calendar_summary = (item.source_calendar_summary or "").strip()
        db.add(row)
        touched.append(row)
    if touched:
        db.commit()
        for row in touched:
            db.refresh(row)
    return touched


@router.post("/procedure-aliases/{alias_id}/resolve", response_model=ProcedureAliasOut)
def resolve_procedure_alias(
    alias_id: str,
    payload: ProcedureAliasResolveRequest,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    alias = db.query(ProcedureAlias).filter(ProcedureAlias.id == alias_id).first()
    if not alias:
        raise HTTPException(status_code=404, detail="Procedure alias not found")
    canonical = " ".join((payload.canonical_procedure or "").strip().split())
    if not canonical:
        raise HTTPException(status_code=400, detail="Hedef ameliyat adı gerekli")

    if payload.add_to_catalog_if_missing:
        normalized_canonical = _normalize_procedure_key(canonical)
        catalog_item = (
            db.query(ProcedureCatalogItem)
            .filter(ProcedureCatalogItem.normalized_name == normalized_canonical)
            .first()
        )
        if catalog_item is None:
            db.add(
                ProcedureCatalogItem(
                    name=canonical,
                    normalized_name=normalized_canonical,
                    is_active=True,
                )
            )
        elif not catalog_item.is_active:
            catalog_item.is_active = True
            catalog_item.name = canonical
            db.add(catalog_item)

    backfilled_appointment_ids: list[str] = []
    if alias.normalized_raw_procedure:
        rows = (
            db.query(Appointment)
            .filter(Appointment.appointment_type == "operation")
            .all()
        )
        for row in rows:
            if _normalize_procedure_key(row.procedure or "") != alias.normalized_raw_procedure:
                continue
            if (row.procedure or "").strip() == canonical:
                continue
            row.procedure = canonical
            db.add(row)
            backfilled_appointment_ids.append(row.id)

    alias.canonical_procedure = canonical
    alias.is_active = payload.is_active
    db.add(alias)
    _record_audit_log(
        db,
        actor=admin_user,
        action="procedure_alias.resolved",
        entity_type="procedure_alias",
        entity_id=alias.id,
        entity_label=alias.raw_procedure,
        details={
            "canonical_procedure": canonical,
            "backfilled_appointments": len(backfilled_appointment_ids),
        },
    )
    db.commit()
    db.refresh(alias)
    return alias


@router.post("/closed-days", response_model=CalendarClosedDayOut, status_code=status.HTTP_201_CREATED)
def close_day_for_appointments(
    payload: CalendarClosedDayCreate,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    existing = db.query(CalendarClosedDay).filter(CalendarClosedDay.day == payload.day).first()
    if existing:
        return existing

    row = CalendarClosedDay(
        day=payload.day,
        note=(payload.note or "").strip(),
        created_by_user_id=admin_user.id,
    )
    db.add(row)
    db.flush()
    _record_audit_log(
        db,
        actor=admin_user,
        action="calendar.day_closed",
        entity_type="calendar_closed_day",
        entity_id=row.id,
        entity_label=row.day.isoformat(),
        details={"changes": [{"field": "day", "before": None, "after": row.day.isoformat()}]},
    )
    db.commit()
    db.refresh(row)
    return row


@router.delete("/closed-days/{day_value}", status_code=status.HTTP_204_NO_CONTENT)
def open_day_for_appointments(
    day_value: date,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.query(CalendarClosedDay).filter(CalendarClosedDay.day == day_value).first()
    if not row:
        return None

    _record_audit_log(
        db,
        actor=admin_user,
        action="calendar.day_opened",
        entity_type="calendar_closed_day",
        entity_id=row.id,
        entity_label=row.day.isoformat(),
        details={"changes": [{"field": "day", "before": row.day.isoformat(), "after": None}]},
    )
    db.delete(row)
    db.commit()
    return None


@router.get("/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(
    limit: int = Query(default=200, ge=1, le=2000),
    entity_type: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    _: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    query = db.query(AuditLog)
    if entity_type:
        query = query.filter(AuditLog.entity_type == entity_type)
    if entity_id:
        query = query.filter(AuditLog.entity_id == entity_id)
    if action:
        query = query.filter(AuditLog.action == action)
    rows = query.order_by(AuditLog.created_at.desc()).limit(limit).all()
    return [_serialize_audit_log(row) for row in rows]


@router.get("/notifications", response_model=list[ClinicNotificationOut])
def list_notifications(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "appointment",
            AuditLog.action.in_(
                [
                    "appointment.created",
                    "appointment.updated",
                    "appointment.google_synced",
                ]
            ),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(limit * 3)
        .all()
    )
    result: list[ClinicNotificationOut] = []
    for row in rows:
        details = _parse_audit_details(row.details_json)
        event = _audit_notification_event(row, details)
        if event is None:
            continue
        can_view, item = _can_view_notification_for_audit(user, row, db)
        if not can_view:
            continue
        result.append(_serialize_notification(row, details, item=item))
        if len(result) >= limit:
            break
    return result


@router.post("/appointments", response_model=AppointmentOut, status_code=status.HTTP_201_CREATED)
def create_appointment(
    payload: AppointmentCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not (_is_admin_like(user) or _is_advisor(user)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu rol ile randevu oluşturamazsınız",
        )

    is_operation = payload.appointment_type == "operation"
    patient_advisor = payload.patient_advisor or ""
    if _is_advisor(user):
        advisor_name = (user.advisor_name or "").strip()
        if not advisor_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Danışman hesabı için danışman adı tanımlı değil",
            )
        patient_advisor = advisor_name
    effective_scheduled_at = payload.scheduled_at
    if payload.status == "cancelled":
        effective_scheduled_at = _move_cancelled_to_week_sunday(effective_scheduled_at)
    is_cancelled = payload.status == "cancelled"

    if _requires_open_day(payload.appointment_type) and not is_cancelled:
        _ensure_appointment_day_open(db, effective_scheduled_at.date())
    if (
        payload.appointment_type == "control"
        and not payload.skip_control_history_check
        and not is_cancelled
    ):
        _ensure_control_has_operation_history(
            db,
            patient_name=payload.patient_name,
            scheduled_at=effective_scheduled_at,
        )
    images = _normalize_appointment_images(payload.images)
    is_note = payload.appointment_type == "note"
    item = Appointment(
        user_id=user.id,
        patient_name=payload.patient_name,
        phone=payload.phone,
        doctor=payload.doctor,
        hospital=payload.hospital or "",
        appointment_type=payload.appointment_type,
        procedure=payload.procedure,
        agency=_normalize_agency_value(payload.agency or ""),
        patient_advisor=patient_advisor,
        interpreter=payload.interpreter or "",
        hotel=payload.hotel or "",
        transfer=payload.transfer or "",
        google_sync_source=payload.google_sync_source,
        google_calendar_id=(payload.google_calendar_id or "").strip(),
        google_event_id=(payload.google_event_id or "").strip(),
        scheduled_at=effective_scheduled_at,
        time_unknown=payload.time_unknown if is_operation else False,
        deposit=payload.deposit if is_operation else 0.0,
        currency=payload.currency if is_operation else "TRY",
        status=payload.status,
        revenue=payload.revenue if is_operation else 0.0,
        cost=payload.cost if is_operation else 0.0,
        payment_status=payload.payment_status if is_operation else "paid",
        note_visibility=payload.note_visibility if is_note else "public",
        created_by_name=_actor_display_name(user),
        note=payload.note or "",
        images_json=_images_to_json(images),
    )
    if payload.import_created_at is not None:
        item.created_at = payload.import_created_at
    db.add(item)
    if _should_sync_patient_card(payload.appointment_type):
        _upsert_patient_card(
            db,
            actor=user,
            patient_name=payload.patient_name,
            phone=payload.phone,
        )
    db.flush()
    changes = _build_changes({}, _appointment_snapshot(item), omit_empty=True)
    _record_audit_log(
        db,
        actor=user,
        action="appointment.created",
        entity_type="appointment",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={"changes": changes},
    )
    db.commit()
    db.refresh(item)

    should_auto_export = (
        _google_local_writes_enabled()
        and
        (item.google_event_id or "").strip() == ""
        and (item.google_sync_source or "").strip().lower() != "google_import"
        and item.appointment_type
        in {
            "operation",
            "consultation",
            "filler_botox",
            "control",
            "local",
            "transfer",
        }
    )
    if should_auto_export:
        target_calendar_id = ""
        try:
            target_calendar_id = _resolve_google_calendar_id_for_export(item)
            api = _google_calendar_service(read_only=False)
            body = _google_export_body(item, actor=user)
            created = (
                api.events()
                .insert(
                    calendarId=target_calendar_id,
                    body=body,
                    sendUpdates="none",
                )
                .execute()
            )
            item.google_sync_source = "google_app_created"
            item.google_calendar_id = target_calendar_id
            item.google_event_id = str(created.get("id") or "").strip()
            item.google_ical_uid = _google_event_ical_uid(created)
            item.google_original_start = _google_event_original_start_key(created)
            db.add(item)
            _record_audit_log(
                db,
                actor=user,
                action="appointment.google_exported",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": target_calendar_id,
                    "google_event_id": item.google_event_id,
                    "google_html_link": str(created.get("htmlLink") or ""),
                    "google_signature": _google_event_signature(created),
                },
            )
            db.commit()
            db.refresh(item)
        except Exception as exc:
            _record_audit_log(
                db,
                actor=user,
                action="appointment.google_export_failed",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": target_calendar_id,
                    "google_event_id": (item.google_event_id or "").strip(),
                    "error": str(exc),
                },
            )
            db.commit()
    return _serialize_appointment_for_user(user, item)


@router.patch("/appointments/{appointment_id}/note", response_model=AppointmentOut)
def update_appointment_note(
    appointment_id: str,
    payload: AppointmentNoteUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    if not _can_edit_appointment_note(user, item):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu randevu için not güncelleme yetkiniz yok",
        )
    new_note = payload.note or ""
    if item.note != new_note:
        before_snapshot = {"note": item.note}
        item.note = new_note
        db.add(item)
        changes = _build_changes(before_snapshot, {"note": item.note})
        _record_audit_log(
            db,
            actor=user,
            action="appointment.note_updated",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={"changes": changes},
        )
        db.commit()
        db.refresh(item)
    return _serialize_appointment_for_user(user, item)


@router.patch("/appointments/{appointment_id}/images", response_model=AppointmentOut)
def update_appointment_images(
    appointment_id: str,
    payload: AppointmentImagesUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    if not _can_edit_appointment_images(user, item):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu randevu için görsel güncelleme yetkiniz yok",
        )

    normalized_images = _normalize_appointment_images(payload.images)
    before_snapshot = {
        "images": [
            _audit_image_value(image)
            for image in _parse_appointment_images_json(item.images_json)
        ]
    }
    after_snapshot = {"images": [_audit_image_value(image) for image in normalized_images]}
    changes = _build_changes(before_snapshot, after_snapshot)
    if changes:
        item.images_json = _images_to_json(normalized_images)
        db.add(item)
        _record_audit_log(
            db,
            actor=user,
            action="appointment.images_updated",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={"changes": changes},
        )
        db.commit()
        db.refresh(item)
    return _serialize_appointment_for_user(user, item)


@router.patch("/appointments/{appointment_id}", response_model=AppointmentOut)
def update_appointment(
    appointment_id: str,
    payload: AppointmentUpdate,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    before_snapshot = _appointment_snapshot(item)
    original_day = item.scheduled_at.date()
    data = payload.model_dump(exclude_unset=True)
    next_appointment_type = data.get("appointment_type", item.appointment_type)
    next_patient_name = data.get("patient_name", item.patient_name)
    next_status = data.get("status", item.status)
    _restore_pre_cancel_scheduled_at_if_applicable(
        db,
        item=item,
        next_status=next_status,
        data=data,
    )
    target_scheduled_at = data.get("scheduled_at", item.scheduled_at)
    if next_status == "cancelled":
        target_scheduled_at = _move_cancelled_to_week_sunday(target_scheduled_at)
        data["scheduled_at"] = target_scheduled_at
    target_day = target_scheduled_at.date()
    is_cancelled = next_status == "cancelled"

    if _requires_open_day(next_appointment_type) and not is_cancelled:
        should_check_open_day = (
            target_day != original_day
            or not _requires_open_day(item.appointment_type)
        )
        if should_check_open_day:
            _ensure_appointment_day_open(db, target_day)
    if next_appointment_type == "control" and not is_cancelled:
        _ensure_control_has_operation_history(
            db,
            patient_name=next_patient_name,
            scheduled_at=target_scheduled_at,
            exclude_appointment_id=item.id,
        )

    if "note" in data and data["note"] is None:
        data["note"] = ""
    for field in (
        "hospital",
        "agency",
        "patient_advisor",
        "interpreter",
        "hotel",
        "transfer",
        "google_calendar_id",
        "google_event_id",
    ):
        if field in data and data[field] is None:
            data[field] = ""
    if "google_sync_source" in data and data["google_sync_source"] is None:
        data["google_sync_source"] = "none"
    if "currency" in data and data["currency"] is None:
        data["currency"] = "TRY"
    if "time_unknown" in data and data["time_unknown"] is None:
        data["time_unknown"] = False
    if "agency" in data:
        data["agency"] = _normalize_agency_value(data["agency"])
    if "images" in data:
        data["images_json"] = _images_to_json(
            _normalize_appointment_images(data.pop("images"))
        )
    for key, value in data.items():
        setattr(item, key, value)

    if item.appointment_type != "operation":
        item.time_unknown = False
        item.deposit = 0.0
        item.currency = "TRY"
        item.revenue = 0.0
        item.cost = 0.0
        item.payment_status = "paid"

    if item.appointment_type != "note":
        item.note_visibility = "public"
    else:
        item.note_visibility = _normalize_note_visibility(item.note_visibility)
    if _should_sync_patient_card(item.appointment_type):
        _upsert_patient_card(
            db,
            actor=admin_user,
            patient_name=item.patient_name,
            phone=item.phone,
        )
    if not (item.created_by_name or "").strip():
        actor_user = db.query(User).filter(User.id == item.user_id).first()
        item.created_by_name = _actor_display_name(actor_user or admin_user)

    db.add(item)
    after_snapshot = _appointment_snapshot(item)
    changes = _build_changes(before_snapshot, after_snapshot)
    if changes:
        _record_audit_log(
            db,
            actor=admin_user,
            action="appointment.updated",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={"changes": changes},
        )
    db.commit()
    db.refresh(item)

    if (
        _google_local_writes_enabled()
        and
        changes
        and (item.google_calendar_id or "").strip()
        and (item.google_event_id or "").strip()
    ):
        target_calendar_id = _expand_google_calendar_id(item.google_calendar_id or "")
        try:
            api = _google_calendar_service(read_only=False)
            body = _google_export_body(item, actor=admin_user)
            updated_event = (
                api.events()
                .patch(
                    calendarId=target_calendar_id,
                    eventId=(item.google_event_id or "").strip(),
                    body=body,
                    sendUpdates="none",
                )
                .execute()
            )
            if target_calendar_id != (item.google_calendar_id or "").strip():
                item.google_calendar_id = target_calendar_id
            next_google_ical_uid = _google_event_ical_uid(updated_event)
            if (item.google_ical_uid or "").strip() != next_google_ical_uid:
                item.google_ical_uid = next_google_ical_uid
            next_google_original_start = _google_event_original_start_key(updated_event)
            if (item.google_original_start or "").strip() != next_google_original_start:
                item.google_original_start = next_google_original_start
            db.add(item)
            _record_audit_log(
                db,
                actor=admin_user,
                action="appointment.google_export_synced",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": target_calendar_id,
                    "google_event_id": (item.google_event_id or "").strip(),
                    "google_updated": str(updated_event.get("updated") or ""),
                    "google_signature": _google_event_signature(updated_event),
                    "changes": changes,
                },
            )
            db.commit()
            db.refresh(item)
        except Exception as exc:
            _record_audit_log(
                db,
                actor=admin_user,
                action="appointment.google_export_sync_failed",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "calendar_id": target_calendar_id,
                    "google_event_id": (item.google_event_id or "").strip(),
                    "error": str(exc),
                },
            )
            db.commit()
    return _serialize_appointment_for_user(admin_user, item)


@router.delete("/appointments/{appointment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_appointment(
    appointment_id: str,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    before_snapshot = _appointment_snapshot(item)
    changes = _build_changes(before_snapshot, {}, omit_empty=True)
    _record_audit_log(
        db,
        actor=admin_user,
        action="appointment.deleted",
        entity_type="appointment",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={"changes": changes},
    )
    db.delete(item)
    db.commit()
    return None


@router.get("/surgeries", response_model=list[SurgeryOut])
def list_surgeries(
    payment_status: PaymentStatus | None = Query(default=None),
    month: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    query = db.query(Surgery).filter(Surgery.user_id == user.id)

    if payment_status:
        query = query.filter(Surgery.payment_status == payment_status)
    if month:
        start_date, end_date = _month_range(month)
        query = query.filter(Surgery.surgery_date >= start_date, Surgery.surgery_date < end_date)

    return query.order_by(Surgery.surgery_date.desc()).all()


@router.post("/surgeries", response_model=SurgeryOut, status_code=status.HTTP_201_CREATED)
def create_surgery(
    payload: SurgeryCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = Surgery(
        user_id=user.id,
        patient_name=payload.patient_name,
        surgery_type=payload.surgery_type,
        surgeon=payload.surgeon,
        surgery_date=payload.surgery_date,
        revenue=payload.revenue,
        cost=payload.cost,
        payment_status=payload.payment_status,
        note=payload.note or "",
    )
    db.add(item)
    db.flush()
    changes = _build_changes({}, _surgery_snapshot(item), omit_empty=True)
    _record_audit_log(
        db,
        actor=user,
        action="surgery.created",
        entity_type="surgery",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={"changes": changes},
    )
    db.commit()
    db.refresh(item)
    return item


@router.patch("/surgeries/{surgery_id}", response_model=SurgeryOut)
def update_surgery(
    surgery_id: str,
    payload: SurgeryUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = _get_surgery_or_404(db, user, surgery_id)
    before_snapshot = _surgery_snapshot(item)
    data = payload.model_dump(exclude_unset=True)
    if "note" in data and data["note"] is None:
        data["note"] = ""

    for key, value in data.items():
        setattr(item, key, value)

    db.add(item)
    after_snapshot = _surgery_snapshot(item)
    changes = _build_changes(before_snapshot, after_snapshot)
    if changes:
        _record_audit_log(
            db,
            actor=user,
            action="surgery.updated",
            entity_type="surgery",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={"changes": changes},
        )
    db.commit()
    db.refresh(item)
    return item


@router.delete("/surgeries/{surgery_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_surgery(
    surgery_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = _get_surgery_or_404(db, user, surgery_id)
    before_snapshot = _surgery_snapshot(item)
    changes = _build_changes(before_snapshot, {}, omit_empty=True)
    _record_audit_log(
        db,
        actor=user,
        action="surgery.deleted",
        entity_type="surgery",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={"changes": changes},
    )
    db.delete(item)
    db.commit()
    return None
