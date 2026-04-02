import base64
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from http.cookiejar import CookieJar
import hashlib
from html import unescape
import json
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request as UrlRequest, build_opener
import re
import threading
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse
from pathlib import Path
from typing import Any
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy import and_, or_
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
from ...core.institutions import InstitutionResolver, sync_appointment_institutions
from ...core.deps import (
    get_current_user,
    get_db,
    require_admin,
    require_super_admin,
)
from ...db.session import SessionLocal
from ...models.audit_log import AuditLog
from ...models.appointment import Appointment
from ...models.agency_catalog_item import AgencyCatalogItem
from ...models.calendar_closed_day import CalendarClosedDay
from ...models.patient_card import PatientCard
from ...models.procedure_alias import ProcedureAlias
from ...models.procedure_catalog_item import ProcedureCatalogItem
from ...models.institution import Institution, InstitutionRole, InstitutionRoleType
from ...models.surgery import Surgery
from ...models.user import User, UserRole
from ...schemas.clinic import (
    AuditLogOut,
    ClinicNotificationCountsOut,
    ClinicNotificationOut,
    CalendarClosedDayCreate,
    CalendarClosedDayOut,
    CalendarAvailabilityOut,
    CalendarAvailabilitySlotOut,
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
    AgencyCatalogItemCreate,
    AgencyCatalogItemOut,
    AgencyCatalogItemUpdate,
    InstitutionOut,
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
    "hospital_institution_id",
    "appointment_type",
    "procedure",
    "agency",
    "agency_institution_id",
    "patient_advisor",
    "advisor_user_id",
    "interpreter",
    "hotel",
    "transfer",
    "google_sync_source",
    "google_calendar_id",
    "google_event_id",
    "google_ical_uid",
    "google_original_start",
    "scheduled_at",
    "original_scheduled_at",
    "cancelled_at",
    "time_unknown",
    "deposit",
    "currency",
    "status",
    "revenue",
    "cost",
    "payment_status",
    "note_visibility",
    "created_by_name",
    "crm_booking_id",
    "crm_patient_id",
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
    "reem masri",
}

_GOOGLE_EVENT_URL_RE = re.compile(
    r"https://www\.google\.com/calendar/event\?[^\s]*",
    flags=re.IGNORECASE,
)
_GOOGLE_HTML_TAG_RE = re.compile(
    r"<\s*/?\s*[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^<>]*?)?>",
    flags=re.IGNORECASE,
)
_GOOGLE_HTML_BR_RE = re.compile(
    r"<\s*br\s*/?\s*>",
    flags=re.IGNORECASE,
)

_GOOGLE_SYNC_JOB_LOCK = threading.Lock()
_GOOGLE_SYNC_JOBS: dict[str, dict[str, Any]] = {}
_GOOGLE_SYNC_JOB_MAX_ITEMS = 32
_GOOGLE_HOSPITAL_SWITCH_DATE = date(2024, 8, 12)
_GOOGLE_DEFAULT_HOSPITAL_BEFORE_SWITCH = "Istanbul Aesthetic Center"
_GOOGLE_DEFAULT_HOSPITAL_AFTER_SWITCH = "Özel Orion Cerrahi Tıp merkezi"
_GOOGLE_NEXT_DAY_CALL_NOTE_LABEL = "Bir sonraki Günün Ameliyat Hastaları Aranacak"
_GOOGLE_ADVISOR_ALIAS_BY_SCOPE: dict[str, str] = {
    "engin": "Engin Yeşilırmak",
    "engin bey": "Engin Yeşilırmak",
    "yuksel by": "Yüksel",
    "jasmine": "Jasmin",
    "yasmin": "Jasmin",
}
_GOOGLE_IMEP_MAIN_CALENDAR_ID = "imepestetik@gmail.com"
_GOOGLE_CLOSED_DAY_NOTE_PREFIX = "Google kapalı gün"
_GOOGLE_DOCTOR_UNAVAILABLE_KEYWORDS: tuple[str, ...] = (
    "trip",
    "tatil",
    "izin",
    "seyahat",
    "out of office",
    "ooo",
    "doktor yok",
    "hekim yok",
)
_AVAILABILITY_SLOT_START_HOUR = 8
_AVAILABILITY_SLOT_END_HOUR = 22
_AVAILABILITY_FULL_THRESHOLD = 3
_COMFORT_OPERATION_SLOT_START_HOUR = 8
_GOOGLE_LAYOUT_ITEMS_PER_SLOT = 1
_GOOGLE_LAYOUT_GAP_HOURS = 1
_GOOGLE_LAYOUT_ORDER = (
    "operation",
    "hair_transplant",
    "control",
    "consultation",
    "filler_botox",
)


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


def _normalize_audit_datetime_like(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return ""
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return value
    else:
        return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.isoformat()


def _audit_datetime_like_to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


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


def _is_imep_main_registry_item(item: GoogleCalendarRegistryItem | None) -> bool:
    if item is None:
        return False
    return _expand_google_calendar_id(item.id or "") == _expand_google_calendar_id(
        _GOOGLE_IMEP_MAIN_CALENDAR_ID
    )


def _is_imep_main_calendar_id(value: str | None) -> bool:
    return _expand_google_calendar_id(value or "") == _expand_google_calendar_id(
        _GOOGLE_IMEP_MAIN_CALENDAR_ID
    )


def _google_event_date_range(event: dict[str, Any]) -> tuple[date | None, date | None]:
    start_dt = _google_event_start_to_local_naive(event.get("start"))
    if start_dt is None:
        return None, None

    start_day = start_dt.date()
    end_obj = event.get("end")
    end_dt = _google_event_start_to_local_naive(end_obj)
    end_day = start_day

    if isinstance(end_obj, dict):
        raw_end_date = str(end_obj.get("date") or "").strip()
        if raw_end_date:
            try:
                parsed_end_date = date.fromisoformat(raw_end_date)
            except ValueError:
                parsed_end_date = None
            if parsed_end_date is not None:
                # Google all-day events use exclusive end-date.
                if parsed_end_date > start_day:
                    end_day = parsed_end_date - timedelta(days=1)
                else:
                    end_day = start_day
        elif end_dt is not None:
            end_day = end_dt.date()
    elif end_dt is not None:
        end_day = end_dt.date()

    if end_day < start_day:
        end_day = start_day
    return start_day, end_day


def _google_should_close_days_for_event(
    *,
    calendar_registry_item: GoogleCalendarRegistryItem | None,
    summary: str,
    description: str,
    location: str,
    start_day: date | None,
    end_day: date | None,
    is_next_day_call_note: bool,
    event_is_cancelled: bool,
) -> bool:
    if is_next_day_call_note or event_is_cancelled:
        return False
    if start_day is None or end_day is None:
        return False

    spans_multiple_days = end_day > start_day
    normalized_blob = _normalize_google_summary_key(
        " ".join(
            part
            for part in [summary or "", description or "", location or ""]
            if (part or "").strip()
        )
    )
    def _contains_keyword(blob: str, keyword: str) -> bool:
        normalized_keyword = _normalize_google_summary_key(keyword)
        if not normalized_keyword:
            return False
        if " " in normalized_keyword:
            return normalized_keyword in blob
        return re.search(
            rf"(?<![a-z0-9]){re.escape(normalized_keyword)}(?![a-z0-9])",
            blob,
        ) is not None

    has_unavailable_keyword = any(
        _contains_keyword(normalized_blob, keyword)
        for keyword in _GOOGLE_DOCTOR_UNAVAILABLE_KEYWORDS
    )

    if _is_imep_main_registry_item(calendar_registry_item):
        return spans_multiple_days or has_unavailable_keyword
    return has_unavailable_keyword


def _google_closed_day_note_for_event(
    *,
    summary: str,
    start_day: date,
    end_day: date,
    calendar_summary: str,
) -> str:
    title = " ".join((summary or "").split()) or "Google etkinliği"
    if end_day > start_day:
        span = f"{start_day.strftime('%d.%m.%Y')} - {end_day.strftime('%d.%m.%Y')}"
    else:
        span = start_day.strftime("%d.%m.%Y")
    calendar_label = " ".join((calendar_summary or "").split())
    if calendar_label:
        return f"{_GOOGLE_CLOSED_DAY_NOTE_PREFIX}: {title} ({span}) [{calendar_label}]"
    return f"{_GOOGLE_CLOSED_DAY_NOTE_PREFIX}: {title} ({span})"


def _upsert_google_closed_days_for_range(
    db: Session,
    *,
    created_by_user_id: str,
    start_day: date,
    end_day: date,
    note: str,
) -> int:
    changed = 0
    safe_note = (note or "").strip()
    current_day = start_day
    while current_day <= end_day:
        existing = (
            db.query(CalendarClosedDay)
            .filter(CalendarClosedDay.day == current_day)
            .first()
        )
        if existing is None:
            db.add(
                CalendarClosedDay(
                    day=current_day,
                    note=safe_note,
                    created_by_user_id=created_by_user_id,
                )
            )
            changed += 1
        else:
            existing_note = (existing.note or "").strip()
            if not existing_note or existing_note.startswith(
                f"{_GOOGLE_CLOSED_DAY_NOTE_PREFIX}:"
            ):
                if existing_note != safe_note:
                    existing.note = safe_note
                    db.add(existing)
                    changed += 1
        current_day += timedelta(days=1)
    return changed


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
    datetime_fields = {"scheduled_at", "original_scheduled_at", "cancelled_at", "created_at"}
    for field in sorted(set(before.keys()) | set(after.keys())):
        before_value = _normalize_audit_value(before.get(field))
        after_value = _normalize_audit_value(after.get(field))
        if field in datetime_fields:
            before_value = _normalize_audit_datetime_like(before_value)
            after_value = _normalize_audit_datetime_like(after_value)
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


def _audit_change_fields(details: dict[str, Any]) -> set[str]:
    result: set[str] = set()
    for change in _audit_detail_changes(details):
        field = str(change.get("field") or "").strip()
        if field:
            result.add(field)
    return result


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


def _move_datetime_to_current_week_sunday(value: datetime) -> datetime:
    # Python weekday(): Monday=0 ... Sunday=6
    days_until_sunday = (6 - value.weekday()) % 7
    target_day = value + timedelta(days=days_until_sunday)
    return datetime.combine(target_day.date(), value.time())


def _now_utc_naive() -> datetime:
    return datetime.utcnow().replace(tzinfo=None)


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

    if item.original_scheduled_at is not None:
        data["scheduled_at"] = item.original_scheduled_at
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
    if row.action in {"appointment.created", "appointment.crm_doctor_created"}:
        if str(details.get("moved_from_appointment_id") or "").strip():
            return "updated"
        return "created"
    if row.action == "appointment.deleted":
        return "deleted"
    if row.action == "appointment.crm_doctor_missing_cancelled":
        return "cancelled"
    if row.action in {
        "appointment.crm_doctor_updated",
        "appointment.crm_doctor_linked",
        "appointment.crm_doctor_skipped_non_comfort",
    }:
        return "updated"
    if row.action not in {"appointment.updated", "appointment.google_synced"}:
        return None
    status_after = _audit_change_value(details, "status", "after")
    status_before = _audit_change_value(details, "status", "before")
    if status_after == "cancelled" and status_before != "cancelled":
        if str(details.get("moved_to_appointment_id") or "").strip():
            return None
        return "cancelled"
    return "updated"


def _normalize_notification_event_group(value: str | None) -> str:
    normalized = str(value or "all").strip().lower()
    if normalized in {"updated", "created", "cancelled_deleted", "all"}:
        return normalized
    return "all"


def _notification_event_matches_group(event: str, group: str) -> bool:
    normalized_group = _normalize_notification_event_group(group)
    if normalized_group == "updated":
        return event == "updated"
    if normalized_group == "created":
        return event == "created"
    if normalized_group == "cancelled_deleted":
        return event in {"cancelled", "deleted"}
    return True


def _can_view_notification_for_audit(user: User, row: AuditLog, db: Session) -> tuple[bool, Appointment | None]:
    item = db.query(Appointment).filter(Appointment.id == row.entity_id).first()
    if item is not None:
        return _can_view_appointment_record(user, item), item
    # Deleted/missing appointments: allow only admin-like and advisors (generic event visibility).
    return (_is_admin_like(user) or _is_advisor(user), None)


_NOTIFICATION_CHANGE_IGNORED_FIELDS = {
    "google_sync_source",
    "google_calendar_id",
    "google_event_id",
    "google_ical_uid",
    "google_original_start",
    "hospital_institution_id",
    "agency_institution_id",
    "note_visibility",
    "created_by_name",
}

_NOTIFICATION_FIELD_LABELS = {
    "patient_name": "Hasta",
    "phone": "Telefon",
    "doctor": "Doktor",
    "hospital": "Hastane",
    "appointment_type": "Randevu türü",
    "procedure": "İşlem",
    "agency": "Acenta",
    "patient_advisor": "Danışman",
    "advisor_user_id": "Danışman",
    "interpreter": "Tercüman",
    "hotel": "Otel",
    "transfer": "Transfer",
    "scheduled_at": "Randevu tarihi",
    "original_scheduled_at": "Ameliyat tarihi",
    "cancelled_at": "İptal tarihi",
    "status": "Durum",
    "note": "Not",
    "images": "Görsel",
    "deposit": "Kapora",
    "revenue": "Gelir",
    "cost": "Hastane ücreti",
    "payment_status": "Ödeme durumu",
}

_NOTIFICATION_APPOINTMENT_TYPE_LABELS = {
    "operation": "Ameliyat",
    "consultation": "Muayene",
    "preop_consultation": "Ameliyat öncesi muayene",
    "video_call": "Video Call",
    "control": "Kontrol",
    "filler_botox": "Dolgu/Botoks",
    "local": "Lokal",
    "transfer": "Transfer",
    "note": "Not",
    "task": "Görev",
}

_NOTIFICATION_STATUS_LABELS = {
    "planned": "Planlandı",
    "completed": "Tamamlandı",
    "cancelled": "İptal",
}

_NOTIFICATION_PAYMENT_STATUS_LABELS = {
    "paid": "Ödendi",
    "pending": "Bekliyor",
}


def _notification_short_text(value: str, *, limit: int = 110) -> str:
    text = " ".join(value.split()).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _notification_datetime_text(value: Any) -> str:
    parsed = _parse_audit_datetime(value)
    if parsed is None:
        raw = str(value or "").strip()
        return raw or "Boş"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=3)))
    localized = parsed.astimezone(timezone(timedelta(hours=3)))
    return localized.strftime("%d.%m.%Y %H:%M")


def _notification_value_text(field: str, value: Any) -> str:
    if isinstance(value, list):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return ", ".join(parts) if parts else "Boş"
    if value is None:
        return "Boş"
    text = str(value).strip()
    if not text:
        return "Boş"
    if field == "appointment_type":
        return _NOTIFICATION_APPOINTMENT_TYPE_LABELS.get(text, text)
    if field == "status":
        return _NOTIFICATION_STATUS_LABELS.get(text, text)
    if field == "payment_status":
        return _NOTIFICATION_PAYMENT_STATUS_LABELS.get(text, text)
    if field in {"scheduled_at", "original_scheduled_at", "cancelled_at"}:
        return _notification_datetime_text(value)
    if field == "note":
        lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().lower().startswith("kaynak:")
        ]
        if not lines:
            return "Boş"
        return _notification_short_text(" / ".join(lines))
    return text


def _notification_split_items(value: Any) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[,;/\n]+", text) if part.strip()]


def _notification_procedure_change_lines(before: Any, after: Any) -> list[str]:
    before_items = _notification_split_items(before)
    after_items = _notification_split_items(after)
    before_map = {_normalize_procedure_key(item): item for item in before_items}
    after_map = {_normalize_procedure_key(item): item for item in after_items}
    added = [
        after_map[key]
        for key in after_map.keys()
        if key and key not in before_map
    ]
    removed = [
        before_map[key]
        for key in before_map.keys()
        if key and key not in after_map
    ]
    lines: list[str] = []
    if added:
        lines.append(f"İşlem eklendi: {', '.join(added)}")
    if removed:
        lines.append(f"İşlem çıkarıldı: {', '.join(removed)}")
    if not lines:
        before_text = _notification_value_text("procedure", before)
        after_text = _notification_value_text("procedure", after)
        if before_text != after_text:
            lines.append(f"İşlem: {before_text} → {after_text}")
    return lines


def _notification_note_change_lines(before: Any, after: Any) -> list[str]:
    def _note_lines(value: Any, *, include_source: bool) -> list[str]:
        lines: list[str] = []
        for line in str(value or "").splitlines():
            normalized = " ".join(str(line).split()).strip()
            if not normalized:
                continue
            if not include_source and normalized.casefold().startswith("kaynak:"):
                continue
            lines.append(normalized)
        return lines

    def _diff_items(before_items: list[str], after_items: list[str]) -> tuple[list[str], list[str]]:
        before_counter = Counter(before_items)
        after_counter = Counter(after_items)
        added_items: list[str] = []
        removed_items: list[str] = []
        for value in after_items:
            if before_counter[value] > 0:
                before_counter[value] -= 1
            else:
                added_items.append(value)
        for value in before_items:
            if after_counter[value] > 0:
                after_counter[value] -= 1
            else:
                removed_items.append(value)
        return added_items, removed_items

    def _join_preview(items: list[str], *, limit: int = 2) -> str:
        if not items:
            return ""
        preview = [
            _notification_short_text(item, limit=90)
            for item in items[:limit]
        ]
        remaining = len(items) - len(preview)
        suffix = f" (+{remaining})" if remaining > 0 else ""
        return " | ".join(preview) + suffix

    before_lines = _note_lines(before, include_source=False)
    after_lines = _note_lines(after, include_source=False)
    added, removed = _diff_items(before_lines, after_lines)
    lines: list[str] = []
    if len(added) == 1 and len(removed) == 1:
        lines.append(
            "Not güncellendi: "
            f"{_notification_short_text(removed[0], limit=80)} → "
            f"{_notification_short_text(added[0], limit=80)}"
        )
    else:
        if added:
            lines.append(f"Not eklendi: {_join_preview(added)}")
        if removed:
            lines.append(f"Not çıkarıldı: {_join_preview(removed)}")

    if not lines:
        before_all_lines = _note_lines(before, include_source=True)
        after_all_lines = _note_lines(after, include_source=True)
        added_all, removed_all = _diff_items(before_all_lines, after_all_lines)
        if added_all or removed_all:
            if len(added_all) == 1 and len(removed_all) == 1:
                before_line = removed_all[0]
                after_line = added_all[0]
                if (
                    before_line.casefold().startswith("kaynak:")
                    and after_line.casefold().startswith("kaynak:")
                ):
                    pass
                else:
                    lines.append(
                        "Not güncellendi: "
                        f"{_notification_short_text(before_line, limit=80)} → "
                        f"{_notification_short_text(after_line, limit=80)}"
                    )
            else:
                if added_all:
                    lines.append(f"Not eklendi: {_join_preview(added_all)}")
                if removed_all:
                    lines.append(f"Not çıkarıldı: {_join_preview(removed_all)}")
    if not lines:
        before_text = _notification_value_text("note", before)
        after_text = _notification_value_text("note", after)
        if before_text != after_text:
            lines.append(f"Not güncellendi: {before_text} → {after_text}")
    return lines


def _notification_calendar_label(calendar_id: Any) -> str:
    raw = str(calendar_id or "").strip()
    if not raw:
        return ""
    registry_item = registry_item_by_id(raw)
    if registry_item is not None and (registry_item.summary or "").strip():
        return " ".join((registry_item.summary or "").split())
    return raw


def _notification_short_id(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 12:
        return raw
    return f"{raw[:8]}…{raw[-4:]}"


def _notification_move_change_lines(details: dict[str, Any], event: str) -> list[str]:
    moved_from_id = str(details.get("moved_from_appointment_id") or "").strip()
    moved_to_id = str(details.get("moved_to_appointment_id") or "").strip()
    moved_from_calendar = _notification_calendar_label(
        details.get("moved_from_calendar_id")
    )
    moved_to_calendar = _notification_calendar_label(
        details.get("moved_to_calendar_id")
    )

    lines: list[str] = []
    if moved_from_calendar and moved_to_calendar and moved_from_calendar != moved_to_calendar:
        lines.append(f"Takvim: {moved_from_calendar} → {moved_to_calendar}")
    elif moved_from_id or moved_to_id:
        lines.append("Takvim değişti")
    return lines


_NOTIFICATION_MOVE_COMPARE_FIELDS = {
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
    "scheduled_at",
    "time_unknown",
    "deposit",
    "currency",
    "revenue",
    "cost",
    "payment_status",
    "note",
    "images",
}


def _notification_move_compare_note(value: Any) -> str:
    lines: list[str] = []
    for line in str(value or "").splitlines():
        normalized = " ".join(str(line).split()).strip()
        if not normalized:
            continue
        normalized_key = _normalize_export_key(normalized)
        if normalized_key.startswith("iptal tarihi:"):
            continue
        if normalized_key.startswith("kaynak:"):
            continue
        lines.append(normalized)
    return "\n".join(lines).strip()


def _notification_move_compare_snapshot(item: Appointment) -> dict[str, Any]:
    raw_snapshot = _appointment_snapshot(item)
    snapshot: dict[str, Any] = {}
    for field in _NOTIFICATION_MOVE_COMPARE_FIELDS:
        if field == "scheduled_at":
            scheduled_value = item.scheduled_at
            if (
                _status_text(item.status) == "cancelled"
                and item.original_scheduled_at is not None
            ):
                scheduled_value = item.original_scheduled_at
            snapshot[field] = _normalize_audit_datetime_like(
                _normalize_audit_value(scheduled_value)
            )
            continue
        if field == "note":
            snapshot[field] = _notification_move_compare_note(raw_snapshot.get("note"))
            continue
        snapshot[field] = raw_snapshot.get(field)
    return snapshot


def _notification_effective_details(
    db: Session,
    *,
    row: AuditLog,
    item: Appointment | None,
    details: dict[str, Any],
) -> dict[str, Any]:
    if row.action != "appointment.created":
        return details
    moved_from_id = str(details.get("moved_from_appointment_id") or "").strip()
    if not moved_from_id or item is None:
        return details
    move_source = db.query(Appointment).filter(Appointment.id == moved_from_id).first()
    if move_source is None:
        return details

    source_snapshot = _notification_move_compare_snapshot(move_source)
    target_snapshot = _notification_move_compare_snapshot(item)
    compared_changes = _build_changes(
        source_snapshot,
        target_snapshot,
        omit_empty=True,
    )
    rebased_details = dict(details)
    rebased_details["changes"] = compared_changes
    return rebased_details


_MOVE_CANCEL_NOISE_FIELDS = {
    "status",
    "scheduled_at",
    "original_scheduled_at",
    "cancelled_at",
    "note",
}


def _notification_is_move_created_candidate(details: dict[str, Any]) -> bool:
    moved_from_id = str(details.get("moved_from_appointment_id") or "").strip()
    return bool(moved_from_id)


def _should_skip_notification_noise(
    *,
    row: AuditLog,
    details: dict[str, Any],
    event: str | None,
    move_created_rows: list[tuple[AuditLog, dict[str, Any]]],
) -> bool:
    if row.action != "appointment.google_synced":
        return False

    changed_fields = _audit_change_fields(details)
    if changed_fields and changed_fields <= {"note"}:
        return True

    if event != "cancelled":
        return False

    if not changed_fields or not changed_fields.issubset(_MOVE_CANCEL_NOISE_FIELDS):
        return False

    current_entity_id = str(row.entity_id or "").strip()
    if not current_entity_id:
        return False
    for _, move_details in move_created_rows:
        moved_from_id = str(move_details.get("moved_from_appointment_id") or "").strip()
        if moved_from_id and moved_from_id == current_entity_id:
            return True
    return False


def _notification_change_details(details: dict[str, Any], event: str) -> list[str]:
    changes = _audit_detail_changes(details)
    has_patient_advisor_change = any(
        str(change.get("field") or "").strip() == "patient_advisor"
        for change in changes
    )

    move_lines = _notification_move_change_lines(details, event)
    lines: list[str] = list(move_lines)
    has_calendar_change_line = any(line.startswith("Takvim:") for line in lines)
    if not has_calendar_change_line:
        for change in changes:
            if str(change.get("field") or "").strip() != "google_calendar_id":
                continue
            before_value = change.get("before")
            after_value = change.get("after")
            before_calendar = _notification_calendar_label(before_value) or str(
                before_value or ""
            ).strip()
            after_calendar = _notification_calendar_label(after_value) or str(
                after_value or ""
            ).strip()
            if before_calendar and after_calendar and before_calendar != after_calendar:
                lines.append(f"Takvim: {before_calendar} → {after_calendar}")
                has_calendar_change_line = True
            break
    if event in {"created", "deleted"}:
        return lines[:8]

    for change in changes:
        field = str(change.get("field") or "").strip()
        if not field:
            continue
        if field == "google_calendar_id":
            continue
        before_value = change.get("before")
        after_value = change.get("after")

        if field in _NOTIFICATION_CHANGE_IGNORED_FIELDS:
            continue

        if field == "advisor_user_id":
            if has_patient_advisor_change:
                continue
            if str(before_value or "").strip() != str(after_value or "").strip():
                lines.append("Danışman ataması güncellendi")
            continue

        if field == "procedure":
            lines.extend(_notification_procedure_change_lines(before_value, after_value))
            continue
        if field == "note":
            if has_calendar_change_line:
                continue
            lines.extend(_notification_note_change_lines(before_value, after_value))
            continue
        if field == "images":
            before_count = len(before_value) if isinstance(before_value, list) else 0
            after_count = len(after_value) if isinstance(after_value, list) else 0
            if before_count != after_count:
                lines.append(f"Görsel: {before_count} → {after_count}")
            continue

        label = _NOTIFICATION_FIELD_LABELS.get(field) or field.replace("_", " ")
        before_text = _notification_value_text(field, before_value)
        after_text = _notification_value_text(field, after_value)
        if before_text == after_text:
            continue
        lines.append(f"{label}: {before_text} → {after_text}")

    deduped: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = _normalize_google_summary_key(line)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(line)
    return deduped[:8]


def _notification_scheduled_at(details: dict[str, Any], item: Appointment | None) -> datetime | None:
    if item is not None and item.scheduled_at is not None:
        return item.scheduled_at
    for field in ("scheduled_at", "original_scheduled_at"):
        after_value = _audit_change_value(details, field, "after")
        after_dt = _parse_audit_datetime(after_value)
        if after_dt is not None:
            return after_dt
        before_value = _audit_change_value(details, field, "before")
        before_dt = _parse_audit_datetime(before_value)
        if before_dt is not None:
            return before_dt
    return None


def _notification_change_summary(details: dict[str, Any], event: str) -> str:
    move_lines = _notification_move_change_lines(details, event)
    if move_lines:
        return move_lines[0]
    if event == "created":
        return "Randevu eklendi"
    if event == "deleted":
        return "Randevu silindi"
    if event == "cancelled":
        return "Randevu iptal edildi"

    detail_lines = _notification_change_details(details, event)
    if detail_lines:
        return detail_lines[0]

    labels: list[str] = []
    for change in _audit_detail_changes(details):
        field = str(change.get("field") or "").strip()
        if not field or field in _NOTIFICATION_CHANGE_IGNORED_FIELDS:
            continue
        label = _NOTIFICATION_FIELD_LABELS.get(field) or field.replace("_", " ")
        if label not in labels:
            labels.append(label)

    if not labels:
        if bool(details.get("metadata_changed_only")):
            return "Senkron güncellemesi"
        return "Güncelleme yapıldı"
    if len(labels) <= 3:
        return f"Değişen: {', '.join(labels)}"
    return f"Değişen: {', '.join(labels[:3])} +{len(labels) - 3}"


def _notification_event_summary(event: str) -> str:
    if event == "created":
        return "Randevu eklendi"
    if event == "deleted":
        return "Randevu silindi"
    if event == "cancelled":
        return "Randevu iptal edildi"
    return "Güncelleme yapıldı"


def _notification_action_summary(
    row: AuditLog,
    details: dict[str, Any],
    event: str,
) -> tuple[str | None, list[str]]:
    crm_code = str(details.get("crm_code") or "").strip()
    crm_patient_id = str(details.get("crm_patient_id") or "").strip()
    agency = str(details.get("agency") or "").strip()
    base_details: list[str] = []
    if crm_code:
        base_details.append(f"CRM kodu: {crm_code}")
    elif crm_patient_id:
        base_details.append(f"CRM hasta kodu: {crm_patient_id}")

    if row.action == "appointment.crm_doctor_created":
        return "CRM Doctor kaydından eklendi", base_details
    if row.action == "appointment.crm_doctor_updated":
        return "CRM Doctor kaydına göre güncellendi", base_details
    if row.action == "appointment.crm_doctor_linked":
        detail_lines = list(base_details)
        detail_lines.append("Canlı kayıt CRM Doctor satırıyla bağlandı")
        return "CRM Doctor kaydı eşleştirildi", detail_lines
    if row.action == "appointment.crm_doctor_skipped_non_comfort":
        detail_lines = list(base_details)
        if agency:
            detail_lines.append(f"Canlı acenta korundu: {agency}")
        detail_lines.append("Non-Comfort kayıt olduğu için canlı veri korunarak eşleşme not edildi")
        return "CRM Doctor kaydı karşılaştırıldı", detail_lines
    return None, []


def _notification_advisor_scope(details: dict[str, Any]) -> str:
    for direction in ("after", "before"):
        value = _audit_change_value(details, "patient_advisor", direction)
        normalized = _normalize_scope_value(
            _canonicalize_advisor_name(str(value or ""))
        )
        if normalized:
            return normalized
    return ""


def _should_mask_notification_for_advisor(
    user: User,
    *,
    item: Appointment | None,
    details: dict[str, Any],
) -> bool:
    if not _is_advisor(user):
        return False
    if item is not None:
        return _should_mask_for_advisor(user, item)
    user_scope = _advisor_scope_key(user)
    if not user_scope:
        return True
    item_scope = _notification_advisor_scope(details)
    if not item_scope:
        return True
    return item_scope != user_scope


def _serialize_notification(
    row: AuditLog,
    details: dict[str, Any],
    *,
    db: Session,
    user: User,
    item: Appointment | None,
    actor_profile_image_data: str = "",
) -> ClinicNotificationOut:
    event = _audit_notification_event(row, details) or "updated"
    change_details = _notification_change_details(details, event)
    entity_label = row.entity_label or ""
    change_summary = _notification_change_summary(details, event)
    action_summary, action_details = _notification_action_summary(row, details, event)
    if action_summary:
        change_summary = action_summary
        if action_details:
            change_details = [*action_details, *change_details]
    moved_from_appointment_id = str(
        details.get("moved_from_appointment_id") or ""
    ).strip() or None
    moved_to_appointment_id = str(
        details.get("moved_to_appointment_id") or ""
    ).strip() or None
    if _should_mask_notification_for_advisor(user, item=item, details=details):
        entity_label = _ADVISOR_MASKED_PATIENT_LABEL
        change_summary = _notification_event_summary(event)
        change_details = []
    actor_identity = _notification_actor_identity(
        db=db,
        row=row,
        details=details,
        item=item,
        default_actor_profile_image_data=actor_profile_image_data,
    )
    return ClinicNotificationOut(
        id=row.id,
        event=event,
        entity_id=row.entity_id,
        entity_label=entity_label,
        actor_user_id=actor_identity["actor_user_id"],
        actor_email=actor_identity["actor_email"],
        actor_role=actor_identity["actor_role"],
        actor_profile_image_data=actor_identity["actor_profile_image_data"],
        appointment_type=(item.appointment_type if item is not None else str(_audit_change_value(details, "appointment_type", "after") or "")),
        appointment_status=(item.status if item is not None else str(_audit_change_value(details, "status", "after") or "")),
        appointment_scheduled_at=_notification_scheduled_at(details, item),
        change_summary=change_summary,
        change_details=change_details,
        moved_from_appointment_id=moved_from_appointment_id,
        moved_to_appointment_id=moved_to_appointment_id,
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
    normalized = _normalize_export_key(value or "")
    if normalized in {"private", "ozel"}:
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


_GOOGLE_NOTIFICATION_ACTOR_EMAIL = "havva.arslan@drilkermanavbasi.com"
_GOOGLE_NOTIFICATION_ACTOR_NAME = "Havva Arslan"
_GOOGLE_NOTIFICATION_ACTOR_ROLE = "Google"
_CRM_NOTIFICATION_DEFAULT_NAME = "ComfortZone Staff"
_CRM_NOTIFICATION_ACTOR_ROLE = "CRM"


def _notification_google_origin(row: AuditLog, details: dict[str, Any]) -> bool:
    if row.action == "appointment.google_synced":
        return True
    source = str(details.get("source") or "").strip().lower()
    return source.startswith("google_")


def _notification_crm_doctor_origin(row: AuditLog, details: dict[str, Any]) -> bool:
    if row.action.startswith("appointment.crm_doctor_"):
        return True
    source = str(details.get("source") or "").strip().lower()
    return source.startswith("crm_doctor:")


def _notification_find_user_by_email(db: Session, email: str | None) -> User | None:
    value = str(email or "").strip()
    if not value:
        return None
    return db.query(User).filter(User.email.ilike(value)).first()


def _notification_find_user_by_advisor_name(db: Session, advisor_name: str | None) -> User | None:
    canonical_name = _canonicalize_advisor_name(advisor_name)
    if not canonical_name:
        return None
    rows = (
        db.query(User)
        .filter(User.advisor_name != "")
        .all()
    )
    target_key = _normalize_scope_value(canonical_name)
    for row in rows:
        if _normalize_scope_value(_canonicalize_advisor_name(row.advisor_name)) == target_key:
            return row
    return None


def _notification_actor_identity(
    *,
    db: Session,
    row: AuditLog,
    details: dict[str, Any],
    item: Appointment | None,
    default_actor_profile_image_data: str = "",
) -> dict[str, str | None]:
    default_identity: dict[str, str | None] = {
        "actor_user_id": row.actor_user_id,
        "actor_email": row.actor_email,
        "actor_role": row.actor_role,
        "actor_profile_image_data": default_actor_profile_image_data,
    }

    if _notification_google_origin(row, details):
        google_user = _notification_find_user_by_email(
            db,
            _GOOGLE_NOTIFICATION_ACTOR_EMAIL,
        )
        if google_user is not None:
            return {
                "actor_user_id": google_user.id,
                "actor_email": (_actor_display_name(google_user) or _GOOGLE_NOTIFICATION_ACTOR_NAME),
                "actor_role": _GOOGLE_NOTIFICATION_ACTOR_ROLE,
                "actor_profile_image_data": google_user.profile_image_data or "",
            }
        return {
            "actor_user_id": "",
            "actor_email": _GOOGLE_NOTIFICATION_ACTOR_NAME,
            "actor_role": _GOOGLE_NOTIFICATION_ACTOR_ROLE,
            "actor_profile_image_data": "",
        }

    if _notification_crm_doctor_origin(row, details):
        staff_name = _canonicalize_advisor_name(str(details.get("staff") or ""))
        if not staff_name and item is not None and _is_comfort_agency(item.agency):
            staff_name = _canonicalize_advisor_name(item.patient_advisor)
        if staff_name:
            staff_user = _notification_find_user_by_advisor_name(db, staff_name)
            if staff_user is not None:
                return {
                    "actor_user_id": staff_user.id,
                    "actor_email": _actor_display_name(staff_user) or staff_name,
                    "actor_role": _CRM_NOTIFICATION_ACTOR_ROLE,
                    "actor_profile_image_data": staff_user.profile_image_data or "",
                }
            return {
                "actor_user_id": "",
                "actor_email": staff_name,
                "actor_role": _CRM_NOTIFICATION_ACTOR_ROLE,
                "actor_profile_image_data": "",
            }
        if item is not None and _is_comfort_agency(item.agency):
            return {
                "actor_user_id": "",
                "actor_email": _CRM_NOTIFICATION_DEFAULT_NAME,
                "actor_role": _CRM_NOTIFICATION_ACTOR_ROLE,
                "actor_profile_image_data": "",
            }

    return default_identity


def _normalize_agency_value(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    key = _normalize_scope_value(raw)
    if not key:
        return ""
    if key == "recep cangir":
        return "IM Klinik"
    if key in {"dr expert", "drexpert", "expert medical", "experts medical"}:
        return "Experts Medical"
    if key in {"he clinic", "he clinik", "hasan erdem", "hasan erdem clinic"}:
        return "Hasan Erdem"
    if key in {
        "iac",
        "istanbul estetik center",
        "istanbul estetik merkezi",
        "istanbul aesthetic center",
    }:
        return "Istanbul Aesthetic Center"
    if key in {"melike", "melike ocal"}:
        return "Melike Öcal"
    if key in {"yuksel", "yuksel by", "yuksel bukusoglu"}:
        return "Yüksel Büküşoğlu"
    if key in {"mediderman", "medi derman"}:
        return "Mediderman"
    return raw


def _normalize_agency_catalog_name(value: str | None) -> str:
    normalized = _normalize_agency_value(value)
    compact = " ".join((normalized or "").split()).strip()
    if not compact:
        return ""
    if _is_unknown_scope_value(compact):
        return ""
    return compact


def _parse_raw_user_permission_agencies(user: User) -> list[str]:
    raw = (user.content_permissions_json or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict):
        return []
    agencies_raw = parsed.get("agencies")
    if not isinstance(agencies_raw, list):
        return []
    result: list[str] = []
    for item in agencies_raw:
        value = str(item or "").strip()
        if not value:
            continue
        key = _normalize_scope_value(value)
        if key in {"", "all", "tumu", "tümü", "hepsi"}:
            continue
        result.append(value)
    return result


def _sync_agency_catalog_from_known_sources(db: Session) -> bool:
    candidate_label_by_key: dict[str, str] = {}
    institution_resolver = InstitutionResolver(db)

    def register(raw_value: str | None) -> None:
        normalized_name = _normalize_agency_catalog_name(raw_value)
        normalized_key = _appointment_agency_scope_key(normalized_name)
        if not normalized_key:
            return
        candidate_label_by_key.setdefault(normalized_key, normalized_name)

    for (agency_value,) in db.query(Appointment.agency).distinct().all():
        register(agency_value)
    register("Istanbul Aesthetic Center")
    for user in db.query(User).all():
        for agency_value in _parse_raw_user_permission_agencies(user):
            register(agency_value)
    for item in registry_items():
        register(item.agency)

    if not candidate_label_by_key:
        return False

    existing_rows = db.query(AgencyCatalogItem).all()
    rows_by_key: dict[str, list[AgencyCatalogItem]] = {}
    for row in existing_rows:
        row_key = _appointment_agency_scope_key(row.normalized_name or row.name)
        if not row_key:
            continue
        rows_by_key.setdefault(row_key, []).append(row)

    changed = False
    existing_by_key: dict[str, AgencyCatalogItem] = {}
    for key, rows in rows_by_key.items():
        rows.sort(
            key=lambda row: (
                0 if _normalize_scope_value(row.normalized_name) == key else 1,
                0 if row.is_active else 1,
                row.created_at or datetime.min,
                row.id,
            )
        )
        primary = rows[0]
        if _normalize_scope_value(primary.normalized_name) != key:
            primary.normalized_name = key
            db.add(primary)
            changed = True
        if not primary.is_active:
            primary.is_active = True
            db.add(primary)
            changed = True
        for duplicate in rows[1:]:
            if duplicate.is_active:
                duplicate.is_active = False
                db.add(duplicate)
                changed = True
        existing_by_key[key] = primary

    for key, label in candidate_label_by_key.items():
        institution_resolver.ensure(label, InstitutionRoleType.AGENCY)
        row = existing_by_key.get(key)
        if row is None:
            db.add(
                AgencyCatalogItem(
                    name=label,
                    normalized_name=key,
                    is_active=True,
                )
            )
            changed = True
            continue
        if _compact_text(row.name) != label:
            row.name = label
            db.add(row)
            changed = True
    return changed


def _ensure_agency_is_active_for_appointment(db: Session, agency_value: str | None) -> None:
    normalized_name = _normalize_agency_catalog_name(agency_value)
    normalized_key = _appointment_agency_scope_key(normalized_name)
    if not normalized_key:
        return
    institution_resolver = InstitutionResolver(db)
    institution_resolver.ensure(normalized_name, InstitutionRoleType.AGENCY)
    row = (
        db.query(AgencyCatalogItem)
        .filter(AgencyCatalogItem.normalized_name == normalized_key)
        .first()
    )
    if row is None:
        db.add(
            AgencyCatalogItem(
                name=normalized_name,
                normalized_name=normalized_key,
                is_active=True,
            )
        )
        return
    if not row.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Seçilen acenta pasif durumda",
        )
    if _compact_text(row.name) != normalized_name:
        row.name = normalized_name
        db.add(row)


def _ensure_patient_advisor_is_active(db: Session, advisor_name: str | None) -> None:
    advisor_key = _normalize_scope_value(_canonicalize_advisor_name(advisor_name))
    if not advisor_key:
        return
    rows = db.query(User).all()
    matching = [
        row
        for row in rows
        if _normalize_scope_value(_canonicalize_advisor_name(row.advisor_name))
        == advisor_key
    ]
    if not matching:
        return
    if any(row.is_active for row in matching):
        return
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Seçilen danışman pasif durumda",
    )


def _normalize_scope_value(value: str | None) -> str:
    trimmed = (value or "").strip()
    if not trimmed:
        return ""
    normalized = _normalize_export_key(trimmed)
    if normalized in {"yok", "belirtilmedi"}:
        return ""
    return normalized


def _is_unknown_scope_value(value: str | None) -> bool:
    return _normalize_scope_value(value) == ""


_PERMISSION_APPOINTMENT_TYPE_ALIASES = {
    "operation": "operation",
    "ameliyat": "operation",
    "consultation": "consultation",
    "muayene": "consultation",
    "preop_consultation": "preop_consultation",
    "ameliyat oncesi muayene": "preop_consultation",
    "ameliyat öncesi muayene": "preop_consultation",
    "video_call": "video_call",
    "video call": "video_call",
    "videocall": "video_call",
    "video-call": "video_call",
    "control": "control",
    "kontrol": "control",
    "filler_botox": "filler_botox",
    "dolgu/botoks": "filler_botox",
    "dolgu/botox": "filler_botox",
    "dolgu botoks": "filler_botox",
    "dolgu botox": "filler_botox",
    "dolgu": "filler_botox",
    "botox": "filler_botox",
    "botoks": "filler_botox",
    "local": "local",
    "lokal": "local",
    "transfer": "transfer",
    "note": "note",
    "not": "note",
    "task": "task",
    "gorev": "task",
    "görev": "task",
}
_PERMISSION_ALL_KEYS = {"all", "tumu", "tümü", "hepsi"}

_DEFAULT_MANAGEABLE_APPOINTMENT_TYPES = {
    "operation",
    "consultation",
    "preop_consultation",
    "video_call",
    "control",
    "filler_botox",
    "local",
    "transfer",
    "note",
    "task",
}

_ADVISOR_MASKED_PATIENT_LABEL = "****"
_ADVISOR_MASKED_AGENCY_LABEL = "ilker manavbaşı"


def _normalize_permission_appointment_type(value: str | None) -> str:
    normalized = _normalize_scope_value(value)
    if not normalized:
        return ""
    if normalized in _PERMISSION_ALL_KEYS:
        return "all"
    return _PERMISSION_APPOINTMENT_TYPE_ALIASES.get(normalized, normalized)


def _normalize_content_permission_set(values: Any) -> set[str]:
    if not isinstance(values, list):
        return set()
    normalized: set[str] = set()
    for raw in values:
        value = _normalize_scope_value(str(raw))
        if not value:
            continue
        if value in _PERMISSION_ALL_KEYS:
            return {"all"}
        normalized.add(value)
    return normalized


def _normalize_agency_permission_set(values: Any) -> set[str]:
    if not isinstance(values, list):
        return set()
    normalized: set[str] = set()
    for raw in values:
        value = _appointment_agency_scope_key(str(raw))
        if not value:
            continue
        if value in _PERMISSION_ALL_KEYS:
            return {"all"}
        normalized.add(value)
    return normalized


def _normalize_advisor_permission_set(values: Any) -> set[str]:
    if not isinstance(values, list):
        return set()
    normalized: set[str] = set()
    for raw in values:
        value = _normalize_scope_value(_canonicalize_advisor_name(str(raw)))
        if not value:
            continue
        if value in _PERMISSION_ALL_KEYS:
            return {"all"}
        normalized.add(value)
    return normalized


def _permission_flag_true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on", "evet"}
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def _parse_user_content_permissions(user: User) -> dict[str, Any]:
    cached = getattr(user, "_content_permissions_cache", None)
    if isinstance(cached, dict):
        return cached

    raw = (user.content_permissions_json or "").strip()
    parsed: dict[str, Any] = {}
    if raw:
        try:
            candidate = json.loads(raw)
            if isinstance(candidate, dict):
                parsed = candidate
        except json.JSONDecodeError:
            parsed = {}

    has_agencies_field = "agencies" in parsed
    has_advisors_field = "advisors" in parsed
    has_appointment_types_field = "appointment_types" in parsed

    manageable_appointment_types = {
        mapped
        for mapped in [
            _normalize_permission_appointment_type(str(item))
            for item in (parsed.get("manageable_appointment_types") or [])
        ]
        if mapped
    }
    if "all" in manageable_appointment_types:
        manageable_appointment_types = {"all"}
    has_manageable_appointment_types_explicit = "manageable_appointment_types" in parsed
    has_legacy_manage_flag = "can_manage_appointments" in parsed
    if not has_manageable_appointment_types_explicit:
        if has_legacy_manage_flag:
            if _permission_flag_true(parsed.get("can_manage_appointments")):
                manageable_appointment_types = set(_DEFAULT_MANAGEABLE_APPOINTMENT_TYPES)
            else:
                manageable_appointment_types = set()
        else:
            manageable_appointment_types = (
                set(_DEFAULT_MANAGEABLE_APPOINTMENT_TYPES)
                if (_is_super_admin(user) or _is_admin(user) or _is_advisor(user))
                else set()
            )

    agencies = _normalize_agency_permission_set(parsed.get("agencies"))
    advisors = _normalize_advisor_permission_set(parsed.get("advisors"))
    appointment_types = {
        mapped
        for mapped in [
            _normalize_permission_appointment_type(str(item))
            for item in (parsed.get("appointment_types") or [])
        ]
        if mapped
    }

    # Backward compatibility for legacy rows: missing fields mean full scope.
    # Explicit empty arrays are treated as "no permission".
    if not has_agencies_field:
        agencies = {"all"}
    if not has_advisors_field:
        advisors = {"all"}
    if not has_appointment_types_field:
        appointment_types = {"all"}
    if "all" in agencies:
        agencies = {"all"}
    if "all" in advisors:
        advisors = {"all"}
    if "all" in appointment_types:
        appointment_types = {"all"}

    permissions = {
        "agencies": agencies,
        "advisors": advisors,
        "appointment_types": appointment_types,
        "manageable_appointment_types": manageable_appointment_types,
        "manageable_appointment_types_explicit": (
            has_manageable_appointment_types_explicit or has_legacy_manage_flag
        ),
        "can_view_availability": _permission_flag_true(
            parsed.get("can_view_availability")
        ),
        "can_view_availability_explicit": "can_view_availability" in parsed,
        "can_manage_appointments": bool(manageable_appointment_types),
        "can_manage_appointments_explicit": (
            has_manageable_appointment_types_explicit or has_legacy_manage_flag
        ),
        "can_manage_users": (
            _permission_flag_true(parsed.get("can_manage_users"))
            if "can_manage_users" in parsed
            else _is_super_admin(user)
        ),
        "can_manage_agencies": (
            _permission_flag_true(parsed.get("can_manage_agencies"))
            if "can_manage_agencies" in parsed
            else _is_super_admin(user)
        ),
    }
    setattr(user, "_content_permissions_cache", permissions)
    return permissions


def _advisor_scope_key(user: User) -> str:
    return _normalize_scope_value(_canonicalize_advisor_name(user.advisor_name))


def _compact_text(value: str | None) -> str:
    return " ".join((value or "").split()).strip()


def _normalize_optional_scope_text(value: str | None) -> str:
    text = _compact_text(value)
    if _is_unknown_scope_value(text):
        return ""
    return text


def _canonicalize_advisor_name(value: str | None) -> str:
    text_value = _normalize_optional_scope_text(value)
    if not text_value:
        return ""
    advisor_key = _normalize_scope_value(text_value)
    alias_value = _GOOGLE_ADVISOR_ALIAS_BY_SCOPE.get(advisor_key)
    if alias_value:
        return alias_value
    return text_value


def _normalize_google_import_advisor(value: str | None) -> str:
    advisor = _canonicalize_advisor_name(value)
    if _is_invalid_google_import_advisor(advisor):
        return ""
    return advisor


def _is_invalid_google_import_advisor(value: str | None) -> bool:
    text = (value or "").strip()
    if not text:
        return True
    key = _normalize_scope_value(text)
    compact_key = re.sub(r"[\s\.\-_/]+", "", key)
    if key in {
        "",
        "0",
        "00",
        "000",
        "-",
        "--",
        "im",
        "oo99",
        "ream",
        "mediderman",
        "medi derman",
        "none",
        "n a",
        "na",
        "null",
    }:
        return True
    if compact_key in {"im", "oo99", "ream", "mediderman"}:
        return True
    # Phone-like values and numeric placeholders are not advisor names.
    if _looks_like_google_phone(text):
        return True
    compact = re.sub(r"[\s()+\-_/\.]", "", text)
    if compact.isdigit():
        return True
    return False


def _appointment_agency_scope_key(value: str | None) -> str:
    key = _normalize_scope_value(_normalize_agency_value(value))
    if key in {"", "yok", "belirtilmedi"}:
        return ""
    return key


def _resolve_advisor_user_for_appointment(
    db: Session,
    *,
    advisor_name: str | None,
    agency: str | None,
    current_advisor_user_id: str | None = None,
) -> User | None:
    canonical_advisor_name = _canonicalize_advisor_name(advisor_name)
    advisor_key = _normalize_scope_value(canonical_advisor_name)
    if advisor_key in {"", "yok", "belirtilmedi"}:
        return None

    rows = db.query(User).all()
    candidates = [
        row
        for row in rows
        if _normalize_scope_value(_canonicalize_advisor_name(row.advisor_name))
        == advisor_key
    ]
    if not candidates:
        return None

    if current_advisor_user_id:
        for row in candidates:
            if row.id == current_advisor_user_id:
                return row

    if len(candidates) == 1:
        return candidates[0]

    agency_key = _appointment_agency_scope_key(agency)
    if agency_key:
        scoped = []
        for row in candidates:
            permissions = _parse_user_content_permissions(row)
            agency_filters = permissions.get("agencies", set())
            if not agency_filters:
                continue
            if "all" in agency_filters or agency_key in agency_filters:
                scoped.append(row)
        if len(scoped) == 1:
            return scoped[0]
        active_scoped = [row for row in scoped if row.is_active]
        if len(active_scoped) == 1:
            return active_scoped[0]

    active_candidates = [row for row in candidates if row.is_active]
    if len(active_candidates) == 1:
        return active_candidates[0]
    return None


def _is_advisor_scoped_user(user: User) -> bool:
    if _is_super_admin(user):
        return False
    if _is_advisor(user):
        return True
    return _is_admin(user)


def _is_same_advisor_scope(user: User, item: Appointment) -> bool:
    if not _is_advisor_scoped_user(user):
        return False
    if (item.advisor_user_id or "").strip():
        return (item.advisor_user_id or "").strip() == (user.id or "").strip()
    user_scope = _advisor_scope_key(user)
    if not user_scope:
        return False
    item_scope = _normalize_scope_value(_canonicalize_advisor_name(item.patient_advisor))
    if not item_scope:
        return False
    return user_scope == item_scope


def _has_assigned_agency_scope_visibility(user: User, item: Appointment) -> bool:
    agency_scope = _appointment_agency_scope_key(item.agency)
    if not agency_scope:
        return False
    permissions = _parse_user_content_permissions(user)
    agency_filters = permissions.get("agencies", set())
    if not agency_filters:
        return False
    if "all" in agency_filters:
        return True
    return agency_scope in agency_filters


def _should_mask_for_advisor(user: User, item: Appointment) -> bool:
    if not _is_advisor_scoped_user(user):
        return False
    if (
        item.appointment_type == "note"
        and _normalize_note_visibility(item.note_visibility) == "public"
    ):
        return False
    if _is_admin(user) and _has_assigned_agency_scope_visibility(user, item):
        return False
    if _is_same_advisor_scope(user, item):
        return False
    return True


def _can_advisor_view_raw_agency(user: User, item: Appointment) -> bool:
    if _is_same_advisor_scope(user, item):
        return True
    return _has_assigned_agency_scope_visibility(user, item)


def _matches_content_permissions(
    user: User,
    item: Appointment,
    *,
    calendar_scope: bool = False,
    list_scope: bool = False,
    apply_appointment_type_visibility: bool = False,
) -> bool:
    permissions = _parse_user_content_permissions(user)

    if apply_appointment_type_visibility:
        # Month/general calendar view is global for all users.
        return True

    if list_scope and _is_advisor(user):
        # Advisors/users see only their own patients in list view.
        return _is_same_advisor_scope(user, item)

    if calendar_scope:
        # Day/week/year scopes (and list for non-advisors) are restricted to
        # assigned agencies only.
        if not _has_assigned_agency_scope_visibility(user, item):
            return False
        return True

    if _is_advisor(user):
        # Advisor report scope: only appointments in own advisor scope.
        return _is_same_advisor_scope(user, item)

    if _is_admin(user):
        # Admin report scope is agency-based. Advisor visibility filters should
        # not zero out agency reports when advisor scope list is empty.
        return _has_assigned_agency_scope_visibility(user, item)

    agency_filters = permissions.get("agencies", set())
    if not agency_filters:
        return False
    if "all" not in agency_filters and _appointment_agency_scope_key(item.agency) not in agency_filters:
        return False

    advisor_filters = permissions.get("advisors", set())
    if not advisor_filters:
        return False
    if "all" not in advisor_filters:
        advisor_scope = _normalize_scope_value(
            _canonicalize_advisor_name(item.patient_advisor)
        )
        # ComfortZone control/consultation rows can legitimately be advisor-less.
        # In report scope, keep those rows visible by agency permission.
        if item.appointment_type in {"consultation", "control"}:
            if advisor_scope and advisor_scope not in advisor_filters:
                return False
        elif advisor_scope not in advisor_filters:
            return False

    return True


def _can_view_calendar_availability(user: User) -> bool:
    if _is_super_admin(user):
        return True
    permissions = _parse_user_content_permissions(user)
    if not permissions.get("can_view_availability_explicit"):
        return _is_admin(user) or _is_advisor(user)
    return permissions.get("can_view_availability") is True


def _can_manage_appointments(user: User) -> bool:
    permissions = _parse_user_content_permissions(user)
    manageable_appointment_types = permissions.get("manageable_appointment_types", set())
    return bool(manageable_appointment_types)


def _can_manage_users(user: User) -> bool:
    if _is_super_admin(user):
        return True
    if not _is_admin(user):
        return False
    permissions = _parse_user_content_permissions(user)
    return bool(permissions.get("can_manage_users"))


def _can_manage_agencies(user: User) -> bool:
    if _is_super_admin(user):
        return True
    if not _is_admin(user):
        return False
    permissions = _parse_user_content_permissions(user)
    return bool(permissions.get("can_manage_agencies"))


def _ensure_admin_can_manage_agencies(user: User) -> None:
    if _can_manage_agencies(user):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin acenta düzenleme yetkisine sahip değil",
    )


def _can_manage_appointment_type(user: User, appointment_type: str | None) -> bool:
    normalized_type = _normalize_permission_appointment_type(appointment_type)
    if not normalized_type:
        return False
    permissions = _parse_user_content_permissions(user)
    manageable_appointment_types = permissions.get("manageable_appointment_types", set())
    if not manageable_appointment_types:
        return False
    if "all" in manageable_appointment_types:
        return True
    return normalized_type in manageable_appointment_types


def _ensure_manageable_appointment_type(
    user: User,
    appointment_type: str | None,
) -> None:
    if _can_manage_appointment_type(user, appointment_type):
        return
    label = (
        _NOTIFICATION_APPOINTMENT_TYPE_LABELS.get(str(appointment_type or "").strip(), "")
        or str(appointment_type or "").strip()
        or "Bu tür"
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"{label} için randevu yönetim yetkiniz yok",
    )


def _normalize_patient_name(value: str | None) -> str:
    compact = " ".join((value or "").strip().split())
    normalized = compact.casefold()
    normalized = "".join(
        char
        for char in unicodedata.normalize("NFKD", normalized)
        if not unicodedata.combining(char)
    )
    patient_aliases = {
        "mohammed el bazizi": "mohammed el bzaizi",
        "solveig helena liell": "solveig helene liell",
        "anastasila": "anastasiia",
    }
    return patient_aliases.get(normalized, normalized)


def _normalize_procedure_key(value: str | None) -> str:
    compact = " ".join((value or "").strip().split())
    return compact.casefold()


def _should_sync_patient_card(appointment_type: str | None) -> bool:
    return appointment_type in {
        "operation",
        "consultation",
        "preop_consultation",
        "video_call",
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


def _sync_appointment_advisor_link(db: Session, item: Appointment) -> None:
    advisor_text = _canonicalize_advisor_name(item.patient_advisor)
    if not advisor_text:
        item.advisor_user_id = None
        item.patient_advisor = ""
        return
    if advisor_text != (item.patient_advisor or "").strip():
        item.patient_advisor = advisor_text

    owner = _resolve_advisor_user_for_appointment(
        db,
        advisor_name=advisor_text,
        agency=item.agency,
        current_advisor_user_id=item.advisor_user_id,
    )
    if owner is None:
        item.advisor_user_id = None
        return

    item.advisor_user_id = owner.id
    canonical_name = _canonicalize_advisor_name(owner.advisor_name)
    if canonical_name:
        item.patient_advisor = canonical_name


def _can_view_appointment_record(
    user: User,
    item: Appointment,
    *,
    calendar_scope: bool = False,
    list_scope: bool = False,
    apply_appointment_type_visibility: bool = False,
) -> bool:
    if item.appointment_type == "note":
        if _normalize_note_visibility(item.note_visibility) == "public":
            return True
        return item.user_id == user.id

    can_view = False
    if _is_admin_like(user) or _is_advisor(user):
        can_view = True
    elif _is_doctor(user):
        can_view = _normalize_scope_value(user.doctor_name) == _normalize_scope_value(
            item.doctor
        )
    elif _is_patient(user):
        can_view = _normalize_scope_value(user.patient_name) == _normalize_scope_value(
            item.patient_name
        )
    if not can_view:
        return False
    if _is_super_admin(user):
        return True
    return _matches_content_permissions(
        user,
        item,
        calendar_scope=calendar_scope,
        list_scope=list_scope,
        apply_appointment_type_visibility=apply_appointment_type_visibility,
    )


def _can_view_operation_finance(user: User, item: Appointment) -> bool:
    if _is_super_admin(user):
        return True
    if _is_admin(user) or _is_advisor(user):
        return _is_same_advisor_scope(user, item)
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
    return _is_same_advisor_scope(user, item)


def _can_edit_appointment_images(user: User, item: Appointment) -> bool:
    return _can_edit_appointment_note(user, item)


def _can_edit_appointment(user: User, item: Appointment) -> bool:
    if not _is_admin_like(user):
        return False
    return _can_manage_appointment_type(user, item.appointment_type)


def _can_delete_appointment(user: User, item: Appointment) -> bool:
    if not _is_admin_like(user):
        return False
    return _can_manage_appointment_type(user, item.appointment_type)


def _serialize_appointment_for_user(
    user: User,
    item: Appointment,
    *,
    disable_masking: bool = False,
) -> AppointmentOut:
    can_view_finance = item.appointment_type != "operation" or _can_view_operation_finance(
        user, item
    )
    can_edit_note = _can_edit_appointment_note(user, item)
    can_edit_images = _can_edit_appointment_images(user, item)
    can_edit = _can_edit_appointment(user, item)
    can_delete = _can_delete_appointment(user, item)
    images = _parse_appointment_images_json(item.images_json)
    payload = AppointmentOut.model_validate(item).model_dump()
    payload["can_view_finance"] = can_view_finance
    payload["can_edit_note"] = can_edit_note
    payload["can_edit_images"] = can_edit_images
    payload["can_edit"] = can_edit
    payload["can_delete"] = can_delete
    payload["images"] = images
    payload["agency"] = _normalize_agency_value(payload["agency"])
    payload["patient_advisor"] = _canonicalize_advisor_name(payload["patient_advisor"])
    if item.appointment_type == "operation" and not can_view_finance:
        payload["deposit"] = 0.0
        payload["revenue"] = 0.0
        payload["cost"] = 0.0
    if not disable_masking and _should_mask_for_advisor(user, item):
        payload["patient_name"] = _ADVISOR_MASKED_PATIENT_LABEL
        payload["patient_advisor"] = ""
        payload["phone"] = ""
        payload["note"] = ""
        payload["images"] = []
        payload["created_by_name"] = ""
        payload["can_edit"] = False
        payload["can_delete"] = False
        payload["can_edit_note"] = False
        payload["can_edit_images"] = False
        if not _can_advisor_view_raw_agency(user, item):
            payload["agency"] = _ADVISOR_MASKED_AGENCY_LABEL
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
        "preop_consultation",
        "video_call",
        "filler_botox",
        "local",
    }


_ISTANBUL_TZ = timezone(timedelta(hours=3))
_CANCELLED_DATE_NOTE_LABEL = "İptal tarihi"


def _format_cancelled_note_datetime(value: datetime | None = None) -> str:
    target = value
    if target is None:
        target = datetime.utcnow().replace(tzinfo=timezone.utc)
    elif target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(_ISTANBUL_TZ).strftime("%d.%m.%Y %H:%M")


def _upsert_cancelled_date_note(
    note: str | None,
    *,
    cancelled_at: datetime | None = None,
) -> str:
    text = (note or "").strip()
    line = f"{_CANCELLED_DATE_NOTE_LABEL}: {_format_cancelled_note_datetime(cancelled_at)}"
    if not text:
        return line

    lines = text.splitlines()
    for idx, raw_line in enumerate(lines):
        if _normalize_export_key(raw_line).startswith("iptal tarihi:"):
            lines[idx] = line
            return "\n".join(lines).strip()

    return "\n".join([*lines, line]).strip()


def _strip_cancelled_date_note(note: str | None) -> str:
    text = (note or "").strip()
    if not text:
        return ""
    lines = [
        raw_line
        for raw_line in text.splitlines()
        if not _normalize_export_key(raw_line).startswith("iptal tarihi:")
    ]
    return "\n".join(line for line in lines if line.strip()).strip()


def _operation_scheduled_anchor(item: Appointment) -> datetime | None:
    if (item.appointment_type or "").strip() != "operation":
        return None
    if _status_text(item.status) == "cancelled":
        return item.original_scheduled_at or item.scheduled_at
    return item.scheduled_at


def _enforce_operation_cancel_date_rule(item: Appointment) -> None:
    """Enforce: created_at < cancelled_at < surgery_datetime for operations."""
    # Rule applies only when there is a cancellation timestamp.
    if item.cancelled_at is None:
        return

    surgery_at = _operation_scheduled_anchor(item)
    if surgery_at is None:
        return

    surgery_naive = _naive_dt(surgery_at)
    if surgery_naive is None:
        return

    created_at = _naive_dt(item.created_at) or _now_utc_naive()
    if created_at >= surgery_naive:
        created_at = surgery_naive - timedelta(seconds=2)

    cancelled_at = _naive_dt(item.cancelled_at) or (created_at + timedelta(seconds=1))
    min_cancelled_at = created_at + timedelta(seconds=1)
    max_cancelled_at = surgery_naive - timedelta(seconds=1)

    if min_cancelled_at > max_cancelled_at:
        created_at = surgery_naive - timedelta(seconds=2)
        min_cancelled_at = created_at + timedelta(seconds=1)
        max_cancelled_at = surgery_naive - timedelta(seconds=1)

    if cancelled_at < min_cancelled_at:
        cancelled_at = min_cancelled_at
    if cancelled_at > max_cancelled_at:
        cancelled_at = max_cancelled_at

    item.created_at = created_at
    item.cancelled_at = cancelled_at
    item.note = _upsert_cancelled_date_note(
        item.note,
        cancelled_at=cancelled_at,
    )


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


def _format_google_export_summary_date(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone(timedelta(hours=3)))
    return value.astimezone(timezone(timedelta(hours=3))).strftime("%d.%m.%Y")


def _google_export_summary(item: Appointment) -> str:
    prefix = {
        "operation": "Op.",
        "consultation": "Muayene.",
        "preop_consultation": "Ameliyat öncesi muayene.",
        "video_call": "Video Call.",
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
        if (item.appointment_type or "").strip() == "operation":
            surgery_date = _format_google_export_summary_date(
                _operation_scheduled_anchor(item)
            )
            if surgery_date:
                parts.append(f"{surgery_date}.")
    if prefix:
        parts.append(prefix)
    patient_name = (item.patient_name or "").strip()
    if patient_name:
        parts.append(patient_name + ".")
    procedure = _google_export_visible_procedure(item)
    if procedure:
        parts.append(procedure)
    return " ".join(parts).strip()


def _google_export_end_datetime(item: Appointment) -> datetime:
    start = item.scheduled_at
    if item.appointment_type == "operation":
        delta = timedelta(hours=1)
    elif item.appointment_type in {
        "consultation",
        "preop_consultation",
        "video_call",
        "control",
        "filler_botox",
    }:
        delta = timedelta(hours=1)
    else:
        delta = timedelta(minutes=20)
    return start + delta


_GOOGLE_WRITABLE_APPOINTMENT_TYPES = {
    "operation",
    "consultation",
    "preop_consultation",
    "video_call",
    "filler_botox",
    "control",
    "local",
    "transfer",
}


def _is_reem_agency(value: str | None) -> bool:
    return _normalize_export_key(value) == "reem masri"


def _is_comfort_agency(value: str | None) -> bool:
    key = _normalize_export_key(value)
    return "comfort" in key


def _is_google_write_eligible(item: Appointment) -> bool:
    return (
        (item.appointment_type or "").strip() in _GOOGLE_WRITABLE_APPOINTMENT_TYPES
        and _is_comfort_agency(item.agency)
    )


def _should_skip_google_import_for_comfort(
    *,
    agency: str | None = None,
    registry_agency: str | None = None,
    item_agency: str | None = None,
) -> bool:
    for candidate in (agency, registry_agency, item_agency):
        if _is_comfort_agency(candidate):
            return True
    return False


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
    if key in {"dr expert", "drexpert", "expert medical", "experts medical"}:
        return "Experts Medical"
    if key in {"he clinic", "he clinik", "hasan erdem", "hasan erdem clinic"}:
        return "Hasan Erdem"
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
        "jasmine": "Jasmin",
        "yasmin": "Jasmin",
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


_CRM_AUTOSYNC_NOTE_LINES = (
    "BİZİM HASTAMIZ DEĞİL",
    "NOT OUR PATIENT",
)
_CRM_SYNC_CUTOFF_DATE = date(2026, 4, 1)
_CRM_DOCTOR_MISSING_CANCELLATION_SOURCE = "crm_doctor_missing"
_CRM_DOCTOR_MISSING_CANCEL_RUNS = 2
_CRM_DOCTOR_MISSING_CANCEL_MINUTES = 10


def _crm_doctorbooking_autosync_enabled() -> bool:
    return bool(
        settings.crm_doctorbooking_auto_sync_enabled
        and (settings.crm_doctorbooking_base_url or "").strip()
        and (settings.crm_doctorbooking_email or "").strip()
        and (settings.crm_doctorbooking_password or "").strip()
    )


def _crm_doctorbooking_base_url() -> str:
    return (settings.crm_doctorbooking_base_url or "").strip().rstrip("/")


def _strip_crm_owned_note(note_value: str | None, crm_note_raw: str | None) -> str:
    note = (note_value or "").strip()
    crm_note = (crm_note_raw or "").strip()
    if not note or not crm_note:
        return note
    if note == crm_note:
        return ""
    for separator in ("\n\n", "\n"):
        prefix = f"{crm_note}{separator}"
        if note.startswith(prefix):
            return note[len(prefix) :].strip()
    return note


def _compose_appointment_note(
    crm_note_raw: str | None,
    local_note: str | None,
) -> str:
    crm_note = (crm_note_raw or "").strip()
    manual_note = (local_note or "").strip()
    if crm_note and manual_note:
        return f"{crm_note}\n\n{manual_note}"
    return crm_note or manual_note


def _set_appointment_crm_note(item: Appointment, crm_note_raw: str | None) -> None:
    manual_note = _strip_crm_owned_note(item.note, item.crm_note_raw)
    item.crm_note_raw = (crm_note_raw or "").strip()
    item.note = _compose_appointment_note(item.crm_note_raw, manual_note)


def _set_appointment_manual_note(item: Appointment, note_value: str | None) -> None:
    manual_note = _strip_crm_owned_note(note_value, item.crm_note_raw)
    item.note = _compose_appointment_note(item.crm_note_raw, manual_note)


def _crm_strip_html(value: str | None, *, preserve_newlines: bool = False) -> str:
    text = value or ""
    if preserve_newlines:
        text = _GOOGLE_HTML_BR_RE.sub("\n", text)
    else:
        text = _GOOGLE_HTML_BR_RE.sub(" ", text)
    text = _GOOGLE_HTML_TAG_RE.sub(" ", text)
    text = unescape(text)
    text = re.sub(r"\r\n?", "\n", text)
    if preserve_newlines:
        lines = [" ".join(line.split()) for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
    return " ".join(text.split()).strip()


def _crm_booking_lookup_name(value: str | None) -> str:
    normalized = _normalize_export_key(_crm_strip_html(value))
    return re.sub(r"\bsee photos\b", "", normalized, flags=re.IGNORECASE).strip()


def _crm_should_sync_appointment(item: Appointment) -> bool:
    if (item.appointment_type or "").strip() != "operation":
        return False
    if _is_comfort_agency(item.agency):
        return False
    if not (item.patient_name or "").strip():
        return False
    if not _crm_doctorbooking_autosync_enabled():
        return False
    target_dt = _crm_booking_target_datetime(item)
    if target_dt is None or target_dt.date() < _CRM_SYNC_CUTOFF_DATE:
        return False
    return True


def _crm_booking_target_datetime(item: Appointment) -> datetime | None:
    anchor = _operation_scheduled_anchor(item)
    return anchor or item.scheduled_at


def _crm_booking_target_date(item: Appointment) -> str:
    target = _crm_booking_target_datetime(item)
    return target.strftime("%d.%m.%Y") if target is not None else ""


def _crm_booking_short_hospital(value: str | None) -> str:
    key = _normalize_export_key(value)
    if not key:
        return ""
    if "orion" in key:
        return "ORION"
    if "avrasya" in key:
        return "AVRASYA"
    if "istanbul aesthetic center" in key or re.search(r"\biac\b", key):
        return "IAC"
    short_value = _google_export_short_hospital(value)
    return short_value.strip().upper()


def _crm_booking_default_note(item: Appointment) -> str:
    lines = list(_CRM_AUTOSYNC_NOTE_LINES)
    hospital = _crm_booking_short_hospital(item.hospital)
    if hospital:
        lines.append(hospital)
    return "\n".join(line for line in lines if line).strip()


def _crm_booking_status(item: Appointment) -> str:
    return "CANCEL" if _status_text(item.status) == "cancelled" else "WAITING"


def _crm_strip_revision_suffix(value: str) -> tuple[str, bool]:
    text = (value or "").strip()
    if not text:
        return "", False
    if re.search(r"\(revizyon\)\s*$", text, flags=re.IGNORECASE):
        return re.sub(r"\s*\(revizyon\)\s*$", "", text, flags=re.IGNORECASE).strip(), True
    return text, False


_CRM_PROCEDURE_TOKEN_MAP: dict[str, str] = {
    _normalize_export_key("Abdominoplasti (Abdominoplasty)"): "FULL TUMMY TUCK",
    _normalize_export_key("Mini Abdominoplasti (Mini Tummy Tuck)"): "MINI TUMMY TUCK",
    _normalize_export_key("Meme Protezi (Breast Implants)"): "BREAST IMPLANTS",
    _normalize_export_key("Meme Dikleştirme (Breast Lift - Mastopexy)"): "BREAST UPLIFT",
    _normalize_export_key("Meme Küçültme (Breast Reduction)"): "BREAST REDUCTION",
    _normalize_export_key("Kol germe (Brachioplasty (Arm Lift Surgery))"): "ARM LIFT",
    _normalize_export_key("Rinoplasti (Rhinoplasty)"): "RHINOPLASTY",
    _normalize_export_key("Sekonder Rinoplasti (Secondary Rhinoplasty)"): "SECONDARY RHINOPLASTY",
    _normalize_export_key("Etnik Rinoplasti (Ethnic Rhinoplasty)"): "ETHNIC RHINOPLASTY",
    _normalize_export_key("Üst Göz Kapağı Estetiği (Upper Blepharoplasty)"): "EYE LID REMOVAL",
    _normalize_export_key("Alt ve Üst Göz Kapağı Estetiği (Upper and Lower Blepharoplasty)"): "EYELIDS REMOVAL",
    _normalize_export_key("Badem Göz Estetiği (Fox Eyes)"): "FOX EYE",
    _normalize_export_key("Badem Göz Estetiği (Almond Eye Surgery)"): "FOX EYE",
    _normalize_export_key("Orta Yüz Germe (Midface/Cheek Lift)"): "CHEEK LIFT",
    _normalize_export_key("Orta Yüz Germe (Midface Lift)"): "CHEEK LIFT",
    _normalize_export_key("Alt Yüz Germe (Lower Facelift)"): "LOWER FACE LIFT",
    _normalize_export_key("Yüz/Boyun Germe"): "FACE AND NECK LIFT",
    _normalize_export_key("Boyun Germe (Neck Lift)"): "NECK LIFT",
    _normalize_export_key("Kaş Kaldırma (Brow Lift)"): "EYE BROW LIFT",
    _normalize_export_key("Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock))"): "BBL",
    _normalize_export_key("Brezilya Popo Estetiği (BBL) Revizyon (BBL Revision)"): "BBL REVISION",
    _normalize_export_key("Sekonder Popoya Yağ Enjeksiyonu (BBL) (Secondary BBL)"): "SECONDARY BBL",
    _normalize_export_key("J-Plasma"): "J PLASMA",
    _normalize_export_key("Yağ Enjeksiyonu (Yüz) (Fat Injection(Facial))"): "FAT TO FACE",
    _normalize_export_key("Uyluk Germe (Thigh Lift)"): "THIGH LIFT",
    _normalize_export_key("Liposuction"): "LIPOSUCTION",
    _normalize_export_key("Liposuction (Tek Alan) (Single Area)"): "VASER 1 AREA",
    _normalize_export_key("Liposuction (2 Alan) (2 Areas)"): "VASER 2 AREAS",
    _normalize_export_key("Liposuction (3 Alan) (3 Areas)"): "VASER 3 AREAS",
    _normalize_export_key("Liposuction (4+ Alan) (Multiple Areas)"): "VASER 4 AREAS",
    _normalize_export_key("Liposuction (Karın)"): "STOMACH LIPO",
    _normalize_export_key("Liposuction (Gıdı)"): "DOUBLE CHIN",
    _normalize_export_key("Liposuction (Uyluk)"): "THIGH LIPO",
}


def _crm_procedure_token(label: str) -> str:
    raw_label = (label or "").strip()
    if not raw_label:
        return ""
    stripped_label, has_revision = _crm_strip_revision_suffix(raw_label)
    normalized = _normalize_export_key(stripped_label)
    token = _CRM_PROCEDURE_TOKEN_MAP.get(normalized, "")
    if not token:
        if normalized.startswith("j plasma"):
            token = "J PLASMA"
        elif normalized.startswith("liposuction "):
            token = "LIPOSUCTION"
        else:
            fallback = re.sub(r"\([^)]*\)", " ", stripped_label)
            token = " ".join(fallback.split()).upper()
    if not has_revision:
        return token
    if token == "RHINOPLASTY":
        return "REVISION RHINOPLASTY"
    if token == "BBL":
        return "BBL REVISION"
    return f"{token} REVISION".strip()


def _crm_booking_surgery_type(item: Appointment) -> str:
    parts = _split_procedure_items_top_level(item.procedure)
    if not parts:
        return " ".join((item.procedure or "").strip().split()).upper()

    normalized_parts = [_normalize_export_key(part) for part in parts]
    consumed: set[int] = set()
    tokens: list[str] = []

    implant_key = _normalize_export_key("Meme Protezi (Breast Implants)")
    uplift_key = _normalize_export_key("Meme Dikleştirme (Breast Lift - Mastopexy)")
    if implant_key in normalized_parts and uplift_key in normalized_parts:
        implant_idx = normalized_parts.index(implant_key)
        uplift_idx = normalized_parts.index(uplift_key)
        consumed.update({implant_idx, uplift_idx})
        tokens.append("BREAST IMPLANTS AND UPLIFT")

    for idx, part in enumerate(parts):
        if idx in consumed:
            continue
        token = _crm_procedure_token(part)
        if token:
            tokens.append(token)

    deduped: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        key = _normalize_export_key(token)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(token)
    return "+".join(deduped)


def _crm_open_session():
    jar = CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar))
    req = UrlRequest(
        f"{_crm_doctorbooking_base_url()}/login.php",
        data=urlencode(
            {
                "devemail": settings.crm_doctorbooking_email,
                "devpwd": settings.crm_doctorbooking_password,
            }
        ).encode(),
        headers={
            "X-Requested-With": "XMLHttpRequest",
            "User-Agent": "takvim-api-crm-sync",
        },
        method="POST",
    )
    with opener.open(req, timeout=settings.crm_doctorbooking_timeout_seconds) as response:
        body = response.read().decode("utf-8", "ignore").strip()
    if body != "ok":
        raise RuntimeError(f"CRM login failed: {body or 'unknown response'}")
    return opener


def _crm_fetch_text(opener, path: str) -> str:
    req = UrlRequest(
        f"{_crm_doctorbooking_base_url()}{path}",
        headers={"User-Agent": "takvim-api-crm-sync"},
    )
    with opener.open(req, timeout=settings.crm_doctorbooking_timeout_seconds) as response:
        return response.read().decode("utf-8", "ignore")


def _crm_post_form(opener, path: str, data: dict[str, Any]) -> str:
    req = UrlRequest(
        f"{_crm_doctorbooking_base_url()}{path}",
        data=urlencode({key: "" if value is None else str(value) for key, value in data.items()}).encode(),
        headers={"User-Agent": "takvim-api-crm-sync"},
        method="POST",
    )
    with opener.open(req, timeout=settings.crm_doctorbooking_timeout_seconds) as response:
        return response.read().decode("utf-8", "ignore")


def _crm_booking_rows_for_month(opener, *, year: int, month: int) -> list[dict[str, str]]:
    html_text = _crm_fetch_text(
        opener,
        f"/surgery/doctorbooking/ajax/getAjaxList.php?year={year}&month={month:02d}&list_type=patient",
    )
    rows: list[dict[str, str]] = []
    for match in re.finditer(
        r'<tr[^>]*id="patientrow(?P<row_id>\d+)"[^>]*>(?P<body>.*?)</tr>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        cols = re.findall(r"<td[^>]*>(.*?)</td>", match.group("body"), flags=re.IGNORECASE | re.DOTALL)
        if len(cols) < 8:
            continue
        fee_amount, fee_currency = _crm_doctor_parse_fee(cols[7])
        rows.append(
            {
                "id": match.group("row_id"),
                "code": _crm_strip_html(cols[2]),
                "patient_name": _crm_strip_html(cols[3]),
                "surgery_date": _crm_strip_html(cols[4]),
                "surgery_type": _crm_strip_html(cols[5]),
                "patient_note": _crm_strip_html(cols[6], preserve_newlines=True),
                "status": _crm_strip_html(cols[7]),
            }
        )
    return rows


def _crm_booking_find_row(
    opener,
    *,
    candidate_names: list[str],
    candidate_dates: list[str],
) -> dict[str, str] | None:
    valid_dates: list[datetime] = []
    for raw_date in candidate_dates:
        try:
            valid_dates.append(datetime.strptime(raw_date, "%d.%m.%Y"))
        except ValueError:
            continue
    if not valid_dates:
        return None

    months_to_fetch: list[tuple[int, int]] = []
    for dt in valid_dates:
        marker = (dt.year, dt.month)
        if marker not in months_to_fetch:
            months_to_fetch.append(marker)
    normalized_names = {
        _crm_booking_lookup_name(name)
        for name in candidate_names
        if _crm_booking_lookup_name(name)
    }
    date_set = {raw for raw in candidate_dates if raw}
    for year, month in months_to_fetch:
        for row in _crm_booking_rows_for_month(opener, year=year, month=month):
            if row.get("surgery_date") not in date_set:
                continue
            if _crm_booking_lookup_name(row.get("patient_name")) in normalized_names:
                return row
    return None


def _sync_appointment_to_crm_doctorbooking(
    db: Session,
    *,
    actor: User,
    item: Appointment,
    source: str,
    previous_patient_name: str | None = None,
    previous_scheduled_at: datetime | None = None,
    commit_after: bool = True,
) -> None:
    if not _crm_should_sync_appointment(item):
        return

    current_dt = _crm_booking_target_datetime(item)
    if current_dt is None:
        return

    candidate_names = [item.patient_name]
    if previous_patient_name:
        candidate_names.append(previous_patient_name)

    candidate_dates = [current_dt.strftime("%d.%m.%Y")]
    if previous_scheduled_at is not None:
        candidate_dates.append(previous_scheduled_at.strftime("%d.%m.%Y"))

    note_value = _crm_booking_default_note(item)
    payload = {
        "fullname": " ".join((item.patient_name or "").split()),
        "firstname": " ".join((item.patient_name or "").split()[:1]),
        "lastname": " ".join((item.patient_name or "").split()[1:]),
        "surgery_type": _crm_booking_surgery_type(item),
        "surgery_date": candidate_dates[0],
        "status": _crm_booking_status(item),
        "patient_note": note_value,
        "doctor_patient": "Y",
    }

    try:
        opener = _crm_open_session()
        existing_row: dict[str, str] | None = None
        crm_booking_id = (item.crm_booking_id or "").strip()
        if crm_booking_id:
            existing_row = {"id": crm_booking_id}
        else:
            existing_row = _crm_booking_find_row(
                opener,
                candidate_names=candidate_names,
                candidate_dates=candidate_dates,
            )

        row_matches = False
        if existing_row is not None:
            row_matches = (
                _crm_booking_lookup_name(existing_row.get("patient_name"))
                == _crm_booking_lookup_name(payload["fullname"])
                and (existing_row.get("surgery_date") or "").strip() == payload["surgery_date"]
                and _normalize_export_key(existing_row.get("surgery_type"))
                == _normalize_export_key(payload["surgery_type"])
                and _normalize_export_key(existing_row.get("status"))
                == _normalize_export_key(payload["status"])
                and _crm_strip_html(existing_row.get("patient_note"), preserve_newlines=True)
                == note_value
            )

        action = "linked" if row_matches else ("updated" if existing_row is not None else "created")
        if not row_matches:
            post_payload = {"id": (existing_row or {}).get("id", "0"), **payload}
            response_text = _crm_post_form(
                opener,
                "/surgery/doctorbooking/ajax/editAjax.php",
                post_payload,
            )
            response_json = json.loads(response_text)
            if str(response_json.get("status") or "").strip().lower() != "success":
                raise RuntimeError(response_text.strip() or "CRM update failed")

        resolved_row = _crm_booking_find_row(
            opener,
            candidate_names=[item.patient_name],
            candidate_dates=[payload["surgery_date"]],
        )
        if resolved_row is not None:
            resolved_id = str(resolved_row.get("id") or "").strip()
            if resolved_id and resolved_id != (item.crm_booking_id or "").strip():
                item.crm_booking_id = resolved_id
                db.add(item)

        _record_audit_log(
            db,
            actor=actor,
            action=f"appointment.crm_booking_{action}",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "crm_booking_id": (item.crm_booking_id or "").strip(),
                "crm_surgery_date": payload["surgery_date"],
                "crm_surgery_type": payload["surgery_type"],
                "crm_status": payload["status"],
            },
        )
        if commit_after:
            db.commit()
            db.refresh(item)
    except Exception as exc:
        if commit_after:
            db.rollback()
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.crm_booking_sync_failed",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "error": str(exc),
            },
        )
        if commit_after:
            db.commit()


def _crm_doctor_sync_available() -> bool:
    return bool(
        (_crm_doctorbooking_base_url() or "").strip()
        and (settings.crm_doctorbooking_email or "").strip()
        and (settings.crm_doctorbooking_password or "").strip()
    )


def _crm_doctor_autosync_enabled() -> bool:
    return bool(
        settings.crm_doctor_auto_sync_enabled
        and _crm_doctor_sync_available()
    )


def _add_months(anchor: date, delta: int) -> date:
    month_index = (anchor.year * 12 + (anchor.month - 1)) + int(delta)
    year = month_index // 12
    month = month_index % 12 + 1
    return date(year, month, 1)


def _crm_doctor_month_markers(
    *,
    months_back: int | None = None,
    months_forward: int | None = None,
    anchor: date | None = None,
) -> list[tuple[int, int]]:
    base = anchor or date.today()
    start_offset = -max(0, int(months_back if months_back is not None else settings.crm_doctor_auto_sync_months_back))
    end_offset = max(0, int(months_forward if months_forward is not None else settings.crm_doctor_auto_sync_months_forward))
    markers: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for offset in range(start_offset, end_offset + 1):
        marker_date = _add_months(date(base.year, base.month, 1), offset)
        marker = (marker_date.year, marker_date.month)
        if marker in seen:
            continue
        seen.add(marker)
        markers.append(marker)
    return markers


def _crm_doctor_clean_patient_name(value: str | None) -> str:
    text = _crm_strip_html(value, preserve_newlines=True)
    text = re.sub(r"\bsee photos\b", "", text, flags=re.IGNORECASE)
    return _compact_text(text)


def _crm_doctor_parse_date(value: str | None) -> date | None:
    raw = _compact_text(value)
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%d.%m.%Y").date()
    except ValueError:
        return None


def _crm_doctor_status(value: str | None) -> str:
    normalized = _normalize_export_key(value)
    if any(token in normalized for token in {"cancel", "iptal"}):
        return "cancelled"
    return "planned"


def _crm_doctor_parse_doctor_name(value: str | None) -> str:
    raw = value or ""
    badge_match = re.search(
        r'<span[^>]*class="badge"[^>]*>(?P<name>.*?)</span>',
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if badge_match is not None:
        return _compact_text(_crm_strip_html(badge_match.group("name")))
    text = _crm_strip_html(raw, preserve_newlines=True)
    first_line = text.splitlines()[0] if text.splitlines() else text
    return _compact_text(first_line)


def _crm_doctor_parse_fee(value: str | None) -> tuple[float | None, str]:
    raw = value or ""
    if not raw:
        return None, ""
    text = _crm_strip_html(raw, preserve_newlines=True)
    for line in text.splitlines():
        compact = _compact_text(line)
        if not compact:
            continue
        match = re.search(
            r"(?P<amount>\d[\d\.,]*)\s*(?P<currency>TRY|USD|EUR|GBP|AUD)\b",
            compact,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        amount_text = str(match.group("amount") or "").strip()
        currency = str(match.group("currency") or "").strip().upper()
        normalized_amount = amount_text.replace(".", "").replace(",", ".")
        try:
            amount_value = float(normalized_amount)
        except ValueError:
            continue
        if amount_value < 0:
            continue
        return amount_value, currency
    return None, ""


def _crm_doctor_has_tr_badge(value: str | None) -> bool:
    raw = value or ""
    if not raw:
        return False
    return bool(
        re.search(
            r'>\s*TR\s*<',
            raw,
            flags=re.IGNORECASE,
        )
    )


def _crm_doctor_note_is_external(value: str | None) -> bool:
    normalized = _normalize_export_key(value)
    return "not our patient" in normalized or "bizim hastamiz degil" in normalized


def _crm_doctor_is_comfort_row(row: dict[str, Any]) -> bool:
    return not bool(row.get("has_tr_badge"))


def _crm_doctor_hospital_from_note(value: str | None) -> str:
    normalized = _normalize_export_key(value)
    if not normalized:
        return ""
    if "orion" in normalized:
        return "Özel Orion Cerrahi Tıp merkezi"
    if "avrasya" in normalized:
        return "Avrasya Hastanesi Gaziosmanpaşa"
    if re.search(r"(^| )iac( |$)", normalized) or "istanbul aesthetic center" in normalized:
        return "Istanbul Aesthetic Center"
    return ""


def _crm_doctor_agency_from_row(row: dict[str, Any]) -> str:
    if not _crm_doctor_is_comfort_row(row):
        return ""
    return "Comfort Zone Surgery İstanbul"


def _crm_doctor_hospital_from_row(row: dict[str, Any]) -> str:
    if not _crm_doctor_is_comfort_row(row):
        return _crm_doctor_hospital_from_note(str(row.get("patient_note") or ""))
    return "Avrasya Hastanesi Gaziosmanpaşa"


def _crm_doctor_advisor_from_staff(value: str | None) -> str:
    staff = _canonicalize_advisor_name(value)
    if _is_invalid_google_import_advisor(staff):
        return ""
    return staff


def _crm_doctor_procedure(value: str | None) -> str:
    compact = _compact_text(
        _crm_strip_html(value, preserve_newlines=True).replace("\n", " ")
    )
    if not compact:
        return ""
    inferred = _google_collect_inferred_procedures(compact)
    if inferred:
        return ", ".join(inferred)
    return compact


def _crm_doctor_procedure_signature(value: str | None) -> tuple[str, ...]:
    parts = _split_procedure_items_top_level(value)
    if parts:
        return tuple(
            sorted(
                key
                for key in (_normalize_procedure_key(part) for part in parts)
                if key
            )
        )
    key = _normalize_procedure_key(value)
    return (key,) if key else ()


def _appointment_operation_anchor_date(item: Appointment) -> date | None:
    anchor = _operation_scheduled_anchor(item)
    return anchor.date() if anchor is not None else None


_CRM_DOCTOR_GOOGLE_AUTHORITY_CUTOFF = _CRM_SYNC_CUTOFF_DATE


def _appointment_has_google_origin(item: Appointment) -> bool:
    if (item.google_event_id or "").strip():
        return True
    note_text = (item.note or "").strip().lower()
    return "google.com/calendar/event?eid=" in note_text


def _crm_doctor_rows_for_month(opener, *, year: int, month: int) -> list[dict[str, Any]]:
    html_text = _crm_fetch_text(
        opener,
        f"/surgery/doctor/getAjaxList?year={year}&month={month:02d}",
    )
    rows: list[dict[str, Any]] = []
    for match in re.finditer(
        r'<tr[^>]*id="patientrow(?P<row_id>\d+)"[^>]*>(?P<body>.*?)</tr>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        cols = re.findall(
            r"<td[^>]*>(.*?)</td>",
            match.group("body"),
            flags=re.IGNORECASE | re.DOTALL,
        )
        if len(cols) < 12:
            continue
        fee_amount, fee_currency = _crm_doctor_parse_fee(cols[7])
        surgery_parts = [
            _compact_text(_crm_strip_html(part))
            for part in re.findall(
                r"<span[^>]*>(.*?)</span>",
                cols[8],
                flags=re.IGNORECASE | re.DOTALL,
            )
        ]
        surgery_value = " ".join(part for part in surgery_parts if part).strip()
        if not surgery_value:
            surgery_value = _compact_text(
                _crm_strip_html(cols[8], preserve_newlines=True).replace("\n", " ")
            )
        code = _crm_strip_html(cols[1])
        patient_id = re.sub(r"\D", "", code)
        rows.append(
            {
                "row_id": str(match.group("row_id") or "").strip(),
                "code": code,
                "patient_id": patient_id,
                "patient_name": _crm_doctor_clean_patient_name(cols[2]),
                "passport": _crm_strip_html(cols[3]),
                "country": _crm_strip_html(cols[4]),
                "surgery_date_raw": _crm_strip_html(cols[5]),
                "surgery_date": _crm_doctor_parse_date(cols[5]),
                "surgery_day": _crm_strip_html(cols[6]),
                "doctor_name": _crm_doctor_parse_doctor_name(cols[7]),
                "fee_amount": fee_amount,
                "fee_currency": fee_currency,
                "has_tr_badge": _crm_doctor_has_tr_badge(cols[7]),
                "doctor_raw": _crm_strip_html(cols[7], preserve_newlines=True),
                "surgery_raw": surgery_value,
                "status_raw": _crm_strip_html(cols[9]),
                "status": _crm_doctor_status(cols[9]),
                "patient_note": _crm_strip_html(cols[10], preserve_newlines=True),
                "staff": _crm_strip_html(cols[11]),
            }
        )
    return rows


def _crm_doctor_candidate_appointments(
    db: Session,
    *,
    patient_name: str,
    surgery_date: date | None,
) -> list[Appointment]:
    query = db.query(Appointment).filter(Appointment.appointment_type == "operation")
    if surgery_date is not None:
        min_dt = datetime.combine(surgery_date - timedelta(days=31), time.min)
        max_dt = datetime.combine(surgery_date + timedelta(days=31), time.max)
        query = query.filter(
            or_(
                and_(
                    Appointment.scheduled_at >= min_dt,
                    Appointment.scheduled_at <= max_dt,
                ),
                and_(
                    Appointment.original_scheduled_at.isnot(None),
                    Appointment.original_scheduled_at >= min_dt,
                    Appointment.original_scheduled_at <= max_dt,
                ),
            )
        )
    normalized_name = _normalize_patient_name(patient_name)
    return [
        row
        for row in query.all()
        if _normalize_patient_name(row.patient_name) == normalized_name
    ]


def _crm_doctor_find_existing_appointment(
    db: Session,
    *,
    row: dict[str, Any],
) -> Appointment | None:
    patient_id = str(row.get("patient_id") or "").strip()
    surgery_date = row.get("surgery_date")
    row_signature = _crm_doctor_procedure_signature(row.get("procedure"))

    def _exact_date_matches(rows: list[Appointment]) -> list[Appointment]:
        if surgery_date is None:
            return rows
        return [
            item
            for item in rows
            if _appointment_operation_anchor_date(item) == surgery_date
        ]

    def _signature_matches(rows: list[Appointment]) -> list[Appointment]:
        if not row_signature:
            return []
        return [
            item
            for item in rows
            if _crm_doctor_procedure_signature(item.procedure) == row_signature
        ]

    if patient_id:
        patient_rows = (
            db.query(Appointment)
            .filter(
                Appointment.appointment_type == "operation",
                Appointment.crm_patient_id == patient_id,
            )
            .all()
        )
        exact_by_id = _exact_date_matches(patient_rows)
        if len(exact_by_id) == 1:
            return exact_by_id[0]
        signature_by_id = _signature_matches(patient_rows)
        if len(signature_by_id) == 1:
            return signature_by_id[0]
        if len(patient_rows) == 1:
            return patient_rows[0]

    name_rows = _crm_doctor_candidate_appointments(
        db,
        patient_name=str(row.get("patient_name") or ""),
        surgery_date=surgery_date,
    )
    exact_by_name = _exact_date_matches(name_rows)
    if len(exact_by_name) == 1:
        return exact_by_name[0]
    signature_by_name = _signature_matches(name_rows)
    if len(signature_by_name) == 1:
        return signature_by_name[0]
    if len(name_rows) == 1:
        return name_rows[0]
    return None


def _crm_doctor_should_update_existing(item: Appointment) -> bool:
    anchor_date = _appointment_operation_anchor_date(item)
    if (
        anchor_date is not None
        and anchor_date < _CRM_DOCTOR_GOOGLE_AUTHORITY_CUTOFF
        and _appointment_has_google_origin(item)
    ):
        return False
    agency = (item.agency or "").strip()
    return not agency or _is_comfort_agency(agency)


def _is_midnight_local_datetime(value: datetime | None) -> bool:
    if value is None:
        return False
    return (
        value.hour == 0
        and value.minute == 0
        and value.second == 0
        and value.microsecond == 0
    )


def _is_preferred_comfort_slot(value: datetime | None) -> bool:
    if value is None:
        return False
    return value.hour >= _COMFORT_OPERATION_SLOT_START_HOUR


def _next_comfort_operation_slot(
    db: Session,
    *,
    surgery_date: date,
    exclude_appointment_id: str | None = None,
) -> datetime:
    day_start = datetime.combine(
        surgery_date,
        time(hour=_COMFORT_OPERATION_SLOT_START_HOUR),
    )
    day_end = datetime.combine(surgery_date + timedelta(days=1), time.min)

    query = db.query(Appointment.scheduled_at).filter(
        Appointment.scheduled_at >= day_start,
        Appointment.scheduled_at < day_end,
        Appointment.status != "cancelled",
        Appointment.appointment_type == "operation",
        Appointment.agency == "Comfort Zone Surgery İstanbul",
    )
    if exclude_appointment_id:
        query = query.filter(Appointment.id != exclude_appointment_id)

    occupied_hours = {
        row[0].hour
        for row in query.all()
        if isinstance(row[0], datetime) and row[0].date() == surgery_date
    }

    slot_hour = _COMFORT_OPERATION_SLOT_START_HOUR
    while slot_hour <= 23 and slot_hour in occupied_hours:
        slot_hour += 1
    if slot_hour > 23:
        latest_hour = max(occupied_hours) if occupied_hours else _COMFORT_OPERATION_SLOT_START_HOUR
        slot_hour = min(max(latest_hour + 1, _COMFORT_OPERATION_SLOT_START_HOUR), 23)

    return datetime.combine(surgery_date, time(hour=slot_hour))


def _crm_doctor_target_datetime(
    db: Session,
    *,
    surgery_date: date,
    current: Appointment | None = None,
) -> datetime:
    if current is None:
        return _next_comfort_operation_slot(db, surgery_date=surgery_date)
    existing_anchor = _operation_scheduled_anchor(current) or current.scheduled_at
    if existing_anchor is not None and existing_anchor.date() == surgery_date:
        return datetime.combine(
            surgery_date,
            existing_anchor.timetz().replace(tzinfo=None),
        )
    return _next_comfort_operation_slot(
        db,
        surgery_date=surgery_date,
        exclude_appointment_id=current.id,
    )


def _is_hair_transplant_procedure(value: str | None) -> bool:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return False
    hair_markers = (
        "sac ekimi",
        "sac ekim",
        "hair transplant",
        "fue",
        "dhi",
        "kas ekimi",
        "sakal ekimi",
    )
    return any(marker in normalized for marker in hair_markers)


def _google_layout_calendar_id_for_item(item: Appointment) -> str:
    existing = _expand_google_calendar_id(item.google_calendar_id or "")
    if existing:
        return existing
    try:
        return _expand_google_calendar_id(_resolve_google_calendar_id_for_export(item))
    except HTTPException:
        return ""


def _google_layout_bucket_for_values(
    *,
    appointment_type: str | None,
    procedure: str | None,
) -> str | None:
    normalized_type = (appointment_type or "").strip()
    if normalized_type == "operation":
        if _is_hair_transplant_procedure(procedure):
            return "hair_transplant"
        return "operation"
    if normalized_type == "control":
        return "control"
    if normalized_type in {"consultation", "preop_consultation"}:
        return "consultation"
    if normalized_type == "filler_botox":
        return "filler_botox"
    return None


def _google_layout_day_for_values(
    *,
    appointment_type: str | None,
    procedure: str | None,
    status: str | None,
    scheduled_at: datetime | None,
) -> date | None:
    if scheduled_at is None:
        return None
    if _status_text(status) == "cancelled":
        return None
    if scheduled_at.date() < _CRM_SYNC_CUTOFF_DATE:
        return None
    if _google_layout_bucket_for_values(
        appointment_type=appointment_type,
        procedure=procedure,
    ) is None:
        return None
    return scheduled_at.date()


def _google_layout_sort_key(item: Appointment) -> tuple[datetime, datetime, str]:
    created_at = item.created_at or item.scheduled_at
    return (item.scheduled_at, created_at, item.id)


def _assign_google_layout_slots(
    grouped: dict[str, list[Appointment]],
    *,
    start_at: datetime,
) -> dict[str, datetime]:
    active_buckets = [bucket for bucket in _GOOGLE_LAYOUT_ORDER if grouped[bucket]]
    targets: dict[str, datetime] = {}
    current_slot = start_at
    for index, bucket in enumerate(active_buckets):
        members = sorted(grouped[bucket], key=_google_layout_sort_key)
        for slot_start in range(0, len(members), _GOOGLE_LAYOUT_ITEMS_PER_SLOT):
            slot_members = members[slot_start : slot_start + _GOOGLE_LAYOUT_ITEMS_PER_SLOT]
            for item in slot_members:
                targets[item.id] = current_slot
            current_slot += timedelta(hours=1)
        if index != len(active_buckets) - 1:
            current_slot += timedelta(hours=_GOOGLE_LAYOUT_GAP_HOURS)
    return targets


def _google_layout_total_hours(grouped: dict[str, list[Appointment]]) -> int:
    active_buckets = [bucket for bucket in _GOOGLE_LAYOUT_ORDER if grouped[bucket]]
    if not active_buckets:
        return 0
    hours = 0
    for index, bucket in enumerate(active_buckets):
        members = grouped[bucket]
        hours += max(
            (len(members) + _GOOGLE_LAYOUT_ITEMS_PER_SLOT - 1)
            // _GOOGLE_LAYOUT_ITEMS_PER_SLOT,
            0,
        )
        if index != len(active_buckets) - 1:
            hours += _GOOGLE_LAYOUT_GAP_HOURS
    return hours


def _reflow_google_day_layout(
    db: Session,
    *,
    actor: User,
    target_date: date,
    source: str,
) -> dict[str, Any]:
    if target_date < _CRM_SYNC_CUTOFF_DATE:
        return {"changed": 0, "synced": 0, "date": target_date.isoformat()}

    day_start = datetime.combine(target_date, time.min)
    day_end = day_start + timedelta(days=1)
    rows = (
        db.query(Appointment)
        .filter(
            Appointment.scheduled_at >= day_start,
            Appointment.scheduled_at < day_end,
            Appointment.status != "cancelled",
            Appointment.appointment_type.in_(
                ("operation", "consultation", "preop_consultation", "control", "filler_botox")
            ),
        )
        .order_by(Appointment.scheduled_at.asc(), Appointment.created_at.asc(), Appointment.id.asc())
        .all()
    )

    imep_grouped: dict[str, list[Appointment]] = {key: [] for key in _GOOGLE_LAYOUT_ORDER}
    main_grouped: dict[str, list[Appointment]] = {key: [] for key in _GOOGLE_LAYOUT_ORDER}
    for item in rows:
        bucket = _google_layout_bucket_for_values(
            appointment_type=item.appointment_type,
            procedure=item.procedure,
        )
        if not bucket:
            continue
        target_group = (
            imep_grouped
            if _is_imep_main_calendar_id(_google_layout_calendar_id_for_item(item))
            else main_grouped
        )
        target_group[bucket].append(item)

    has_imep = any(imep_grouped[bucket] for bucket in _GOOGLE_LAYOUT_ORDER)
    has_main = any(main_grouped[bucket] for bucket in _GOOGLE_LAYOUT_ORDER)
    if not has_imep and not has_main:
        return {"changed": 0, "synced": 0, "date": target_date.isoformat()}

    targets: dict[str, datetime] = {}
    main_start = datetime.combine(
        target_date,
        time(hour=_COMFORT_OPERATION_SLOT_START_HOUR),
    )
    if has_imep:
        imep_hours = _google_layout_total_hours(imep_grouped)
        imep_start = main_start - timedelta(hours=imep_hours)
        day_floor = datetime.combine(target_date, time.min)
        if imep_start < day_floor:
            imep_start = day_floor
        targets.update(_assign_google_layout_slots(imep_grouped, start_at=imep_start))
    if has_main:
        targets.update(_assign_google_layout_slots(main_grouped, start_at=main_start))

    changed_rows: list[tuple[Appointment, list[dict[str, Any]]]] = []
    for item in rows:
        target_slot = targets.get(item.id)
        if target_slot is None or item.scheduled_at == target_slot:
            continue
        before_snapshot = _appointment_snapshot(item)
        item.scheduled_at = target_slot
        db.add(item)
        after_snapshot = _appointment_snapshot(item)
        changes = _build_changes(before_snapshot, after_snapshot)
        if not changes:
            continue
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.google_layout_reflowed",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "target_date": target_date.isoformat(),
                "changes": changes,
            },
        )
        changed_rows.append((item, changes))

    if not changed_rows:
        return {"changed": 0, "synced": 0, "date": target_date.isoformat()}

    db.commit()
    synced = 0
    for item, changes in changed_rows:
        db.refresh(item)
        sync_result = _sync_appointment_to_google_calendar(
            db,
            actor=actor,
            item=item,
            source=f"{source}:reflow",
            changes=changes,
        )
        if sync_result in {"synced", "exported", "updated", "created"}:
            synced += 1

    return {
        "changed": len(changed_rows),
        "synced": synced,
        "date": target_date.isoformat(),
    }


def _crm_doctor_sync_window_bounds(
    *,
    months_back: int | None = None,
    months_forward: int | None = None,
    anchor: date | None = None,
) -> tuple[date, date] | None:
    markers = _crm_doctor_month_markers(
        months_back=months_back,
        months_forward=months_forward,
        anchor=anchor,
    )
    if not markers:
        return None
    first_year, first_month = markers[0]
    last_year, last_month = markers[-1]
    start_date = date(first_year, first_month, 1)
    next_month = _add_months(date(last_year, last_month, 1), 1)
    end_date = next_month - timedelta(days=1)
    return start_date, end_date


def _should_track_crm_doctor_missing_candidate(
    item: Appointment,
    *,
    window_start: date,
    window_end: date,
) -> bool:
    if (item.appointment_type or "").strip() != "operation":
        return False
    if not _is_comfort_agency(item.agency):
        return False
    if _status_text(item.status) == "cancelled":
        return False
    if not (item.crm_patient_id or "").strip():
        return False
    anchor = _operation_scheduled_anchor(item)
    if anchor is None:
        return False
    anchor_date = anchor.date()
    if anchor_date < _CRM_SYNC_CUTOFF_DATE:
        return False
    if anchor_date < date.today():
        return False
    if anchor_date < window_start or anchor_date > window_end:
        return False
    return True


def _clear_crm_doctor_missing_state(item: Appointment) -> bool:
    changed = False
    if item.crm_missing_since is not None:
        item.crm_missing_since = None
        changed = True
    if int(item.crm_missing_runs or 0) != 0:
        item.crm_missing_runs = 0
        changed = True
    if (item.cancellation_source or "").strip() == _CRM_DOCTOR_MISSING_CANCELLATION_SOURCE:
        item.cancellation_source = ""
        changed = True
    return changed


def _finalize_crm_doctor_missing_state(
    db: Session,
    *,
    actor: User,
    seen_item_ids: set[str],
    months_back: int | None = None,
    months_forward: int | None = None,
    source: str,
) -> dict[str, int]:
    bounds = _crm_doctor_sync_window_bounds(
        months_back=months_back,
        months_forward=months_forward,
    )
    if bounds is None:
        return {"missing_cancelled": 0, "missing_reappeared": 0}
    window_start, window_end = bounds
    now = _now_utc_naive()
    cancel_threshold = timedelta(minutes=_CRM_DOCTOR_MISSING_CANCEL_MINUTES)

    active_candidates = (
        db.query(Appointment)
        .filter(
            Appointment.appointment_type == "operation",
            Appointment.crm_patient_id != "",
        )
        .all()
    )

    missing_cancelled = 0
    missing_reappeared = 0
    cancel_queue: list[tuple[str, set[date]]] = []

    for item in active_candidates:
        if not _is_comfort_agency(item.agency):
            continue
        item_seen = item.id in seen_item_ids
        if item_seen:
            if _clear_crm_doctor_missing_state(item):
                db.add(item)
                if _status_text(item.status) != "cancelled":
                    missing_reappeared += 1
            continue

        if not _should_track_crm_doctor_missing_candidate(
            item,
            window_start=window_start,
            window_end=window_end,
        ):
            continue

        if item.crm_missing_since is None:
            item.crm_missing_since = now
            item.crm_missing_runs = 1
            db.add(item)
            continue

        item.crm_missing_runs = max(1, int(item.crm_missing_runs or 0)) + 1
        db.add(item)
        if item.crm_missing_runs < _CRM_DOCTOR_MISSING_CANCEL_RUNS:
            continue
        if now - item.crm_missing_since < cancel_threshold:
            continue

        before_snapshot = _appointment_snapshot(item)
        original_layout_day = _google_layout_day_for_values(
            appointment_type=item.appointment_type,
            procedure=item.procedure,
            status=item.status,
            scheduled_at=item.scheduled_at,
        )
        cancel_anchor = _operation_scheduled_anchor(item) or item.scheduled_at
        item.status = "cancelled"
        item.original_scheduled_at = cancel_anchor
        item.scheduled_at = _move_datetime_to_current_week_sunday(cancel_anchor)
        item.cancelled_at = item.cancelled_at or now
        item.cancellation_source = _CRM_DOCTOR_MISSING_CANCELLATION_SOURCE
        item.note = _upsert_cancelled_date_note(
            _strip_cancelled_date_note(item.note),
            cancelled_at=item.cancelled_at,
        )
        _enforce_operation_cancel_date_rule(item)
        db.add(item)
        after_snapshot = _appointment_snapshot(item)
        changes = _build_changes(before_snapshot, after_snapshot)
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.crm_doctor_missing_cancelled",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "crm_patient_id": item.crm_patient_id,
                "crm_missing_since": _normalize_audit_value(item.crm_missing_since),
                "crm_missing_runs": int(item.crm_missing_runs or 0),
                "staff": item.patient_advisor or "",
                "patient_advisor": item.patient_advisor or "",
                "changes": changes,
            },
        )
        target_layout_days = {
            value
            for value in (
                original_layout_day,
                _google_layout_day_for_values(
                    appointment_type=item.appointment_type,
                    procedure=item.procedure,
                    status=item.status,
                    scheduled_at=item.scheduled_at,
                ),
            )
            if value is not None
        }
        cancel_queue.append((item.id, target_layout_days))
        missing_cancelled += 1

    db.commit()

    for item_id, layout_days in cancel_queue:
        item = _get_appointment_or_404(db, item_id)
        _sync_appointment_to_google_calendar(
            db,
            actor=actor,
            item=item,
            source=f"{source}:cancelled",
            changes=[
                {"field": "status", "before": "planned", "after": "cancelled"},
                {
                    "field": "scheduled_at",
                    "before": None,
                    "after": _normalize_audit_value(item.scheduled_at),
                },
            ],
        )
        for layout_day in sorted(layout_days):
            _reflow_google_day_layout(
                db,
                actor=actor,
                target_date=layout_day,
                source=f"{source}:cancelled",
            )

    return {
        "missing_cancelled": missing_cancelled,
        "missing_reappeared": missing_reappeared,
    }


def _sync_appointment_from_crm_doctor_row(
    db: Session,
    *,
    actor: User,
    row: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    patient_name = _compact_text(str(row.get("patient_name") or ""))
    surgery_date = row.get("surgery_date")
    if not patient_name or surgery_date is None:
        return {"action": "skipped", "item_id": None, "is_comfort": False}
    if surgery_date < _CRM_SYNC_CUTOFF_DATE:
        return {"action": "skipped", "item_id": None, "is_comfort": False}

    row = {
        **row,
        "patient_name": patient_name,
        "procedure": _crm_doctor_procedure(row.get("surgery_raw")),
        "doctor_name": _compact_text(str(row.get("doctor_name") or "")),
        "patient_advisor": _crm_doctor_advisor_from_staff(row.get("staff")),
        "is_comfort": _crm_doctor_is_comfort_row(row),
        "agency": _crm_doctor_agency_from_row(row),
        "hospital": _crm_doctor_hospital_from_row(row),
    }

    patient_id = str(row.get("patient_id") or "").strip()
    note_value = str(row.get("patient_note") or "").strip()
    status_value = str(row.get("status") or "planned").strip() or "planned"
    is_comfort = bool(row.get("is_comfort"))
    fee_amount_raw = row.get("fee_amount")
    fee_amount = float(fee_amount_raw) if isinstance(fee_amount_raw, (int, float)) else None
    fee_currency = str(row.get("fee_currency") or "").strip().upper()

    item = _crm_doctor_find_existing_appointment(db, row=row)
    if not is_comfort:
        if item is not None:
            _record_audit_log(
                db,
                actor=actor,
                action="appointment.crm_doctor_skipped_non_comfort",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "source": source,
                    "crm_patient_id": patient_id,
                    "crm_code": str(row.get("code") or ""),
                    "agency": item.agency,
                    "staff": str(row.get("staff") or ""),
                    "patient_advisor": str(row.get("patient_advisor") or ""),
                    "reason": "doctor_tr_badge",
                },
            )
            db.commit()
        return {"action": "skipped_non_comfort", "item_id": None, "is_comfort": False}

    if item is not None and not _crm_doctor_should_update_existing(item):
        changed = False
        if patient_id and (item.crm_patient_id or "").strip() != patient_id:
            item.crm_patient_id = patient_id
            db.add(item)
            changed = True
        if changed:
            _record_audit_log(
                db,
                actor=actor,
                action="appointment.crm_doctor_linked",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "source": source,
                    "crm_patient_id": patient_id,
                    "crm_code": str(row.get("code") or ""),
                    "staff": str(row.get("staff") or ""),
                    "patient_advisor": str(row.get("patient_advisor") or ""),
                },
            )
            db.commit()
            db.refresh(item)
            return {"action": "linked", "item_id": item.id, "is_comfort": True}
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.crm_doctor_skipped_non_comfort",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "crm_patient_id": patient_id,
                "crm_code": str(row.get("code") or ""),
                "agency": item.agency,
                "staff": str(row.get("staff") or ""),
                "patient_advisor": str(row.get("patient_advisor") or ""),
            },
        )
        db.commit()
        return {"action": "skipped_non_comfort", "item_id": None, "is_comfort": False}

    if item is None:
        scheduled_at = _crm_doctor_target_datetime(
            db,
            surgery_date=surgery_date,
        )
        original_scheduled_at: datetime | None = None
        cancelled_at_value: datetime | None = None
        if status_value == "cancelled":
            original_scheduled_at = scheduled_at
            scheduled_at = _move_datetime_to_current_week_sunday(scheduled_at)
            cancelled_at_value = _now_utc_naive()

        item = Appointment(
            user_id=actor.id,
            patient_name=patient_name,
            phone="",
            doctor=str(row.get("doctor_name") or ""),
            hospital=str(row.get("hospital") or ""),
            appointment_type="operation",
            procedure=str(row.get("procedure") or ""),
            agency=str(row.get("agency") or ""),
            patient_advisor=str(row.get("patient_advisor") or ""),
            interpreter="",
            hotel="",
            transfer="",
            google_sync_source="none",
            google_calendar_id="",
            google_event_id="",
            google_ical_uid="",
            google_original_start="",
            scheduled_at=scheduled_at,
            original_scheduled_at=original_scheduled_at,
            cancelled_at=cancelled_at_value,
            time_unknown=True,
            deposit=0.0,
            currency=fee_currency or "TRY",
            status=status_value,
            revenue=fee_amount if fee_amount is not None else 0.0,
            cost=0.0,
            payment_status="pending",
            note=_compose_appointment_note(note_value, ""),
            crm_note_raw=note_value,
            note_visibility="public",
            created_by_name="CRM Doctor Sync",
            crm_booking_id="",
            crm_patient_id=patient_id,
            images_json="[]",
        )
        sync_appointment_institutions(db, item)
        _sync_appointment_advisor_link(db, item)
        _enforce_operation_cancel_date_rule(item)
        db.add(item)
        if _should_sync_patient_card(item.appointment_type):
            _upsert_patient_card(
                db,
                actor=actor,
                patient_name=item.patient_name,
                phone=item.phone,
            )
        db.flush()
        changes = _build_changes({}, _appointment_snapshot(item), omit_empty=True)
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.crm_doctor_created",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "crm_patient_id": patient_id,
                "crm_code": str(row.get("code") or ""),
                "staff": str(row.get("staff") or ""),
                "patient_advisor": str(row.get("patient_advisor") or ""),
                "changes": changes,
            },
        )
        db.commit()
        db.refresh(item)
        _sync_appointment_to_google_calendar(
            db,
            actor=actor,
            item=item,
            source=f"{source}:created",
            changes=changes,
        )
        layout_day = _google_layout_day_for_values(
            appointment_type=item.appointment_type,
            procedure=item.procedure,
            status=item.status,
            scheduled_at=item.scheduled_at,
        )
        if layout_day is not None:
            _reflow_google_day_layout(
                db,
                actor=actor,
                target_date=layout_day,
                source=f"{source}:created",
            )
        return {"action": "created", "item_id": item.id, "is_comfort": True}

    original_layout_day = _google_layout_day_for_values(
        appointment_type=item.appointment_type,
        procedure=item.procedure,
        status=item.status,
        scheduled_at=item.scheduled_at,
    )
    before_snapshot = _appointment_snapshot(item)
    previous_status_text = _status_text(item.status)
    if patient_id:
        item.crm_patient_id = patient_id
    item.patient_name = patient_name
    if str(row.get("doctor_name") or "").strip():
        item.doctor = str(row.get("doctor_name") or "").strip()
    if str(row.get("procedure") or "").strip():
        item.procedure = str(row.get("procedure") or "").strip()
    if fee_amount is not None:
        item.revenue = fee_amount
        if fee_currency:
            item.currency = fee_currency
    if previous_status_text == "cancelled" and status_value != "cancelled":
        item.note = _strip_cancelled_date_note(item.note)
    item.status = status_value
    _set_appointment_crm_note(item, note_value)
    item.time_unknown = True
    item.created_by_name = item.created_by_name or "CRM Doctor Sync"

    derived_agency = str(row.get("agency") or "")
    derived_hospital = str(row.get("hospital") or "")
    if derived_agency or _is_comfort_agency(item.agency):
        item.agency = derived_agency
    if derived_hospital:
        item.hospital = derived_hospital
    elif not (item.hospital or "").strip() and derived_agency:
        item.hospital = "Avrasya Hastanesi Gaziosmanpaşa"
    if str(row.get("patient_advisor") or "").strip():
        item.patient_advisor = str(row.get("patient_advisor") or "").strip()

    target_scheduled_at = _crm_doctor_target_datetime(
        db,
        surgery_date=surgery_date,
        current=item,
    )
    if status_value == "cancelled":
        item.original_scheduled_at = target_scheduled_at
        item.scheduled_at = _move_datetime_to_current_week_sunday(target_scheduled_at)
        item.cancelled_at = item.cancelled_at or _now_utc_naive()
    else:
        item.scheduled_at = target_scheduled_at
        item.original_scheduled_at = None
        item.cancelled_at = None
        if (item.cancellation_source or "").strip() == _CRM_DOCTOR_MISSING_CANCELLATION_SOURCE:
            item.cancellation_source = ""

    sync_appointment_institutions(db, item)
    _sync_appointment_advisor_link(db, item)
    if _should_sync_patient_card(item.appointment_type):
        _upsert_patient_card(
            db,
            actor=actor,
            patient_name=item.patient_name,
            phone=item.phone,
        )
    _enforce_operation_cancel_date_rule(item)
    db.add(item)
    after_snapshot = _appointment_snapshot(item)
    changes = _build_changes(before_snapshot, after_snapshot)
    if not changes:
        db.commit()
        db.refresh(item)
        return {"action": "unchanged", "item_id": item.id, "is_comfort": True}
    _record_audit_log(
        db,
        actor=actor,
        action="appointment.crm_doctor_updated",
        entity_type="appointment",
        entity_id=item.id,
        entity_label=item.patient_name,
        details={
            "source": source,
            "crm_patient_id": patient_id,
            "crm_code": str(row.get("code") or ""),
            "staff": str(row.get("staff") or ""),
            "patient_advisor": str(row.get("patient_advisor") or ""),
            "changes": changes,
        },
    )
    db.commit()
    db.refresh(item)
    _sync_appointment_to_google_calendar(
        db,
        actor=actor,
        item=item,
        source=f"{source}:updated",
        changes=changes,
    )
    layout_days = {
        value
        for value in (
            original_layout_day,
            _google_layout_day_for_values(
                appointment_type=item.appointment_type,
                procedure=item.procedure,
                status=item.status,
                scheduled_at=item.scheduled_at,
            ),
        )
        if value is not None
    }
    for layout_day in sorted(layout_days):
        _reflow_google_day_layout(
            db,
            actor=actor,
            target_date=layout_day,
            source=f"{source}:updated",
        )
    return {"action": "updated", "item_id": item.id, "is_comfort": True}


def sync_crm_doctor_changes(
    *,
    user: User,
    db: Session,
    months_back: int | None = None,
    months_forward: int | None = None,
) -> dict[str, Any]:
    if not _crm_doctor_sync_available():
        raise RuntimeError("CRM Doctor erişimi için gerekli ayarlar eksik")

    result: dict[str, Any] = {
        "scanned": 0,
        "created": 0,
        "updated": 0,
        "linked": 0,
        "skipped_non_comfort": 0,
        "unchanged": 0,
        "skipped": 0,
        "missing_cancelled": 0,
        "missing_reappeared": 0,
        "errors": [],
    }
    seen_item_ids: set[str] = set()
    opener = _crm_open_session()
    for year, month in _crm_doctor_month_markers(
        months_back=months_back,
        months_forward=months_forward,
    ):
        for row in _crm_doctor_rows_for_month(opener, year=year, month=month):
            result["scanned"] += 1
            try:
                sync_result = _sync_appointment_from_crm_doctor_row(
                    db,
                    actor=user,
                    row=row,
                    source=f"crm_doctor:{year}-{month:02d}",
                )
                action = str(sync_result.get("action") or "").strip()
                if action in result:
                    result[action] += 1
                if bool(sync_result.get("is_comfort")) and str(sync_result.get("item_id") or "").strip():
                    seen_item_ids.add(str(sync_result.get("item_id")))
            except Exception as exc:
                db.rollback()
                if len(result["errors"]) < 50:
                    result["errors"].append(
                        {
                            "year": year,
                            "month": month,
                            "code": str(row.get("code") or ""),
                            "patient_name": str(row.get("patient_name") or ""),
                            "error": str(exc),
                        }
                    )
    if not result["errors"]:
        finalize_result = _finalize_crm_doctor_missing_state(
            db,
            actor=user,
            seen_item_ids=seen_item_ids,
            months_back=months_back,
            months_forward=months_forward,
            source="crm_doctor:missing_finalize",
        )
        result["missing_cancelled"] = int(finalize_result.get("missing_cancelled") or 0)
        result["missing_reappeared"] = int(finalize_result.get("missing_reappeared") or 0)
    return result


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
    add_line("İşlem", _google_export_visible_procedure(item))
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
    add_line("Maliyet", _google_export_visible_cost(item))
    add_line("Ödeme Durumu", item.payment_status)
    add_line("Oluşturan", creator_name)
    add_line("Kayıt Tarihi", _format_google_export_short_dt(item.created_at))
    note = (
        _google_export_crm_note(item)
        if _is_comfort_agency(item.agency)
        else (item.note or "").strip()
    )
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
        "currency": (item.currency or "").strip().upper(),
        "revenue": str(item.revenue),
        "cost": str(item.cost),
        "payment_status": (item.payment_status or "").strip(),
        "created_by_name": creator_name,
        "created_at": _to_google_dt(item.created_at),
        "crm_patient_id": (item.crm_patient_id or "").strip(),
        "local_appointment_id": item.id,
        "google_sync_source": "google_app_created",
    }


def _google_export_crm_note(item: Appointment) -> str:
    return (item.crm_note_raw or "").strip()


def _google_export_visible_cost(item: Appointment) -> str:
    if _is_comfort_agency(item.agency):
        currency = ((item.currency or "").strip().upper() or "TRY")
        try:
            revenue_value = float(item.revenue or 0.0)
        except (TypeError, ValueError):
            revenue_text = str(item.revenue or "").strip()
        else:
            revenue_text = (
                str(int(revenue_value))
                if revenue_value.is_integer()
                else ("{:.2f}".format(revenue_value)).rstrip("0").rstrip(".")
            )
        return f"{revenue_text} {currency}".strip()

    try:
        cost_value = float(item.cost or 0.0)
    except (TypeError, ValueError):
        return str(item.cost or "").strip()
    if cost_value.is_integer():
        return str(int(cost_value))
    return str(item.cost)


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


def _google_changed_field_names(changes: list[dict[str, Any]] | None) -> set[str]:
    return {
        str(change.get("field") or "").strip()
        for change in (changes or [])
        if str(change.get("field") or "").strip()
    }


def _should_use_crm_selective_google_patch(
    *,
    source: str,
    item: Appointment,
    changes: list[dict[str, Any]] | None,
) -> bool:
    return (
        source.startswith("crm_doctor:")
        and _is_comfort_agency(item.agency)
        and bool(_google_changed_field_names(changes))
    )


def _is_explicit_non_comfort_google_content_write(source: str) -> bool:
    return False


def _should_use_non_comfort_time_only_google_patch(
    *,
    source: str,
    item: Appointment,
    changes: list[dict[str, Any]] | None,
) -> bool:
    return False


def _build_google_time_only_patch_body(
    *,
    item: Appointment,
    existing_event: dict[str, Any],
    preserve_existing_duration: bool = True,
) -> dict[str, Any]:
    timezone_name = (settings.google_calendar_timezone or "Europe/Istanbul").strip() or "Europe/Istanbul"
    start = item.scheduled_at
    duration = _google_export_end_datetime(item) - item.scheduled_at
    if preserve_existing_duration:
        existing_start = _google_event_start_to_local_naive(existing_event.get("start"))
        existing_end = _google_event_start_to_local_naive(existing_event.get("end"))
        if existing_start is not None and existing_end is not None and existing_end > existing_start:
            duration = existing_end - existing_start
    end = start + duration
    return {
        "start": {"dateTime": _to_google_dt(start), "timeZone": timezone_name},
        "end": {"dateTime": _to_google_dt(end), "timeZone": timezone_name},
    }


def _should_use_reflow_time_only_google_patch(
    *,
    source: str,
    changes: list[dict[str, Any]] | None,
) -> bool:
    normalized = (source or "").strip().lower()
    if not normalized.endswith(":reflow"):
        return False
    fields = _google_changed_field_names(changes)
    return bool(fields) and fields <= {"scheduled_at"}


def _build_google_crm_selective_patch_body(
    *,
    item: Appointment,
    actor: User,
    existing_event: dict[str, Any],
    changes: list[dict[str, Any]],
) -> dict[str, Any]:
    fields = _google_changed_field_names(changes)
    if not fields:
        return {}

    patch_body: dict[str, Any] = {}
    if fields & {"patient_name", "procedure", "status", "appointment_type"}:
        patch_body["summary"] = _google_export_summary(item)

    if fields & {"agency", "hospital", "patient_advisor"}:
        suppress_agency_fields = (
            _normalize_export_key(item.agency) in _GOOGLE_EXPORT_AGENCY_SUPPRESS_FIELDS
        )
        patch_body["location"] = (
            _google_export_location(item, suppress_advisor=suppress_agency_fields) or None
        )

    description = str(existing_event.get("description") or "")
    description_changed = False
    description_field_map: tuple[tuple[set[str], tuple[str, ...], str, str], ...] = (
        ({"patient_name"}, ("hasta adı", "hasta adi", "hasta"), "Hasta", (item.patient_name or "").strip()),
        (
            {"procedure"},
            ("işlem", "islem", "ameliyat", "procedure", "prosedur"),
            "İşlem",
            _google_export_visible_procedure(item),
        ),
        ({"hospital"}, ("hastane",), "Hastane", (item.hospital or "").strip()),
        ({"agency"}, ("acenta", "agency"), "Acenta", (item.agency or "").strip()),
        (
            {"patient_advisor"},
            ("hasta danışmanı", "hasta danismani", "danışman", "danisman"),
            "Hasta Danışmanı",
            (item.patient_advisor or "").strip(),
        ),
        ({"status"}, ("durum", "status"), "Durum", (item.status or "").strip()),
        (
            {"scheduled_at"},
            ("randevu tarihi",),
            "Randevu Tarihi",
            _format_google_export_short_dt(item.scheduled_at),
        ),
        (
            {"revenue", "currency", "cost"},
            ("maliyet", "ucret", "ücret"),
            "Maliyet",
            _google_export_visible_cost(item),
        ),
    )
    for tracked_fields, labels, canonical_label, next_value in description_field_map:
        if not (fields & tracked_fields):
            continue
        description, changed = _upsert_google_labeled_value(
            description,
            labels=labels,
            canonical_label=canonical_label,
            value=next_value,
        )
        description_changed = description_changed or changed

    if fields & {"crm_note_raw", "note"}:
        description, changed = _upsert_google_note_block(
            description,
            note_value=_google_export_crm_note(item),
        )
        description_changed = description_changed or changed

    if description_changed:
        patch_body["description"] = description or None

    private_metadata = dict(
        ((existing_event.get("extendedProperties") or {}).get("private") or {})
    )
    metadata_changed = False
    metadata_field_map: tuple[tuple[set[str], str, str], ...] = (
        ({"patient_name"}, "patient_name", (item.patient_name or "").strip()),
        ({"procedure"}, "procedure", (item.procedure or "").strip()),
        ({"hospital"}, "hospital", (item.hospital or "").strip()),
        ({"agency"}, "agency", (item.agency or "").strip()),
        ({"patient_advisor"}, "patient_advisor", (item.patient_advisor or "").strip()),
        ({"status"}, "status", (item.status or "").strip()),
        ({"scheduled_at"}, "scheduled_at", _to_google_dt(item.scheduled_at)),
        ({"currency"}, "currency", (item.currency or "").strip().upper()),
        ({"revenue"}, "revenue", str(item.revenue)),
        ({"cost"}, "cost", str(item.cost)),
        ({"crm_patient_id"}, "crm_patient_id", (item.crm_patient_id or "").strip()),
    )
    for tracked_fields, key, next_value in metadata_field_map:
        if not (fields & tracked_fields):
            continue
        if (private_metadata.get(key) or "").strip() == next_value:
            continue
        private_metadata[key] = next_value
        metadata_changed = True
    if metadata_changed:
        patch_body.setdefault("extendedProperties", {})["private"] = private_metadata

    if fields & {"scheduled_at", "appointment_type"}:
        timezone_name = (
            (settings.google_calendar_timezone or "Europe/Istanbul").strip()
            or "Europe/Istanbul"
        )
        patch_body["start"] = {
            "dateTime": _to_google_dt(item.scheduled_at),
            "timeZone": timezone_name,
        }
        patch_body["end"] = {
            "dateTime": _to_google_dt(_google_export_end_datetime(item)),
            "timeZone": timezone_name,
        }

    return patch_body


def _should_auto_slot_comfort_operation(
    *,
    appointment_type: str,
    agency: str | None,
    time_unknown: bool,
) -> bool:
    return (
        appointment_type == "operation"
        and bool(time_unknown)
        and _is_comfort_agency(agency)
    )


def _google_import_scheduled_at(
    *,
    google_start: datetime,
    appointment_type: str,
    agency_hint: str | None,
    has_summary_time: bool,
    summary_hour: int | None,
    summary_minute: int | None,
    is_next_day_call_note: bool,
) -> datetime:
    if has_summary_time and isinstance(summary_hour, int) and isinstance(summary_minute, int):
        scheduled_at = datetime.combine(
            google_start.date(),
            time(hour=summary_hour, minute=summary_minute),
        )
    else:
        scheduled_at = google_start.replace(second=0, microsecond=0, tzinfo=None)
    if is_next_day_call_note:
        scheduled_at = datetime.combine(scheduled_at.date(), time.min)
    return scheduled_at


def _google_find_existing_event_for_appointment(
    item: Appointment,
    *,
    target_calendar_id: str,
):
    anchor_candidates = [
        _operation_scheduled_anchor(item),
        item.scheduled_at,
        item.original_scheduled_at,
    ]
    anchor_values = [value for value in anchor_candidates if value is not None]
    if not anchor_values:
        return None

    target_patient = _normalize_patient_name(item.patient_name)
    if not target_patient:
        return None
    target_signature = _crm_doctor_procedure_signature(item.procedure)
    target_dates = {value.date() for value in anchor_values}

    min_date = min(target_dates) - timedelta(days=1)
    max_date = max(target_dates) + timedelta(days=2)
    timezone_name = (settings.google_calendar_timezone or "Europe/Istanbul").strip() or "Europe/Istanbul"
    time_min = datetime.combine(min_date, time.min).replace(tzinfo=_ISTANBUL_TZ).isoformat()
    time_max = datetime.combine(max_date, time.min).replace(tzinfo=_ISTANBUL_TZ).isoformat()

    api = _google_calendar_service(read_only=False)
    response = (
        api.events()
        .list(
            calendarId=target_calendar_id,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True,
            showDeleted=False,
            maxResults=100,
            orderBy="startTime",
            timeZone=timezone_name,
        )
        .execute()
    )
    best_match = None
    best_score: tuple[int, int, int, str] | None = None
    for event in response.get("items") or []:
        private = (((event.get("extendedProperties") or {}).get("private") or {}))
        event_crm_patient_id = _compact_text(str(private.get("crm_patient_id") or ""))
        target_crm_patient_id = _compact_text(item.crm_patient_id)
        event_patient_name = str(private.get("patient_name") or "").strip()
        if not event_patient_name:
            parsed_summary = _google_parse_summary_fields(
                str(event.get("summary") or ""),
                fallback_appointment_type=item.appointment_type,
            )
            event_patient_name = str(parsed_summary.get("patient_name") or "").strip()
            event_procedure = str(parsed_summary.get("procedure") or "").strip()
        else:
            event_procedure = str(private.get("procedure") or "").strip()

        crm_id_matches = bool(
            target_crm_patient_id
            and event_crm_patient_id
            and target_crm_patient_id == event_crm_patient_id
        )
        if not crm_id_matches and _normalize_patient_name(event_patient_name) != target_patient:
            continue

        event_start = _google_event_start_to_local_naive(event.get("start"))
        if event_start is None:
            continue
        event_date = event_start.date()
        event_signature = _crm_doctor_procedure_signature(event_procedure)
        score = (
            0 if crm_id_matches else 1,
            0 if event_date in target_dates else 1,
            0 if target_signature and event_signature == target_signature else 1,
            0
            if _status_text(item.status) == "cancelled" and event_date == min(target_dates)
            else 1,
            str(event.get("id") or ""),
        )
        if best_score is None or score < best_score:
            best_score = score
            best_match = event
    return best_match


def _google_find_existing_appointment_by_private_metadata(
    db: Session,
    *,
    private_metadata: dict[str, Any] | None,
    patient_name: str,
    appointment_type: str,
    scheduled_at: datetime | None,
    procedure: str,
) -> Appointment | None:
    private_metadata = private_metadata or {}
    local_appointment_id = _compact_text(str(private_metadata.get("local_appointment_id") or ""))
    if local_appointment_id:
        local_match = (
            db.query(Appointment)
            .filter(Appointment.id == local_appointment_id)
            .first()
        )
        if local_match is not None:
            return local_match

    crm_patient_id = _compact_text(str(private_metadata.get("crm_patient_id") or ""))
    if appointment_type != "operation" or not crm_patient_id:
        return None

    return _crm_doctor_find_existing_appointment(
        db,
        row={
            "patient_id": crm_patient_id,
            "patient_name": patient_name,
            "surgery_date": scheduled_at.date() if scheduled_at is not None else None,
            "procedure": procedure,
        },
    )


def _sync_appointment_to_google_calendar(
    db: Session,
    *,
    actor: User,
    item: Appointment,
    source: str,
    changes: list[dict[str, Any]] | None = None,
) -> str:
    if not _is_comfort_agency(item.agency):
        return "skipped"

    has_existing_event = bool(
        (item.google_calendar_id or "").strip() and (item.google_event_id or "").strip()
    )
    if not _google_local_writes_enabled():
        return "skipped"
    if not has_existing_event and not _is_google_write_eligible(item):
        return "skipped"
    if (
        (item.google_sync_source or "").strip().lower() == "google_import"
        and not (item.google_event_id or "").strip()
    ):
        return "skipped"

    target_calendar_id = ""
    try:
        linked_existing = False
        if not has_existing_event:
            target_calendar_id = _resolve_google_calendar_id_for_export(item)
            matched_event = _google_find_existing_event_for_appointment(
                item,
                target_calendar_id=target_calendar_id,
            )
            if matched_event is not None:
                item.google_sync_source = "google_app_created"
                item.google_calendar_id = target_calendar_id
                item.google_event_id = str(matched_event.get("id") or "").strip()
                item.google_ical_uid = _google_event_ical_uid(matched_event)
                item.google_original_start = _google_event_original_start_key(matched_event)
                item.google_created_at = _google_event_created_at_naive_utc(matched_event)
                db.add(item)
                has_existing_event = bool((item.google_event_id or "").strip())
                linked_existing = has_existing_event

        api = _google_calendar_service(read_only=False)

        if has_existing_event:
            effective_calendar_id = _expand_google_calendar_id(item.google_calendar_id or "")
            if not effective_calendar_id:
                effective_calendar_id = _resolve_google_calendar_id_for_export(item)
            current_event: dict[str, Any] | None = None
            if _should_use_reflow_time_only_google_patch(
                source=source,
                changes=changes,
            ) or _should_use_crm_selective_google_patch(
                source=source,
                item=item,
                changes=changes,
            ) or _should_use_non_comfort_time_only_google_patch(
                source=source,
                item=item,
                changes=changes,
            ):
                current_event = (
                    api.events()
                    .get(
                        calendarId=effective_calendar_id,
                        eventId=(item.google_event_id or "").strip(),
                    )
                    .execute()
                )
            if _should_use_reflow_time_only_google_patch(
                source=source,
                changes=changes,
            ):
                patch_body = _build_google_time_only_patch_body(
                    item=item,
                    existing_event=current_event or {},
                    preserve_existing_duration=False,
                )
                updated_event = (
                    api.events()
                    .patch(
                        calendarId=effective_calendar_id,
                        eventId=(item.google_event_id or "").strip(),
                        body=patch_body,
                        sendUpdates="none",
                    )
                    .execute()
                )
            elif _should_use_crm_selective_google_patch(
                source=source,
                item=item,
                changes=changes,
            ):
                patch_body = _build_google_crm_selective_patch_body(
                    item=item,
                    actor=actor,
                    existing_event=current_event or {},
                    changes=changes or [],
                )
                if patch_body:
                    updated_event = (
                        api.events()
                        .patch(
                            calendarId=effective_calendar_id,
                            eventId=(item.google_event_id or "").strip(),
                            body=patch_body,
                            sendUpdates="none",
                        )
                        .execute()
                    )
                else:
                    updated_event = current_event or {}
            elif _should_use_non_comfort_time_only_google_patch(
                source=source,
                item=item,
                changes=changes,
            ):
                patch_body = _build_google_time_only_patch_body(
                    item=item,
                    existing_event=current_event or {},
                )
                updated_event = (
                    api.events()
                    .patch(
                        calendarId=effective_calendar_id,
                        eventId=(item.google_event_id or "").strip(),
                        body=patch_body,
                        sendUpdates="none",
                    )
                    .execute()
                )
            elif not _is_comfort_agency(item.agency) and not _is_explicit_non_comfort_google_content_write(source):
                return "skipped"
            else:
                if not target_calendar_id:
                    target_calendar_id = _resolve_google_calendar_id_for_export(item)
                body = _google_export_body(item, actor=actor)
                updated_event = (
                    api.events()
                    .patch(
                        calendarId=effective_calendar_id,
                        eventId=(item.google_event_id or "").strip(),
                        body=body,
                        sendUpdates="none",
                    )
                    .execute()
                )
            if effective_calendar_id != (item.google_calendar_id or "").strip():
                item.google_calendar_id = effective_calendar_id
            next_google_ical_uid = _google_event_ical_uid(updated_event)
            if (item.google_ical_uid or "").strip() != next_google_ical_uid:
                item.google_ical_uid = next_google_ical_uid
            next_google_original_start = _google_event_original_start_key(updated_event)
            if (item.google_original_start or "").strip() != next_google_original_start:
                item.google_original_start = next_google_original_start
            next_google_created_at = _google_event_created_at_naive_utc(updated_event)
            if (
                next_google_created_at is not None
                and item.google_created_at != next_google_created_at
            ):
                item.google_created_at = next_google_created_at
            db.add(item)
            _record_audit_log(
                db,
                actor=actor,
                action="appointment.google_export_synced",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details={
                    "source": source,
                    "calendar_id": effective_calendar_id,
                    "google_event_id": (item.google_event_id or "").strip(),
                    "google_updated": str(updated_event.get("updated") or ""),
                    "google_signature": _google_event_signature(updated_event),
                    "linked_existing": linked_existing,
                    "changes": changes or [],
                },
            )
            db.commit()
            db.refresh(item)
            return "updated"

        body = _google_export_body(item, actor=actor)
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
        item.google_created_at = _google_event_created_at_naive_utc(created)
        db.add(item)
        _record_audit_log(
            db,
            actor=actor,
            action="appointment.google_exported",
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "calendar_id": target_calendar_id,
                "google_event_id": item.google_event_id,
                "google_html_link": str(created.get("htmlLink") or ""),
                "google_signature": _google_event_signature(created),
                "changes": changes or [],
            },
        )
        db.commit()
        db.refresh(item)
        return "created"
    except Exception as exc:
        _record_audit_log(
            db,
            actor=actor,
            action=(
                "appointment.google_export_sync_failed"
                if has_existing_event
                else "appointment.google_export_failed"
            ),
            entity_type="appointment",
            entity_id=item.id,
            entity_label=item.patient_name,
            details={
                "source": source,
                "calendar_id": target_calendar_id or (item.google_calendar_id or "").strip(),
                "google_event_id": (item.google_event_id or "").strip(),
                "error": str(exc),
            },
        )
        db.commit()
        return "failed"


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


def _to_utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _earliest_datetime(*values: datetime | None) -> datetime | None:
    valid_values = [value for value in values if value is not None]
    if not valid_values:
        return None
    return min(valid_values)


def _resolve_google_logical_created_at(
    *,
    existing_created_at: datetime | None,
    google_created_at: datetime | None,
    import_created_at: datetime | None,
    audit_created_at: datetime | None,
    scheduled_anchor: datetime | None,
) -> datetime:
    resolved = _earliest_datetime(
        existing_created_at,
        google_created_at,
        import_created_at,
        audit_created_at,
    )
    if resolved is None:
        resolved = datetime.utcnow()
    if scheduled_anchor is not None and resolved > scheduled_anchor:
        return scheduled_anchor
    return resolved


def _find_recent_cancelled_move_source(
    db: Session,
    *,
    patient_name: str,
    appointment_type: str,
    scheduled_anchor: datetime | None,
    target_calendar_id: str | None = None,
    target_event_id: str | None = None,
    target_ical_uid: str | None = None,
    target_original_start_key: str | None = None,
    include_non_cancelled: bool = True,
    scheduled_tolerance_hours: int = 36,
    lookback_days: int = 14,
) -> Appointment | None:
    if scheduled_anchor is None:
        return None
    if _google_patient_name_looks_invalid(patient_name):
        return None

    normalized_patient = _normalize_patient_name(patient_name)
    if not normalized_patient:
        return None

    now_utc = _now_utc_naive()
    cancelled_since = now_utc - timedelta(days=max(1, lookback_days))
    base_query = db.query(Appointment).filter(
        Appointment.google_sync_source == "google_import",
        Appointment.appointment_type == appointment_type,
        Appointment.created_at.isnot(None),
    )
    if not include_non_cancelled:
        base_query = base_query.filter(
            Appointment.status == "cancelled",
            Appointment.cancelled_at.isnot(None),
            Appointment.cancelled_at >= cancelled_since,
        )

    target_calendar_key = _expand_google_calendar_id(target_calendar_id or "")
    target_event_key = (target_event_id or "").strip()
    target_ical_key = (target_ical_uid or "").strip().casefold()
    target_original_start = (target_original_start_key or "").strip()
    best_score: tuple[int, int, int, int, int, int, int, datetime] | None = None
    best_candidate: Appointment | None = None
    seen_ids: set[str] = set()

    def _consider_candidates(candidates: list[Appointment]) -> None:
        nonlocal best_score, best_candidate
        for candidate in candidates:
            candidate_id = (candidate.id or "").strip()
            if candidate_id:
                if candidate_id in seen_ids:
                    continue
                seen_ids.add(candidate_id)
            if _normalize_patient_name(candidate.patient_name) != normalized_patient:
                continue
            candidate_calendar_key = _expand_google_calendar_id(
                candidate.google_calendar_id or ""
            )
            candidate_event_key = (candidate.google_event_id or "").strip()
            # Same provider event is not a move source.
            if (
                target_calendar_key
                and target_event_key
                and candidate_calendar_key == target_calendar_key
                and candidate_event_key == target_event_key
            ):
                continue

            candidate_anchor = candidate.original_scheduled_at or candidate.scheduled_at
            delta_minutes = 10**9
            if candidate_anchor is not None and scheduled_anchor is not None:
                delta_minutes = int(
                    abs((candidate_anchor - scheduled_anchor).total_seconds()) // 60
                )
            candidate_original_start = (candidate.google_original_start or "").strip()
            candidate_ical_key = (candidate.google_ical_uid or "").strip().casefold()
            original_start_match = bool(target_original_start) and (
                candidate_original_start == target_original_start
            )
            ical_match = bool(target_ical_key) and (candidate_ical_key == target_ical_key)
            status_cancelled = _status_text(candidate.status) == "cancelled"
            recently_cancelled = (
                candidate.cancelled_at is not None
                and candidate.cancelled_at >= cancelled_since
            )
            same_calendar = bool(target_calendar_key) and (
                candidate_calendar_key == target_calendar_key
            )
            same_event = bool(target_event_key) and (candidate_event_key == target_event_key)
            score = (
                0 if original_start_match else 1,
                0 if ical_match else 1,
                0 if status_cancelled else 1,
                0 if recently_cancelled else 1,
                0 if not same_calendar else 1,
                0 if not same_event else 1,
                delta_minutes,
                candidate.created_at or datetime.max,
            )
            if best_score is None or score < best_score:
                best_score = score
                best_candidate = candidate

    if target_original_start:
        rows = (
            base_query.filter(Appointment.google_original_start == target_original_start)
            .order_by(Appointment.created_at.asc())
            .limit(200)
            .all()
        )
        _consider_candidates(rows)

    if best_candidate is None and target_ical_key:
        rows = (
            base_query.filter(Appointment.google_ical_uid != "")
            .order_by(Appointment.created_at.asc())
            .limit(320)
            .all()
        )
        _consider_candidates(
            [
                row
                for row in rows
                if (row.google_ical_uid or "").strip().casefold() == target_ical_key
            ]
        )

    if best_candidate is None:
        rows = (
            base_query.filter(
                or_(
                    Appointment.original_scheduled_at == scheduled_anchor,
                    and_(
                        Appointment.original_scheduled_at.is_(None),
                        Appointment.scheduled_at == scheduled_anchor,
                    ),
                )
            )
            .order_by(Appointment.created_at.asc())
            .limit(200)
            .all()
        )
        _consider_candidates(rows)

    if best_candidate is None:
        tolerance = timedelta(hours=max(1, scheduled_tolerance_hours))
        lower_bound = scheduled_anchor - tolerance
        upper_bound = scheduled_anchor + tolerance
        rows = (
            base_query.filter(
                or_(
                    and_(
                        Appointment.original_scheduled_at.isnot(None),
                        Appointment.original_scheduled_at >= lower_bound,
                        Appointment.original_scheduled_at <= upper_bound,
                    ),
                    and_(
                        Appointment.original_scheduled_at.is_(None),
                        Appointment.scheduled_at >= lower_bound,
                        Appointment.scheduled_at <= upper_bound,
                    ),
                )
            )
            .order_by(Appointment.created_at.asc())
            .limit(320)
            .all()
        )
        _consider_candidates(rows)

    if best_candidate is not None:
        return best_candidate
    return None


def _find_recent_deleted_move_source(
    db: Session,
    *,
    patient_name: str,
    appointment_type: str,
    scheduled_anchor: datetime | None,
    target_calendar_id: str | None = None,
    target_event_id: str | None = None,
    target_ical_uid: str | None = None,
    target_original_start_key: str | None = None,
    lookback_days: int = 30,
) -> dict[str, Any] | None:
    if scheduled_anchor is None:
        return None
    if _google_patient_name_looks_invalid(patient_name):
        return None

    normalized_patient = _normalize_patient_name(patient_name)
    if not normalized_patient:
        return None

    since = _now_utc_naive() - timedelta(days=max(1, lookback_days))
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "appointment",
            AuditLog.action == "appointment.deleted",
            AuditLog.created_at >= since,
        )
        .order_by(AuditLog.created_at.desc())
        .limit(800)
        .all()
    )

    target_calendar_key = _expand_google_calendar_id(target_calendar_id or "")
    target_event_key = (target_event_id or "").strip()
    target_ical_key = (target_ical_uid or "").strip().casefold()
    target_original_start = (target_original_start_key or "").strip()

    best_score: tuple[int, int, int, int, datetime] | None = None
    best_candidate: dict[str, Any] | None = None

    for row in rows:
        details = _parse_audit_details(row.details_json)
        deleted_patient_name = str(
            _audit_change_value(details, "patient_name", "before")
            or row.entity_label
            or ""
        ).strip()
        if _normalize_patient_name(deleted_patient_name) != normalized_patient:
            continue

        deleted_type = str(
            _audit_change_value(details, "appointment_type", "before") or ""
        ).strip()
        if deleted_type and deleted_type != appointment_type:
            continue

        deleted_calendar_key = _expand_google_calendar_id(
            str(_audit_change_value(details, "google_calendar_id", "before") or "")
        )
        deleted_event_id = str(
            _audit_change_value(details, "google_event_id", "before") or ""
        ).strip()
        deleted_ical_key = str(
            _audit_change_value(details, "google_ical_uid", "before") or ""
        ).strip().casefold()
        deleted_original_start = str(
            _audit_change_value(details, "google_original_start", "before") or ""
        ).strip()

        deleted_anchor = _parse_audit_datetime(
            _audit_change_value(details, "original_scheduled_at", "before")
        ) or _parse_audit_datetime(
            _audit_change_value(details, "scheduled_at", "before")
        )
        if deleted_anchor is None:
            continue

        delta_minutes = int(abs((deleted_anchor - scheduled_anchor).total_seconds()) // 60)
        original_start_match = bool(target_original_start) and (
            deleted_original_start == target_original_start
        )
        ical_match = bool(target_ical_key) and (deleted_ical_key == target_ical_key)
        event_match = bool(target_calendar_key and target_event_key) and (
            deleted_calendar_key == target_calendar_key
            and deleted_event_id == target_event_key
        )

        score = (
            0 if original_start_match else 1,
            0 if ical_match else 1,
            0 if event_match else 1,
            delta_minutes,
            row.created_at,
        )
        if best_score is not None and score >= best_score:
            continue

        deleted_created_at = _parse_audit_datetime(
            _audit_change_value(details, "created_at", "before")
        )
        best_score = score
        best_candidate = {
            "appointment_id": str(row.entity_id or "").strip(),
            "created_at": deleted_created_at,
            "calendar_id": deleted_calendar_key,
            "google_event_id": deleted_event_id,
        }

    return best_candidate


def _find_recent_cancelled_move_source_created_at(
    db: Session,
    *,
    patient_name: str,
    appointment_type: str,
    scheduled_anchor: datetime | None,
    lookback_days: int = 14,
) -> datetime | None:
    source = _find_recent_cancelled_move_source(
        db,
        patient_name=patient_name,
        appointment_type=appointment_type,
        scheduled_anchor=scheduled_anchor,
        include_non_cancelled=False,
        lookback_days=lookback_days,
    )
    if source is None:
        return None
    return source.created_at


def _find_recent_active_move_target_appointment(
    db: Session,
    *,
    source_item: Appointment,
    scheduled_anchor: datetime | None,
    lookback_days: int = 14,
) -> Appointment | None:
    if scheduled_anchor is None:
        return None
    if _google_patient_name_looks_invalid(source_item.patient_name):
        return None
    normalized_patient = _normalize_patient_name(source_item.patient_name)
    if not normalized_patient:
        return None

    source_uid = (source_item.google_ical_uid or "").strip().casefold()
    source_calendar_key = _expand_google_calendar_id(source_item.google_calendar_id or "")
    source_event_id = (source_item.google_event_id or "").strip()
    rows = (
        db.query(Appointment)
        .filter(
            Appointment.id != source_item.id,
            Appointment.google_sync_source == "google_import",
            Appointment.status != "cancelled",
            Appointment.appointment_type == source_item.appointment_type,
            Appointment.scheduled_at == scheduled_anchor,
        )
        .order_by(Appointment.created_at.desc())
        .limit(160)
        .all()
    )
    if source_uid:
        for candidate in rows:
            if (candidate.google_ical_uid or "").strip().casefold() != source_uid:
                continue
            if _normalize_patient_name(candidate.patient_name) == normalized_patient:
                return candidate
    for candidate in rows:
        if _normalize_patient_name(candidate.patient_name) != normalized_patient:
            continue
        candidate_calendar_key = _expand_google_calendar_id(candidate.google_calendar_id or "")
        candidate_event_id = (candidate.google_event_id or "").strip()
        if (
            candidate_calendar_key != source_calendar_key
            or candidate_event_id != source_event_id
        ):
            return candidate
    for candidate in rows:
        if _normalize_patient_name(candidate.patient_name) == normalized_patient:
            return candidate
    return None


def _google_event_created_at_naive_utc(event: dict[str, Any]) -> datetime | None:
    return _to_utc_naive(_parse_google_datetime(str(event.get("created") or "")))


def _parse_google_import_created_at(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None

    candidate = " ".join(raw.replace("T", " ").split())
    candidate = re.sub(
        r"^(\d{4}[./-]\d{2}[./-]\d{2})\s*:\s*(\d{1,2}:\d{2})(?::\d{2})?$",
        r"\1 \2",
        candidate,
    )
    candidate = re.sub(
        r"^(\d{2}[./-]\d{2}[./-]\d{4})\s*:\s*(\d{1,2}:\d{2})(?::\d{2})?$",
        r"\1 \2",
        candidate,
    )

    formats = [
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d-%m-%Y %H:%M",
        "%d-%m-%Y",
        "%Y.%m.%d %H:%M",
        "%Y.%m.%d",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ]
    for fmt in formats:
        try:
            parsed = datetime.strptime(candidate, fmt)
            if "%H:%M" not in fmt:
                parsed = parsed.replace(hour=0, minute=0, second=0, microsecond=0)
            return parsed
        except ValueError:
            continue

    date_match = re.search(
        r"(\d{2}[./-]\d{2}[./-]\d{4}|\d{4}[./-]\d{2}[./-]\d{2})(?:\s+(\d{1,2}:\d{2})(?::\d{2})?)?",
        candidate,
    )
    if not date_match:
        return None

    date_part = (date_match.group(1) or "").strip()
    time_part = (date_match.group(2) or "").strip()
    if not date_part:
        return None

    if re.match(r"^\d{4}[./-]\d{2}[./-]\d{2}$", date_part):
        date_formats = ["%Y.%m.%d", "%Y/%m/%d", "%Y-%m-%d"]
    else:
        date_formats = ["%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y"]

    date_value: datetime | None = None
    for fmt in date_formats:
        try:
            date_value = datetime.strptime(date_part, fmt)
            break
        except ValueError:
            continue
    if date_value is None:
        return None

    if time_part:
        try:
            parsed_time = datetime.strptime(time_part, "%H:%M")
            date_value = date_value.replace(
                hour=parsed_time.hour,
                minute=parsed_time.minute,
                second=0,
                microsecond=0,
            )
        except ValueError:
            date_value = date_value.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        date_value = date_value.replace(hour=0, minute=0, second=0, microsecond=0)

    return date_value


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
        token_pattern = r"m(?:[1-4])?"
    elif normalized_code == "u":
        token_pattern = r"u(?:[1-4])?"
    elif normalized_code == "k":
        token_pattern = r"k(?:[1-4])?"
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
        r"^(?:m(?:[1-4])?|u(?:[1-4])?|k(?:[1-4])?)(?:(?=[\s\-.:]|$))[\s\-.:]*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()


def _google_patient_name_looks_invalid(value: str | None) -> bool:
    raw = " ".join((value or "").split()).strip()
    if not raw:
        return True
    normalized = _normalize_google_summary_key(raw)
    if not normalized:
        return True
    if normalized in {
        "google takvim hastasi",
        "hasta",
        "name",
        "ne",
        "na",
        "n a",
        "yok",
        "belirtilmedi",
        "unknown",
    }:
        return True
    if ":" in raw and len(raw) <= 6:
        return True
    if raw.lower().startswith("ne:") or normalized.startswith("ne "):
        return True
    if len(normalized) <= 2:
        return True
    return False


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
        ("Karın", r"\bkarin\b|\bstomach\b|\babdomen\b|\btummy\b"),
        ("Bel", r"\bbel\b"),
        ("Sırt", r"\bsirt\b"),
        ("Kol", r"\bkol\b|\bkollar\b"),
        ("Basen", r"\bbasen\b"),
        ("Uyluk", r"\buyluk\b|\bthighs?\b"),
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


def _google_collect_j_plasma_regions(value: str | None) -> list[str]:
    raw = (value or "").strip()
    if not raw:
        return []

    j_plasma_chunks = [
        chunk
        for chunk in _split_procedure_items_top_level(raw)
        if any(
            token in _normalize_google_summary_key(chunk)
            for token in ("j plasma", "jplasma", "j plazma", "jplazma", "jpasma")
        )
    ]
    if not j_plasma_chunks:
        j_plasma_chunks = [raw]

    regions: list[str] = []
    seen: set[str] = set()
    for chunk in j_plasma_chunks:
        for region in _google_collect_liposuction_regions(chunk):
            key = _normalize_google_summary_key(region)
            if not key or key in seen:
                continue
            seen.add(key)
            regions.append(region)
    return regions


def _google_infer_j_plasma_label(value: str | None) -> str | None:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return None
    if not any(token in normalized for token in ("j plasma", "jplasma", "j plazma", "jplazma", "jpasma")):
        return None

    regions = _google_collect_j_plasma_regions(value)
    if regions:
        return f"J-Plasma ({', '.join(regions)})"
    return "J-Plasma"


def _google_is_lipo_style_text(value: str | None) -> bool:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return False
    return (
        "yag alinmasi" in normalized
        or "liposuction" in normalized
        or "vaser" in normalized
        or re.search(r"(^| )lipo( |$)", normalized) is not None
    )


def _google_liposuction_context_chunks(value: str | None) -> list[str]:
    raw = (value or "").strip()
    if not raw:
        return []

    chunks = [
        chunk
        for chunk in _split_procedure_items_top_level(raw)
        if _google_is_lipo_style_text(chunk)
    ]
    if chunks:
        return chunks
    if _google_is_lipo_style_text(raw):
        return [raw]
    return []


def _google_liposuction_area_label(value: str | None) -> str:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return ""

    token_match = re.search(
        r"(?:liposuction|lipo|yag\s*alinmasi)[^,;\n]{0,24}\b(\d+\+?|tek|bir|iki|uc|dort)\s*alan\b",
        normalized,
        flags=re.IGNORECASE,
    )
    if token_match is None:
        token_match = re.search(
            r"\b(\d+\+?|tek|bir|iki|uc|dort)\s*alan\b[^,;\n]{0,24}(?:liposuction|lipo|yag\s*alinmasi)",
            normalized,
            flags=re.IGNORECASE,
        )
    if token_match is None:
        token_match = re.search(
            r"\b(\d+\+?|tek|bir|iki|uc|dort)\s*alan\b",
            normalized,
            flags=re.IGNORECASE,
        )
    if token_match is None:
        token_match = re.search(
            r"(?:vaser|liposuction|lipo)[^,;\n]{0,24}\b(\d+\+?|one|two|three|four)\s*areas?\b",
            normalized,
            flags=re.IGNORECASE,
        )
    if token_match is None:
        token_match = re.search(
            r"\b(\d+\+?|one|two|three|four)\s*areas?\b[^,;\n]{0,24}(?:vaser|liposuction|lipo)",
            normalized,
            flags=re.IGNORECASE,
        )
    if token_match is None:
        token_match = re.search(
            r"\b(\d+\+?|one|two|three|four)\s*areas?\b",
            normalized,
            flags=re.IGNORECASE,
        )

    token = _normalize_google_summary_key(token_match.group(1) if token_match else "")
    if not token:
        return ""

    count_map = {
        "tek": 1,
        "bir": 1,
        "iki": 2,
        "uc": 3,
        "dort": 4,
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
    }

    count: int | None = None
    if token.isdigit():
        count = int(token)
    elif token.endswith("+") and token[:-1].isdigit():
        count = int(token[:-1])
    elif token in count_map:
        count = count_map[token]

    if count is None:
        return ""
    if count <= 1:
        return "Tek Alan"
    if count == 2:
        return "2 Alan"
    if count == 3:
        return "3 Alan"
    return "4+ Alan"


def _google_infer_liposuction_label(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw:
        return None

    normalized = _normalize_google_summary_key(raw)
    if not _google_is_lipo_style_text(raw):
        return None

    lipo_chunks = _google_liposuction_context_chunks(raw)
    if not lipo_chunks:
        lipo_chunks = [raw]

    regions: list[str] = []
    seen_regions: set[str] = set()
    for chunk in lipo_chunks:
        for group in re.findall(
            r"(?:liposuction|lipo|yag\s*alinmasi)\s*\(([^)]*)\)",
            chunk,
            flags=re.IGNORECASE,
        ):
            for region in _google_collect_liposuction_regions(group):
                key = _normalize_google_summary_key(region)
                if key in seen_regions:
                    continue
                seen_regions.add(key)
                regions.append(region)

    if not regions:
        for chunk in lipo_chunks:
            for match in re.finditer(
                r"[^,;\n+)]{0,32}(?:liposuction|lipo|yag\s*alinmasi)[^,;\n+)]{0,48}",
                chunk,
                flags=re.IGNORECASE,
            ):
                snippet = " ".join((match.group(0) or "").split())
                if not snippet:
                    continue
                for region in _google_collect_liposuction_regions(snippet):
                    key = _normalize_google_summary_key(region)
                    if key in seen_regions:
                        continue
                    seen_regions.add(key)
                    regions.append(region)

    if not regions:
        for chunk in lipo_chunks:
            for match in re.finditer(
                r"(?:liposuction|lipo|yag\s*alinmasi)(?:[^,;\n)]{0,96})",
                chunk,
                flags=re.IGNORECASE,
            ):
                snippet = (match.group(0) or "").strip()
                if not snippet:
                    continue
                for region in _google_collect_liposuction_regions(snippet):
                    key = _normalize_google_summary_key(region)
                    if key in seen_regions:
                        continue
                    seen_regions.add(key)
                    regions.append(region)

    area_label = ""
    for chunk in lipo_chunks:
        area_label = _google_liposuction_area_label(chunk)
        if area_label:
            break
    if not area_label:
        area_label = _google_liposuction_area_label(normalized)

    is_revision = (
        re.search(r"(^| )rev(izyon)?( |$)", normalized, flags=re.IGNORECASE) is not None
        or "revision" in normalized
    )

    if len(regions) == 1 and _normalize_google_summary_key(regions[0]) == "jinekomasti":
        return "Jinekomasti(Gynecomasty)"

    label = "Liposuction"
    # Region names have priority over generic area-count labels when both exist.
    if regions:
        label += f" ({', '.join(regions)})"
    elif area_label:
        label += f" ({area_label})"
    if is_revision:
        label += " (Revizyon)"
    return label


def _google_has_revision_signal(value: str | None) -> bool:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return False
    return (
        re.search(r"(^| )rev(izyon)?( |$)", normalized, flags=re.IGNORECASE) is not None
        or "revizyon" in normalized
        or "revision" in normalized
    )


def _google_apply_revision_suffix(label: str) -> str:
    normalized = _PROCEDURE_LABEL_NORMALIZATION.get(label, label).strip()
    if not normalized:
        return ""

    key = _normalize_procedure_key(normalized)
    if not key:
        return normalized

    if (
        "revizyon" in key
        or "revision" in key
        or "secondary rhinoplasty" in key
        or "sekonder rinoplasti" in key
        or "scar revision" in key
        or "skar revizyon" in key
    ):
        return normalized

    return f"{normalized} (Revizyon)"


def _strip_revision_suffix_from_key(value: str) -> str:
    return re.sub(r"\s+(revizyon|revision)$", "", value).strip()


def _procedure_base_key(label: str) -> str:
    normalized = _PROCEDURE_LABEL_NORMALIZATION.get(label, label).strip()
    key = _normalize_procedure_key(normalized)
    if not key:
        return ""
    return _strip_revision_suffix_from_key(key)


def _google_split_revision_snippets(value: str | None) -> list[str]:
    text = " ".join((value or "").split()).strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[,;+\n]+", text) if part.strip()]


def _google_collect_inferred_procedures_core(value: str | None) -> list[str]:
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
        inferred_area_label = _google_liposuction_area_label(value)
        if (
            inferred_area_label
            and inferred_area_label not in inferred_liposuction
            and "Tek Alan" not in inferred_liposuction
            and "2 Alan" not in inferred_liposuction
            and "3 Alan" not in inferred_liposuction
            and "4+ Alan" not in inferred_liposuction
        ):
            add_if(True, f"Liposuction ({inferred_area_label})")

    add_if(
        normalized in {"fue", "fue sac ekimi"} or normalized.startswith("fue sac"),
        "FUE saç ekimi",
    )
    add_if(
        normalized in {"dhi", "dhi sac ekimi"} or normalized.startswith("dhi sac"),
        "DHI saç ekimi",
    )
    add_if(
        normalized in {"sac ekimi", "sac ekim", "hair transplant"},
        "Saç Ekimi",
    )
    add_if(
        "tipplasty" in normalized
        or "tip plasty" in normalized
        or "tipplasti" in normalized
        or ("burun ucu" in normalized and ("estetik" in normalized or "estetigi" in normalized)),
        "Burun ucu estetiği (Tipplasti)",
    )
    has_rhinoplasty_token = (
        "rhinoplasty" in normalized
        or "rinoplasti" in normalized
        or "rhino" in normalized
        or "rino" in normalized
        or re.search(r"(^| )rhi( |$)", normalized) is not None
        or "burun kanat" in normalized
    )
    has_secondary_rhinoplasty = has_rhinoplasty_token and (
        "seconder" in normalized
        or "secondary" in normalized
        or "revision rhinoplasty" in normalized
    )
    has_ethnic_rhinoplasty = has_rhinoplasty_token and (
        "ethnic rhinoplasty" in normalized or "etnik rinoplasti" in normalized
    )
    has_rhinoplasty_revision = (
        has_rhinoplasty_token
        and not has_secondary_rhinoplasty
        and not has_ethnic_rhinoplasty
        and (
            " rev" in normalized
            or "revizyon" in normalized
            or "revision" in normalized
        )
    )
    add_if(has_secondary_rhinoplasty, "Secondary Rhinoplasty")
    add_if(has_ethnic_rhinoplasty, "Etnik rinoplasti")
    add_if(has_rhinoplasty_revision, "Rinoplasti(Burun Estetiği) (Revizyon)")
    add_if(
        has_rhinoplasty_token
        and not has_secondary_rhinoplasty
        and not has_ethnic_rhinoplasty
        and not has_rhinoplasty_revision,
        "Rinoplasti(Burun Estetiği)",
    )
    add_if(
        "alar base reduction" in normalized
        or "burun kanadi daraltma" in normalized,
        "Burun kanadı daraltma (Alar base reduction)",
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
        "lower body lift" in normalized
        or "alt vucut germe" in normalized
        or "belt lipectomy" in normalized
        or "body lift" in normalized,
        "Alt vücut germe (Lower body lift)",
    )
    add_if(
        "massive weight loss" in normalized
        or "post bariatric body contouring" in normalized
        or "postbariatric" in normalized,
        "Massive weight loss sonrası vücut şekillendirme",
    )
    has_face_and_neck_lift = (
        "face and neck lift" in normalized
        or "face neck lift" in normalized
        or "yuz boyun germe" in normalized
    )
    add_if(has_face_and_neck_lift, "Yüz/Boyun Germe")
    add_if(
        (
            "boyun germe" in normalized
            or "neck lift" in normalized
            or re.search(r"(^| )boyun g( |$)", normalized) is not None
        )
        and not has_face_and_neck_lift,
        "Boyun germe",
    )
    has_lower_face_lift = (
        "alt yuz germe" in normalized
        or "lower face lift" in normalized
        or "lower facelift" in normalized
    )
    add_if(has_lower_face_lift, "Alt yüz germe")
    add_if(
        (
            "yuz germe" in normalized
            or "facelift" in normalized
            or "face lift" in normalized
        )
        and not has_face_and_neck_lift
        and "orta yuz" not in normalized
        and "midface" not in normalized
        and not has_lower_face_lift,
        "Yüz Germe",
    )
    add_if(
        "kol germe" in normalized
        or "arm lift" in normalized
        or "brakioplasti" in normalized
        or "brachioplasty" in normalized,
        "Kol germe (Brachioplasty (Arm Lift Surgery))",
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
    add_if(
        "cheek lift" in normalized or "cheeklift" in normalized,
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
            or ("breast" in normalized and "uplift" in normalized)
            or ("diklestirme" in normalized and "meme" in normalized)
        )
        and "popo" not in normalized,
        "Meme Dikleştirme(Mastopexy)",
    )
    add_if(
        "meme kucultme" in normalized
        or "breast reduction" in normalized
        or ("reduction" in normalized and "breast" in normalized),
        "Meme Küçültme",
    )
    add_if(
        "meme protez" in normalized
        or re.search(r"(^| )meme prt( |$)", normalized) is not None
        or ("meme" in normalized and "implant" in normalized),
        "Meme Protez",
    )
    add_if(
        "breast implants" in normalized
        or ("breast" in normalized and "implant" in normalized),
        "Meme Protez",
    )
    add_if(
        ("masto" in normalized or "mastopeksi" in normalized or "mastopexy" in normalized)
        and ("protez" in normalized or "implant" in normalized),
        "Meme Protez",
    )
    add_if(
        "breast reconstruction" in normalized
        or "meme rekonstruksiyon" in normalized
        or "meme rekonstruksiyonu" in normalized
        or "diep" in normalized
        or "tram flap" in normalized
        or "latissimus dorsi flap" in normalized,
        "Meme rekonstrüksiyonu",
    )
    add_if(
        "capsulectomy" in normalized
        or "kapsulektomi" in normalized
        or "kapsulektom" in normalized,
        "Kapsülektomi",
    )
    add_if(
        "capsulotomy" in normalized
        or "kapsulotomi" in normalized
        or "kapsulotom" in normalized,
        "Kapsülotomi",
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
    inferred_j_plasma = _google_infer_j_plasma_label(value)
    if inferred_j_plasma:
        add_if(True, inferred_j_plasma)
    add_if("seroma" in normalized and "bosalt" in normalized, "Seroma Boşaltılması")
    add_if("hematom" in normalized and "bosalt" in normalized, "Hematom Boşaltılması")
    add_if("radyofrekans" in normalized, "Radyofrekans (Radiofrequency)")
    add_if("konka" in normalized and "koter" in normalized, "Konka Koterizasyon")
    add_if("buruna dikis" in normalized, "Buruna Dikiş Atılması")
    add_if("boyuna dikis" in normalized, "Boyuna Dikiş Atılması")
    add_if("memeye dikis" in normalized, "Memeye Dikiş Atılması")
    add_if(
        ("aqua peeling" in normalized or "aquafilling" in normalized)
        and "bosalt" in normalized,
        "Aquafilling Boşaltılması (Aquafilling Removal)",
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
    add_if(
        "dimpleplasty" in normalized
        or "gamze estetigi" in normalized
        or "gamze estetik" in normalized,
        "Gamze estetiği (Dimpleplasti)",
    )
    add_if(
        "fox eyes" in normalized or "fox eye" in normalized,
        "Badem göz estetiği",
    )
    add_if(
        "fat to face" in normalized,
        "Yağ Enjeksiyonu (Yüz) (Fat Injection(Facial))",
    )
    add_if(
        "eyelids removal" in normalized,
        "Alt ve Üst Göz Kapağı Estetiği (Upper and Lower Blepharoplasty)",
    )
    add_if(
        "eyelid removal" in normalized
        or "eye lid removal" in normalized,
        "Üst Göz Kapağı Estetiği (Upper Blepharoplasty)",
    )
    add_if(
        "eyebrow lift" in normalized or "eye brow lift" in normalized,
        "Kaş kaldırma",
    )
    add_if(re.search(r"(^| )prp( |$)", normalized) is not None, "PRP")
    add_if(
        "jawline" in normalized,
        "Çene Hattı Belirginleştirme(Jawline)",
    )
    add_if(
        "liquid facelift" in normalized
        or ("kombine dolgu" in normalized and "facelift" in normalized),
        "Liquid facelift (kombine dolgu)",
    )
    add_if(
        "microbotox" in normalized
        or "mikrobotoks" in normalized,
        "Mikrobotoks (Microbotox)",
    )
    add_if(
        "ele yag enj" in normalized
        or "el yag enj" in normalized
        or "ellere yag enj" in normalized
        or "eller yag enj" in normalized
        or "hand fat injection" in normalized,
        "Yağ Enjeksiyonu (El)",
    )
    add_if(
        "memeye yag enj" in normalized
        or "meme yag enj" in normalized
        or "breast fat injection" in normalized,
        "Yağ Enjeksiyonu (Meme) (Fat Injection(Breast))",
    )
    add_if(
        "bacaga yag enj" in normalized
        or "bacak yag enj" in normalized
        or "leg fat injection" in normalized,
        "Yağ Enjeksiyonu (Bacak) (Fat Injection(Leg))",
    )
    add_if(
        (
            "popoya yag enj" in normalized
            or ("popo" in normalized and "yag enj" in normalized)
            or "buttock fat injection" in normalized
        )
        and "revizyon" not in normalized
        and "revision" not in normalized
        and "seconder" not in normalized
        and "secondary" not in normalized,
        "Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock))",
    )
    add_if(
        (
            "popoya yag enj" in normalized
            or ("popo" in normalized and "yag enj" in normalized)
            or "buttock fat injection" in normalized
        )
        and (
            "revizyon" in normalized
            or "revision" in normalized
            or re.search(r"(^| )rev( |$)", normalized) is not None
        )
        and "seconder" not in normalized
        and "secondary" not in normalized
        and "bbl" not in normalized,
        "Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock)) (Revizyon)",
    )
    add_if(
        "seconder popoya yag enj" in normalized
        or "secondary popoya yag enj" in normalized,
        "Brezilya Popo Estetiği (BBL) (Revizyon)",
    )
    add_if(
        "yuze yag enj" in normalized
        or "yuz yag enj" in normalized
        or "yuz yag enjeksiyonu" in normalized
        or "yuze yag enjeksiyonu" in normalized
        or "facial fat injection" in normalized,
        "Yağ Enjeksiyonu (Yüz) (Fat Injection(Facial))",
    )
    add_if(
        ("yag enjeksiyon" in normalized or "yag enj" in normalized)
        and "popo" not in normalized
        and "yuz" not in normalized
        and "yuze" not in normalized
        and "bacak" not in normalized
        and "bacaga" not in normalized
        and "el" not in normalized
        and "ele" not in normalized
        and "eller" not in normalized
        and "ellere" not in normalized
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
        re.search(r"(^| )u\s*g\s*k( |$)", normalized) is not None
        or re.search(r"(^| )ugk( |$)", normalized) is not None
        or (
            "ust" in normalized
            and ("goz kapagi" in normalized or "goz kapag" in normalized)
        )
        or "upper bleph" in normalized
        or "upper blepharoplasty" in normalized,
        "Üst göz kapağı estetiği",
    )
    add_if(
        (
            "alt" in normalized
            and "ust" not in normalized
            and ("goz kapagi" in normalized or "goz kapag" in normalized)
        )
        or "lower bleph" in normalized
        or "lower blepharoplasty" in normalized,
        "Alt göz kapağı estetiği",
    )
    add_if(
        re.search(r"(^| )a\s*u\s*g\s*k( |$)", normalized) is not None
        or re.search(r"(^| )augk( |$)", normalized) is not None
        or (
            ("alt" in normalized and "ust" in normalized)
            and ("goz kapagi" in normalized or "goz kapag" in normalized)
        ),
        "Blefaroplasti (Alt / Üst göz kapağı estetiği)",
    )
    has_bbl_token = "bbl" in normalized
    has_bbl_revision = has_bbl_token and (
        "revizyon" in normalized
        or "revision" in normalized
        or re.search(r"(^| )rev( |$)", normalized) is not None
        or "seconder" in normalized
        or "secondary" in normalized
    )
    add_if(
        has_bbl_revision,
        "Brezilya Popo Estetiği (BBL) (Revizyon)",
    )
    add_if(
        has_bbl_token and not has_bbl_revision,
        "Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock))",
    )
    add_if(
        "popo diklestirme" in normalized
        or "popo germe" in normalized
        or "butt lift" in normalized,
        "Popo Germe",
    )
    add_if(
        "buttock lift" in normalized
        or "kalca kaldirma" in normalized,
        "Kalça kaldırma (Buttock lift)",
    )
    add_if(
        "uyluk germe" in normalized
        or re.search(r"(^| )uyluk g( |$)", normalized) is not None
        or "thigh lift" in normalized
        or "inner thigh lift" in normalized
        or "medial thigh lift" in normalized
        or "thighplasty" in normalized
        or "thigh plasty" in normalized,
        "Uyluk germe",
    )
    add_if(
        "cene protez" in normalized
        or "cene ucu protez" in normalized
        or "chin implant" in normalized
        or ("chin augmentation" in normalized and "implant" in normalized)
        or (
            ("genioplasty" in normalized or "genioplasti" in normalized)
            and "implant" in normalized
        )
        or (
            ("mentoplasty" in normalized or "mentoplasti" in normalized)
            and "implant" in normalized
        ),
        "Çene protezi",
    )
    has_submental_lipo = (
        ("gidi" in normalized and ("lipo" in normalized or "liposuction" in normalized))
        or ("submental" in normalized and "lipo" in normalized)
        or "double chin" in normalized
    )
    add_if(has_submental_lipo and not has_explicit_liposuction, "Liposuction (Gıdı)")
    add_if(
        ("lipo" in normalized or "liposuction" in normalized)
        and not has_submental_lipo
        and not has_explicit_liposuction,
        "Liposuction",
    )

    return _normalize_procedure_labels(results)


def _google_collect_inferred_procedures(value: str | None) -> list[str]:
    base_results = _google_collect_inferred_procedures_core(value)
    if not _google_has_revision_signal(value):
        return base_results

    merged = list(base_results)
    for snippet in _google_split_revision_snippets(value):
        if not _google_has_revision_signal(snippet):
            continue
        for label in _google_collect_inferred_procedures_core(snippet):
            revised_label = _google_apply_revision_suffix(label)
            if not revised_label:
                continue
            base_key = _procedure_base_key(revised_label)
            if not base_key:
                continue
            merged = [
                item
                for item in merged
                if _procedure_base_key(item) != base_key
            ]
            merged.append(revised_label)
    return _normalize_procedure_labels(merged)


def _split_google_procedure_items(value: str | None) -> list[str]:
    return [
        part.strip()
        for part in re.split(r"[,;/\n]+", (value or "").strip())
        if part.strip()
    ]


def _split_procedure_items_top_level(value: str | None) -> list[str]:
    text = (value or "").strip()
    if not text:
        return []
    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            buffer.append(ch)
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buffer.append(ch)
            continue
        if ch == "," and depth == 0:
            token = "".join(buffer).strip()
            if token:
                parts.append(token)
            buffer = []
            continue
        buffer.append(ch)
    tail = "".join(buffer).strip()
    if tail:
        parts.append(tail)
    deduped: list[str] = []
    seen: set[str] = set()
    for part in parts:
        key = _normalize_procedure_key(part)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(part)
    return deduped


def _is_generic_liposuction_procedure_item(value: str | None) -> bool:
    key = _normalize_google_summary_key(value)
    return bool(key) and (key == "liposuction" or key.startswith("liposuction "))


def _generic_liposuction_rank(value: str | None) -> int:
    key = _normalize_google_summary_key(value)
    if not key:
        return 0

    base = 100
    if "4 alan" in key:
        base = 450
    elif "3 alan" in key:
        base = 430
    elif "2 alan" in key:
        base = 420
    elif "tek alan" in key or "1 alan" in key:
        base = 410
    elif key.startswith("liposuction "):
        # Region-specific labels are still preferred over plain Liposuction.
        base = 300

    if "revizyon" in key:
        base += 5
    return base


def _collapse_generic_liposuction_items(items: list[str]) -> list[str]:
    generic_items = [item for item in items if _is_generic_liposuction_procedure_item(item)]
    if len(generic_items) <= 1:
        return items

    def is_area_count_item(item: str) -> bool:
        key = _normalize_google_summary_key(item)
        return any(
            token in key for token in ("tek alan", "1 alan", "2 alan", "3 alan", "4 alan", "4+ alan")
        )

    def is_region_item(item: str) -> bool:
        key = _normalize_google_summary_key(item)
        return key.startswith("liposuction ") and not is_area_count_item(item)

    area_items = [item for item in generic_items if is_area_count_item(item)]
    region_items = [item for item in generic_items if is_region_item(item)]
    keep_keys: set[str] = set()
    if area_items:
        keep_keys.add(_normalize_procedure_key(max(area_items, key=_generic_liposuction_rank)))
    if region_items:
        keep_keys.add(_normalize_procedure_key(max(region_items, key=_generic_liposuction_rank)))
    if not keep_keys:
        keep_keys.add(_normalize_procedure_key(max(generic_items, key=_generic_liposuction_rank)))

    collapsed: list[str] = []
    added_keys: set[str] = set()
    for item in items:
        if _is_generic_liposuction_procedure_item(item):
            item_key = _normalize_procedure_key(item)
            if item_key in keep_keys and item_key not in added_keys:
                collapsed.append(item)
                added_keys.add(item_key)
            continue
        collapsed.append(item)

    for item in generic_items:
        item_key = _normalize_procedure_key(item)
        if item_key in keep_keys and item_key not in added_keys:
            collapsed.append(item)
            added_keys.add(item_key)
    return collapsed


def _merge_google_operation_procedure(
    existing_value: str | None,
    parsed_value: str | None,
) -> str:
    parsed_items = _split_procedure_items_top_level(parsed_value)
    if not parsed_items:
        return " ".join((existing_value or "").split()).strip()
    # Google tarafında operasyon içeriği değiştiğinde eski ameliyat adlarını
    # biriktirmemek için, parse edilen güncel listeyi esas al.
    collapsed = _collapse_generic_liposuction_items(parsed_items)
    return ", ".join(collapsed).strip()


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


def _build_google_procedure_raw(
    *,
    appointment_type: str | None,
    summary_appointment_type: str | None,
    summary_procedure: str | None,
    description_procedure: str | None,
    location_procedure: str | None,
) -> str:
    normalized_appointment_type = _normalize_google_appointment_type(
        appointment_type,
        fallback="",
    )
    normalized_summary_type = _normalize_google_appointment_type(
        summary_appointment_type,
        fallback="",
    )
    if (
        normalized_appointment_type == "operation"
        or normalized_summary_type == "operation"
    ):
        # Operasyonlarda işlem bilgisini sadece başlıktan al.
        return _strip_google_cancelled_prefix(summary_procedure or "")

    merged = _merge_google_procedure_values(
        _strip_google_cancelled_prefix(summary_procedure or ""),
        _strip_google_cancelled_prefix(description_procedure or ""),
    )
    return _merge_google_procedure_values(
        merged,
        _strip_google_cancelled_prefix(location_procedure or ""),
    )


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
        "botoks",
        "dolgu botox",
        "dolgu botoks",
        "video call",
        "videocall",
        "ameliyat oncesi muayene",
        "ameliyat sonrasi muayene",
        "transfer",
        "m",
        "u",
        "k",
    }
    if normalized in exact_labels:
        return True
    if re.match(r"^(?:m(?:[1-4])?|u(?:[1-4])?|k(?:[1-4])?)(?: |$)", normalized, flags=re.IGNORECASE):
        return True
    for label in (
        "op",
        "kontrol",
        "muayene",
        "pansuman",
        "lokal",
        "dolgu",
        "botox",
        "botoks",
        "video call",
        "videocall",
        "ameliyat oncesi muayene",
        "ameliyat sonrasi muayene",
        "transfer",
    ):
        if normalized.startswith(f"{label} "):
            return True
    return False


def _google_summary_prefix_looks_like_hair_transplant_label(prefix: str) -> bool:
    normalized = _normalize_google_summary_key(prefix)
    if not normalized:
        return False
    return normalized in {
        "sac ekimi",
        "sac ekim",
        "hair transplant",
        "dhi sac ekimi",
        "fue sac ekimi",
    }


def _google_hair_transplant_method_label(value: str | None) -> str:
    normalized = _normalize_google_summary_key(value)
    if not normalized:
        return ""
    if "dhi" in normalized:
        return "DHI saç ekimi"
    if "fue" in normalized:
        return "FUE saç ekimi"
    if normalized in {"sac ekimi", "sac ekim", "hair transplant"}:
        return "Saç Ekimi"
    return ""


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
        # Prevent partial label matches such as "hasta" matching "hastane".
        # Require an explicit delimiter (":", ".", "-") or at least one whitespace
        # before the value, so lines like "Hastane:" (no value) do not parse as ":".
        rf"^\s*(?:{escaped_labels})(?![A-Za-z0-9_çğıöşüÇĞİÖŞÜ])(?:\s*[\.\:\-]\s*|\s+)(.+?)\s*$",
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


def _upsert_google_labeled_value(
    description: str | None,
    *,
    labels: tuple[str, ...],
    canonical_label: str,
    value: str | None,
) -> tuple[str, bool]:
    text = (description or "").strip()
    next_value = (value or "").strip()
    lines = text.splitlines() if text else []
    hospital_label = "hastane" in {_normalize_export_key(label) for label in labels}

    for idx, raw_line in enumerate(lines):
        current_value = _extract_google_labeled_value(raw_line, labels=labels)
        if current_value is None:
            continue
        if not next_value:
            next_lines = [line for line in lines[:idx] + lines[idx + 1 :] if line.strip()]
            next_text = "\n".join(next_lines).strip()
            return next_text, next_text != text
        if hospital_label:
            current_key = _normalize_google_hospital_compare_key(current_value)
            next_key = _normalize_google_hospital_compare_key(next_value)
        else:
            current_key = _normalize_export_key(current_value)
            next_key = _normalize_export_key(next_value)
        replacement = f"{canonical_label}: {next_value}"
        if current_key == next_key and raw_line.strip() == replacement:
            return text, False
        lines[idx] = replacement
        next_text = "\n".join(lines).strip()
        return next_text, next_text != text

    if not next_value:
        return text, False
    lines.append(f"{canonical_label}: {next_value}")
    next_text = "\n".join(lines).strip()
    return next_text, True


def _upsert_google_note_block(
    description: str | None,
    *,
    note_value: str | None,
) -> tuple[str, bool]:
    text = (description or "").strip()
    next_note = (note_value or "").strip()
    lines = text.splitlines() if text else []
    note_index: int | None = None
    current_note = ""

    for idx, raw_line in enumerate(lines):
        first_line = _extract_google_labeled_value(raw_line, labels=("not",))
        if first_line is None:
            continue
        note_index = idx
        trailing = lines[idx + 1 :]
        current_note = "\n".join([first_line, *trailing]).strip()
        break

    if note_index is None:
        if not next_note:
            return text, False
        note_lines = next_note.splitlines()
        insertion = [f"Not: {note_lines[0]}", *note_lines[1:]]
        next_text = "\n".join([*lines, *insertion]).strip()
        return next_text, True

    if _normalize_export_key(current_note) == _normalize_export_key(next_note):
        return text, False

    prefix_lines = lines[:note_index]
    if not next_note:
        next_text = "\n".join(prefix_lines).strip()
        return next_text, next_text != text

    note_lines = next_note.splitlines()
    replacement = [f"Not: {note_lines[0]}", *note_lines[1:]]
    next_text = "\n".join([*prefix_lines, *replacement]).strip()
    return next_text, next_text != text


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
            value = _extract_google_labeled_value(
                line,
                labels=("hasta adı", "hasta adi", "hasta"),
            )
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
        if "import_created_at" not in parsed:
            value = _extract_google_labeled_value(
                line,
                labels=(
                    "google eklenme tarihi",
                    "google ekleme tarihi",
                    "eklenme tarihi",
                    "ekleme tarihi",
                    "kayıt tarihi",
                    "kayit tarihi",
                ),
            )
            if value:
                parsed["import_created_at"] = value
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
                parsed["patient_advisor"] = _normalize_google_import_advisor(value)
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
        "he clinic",
        "he clinik",
        "hasan erdem",
        "hasan erdem clinic",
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

    chunks = [_compact_text(part) for part in re.split(r"[,;/\n]+", raw) if _compact_text(part)]
    if not chunks:
        return {}

    normalized = _normalize_google_summary_key(raw)
    if not normalized:
        return {}

    parsed: dict[str, str] = {}

    # Agency precedence rule:
    # If location contains any Experts alias, force agency to Experts Medical
    # even when other tokens (e.g. "ilker manavbaşı") are present.
    if "mediderman" in normalized or "medi derman" in normalized:
        parsed["agency"] = "Mediderman"
    elif (
        "dr expert" in normalized
        or "drexpert" in normalized
        or "expert medical" in normalized
        or "experts medical" in normalized
    ):
        parsed["agency"] = "Experts Medical"
    elif (
        "he clinic" in normalized
        or "he clinik" in normalized
        or "hasan erdem" in normalized
    ):
        parsed["agency"] = "Hasan Erdem"

    chunk_key_counts: dict[str, int] = {}
    for chunk in chunks:
        key = _normalize_google_summary_key(chunk)
        if not key:
            continue
        chunk_key_counts[key] = chunk_key_counts.get(key, 0) + 1

    def _agency_from_chunk(chunk: str) -> str:
        key = _normalize_google_summary_key(chunk)
        if not key:
            return ""
        if "mediderman" in key or "medi derman" in key:
            return "Mediderman"
        if (
            "dr expert" in key
            or "drexpert" in key
            or "expert medical" in key
            or "experts medical" in key
        ):
            return "Experts Medical"
        if "he clinic" in key or "he clinik" in key or "hasan erdem" in key:
            return "Hasan Erdem"
        if "reem masri" in key or re.search(r"(^| )reem( |$)", key):
            return "Reem Masri"
        if (
            re.search(r"(^| )engin( |$)", key)
            or "comfortzone" in key
            or "comfort zone" in key
        ):
            return "Comfort Zone Surgery İstanbul"
        if (
            "im klinik" in key
            or key == "klinik"
            or key == "im"
            or "ilker manavbasi" in key
            or "recep cangir" in key
        ):
            return "IM Klinik"
        if "esra gulhan" in key:
            return "Esra Gülhan"
        if "melike ocal" in key or re.search(r"(^| )melike( |$)", key):
            return "Melike Öcal"
        if (
            "yuksel bukusoglu" in key
            or "yuksel by" in key
            or re.search(r"(^| )yuksel( |$)", key)
        ):
            return "Yüksel Büküşoğlu"
        if "gokhan bircan" in key:
            return "Gökhan Bircan"
        if "spectra" in key:
            return "Spectra"
        return ""

    def _hospital_from_chunk(chunk: str) -> str:
        key = _normalize_google_summary_key(chunk)
        if not key:
            return ""
        if "orion" in key:
            return "Özel Orion Cerrahi Tıp merkezi"
        if "avrasya" in key:
            return "Avrasya Hastanesi Gaziosmanpaşa"
        if "balat h" in key or "balat hastanesi" in key:
            return "Balat Hastanesi"
        if "istanbul estetik merkezi" in key or "istanbul aesthetic center" in key:
            return "Istanbul Aesthetic Center"
        if re.search(r"(^| )iac( |$)", key):
            return "Istanbul Aesthetic Center"
        if "liv hospital" in key:
            return "Liv Hospital"
        return ""

    def _known_advisor_from_chunk(chunk: str) -> str:
        key = _normalize_google_summary_key(chunk)
        if not key:
            return ""
        if re.search(r"(^| )engin( |$)", key):
            return "Engin Yeşilırmak"
        if "iac yasin" in key:
            return "IAC-Yasin"
        if "iac ege" in key:
            return "IAC-Ege"
        if "iac abdul" in key:
            return "IAC-Abdul"
        if "iac halil" in key:
            return "IAC-Halil"
        if "iac hulya" in key:
            return "IAC-Hulya"
        if re.search(r"(^| )recep( |$)", key):
            return "Recep Cangır"
        if re.search(r"(^| )havva( |$)", key):
            return "Havva Arslan"
        if re.search(r"(^| )yasin( |$)", key):
            return "Yasin Şakrak"
        if re.search(r"(^| )ege( |$)", key):
            return "Ege Çınar"
        if re.search(r"(^| )yuksel( |$)", key) or "yuksel by" in key:
            return "Yüksel"
        if re.search(r"(^| )riccardo( |$)", key):
            return "Riccardo"
        if re.search(r"(^| )eylem( |$)", key):
            return "Eylem"
        if "ismail abi" in key:
            return "İsmail Abi"
        if re.search(r"(^| )yasemin( |$)", key) or re.search(r"(^| )ym( |$)", key):
            return "Yasemin"
        if "leyla akdemir" in key:
            return "Leyla Akdemir"
        if re.search(r"(^| )(jasmin|jasmine|yasmin)( |$)", key):
            return "Jasmin"
        if "suat yildiz" in key:
            return "Suat Yıldız"
        if re.search(r"(^| )yesim( |$)", key):
            return "Yeşim"
        return ""

    # If the same institution token appears at least twice in location
    # (e.g. "IAC, IAC, Ege"), treat it as both hospital and agency,
    # independent from token order.
    duplicate_shared_hospital = ""
    duplicate_shared_agency = ""
    for chunk in chunks:
        key = _normalize_google_summary_key(chunk)
        if not key or chunk_key_counts.get(key, 0) < 2:
            continue
        hospital_value = _hospital_from_chunk(chunk)
        agency_value = _agency_from_chunk(chunk)
        if re.search(r"(^| )iac( |$)", key):
            agency_value = "Istanbul Aesthetic Center"
        if not hospital_value and agency_value:
            hospital_value = agency_value
        if not agency_value and hospital_value:
            agency_value = hospital_value
        if hospital_value or agency_value:
            duplicate_shared_hospital = hospital_value
            duplicate_shared_agency = agency_value
            break

    if duplicate_shared_hospital and "hospital" not in parsed:
        parsed["hospital"] = duplicate_shared_hospital
    if duplicate_shared_agency and "agency" not in parsed:
        parsed["agency"] = duplicate_shared_agency

    for chunk in chunks:
        if "agency" not in parsed:
            agency_value = _agency_from_chunk(chunk)
            if agency_value:
                parsed["agency"] = agency_value
        if "hospital" not in parsed:
            hospital_value = _hospital_from_chunk(chunk)
            if hospital_value:
                parsed["hospital"] = hospital_value
        if "patient_advisor" not in parsed:
            advisor_value = _known_advisor_from_chunk(chunk)
            if advisor_value:
                parsed["patient_advisor"] = advisor_value

    if "patient_advisor" not in parsed:
        inferred = _google_infer_advisor_from_location(raw)
        if inferred:
            parsed["patient_advisor"] = inferred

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


def _google_infer_advisor_from_location(location: str | None) -> str:
    raw = (location or "").strip()
    if not raw:
        return ""

    chunks = [_compact_text(part) for part in re.split(r"[,;/\n]+", raw) if _compact_text(part)]
    if not chunks:
        return ""

    for chunk in chunks:
        labeled = _extract_google_labeled_value(
            chunk,
            labels=("hasta danışmanı", "hasta danismani", "danışman", "danisman"),
        )
        if labeled:
            return _normalize_google_import_advisor(labeled)

    for chunk in chunks:
        normalized = _normalize_google_summary_key(chunk)
        if not normalized:
            continue
        if normalized in {"yok", "belirtilmedi", "none", "n a"}:
            continue
        if _looks_like_google_phone(chunk) or _google_has_flight_code(chunk):
            continue
        if normalized in {"transfer", "gelis", "gidis"}:
            continue
        if _google_collect_inferred_procedures(chunk):
            continue
        if (
            "comfortzone" in normalized
            or "comfort zone" in normalized
            or "mediderman" in normalized
            or "medi derman" in normalized
            # "Levent" is a district/clinic location, not an advisor.
            or "levent" in normalized
            or "reem" in normalized
            or "im klinik" in normalized
            or "ilker manavbasi" in normalized
            or "expert medical" in normalized
            or "experts medical" in normalized
            or "he clinic" in normalized
            or "he clinik" in normalized
            or "hasan erdem" in normalized
            or "esra gulhan" in normalized
            or "gokhan bircan" in normalized
            or "melike ocal" in normalized
            or "yuksel bukusoglu" in normalized
            or "spectra" in normalized
            or "orion" in normalized
            or "avrasya" in normalized
            or "balat" in normalized
            or "liv hospital" in normalized
            or "iac" in normalized
            or "istanbul aesthetic center" in normalized
            or "istanbul estetik merkezi" in normalized
        ):
            continue
        return _normalize_google_import_advisor(chunk)

    return ""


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


def _strip_google_html_tags(
    value: str | None,
    *,
    keep_line_breaks: bool = False,
) -> str:
    text = str(value or "")
    if not text:
        return ""
    if keep_line_breaks:
        text = _GOOGLE_HTML_BR_RE.sub("\n", text)
    text = _GOOGLE_HTML_TAG_RE.sub("", text)
    text = unescape(text).replace("\u00a0", " ")
    text = re.sub(r"\r\n?", "\n", text)
    if keep_line_breaks:
        text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def _google_sanitize_event_text_fields(
    event: dict[str, Any],
) -> tuple[str, str, str]:
    summary = _strip_google_html_tags(event.get("summary"), keep_line_breaks=False)
    description = _strip_google_html_tags(
        event.get("description"),
        keep_line_breaks=True,
    )
    location = _strip_google_html_tags(event.get("location"), keep_line_breaks=False)
    return summary, description, location


def _google_import_note_from_event(
    event: dict[str, Any],
    *,
    extra_lines: list[str] | None = None,
) -> str:
    lines: list[str] = ["Google Calendar import"]
    _, description, location = _google_sanitize_event_text_fields(event)
    if location:
        lines.append(f"Konum: {location}")
    html_link = str(event.get("htmlLink") or "").strip()
    if html_link:
        lines.append(f"Kaynak: {html_link}")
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
    if normalized in {
        "operation",
        "consultation",
        "control",
        "local",
        "transfer",
        "note",
        "task",
    }:
        return normalized
    if normalized in {"video call", "videocall"}:
        return "video_call"
    if normalized in {"preop consultation", "ameliyat oncesi muayene"}:
        return "preop_consultation"
    if normalized in {"filler botox", "filler botoks", "filler_botox"}:
        return "filler_botox"
    if _google_has_flight_code(value):
        return "transfer"
    if _google_starts_with_short_type_code(value, "m"):
        return "consultation"
    if _google_starts_with_short_type_code(value, "u"):
        return "filler_botox"
    if _google_starts_with_short_type_code(value, "k"):
        return "control"
    no_time = re.sub(r"^\d{1,2}\s+\d{2}(?:\s+|$)", "", normalized).strip()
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
        or no_time == "botoks"
        or no_time.startswith("botoks ")
        or no_time == "dolgu botox"
        or no_time.startswith("dolgu botox ")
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
    if no_time.startswith("video call") or no_time.startswith("videocall"):
        return "video_call"
    if no_time.startswith("ameliyat oncesi muayene"):
        return "preop_consultation"
    if no_time.startswith("ameliyat sonrasi muayene"):
        return "consultation"
    if no_time.startswith("muayene"):
        return "consultation"
    if no_time.startswith("transfer"):
        return "transfer"
    if no_time.startswith("lokal"):
        return "local"
    if no_time.startswith("dolgu") or no_time.startswith("botox") or no_time.startswith("botoks"):
        return "filler_botox"
    if fallback in {
        "operation",
        "consultation",
        "preop_consultation",
        "video_call",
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


def _parse_google_time_prefix_token(
    value: str | None,
) -> tuple[int, int, str] | None:
    text = str(value or "")
    match = re.match(r"^(\d{1,2})(?:([:.]?)(\d{2}))(.*)$", text)
    if match is None:
        return None
    hour = int(match.group(1))
    minute = int(match.group(3))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    rest = str(match.group(4) or "")
    return hour, minute, rest


def _extract_google_summary_time_prefix(value: str | None) -> tuple[int | None, int | None, str]:
    raw = str(value or "").strip()
    parsed = _parse_google_time_prefix_token(raw)
    if parsed is None:
        return None, None, raw

    hour, minute, rest = parsed
    remainder = rest.lstrip()

    # Accept hour-range variants like "13:30-1400Muayene..." or "13:30-14:00 Op..."
    if remainder.startswith(("-", "–", "—")):
        range_candidate = remainder[1:].lstrip()
        range_parsed = _parse_google_time_prefix_token(range_candidate)
        if range_parsed is not None:
            _, _, remainder = range_parsed
            remainder = remainder.lstrip()
        else:
            remainder = range_candidate

    # Normalize separator noise between time and title payload.
    remainder = re.sub(r"^[\s\.\-:]+", "", remainder).strip()
    return hour, minute, remainder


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

    summary_hour, summary_minute, raw = _extract_google_summary_time_prefix(raw)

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
    if appointment_type in {"video_call", "preop_consultation"}:
        if (
            len(parts) >= 3
            and _google_summary_prefix_looks_like_appointment_label(parts[0])
        ):
            patient_name = parts[1].strip()
            procedure = ". ".join(parts[2:]).strip()
        else:
            stripped = raw
            if appointment_type == "video_call":
                stripped = re.sub(
                    r"^(?:video\s*call|videocall)(?:[\s\.\-_:]+)?",
                    "",
                    stripped,
                    flags=re.IGNORECASE,
                ).strip()
            elif appointment_type == "preop_consultation":
                stripped = re.sub(
                    r"^(?:ameliyat\s+oncesi\s+muayene|preop(?:\s+consultation)?)(?:[\s\.\-_:]+)?",
                    "",
                    stripped,
                    flags=re.IGNORECASE,
                ).strip()
            stripped_parts = [
                _strip_google_cancelled_prefix(part.strip())
                for part in stripped.split(".")
                if _strip_google_cancelled_prefix(part.strip())
            ]
            if len(stripped_parts) >= 2:
                patient_name = stripped_parts[0].strip()
                procedure = ". ".join(stripped_parts[1:]).strip()
            else:
                inferred = _google_collect_inferred_procedures(stripped)
                if inferred:
                    procedure = ", ".join(inferred).strip()
                    patient_candidate = stripped
                    for inferred_item in inferred:
                        patient_candidate = re.sub(
                            re.escape(inferred_item),
                            " ",
                            patient_candidate,
                            flags=re.IGNORECASE,
                        )
                    patient_candidate = re.sub(
                        r"[\(\)\[\],;/+]+",
                        " ",
                        patient_candidate,
                    )
                    patient_candidate = " ".join(patient_candidate.split()).strip(" .:-")
                    patient_name = patient_candidate
                else:
                    patient_name = stripped
    elif (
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
    elif (
        appointment_type == "operation"
        and len(parts) >= 2
        and _google_summary_prefix_looks_like_hair_transplant_label(parts[0])
    ):
        patient_name = parts[1].strip()
        method_label = ""
        for method_part in parts[2:]:
            method_label = _google_hair_transplant_method_label(method_part)
            if method_label:
                break
        procedure = method_label or _google_hair_transplant_method_label(parts[0]) or "Saç Ekimi"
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
            # "<Tip>. <Hasta>." formatında (2 parça) prosedür boş kalmalı.
            procedure = ". ".join(parts[2:]).strip() if len(parts) >= 3 else ""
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


_PROCEDURE_LABEL_NORMALIZATION: dict[str, str] = {
    "Yüz/Boyun Germe": "Yüz/Boyun Germe",
    "Yüz germe (Facelift)": "Yüz Germe (Facelift)",
    "SMAS facelift": "SMAS Yüz Germe (SMAS Facelift)",
    "Deep plane facelift": "Derin Plan Yüz Germe (Deep Plane Facelift)",
    "Mini facelift": "Mini Facelift",
    "Endoskopik yüz germe": "Endoskopik Yüz Germe (Endoscopic Facelift)",
    "Alt yüz germe": "Alt Yüz Germe (Lower Facelift)",
    "Orta yüz germe": "Orta Yüz Germe (Midface/Cheek Lift)",
    "Boyun germe": "Boyun Germe (Neck Lift)",
    "Alın germe (Forehead lift)": "Alın Germe (Forehead Lift)",
    "Kaş kaldırma": "Kaş Kaldırma (Brow Lift)",
    "Şakak germe": "Şakak Germe (Temporal Lift)",
    "Tek taraflı şakak germe": "Tek Taraflı Şakak Germe (Unilateral Temporal Lift)",
    "Badem göz estetiği": "Badem Göz Estetiği (Fox Eyes)",
    "Fox eyes": "Badem Göz Estetiği (Fox Eyes)",
    "Rinoplasti (Burun estetiği)": "Rinoplasti (Rhinoplasty)",
    "Rinoplasti(Burun Estetiği)": "Rinoplasti (Rhinoplasty)",
    "Ethnic Rhinoplasty": "Etnik Rinoplasti (Ethnic Rhinoplasty)",
    "Secondary Rhinoplasty": "Sekonder Rinoplasti (Secondary Rhinoplasty)",
    "Revision Rhinoplasty": "Sekonder Rinoplasti (Secondary Rhinoplasty)",
    "Revizyon rinoplasti": "Rinoplasti (Rhinoplasty) (Revizyon)",
    "Rinoplasti(Burun Estetiği) (Revizyon)": "Rinoplasti (Rhinoplasty) (Revizyon)",
    "Rinoplasti (Kostagreftli)": "Kostagreftli Rinoplasti (Rib Graft Rhinoplasty)",
    "Revizyon rinoplasti (Kosta greftli)": "Kostagreftli Rinoplasti (Rib Graft Rhinoplasty) (Revizyon)",
    "Fonksiyonel rinoplasti": "Fonksiyonel Rinoplasti (Functional Rhinoplasty)",
    "Etnik rinoplasti": "Etnik Rinoplasti (Ethnic Rhinoplasty)",
    "Erkek rinoplasti": "Erkek Rinoplasti (Male Rhinoplasty)",
    "Burun ucu estetiği (Tipplasti)": "Burun Ucu Estetiği (Tip Plasty)",
    "Revizyon tipplasti": "Burun Ucu Estetiği (Tip Plasty) (Revizyon)",
    "Septorinoplasti": "Septorinoplasti (Septorhinoplasty)",
    "Septoplasti": "Septoplasti (Septoplasty)",
    "Turbinoplasti (Konka cerrahisi)": "Konka Cerrahisi (Turbinate Surgery)",
    "Konka koterizasyon": "Konka Koterizasyonu (Turbinate Cauterization)",
    "Burun kanadı revizyonu": "Burun Kanadı Revizyonu (Alar Base Revision)",
    "Burun kanadı daraltma (Alar base reduction)": "Burun Kanadı Daraltma (Alar Base Reduction)",
    "Göz Kapağı": "Göz Kapağı",
    "Blefaroplasti (Alt / Üst göz kapağı estetiği)": "Alt ve Üst Göz Kapağı Estetiği (Upper and Lower Blepharoplasty)",
    "Üst göz kapağı estetiği": "Üst Göz Kapağı Estetiği (Upper Blepharoplasty)",
    "Alt göz kapağı estetiği": "Alt Göz Kapağı Estetiği (Lower Blepharoplasty)",
    "Alt göz kapağı revizyonu": "Alt Göz Kapağı Estetiği (Lower Blepharoplasty) (Revizyon)",
    "Alt ve üst göz kapağı estetiği": "Alt ve Üst Göz Kapağı Estetiği (Upper and Lower Blepharoplasty)",
    "Üst Göz Kapağı Estetiği (ÜGK)": "Üst Göz Kapağı Estetiği (Upper Blepharoplasty)",
    "Üst Göz Kapağı Estetiği (Upper Blepharoplasty)": "Üst Göz Kapağı Estetiği (Upper Blepharoplasty)",
    "Dudak kaldırma (Lip lift)": "Dudak Kaldırma (Lip Lift)",
    "Dudak küçültme": "Dudak Küçültme (Lip Reduction)",
    "Dudak köşesi kaldırma": "Dudak Köşesi Kaldırma (Corner Lip Lift)",
    "Yüz askılama": "Yüz Askılama (Facial Suspension)",
    "İp askı (Thread lift)": "İp Askı (Thread Lift)",
    "İp askı çıkarma": "İp Askı Çıkarma (Thread Removal)",
    "Yağ enjeksiyonu": "Yağ Enjeksiyonu (Fat Injection)",
    "Yağ Enjeksiyonu": "Yağ Enjeksiyonu (Fat Injection)",
    "Yüze yağ enjeksiyonu": "Yağ Enjeksiyonu (Yüz) (Fat Injection(Facial))",
    "Yüze yağ enjeksiyonu (Revizyon)": "Yağ Enjeksiyonu (Yüz) (Fat Injection(Facial)) (Revizyon)",
    "Yağ Enjeksiyonu (Meme)": "Yağ Enjeksiyonu (Meme) (Fat Injection(Breast))",
    "Yağ Enjeksiyonu(Meme)": "Yağ Enjeksiyonu (Meme) (Fat Injection(Breast))",
    "Yağ Enjeksiyonu (Bacak)": "Yağ Enjeksiyonu (Bacak) (Fat Injection(Leg))",
    "Bacağa yağ enjeksiyonu": "Yağ Enjeksiyonu (Bacak) (Fat Injection(Leg))",
    "Tek taraflı bacağa yağ enjeksiyonu (Revizyon)": "Yağ Enjeksiyonu (Bacak) (Fat Injection(Leg)) (Revizyon)",
    "Yağ Enjeksiyonu (El) (Hand Fat Injection)": "Yağ Enjeksiyonu (El)",
    "Brezilya Popo Estetiği (BBL)": "Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock))",
    "Brezilya Popo Estetiği (BBL) (Revizyon)": "Brezilya Popo Estetiği (BBL) Revizyon (BBL Revision)",
    "Popoya yağ enjeksiyonu (Revizyon)": "Yağ Enjeksiyonu (Popo) (Fat Injection(Buttock)) (Revizyon)",
    "Seconder popoya yağ enjeksiyonu": "Sekonder Popoya Yağ Enjeksiyonu (BBL) (Secondary BBL)",
    "Bişektomi (yanak inceltme)": "Bişektomi (Buccal Fat Removal)",
    "Gamze estetiği (Dimpleplasti)": "Gamze Estetiği (Dimple Creation)",
    "Brakioplasti (Kol germe)": "Kol germe (Brachioplasty (Arm Lift Surgery))",
    "Otoplasti (Kepçe kulak estetiği)": "Kepçe Kulak Estetiği (Otoplasty)",
    "Kepçe kulak revizyonu": "Kepçe Kulak Estetiği (Otoplasty) (Revizyon)",
    "Kepçe kulak revizyonu (Tek taraflı)": "Kepçe Kulak Estetiği (Otoplasty) (Revizyon)",
    "Kulak memesi onarımı": "Kulak Memesi Onarımı (Earlobe Repair)",
    "Meme büyütme (İmplant ile)": "Meme Büyütme (Silikon Protez İle) (Breast Augmentation with Implants)",
    "Meme Protez": "Meme Protezi (Breast Implants)",
    "Meme Protez Değişimi": "Meme Protezi Değişimi (Breast Implant Replacement)",
    "Meme protez çıkarılması": "Meme Protezi Çıkarılması (Breast Implant Removal)",
    "Meme protez revizyonu": "Meme Protezi (Breast Implants) (Revizyon)",
    "Meme küçültme": "Meme Küçültme (Breast Reduction)",
    "Meme Küçültme": "Meme Küçültme (Breast Reduction)",
    "Meme dikleştirme": "Meme Dikleştirme (Breast Lift - Mastopexy)",
    "Meme Dikleştirme(Mastopexy)": "Meme Dikleştirme (Breast Lift - Mastopexy)",
    "Meme Dikleştirme(Mastopexy) (Revizyon)": "Meme Dikleştirme (Breast Lift - Mastopexy) (Revizyon)",
    "Mastopeksi revizyonu": "Meme Dikleştirme (Breast Lift - Mastopexy) (Revizyon)",
    "Meme başı estetiği (Areola/Nipple)": "Meme Başı Estetiği (Nipple Surgery)",
    "Tübüler meme düzeltme": "Tübüler Meme Düzeltme (Tuberous Breast Correction)",
    "Meme asimetrisi düzeltme": "Meme Asimetrisi Düzeltme (Breast Asymmetry Correction)",
    "Meme rekonstrüksiyonu": "Meme Rekonstrüksiyonu (Breast Reconstruction)",
    "Meme rekonstrüksiyonu (Doku genişletici)": "Meme Rekonstrüksiyonu (Doku Genişletici İle) (Tissue Expander Reconstruction)",
    "Meme rekonstrüksiyonu (DIEP flep)": "Meme Rekonstrüksiyonu (DIEP Flep) (DIEP Flap Reconstruction)",
    "Meme rekonstrüksiyonu (TRAM flep)": "Meme Rekonstrüksiyonu (TRAM Flep) (TRAM Flap Reconstruction)",
    "Meme rekonstrüksiyonu (Latissimus dorsi flep)": "Meme Rekonstrüksiyonu (Latissimus Dorsi Flep) (Latissimus Dorsi Flap Reconstruction)",
    "Meme başı/areola rekonstrüksiyonu": "Meme Başı / Areola Rekonstrüksiyonu (Nipple / Areola Reconstruction)",
    "Kapsülotomi": "Kapsülotomi (Capsulotomy)",
    "Kapsülektomi": "Kapsülektomi (Capsulectomy)",
    "Liposuction (Tek Alan)": "Liposuction (Tek Alan) (Single Area)",
    "Liposuction (2 Alan)": "Liposuction (2 Alan) (2 Areas)",
    "Liposuction (3 Alan)": "Liposuction (3 Alan) (3 Areas)",
    "Liposuction (4+ Alan)": "Liposuction (4+ Alan) (Multiple Areas)",
    "Pubis liposuction": "Pubis Liposuction (Pubic Liposuction)",
    "Mons pubis liposuction": "Mons Pubis Liposuction",
    "Vaser liposuction": "Liposuction",
    "Power-assisted liposuction": "Liposuction",
    "High-definition liposuction": "High-Definition Liposuction",
    "Abdominoplasti": "Abdominoplasti (Abdominoplasty)",
    "Abdominoplasty": "Abdominoplasti (Abdominoplasty)",
    "Mini abdominoplasti": "Mini Abdominoplasti (Mini Tummy Tuck)",
    "360 body lift": "360 Body Lift",
    "Alt vücut germe (Lower body lift)": "Alt Vücut Germe (Lower Body Lift)",
    "Sırt germe (Torsoplasti)": "Sırt Germe (Back Lift)",
    "Bel germe": "Bel Germe (Waist Lift)",
    "Diastazis onarımı": "Diastazis Onarımı (Diastasis Recti Repair)",
    "Mommy makeover": "Mommy Makeover",
    "Kalça protezi": "Kalça Protezi (Buttock Implants)",
    "Popo Germe": "Popo Germe (Buttock Lift)",
    "Popo dikleştirme": "Popo Dikleştirme (Buttock Lift)",
    "Kalça kaldırma (Buttock lift)": "Kalça Kaldırma (Hip Lift)",
    "Kalça küçültme": "Kalça Küçültme (Buttock Reduction)",
    "Uyluk germe": "Uyluk Germe (Thigh Lift)",
    "Bacak germe": "Bacak Germe (Leg Lift)",
    "Bacak inceltme": "Bacak İnceltme (Leg Contouring)",
    "Baldır protezi": "Baldır Protezi (Calf Implants)",
    "Jinekomasti ameliyatı": "Jinekomasti Ameliyatı (Gynecomastia Surgery)",
    "Jinekomasti(Gynecomasty)": "Jinekomasti Ameliyatı (Gynecomastia Surgery)",
    "Jinekomasti revizyonu": "Jinekomasti Ameliyatı (Gynecomastia Surgery) (Revizyon)",
    "Erkek yüz germe": "Erkek Yüz Germe (Male Facelift)",
    "Labioplasti": "Labioplasti (Labiaplasty)",
    "Hudoplasti (Clitoral hood reduction)": "Hudoplasti (Clitoral Hood Reduction)",
    "Vajinoplasti": "Vajinoplasti (Vaginoplasty)",
    "Perineoplasti": "Perineoplasti (Perineoplasty)",
    "Penis kalınlaştırma": "Penis Kalınlaştırma (Penis Enlargement - Girth)",
    "Penis uzatma": "Penis Uzatma (Penis Lengthening)",
    "Skrotoplasti": "Skrotoplasti (Scrotoplasty)",
    "Skrotum estetiği": "Skrotum Estetiği (Scrotal Aesthetic Surgery)",
    "Çene ucu estetiği (Genioplasti)": "Çene Ucu Estetiği (Chin Surgery)",
    "Çene ucu protez": "Çene Ucu Protezi (Chin Implant)",
    "Çene protezi": "Çene Protezi (Jaw Implant)",
    "Elmacık kemiği protezi": "Elmacık Kemiği Protezi (Cheek Implant)",
    "Ortognatik cerrahi": "Ortognatik Cerrahi (Orthognathic Surgery)",
    "Çene hattı belirginleştirme": "Çene Hattı Belirginleştirme(Jawline)",
    "Jawline dolgusu": "Çene Hattı Belirginleştirme(Jawline)",
    "Six-pack liposuction": "Six-Pack Liposuction",
    "Skar revizyonu": "Skar Revizyonu (Scar Revision)",
    "Seroma Boşaltılması": "Seroma Boşaltılması (Seroma Drainage)",
    "Hematom Boşaltılması": "Hematom Boşaltılması (Hematoma Drainage)",
    "Granülom eksizyonu": "Granülom Eksizyonu (Granuloma Excision)",
    "Buruna dikiş atılması": "Buruna Dikiş Atılması (Nasal Suturing)",
    "Boyuna dikiş atılması": "Boyuna Dikiş Atılması (Neck Suturing)",
    "Memeye dikiş atılması": "Memeye Dikiş Atılması (Breast Suturing)",
    "Kateter takılması": "Kateter Takılması (Catheter Placement)",
    "Dren yerleştirilmesi": "Dren Yerleştirilmesi (Drain Placement)",
    "Aqua peeling boşaltılması": "Aquafilling Boşaltılması (Aquafilling Removal)",
    "FUE saç ekimi": "Saç Ekimi (FUE) (Hair Transplant - FUE)",
    "DHI saç ekimi": "Saç Ekimi (DHI) (Hair Transplant - DHI)",
    "Kaş ekimi": "Kaş Ekimi (Eyebrow Transplant)",
    "Sakal ekimi": "Sakal Ekimi (Beard Transplant)",
}

_PROCEDURE_VARIANT_MIX = "mix"
_PROCEDURE_VARIANT_TURKISH = "turkish"
_PROCEDURE_VARIANT_ENGLISH = "english"

_PROCEDURE_PARENTHESES_ENGLISH_OVERRIDES: dict[str, str] = {
    _normalize_export_key("Tek Alan"): "Single Area",
    _normalize_export_key("1 Alan"): "Single Area",
    _normalize_export_key("2 Alan"): "2 Areas",
    _normalize_export_key("3 Alan"): "3 Areas",
    _normalize_export_key("4 Alan"): "Multiple Areas",
    _normalize_export_key("4+ Alan"): "Multiple Areas",
    _normalize_export_key("Karın"): "Abdomen",
    _normalize_export_key("Bel"): "Waist",
    _normalize_export_key("Sırt"): "Back",
    _normalize_export_key("Basen"): "Flanks",
    _normalize_export_key("Uyluk"): "Thigh",
    _normalize_export_key("Uyluk İçi"): "Inner Thigh",
    _normalize_export_key("Gıdı"): "Double Chin",
    _normalize_export_key("Popo"): "Buttock",
    _normalize_export_key("Yüz"): "Face",
    _normalize_export_key("Meme"): "Breast",
    _normalize_export_key("Bacak"): "Leg",
    _normalize_export_key("El"): "Hand",
}

_PROCEDURE_LABEL_ENGLISH_OVERRIDES: dict[str, str] = {
    _normalize_export_key("Yüz/Boyun Germe"): "Face and Neck Lift",
    _normalize_export_key("Yüz Germe"): "Face Lift",
    _normalize_export_key("J-Plasma"): "J-Plasma",
    _normalize_export_key("PRP"): "PRP",
    _normalize_export_key("Pansuman"): "Dressing",
    _normalize_export_key("Kontrol"): "Control",
    _normalize_export_key("Yüz Askılama (Facial Suspension)"): "Facial Suspension",
    _normalize_export_key("Yağ Enjeksiyonu (El)"): "Hand Fat Injection",
    _normalize_export_key("Kalça Kaldırma (Hip Lift)"): "Hip Lift",
    _normalize_export_key("Six-Pack Liposuction"): "Six-Pack Liposuction",
}

_PROCEDURE_LABEL_TURKISH_OVERRIDES: dict[str, str] = {
    _normalize_export_key("Yüz/Boyun Germe"): "Yüz/Boyun Germe",
    _normalize_export_key("J-Plasma"): "J-Plasma",
    _normalize_export_key("PRP"): "PRP",
}


def _procedure_top_level_parenthetical_contents(value: str | None) -> list[str]:
    text = (value or "").strip()
    if not text:
        return []
    contents: list[str] = []
    buffer: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            if depth == 1:
                buffer = []
                continue
        if ch == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                content = "".join(buffer).strip()
                if content:
                    contents.append(content)
                buffer = []
                continue
        if depth > 0:
            buffer.append(ch)
    return contents


def _procedure_leading_text(value: str | None) -> str:
    text = (value or "").strip()
    if "(" not in text:
        return text
    return text.split("(", 1)[0].strip()


def _looks_english_procedure_fragment(value: str | None) -> bool:
    key = _normalize_export_key(value)
    if not key:
        return False
    english_markers = (
        "abdominoplasty",
        "augmentation",
        "lift",
        "rhinoplasty",
        "bleph",
        "lip",
        "liposuction",
        "fat injection",
        "breast",
        "implant",
        "reduction",
        "replacement",
        "removal",
        "reconstruction",
        "repair",
        "correction",
        "transplant",
        "revision",
        "buttock",
        "face",
        "neck",
        "brow",
        "jaw",
        "chin",
        "otoplasty",
        "labiaplasty",
        "vaginoplasty",
        "perineoplasty",
        "scrotoplasty",
        "mastopexy",
        "dorsi",
        "flap",
        "tummy tuck",
        "body lift",
        "back lift",
        "waist lift",
        "hip lift",
        "area",
        "areas",
        "single",
        "multiple",
        "double chin",
        "abdomen",
        "waist",
        "back",
        "thigh",
        "inner thigh",
        "hand",
        "j-plasma",
        "plasma",
        "dimple",
        "bbl",
        "control",
        "consultation",
        "filler",
        "botox",
        "drainage",
        "cauterization",
        "creation",
        "surgery",
    )
    return any(marker in key for marker in english_markers)


def _procedure_parenthetical_to_english(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    key = _normalize_export_key(text)
    if key in _PROCEDURE_PARENTHESES_ENGLISH_OVERRIDES:
        return _PROCEDURE_PARENTHESES_ENGLISH_OVERRIDES[key]
    return text


def _canonical_procedure_label(value: str | None) -> str:
    labels = _normalize_procedure_labels([value or ""])
    if labels:
        return labels[0]
    return " ".join((value or "").strip().split())


def _procedure_label_for_variant(label: str | None, variant: str) -> str:
    canonical = _canonical_procedure_label(label)
    if not canonical or variant == _PROCEDURE_VARIANT_MIX:
        return canonical

    stripped_label, has_revision = _crm_strip_revision_suffix(canonical)
    normalized_key = _normalize_export_key(stripped_label)

    if variant == _PROCEDURE_VARIANT_ENGLISH:
        base_value = _PROCEDURE_LABEL_ENGLISH_OVERRIDES.get(normalized_key, "")
        if not base_value:
            parenthetical_contents = _procedure_top_level_parenthetical_contents(stripped_label)
            leading_text = _procedure_leading_text(stripped_label)
            if parenthetical_contents:
                last_content = parenthetical_contents[-1]
                if _looks_english_procedure_fragment(last_content):
                    if _looks_english_procedure_fragment(leading_text):
                        base_value = (
                            last_content
                            if _normalize_export_key(last_content).startswith(
                                _normalize_export_key(leading_text)
                            )
                            else f"{leading_text} ({last_content})"
                        )
                    else:
                        base_value = last_content
                elif _looks_english_procedure_fragment(leading_text):
                    translated_parenthetical = _procedure_parenthetical_to_english(
                        parenthetical_contents[0]
                    )
                    if translated_parenthetical:
                        base_value = f"{leading_text} ({translated_parenthetical})"
            if not base_value and _looks_english_procedure_fragment(stripped_label):
                base_value = stripped_label
        if not base_value:
            base_value = stripped_label
        if has_revision and "revision" not in _normalize_export_key(base_value):
            return f"{base_value} (Revision)"
        return base_value

    if variant == _PROCEDURE_VARIANT_TURKISH:
        base_value = _PROCEDURE_LABEL_TURKISH_OVERRIDES.get(normalized_key, "")
        if not base_value:
            leading_text = _procedure_leading_text(stripped_label)
            parenthetical_contents = _procedure_top_level_parenthetical_contents(stripped_label)
            if leading_text and not _looks_english_procedure_fragment(leading_text):
                base_value = leading_text
                if parenthetical_contents:
                    first_content = parenthetical_contents[0]
                    if not _looks_english_procedure_fragment(first_content):
                        base_value = f"{leading_text} ({first_content})"
            elif not _looks_english_procedure_fragment(stripped_label):
                base_value = stripped_label
        if not base_value:
            base_value = stripped_label
        if has_revision and "revizyon" not in _normalize_export_key(base_value):
            return f"{base_value} (Revizyon)"
        return base_value

    return canonical


def _procedure_list_for_variant(value: str | None, variant: str) -> str:
    items = _split_procedure_items_top_level(value)
    if not items:
        return _procedure_label_for_variant(value, variant)
    return ", ".join(
        translated
        for translated in (
            _procedure_label_for_variant(item, variant) for item in items
        )
        if translated
    ).strip()


def _google_export_visible_procedure(item: Appointment) -> str:
    variant = (
        _PROCEDURE_VARIANT_ENGLISH
        if _is_comfort_agency(item.agency)
        else _PROCEDURE_VARIANT_MIX
    )
    return _procedure_list_for_variant(item.procedure, variant)


def _normalize_procedure_labels(values: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _PROCEDURE_LABEL_NORMALIZATION.get(value, value).strip()
        if not normalized:
            continue
        key = _normalize_procedure_key(normalized)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(normalized)
    return deduped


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
        "botoks",
        "dolgu",
        "dolgu botox",
        "dolgu botoks",
    }:
        # Generic labels should stay empty if target area is not provided.
        return ""
    if normalized in {"fue", "fue sac ekimi"}:
        return "FUE saç ekimi"
    if normalized in {"dhi", "dhi sac ekimi"}:
        return "DHI saç ekimi"
    if normalized in {"sac ekimi", "sac ekim", "hair transplant"}:
        return "Saç Ekimi"
    return raw


def _strip_google_procedure_type_prefix(value: str | None) -> str:
    text = " ".join((value or "").split()).strip()
    if not text:
        return ""
    return re.sub(
        r"^(?:op(?:erasyon)?|ameliyat|kontrol|muayene|ameliyat(?:\s+)?oncesi(?:\s+)?muayene|preop(?:\s+consultation)?|video(?:\s*)call|videocall|not|lokal|transfer|dolgu(?:[\s/\-]*)(?:botoks|botox)|dolgu|botoks|botox)(?:[\s\.\-_:]+)",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()


def _sanitize_google_procedure_patient_echo(
    value: str | None,
    *,
    patient_name: str | None,
    appointment_type: str | None,
) -> str:
    raw = " ".join((value or "").split()).strip()
    if not raw:
        return ""
    if appointment_type in {"note", "transfer"}:
        return raw

    patient = " ".join((patient_name or "").split()).strip()
    if not patient:
        return raw

    normalized_patient = _normalize_google_summary_key(patient)
    if not normalized_patient or normalized_patient == "google takvim hastasi":
        return raw

    normalized_raw = _normalize_google_summary_key(raw)
    if normalized_raw == normalized_patient:
        return ""

    stripped = _strip_google_procedure_type_prefix(raw)
    normalized_stripped = _normalize_google_summary_key(stripped)
    if normalized_stripped == normalized_patient:
        return ""

    compact_stripped = re.sub(r"[^a-z0-9]+", "", normalized_stripped)
    compact_patient = re.sub(r"[^a-z0-9]+", "", normalized_patient)
    if compact_stripped and compact_stripped == compact_patient:
        return ""

    return raw


def _google_event_status_is_cancelled(event: dict[str, Any]) -> bool:
    status_value = str(event.get("status") or "").strip().lower()
    return status_value == "cancelled"


def _google_event_is_cancelled(event: dict[str, Any]) -> bool:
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
    year: int | None = Query(default=None, ge=2010, le=2100),
    q: str | None = Query(default=None),
    agencies: str | None = Query(default=None),
    advisors: str | None = Query(default=None),
    scope: str | None = Query(default="calendar"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    normalized_scope = (scope or "calendar").strip().lower().replace("_", "-")
    calendar_scope = normalized_scope != "report"
    list_scope = normalized_scope in {"list", "calendar-list"}
    apply_appointment_type_visibility = normalized_scope in {
        "month",
        "calendar-month",
    }
    def _parse_csv_query_values(raw: str | None) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()
        if not raw:
            return values
        for piece in re.split(r"[,;|\n]+", raw):
            value = " ".join((piece or "").split()).strip()
            if not value:
                continue
            key = value.casefold()
            if key in seen:
                continue
            seen.add(key)
            values.append(value)
        return values

    def _expand_requested_agency_values(values: list[str]) -> list[str]:
        expanded: list[str] = []
        seen: set[str] = set()
        istanbul_aesthetic_key = _appointment_agency_scope_key(
            "Istanbul Aesthetic Center"
        )
        for raw_value in values:
            base_value = _compact_text(raw_value)
            normalized_value = _normalize_agency_value(raw_value)
            candidates = [base_value, normalized_value]
            if _appointment_agency_scope_key(raw_value) == istanbul_aesthetic_key:
                candidates.extend(
                    [
                        "Istanbul Aesthetic Center",
                        "İstanbul Aesthetic Center",
                        "İstanbul Estetik Center",
                    ]
                )
            for candidate in candidates:
                value = _compact_text(candidate)
                if not value:
                    continue
                key = value.casefold()
                if key in seen:
                    continue
                seen.add(key)
                expanded.append(value)
        return expanded

    search_text = " ".join((q or "").split()).strip()
    requested_agencies = _expand_requested_agency_values(
        _parse_csv_query_values(agencies)
    )
    requested_advisors = _parse_csv_query_values(advisors)
    has_explicit_list_filters = bool(
        appointment_status
        or appointment_type
        or appointment_date
        or search_text
        or requested_agencies
        or requested_advisors
    )
    # Safety guard: unbounded list payloads can exceed memory on very large data.
    # Unbounded list scope is only allowed when there is an explicit narrowing filter.
    if list_scope and not month and year is None and not has_explicit_list_filters:
        year = datetime.now().year
    query = db.query(Appointment)

    if appointment_status:
        query = query.filter(Appointment.status == appointment_status)
    if appointment_type:
        query = query.filter(Appointment.appointment_type == appointment_type)
    if appointment_date:
        start_dt = datetime.combine(appointment_date, time.min)
        end_dt = start_dt + timedelta(days=1)
        query = query.filter(Appointment.scheduled_at >= start_dt, Appointment.scheduled_at < end_dt)
    if month and year is not None:
        raise HTTPException(
            status_code=400,
            detail="month ve year parametreleri birlikte kullanılamaz",
        )
    if month:
        start_date, end_date = _month_range(month)
        start_dt = datetime.combine(start_date, time.min)
        end_dt = datetime.combine(end_date, time.min)
        query = query.filter(Appointment.scheduled_at >= start_dt, Appointment.scheduled_at < end_dt)
    elif year is not None:
        start_dt = datetime(year, 1, 1)
        end_dt = datetime(year + 1, 1, 1)
        query = query.filter(Appointment.scheduled_at >= start_dt, Appointment.scheduled_at < end_dt)

    if requested_agencies:
        query = query.filter(Appointment.agency.in_(requested_agencies))
    if requested_advisors:
        query = query.filter(Appointment.patient_advisor.in_(requested_advisors))
    if search_text:
        for token in [part for part in search_text.split(" ") if part][:6]:
            pattern = f"%{token}%"
            query = query.filter(
                or_(
                    Appointment.patient_name.ilike(pattern),
                    Appointment.phone.ilike(pattern),
                    Appointment.doctor.ilike(pattern),
                    Appointment.procedure.ilike(pattern),
                    Appointment.agency.ilike(pattern),
                    Appointment.patient_advisor.ilike(pattern),
                    Appointment.hospital.ilike(pattern),
                )
            )

    rows = query.order_by(Appointment.scheduled_at.asc()).all()
    visible_rows = [
        item
        for item in rows
        if _can_view_appointment_record(
            user,
            item,
            calendar_scope=calendar_scope,
            list_scope=list_scope,
            apply_appointment_type_visibility=apply_appointment_type_visibility,
        )
    ]
    return [_serialize_appointment_for_user(user, item) for item in visible_rows]


@router.get("/appointments/{appointment_id}", response_model=AppointmentOut)
def get_appointment(
    appointment_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = db.query(Appointment).filter(Appointment.id == appointment_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Randevu bulunamadı")
    if not _can_view_appointment_record(user, item):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu randevuyu görüntüleme yetkiniz yok",
        )
    return _serialize_appointment_for_user(user, item)


def _availability_level(total: int, *, closed: bool) -> str:
    if closed:
        return "closed"
    if total <= 0:
        return "free"
    if total >= _AVAILABILITY_FULL_THRESHOLD:
        return "full"
    return "busy"


def _parse_selected_time(value: str | None) -> tuple[int, int] | None:
    raw = (value or "").strip()
    if not raw:
        return None
    matched = re.match(r"^(\d{1,2}):(\d{2})$", raw)
    if matched is None:
        return None
    hour = int(matched.group(1))
    minute = int(matched.group(2))
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return hour, minute


@router.get("/calendar-availability", response_model=CalendarAvailabilityOut)
def calendar_availability(
    day: date = Query(...),
    selected_time: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _can_view_calendar_availability(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bu kullanıcı genel uygunluk görünümünü açamaz",
        )

    start_dt = datetime.combine(day, time.min)
    end_dt = start_dt + timedelta(days=1)
    rows = (
        db.query(Appointment)
        .filter(
            Appointment.scheduled_at >= start_dt,
            Appointment.scheduled_at < end_dt,
            Appointment.status != "cancelled",
            Appointment.appointment_type.in_(
                [
                    "operation",
                    "consultation",
                    "preop_consultation",
                    "video_call",
                    "control",
                    "filler_botox",
                    "local",
                    "transfer",
                ]
            ),
        )
        .all()
    )

    unknown_time_total = sum(1 for row in rows if bool(row.time_unknown))
    hour_counts: dict[int, int] = {}
    for row in rows:
        if bool(row.time_unknown):
            continue
        hour = row.scheduled_at.hour
        hour_counts[hour] = hour_counts.get(hour, 0) + 1

    is_closed = _is_calendar_day_closed(db, day)
    slots: list[CalendarAvailabilitySlotOut] = []
    first_available_time: str | None = None
    for hour in range(_AVAILABILITY_SLOT_START_HOUR, _AVAILABILITY_SLOT_END_HOUR):
        slot_total = hour_counts.get(hour, 0)
        level = _availability_level(slot_total, closed=is_closed)
        slot_label = f"{hour:02d}:00"
        if not is_closed and level == "free" and first_available_time is None:
            first_available_time = slot_label
        slots.append(
            CalendarAvailabilitySlotOut(
                time=slot_label,
                total=slot_total,
                level=level,
            )
        )

    parsed_selected_time = _parse_selected_time(selected_time)
    if parsed_selected_time is None:
        selected_label = None
        selected_total = 0
    else:
        selected_hour, selected_minute = parsed_selected_time
        selected_label = f"{selected_hour:02d}:{selected_minute:02d}"
        selected_total = hour_counts.get(selected_hour, 0)
    selected_level = _availability_level(selected_total, closed=is_closed)

    return CalendarAvailabilityOut(
        day=day,
        closed=is_closed,
        total_appointments=len(rows),
        unknown_time_appointments=unknown_time_total,
        first_available_time=first_available_time,
        selected_time=selected_label,
        selected_time_total=selected_total,
        selected_time_level=selected_level,
        slots=slots,
    )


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


@router.post("/google-calendar/push", include_in_schema=False, status_code=204)
async def google_calendar_push_webhook(
    request: Request,
    _: str | None = Header(default=None, alias="X-Goog-Channel-ID"),
):
    from ...core.google_push_sync import handle_push_notification

    header_map = {
        key.lower(): value
        for key, value in request.headers.items()
    }
    handle_push_notification(header_map)
    return Response(status_code=204)


@router.get("/google-calendar/push/status")
def google_calendar_push_status(
    _: User = Depends(require_admin),
):
    from ...core.google_push_sync import push_sync_status

    return push_sync_status()


@router.post("/google-calendar/push/register")
def register_google_calendar_push_channels(
    _: User = Depends(require_admin),
):
    from ...core.google_push_sync import trigger_watch_refresh

    try:
        return trigger_watch_refresh()
    except Exception as exc:
        raise _google_error_to_http(exc) from exc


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
    force_reparse: bool = Query(default=False),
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

    # Keep SQLite write-lock windows short; frequent commits reduce
    # "database is locked" errors when users edit appointments while sync runs.
    commit_batch_size = 1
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
    created_audit_at_by_appointment: dict[str, datetime] = {}
    if appointment_ids:
        for appointment_id_chunk in _iter_chunks(appointment_ids, 800):
            created_logs = (
                db.query(AuditLog.entity_id, AuditLog.created_at)
                .filter(
                    AuditLog.entity_type == "appointment",
                    AuditLog.action == "appointment.created",
                    AuditLog.entity_id.in_(appointment_id_chunk),
                )
                .all()
            )
            for entity_id, created_at in created_logs:
                existing_created = created_audit_at_by_appointment.get(entity_id)
                if existing_created is None or created_at < existing_created:
                    created_audit_at_by_appointment[entity_id] = created_at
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
    institution_resolver = InstitutionResolver(db)
    imported_new = 0
    skipped = 0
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
                    "showDeleted": False,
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
                    private_metadata = (
                        ((event.get("extendedProperties") or {}).get("private") or {})
                    )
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

                    summary_value, description_value, location_value = (
                        _google_sanitize_event_text_fields(event)
                    )
                    is_next_day_call_note = _is_google_next_day_call_note(
                        summary_value,
                        description_value,
                        location_value,
                    )
                    event_status_cancelled = _google_event_status_is_cancelled(event)
                    event_is_cancelled = event_status_cancelled or _google_event_is_cancelled(event)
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
                    event_start_day, event_end_day = _google_event_date_range(event)

                    google_start = _google_event_start_to_local_naive(event.get("start"))
                    if google_start is None:
                        continue
                    appointment_type = _normalize_google_appointment_type(
                        description_fields.get("appointment_type")
                        or (location_fields.get("appointment_type") or "").strip()
                        or str(summary_fields.get("appointment_type") or "")
                        or fallback_type,
                        fallback=fallback_type,
                    )
                    if is_next_day_call_note:
                        appointment_type = "note"
                    summary_hour = summary_fields.get("summary_hour")
                    summary_minute = summary_fields.get("summary_minute")
                    has_summary_time = isinstance(summary_hour, int) and isinstance(
                        summary_minute, int
                    )
                    agency_hint = (
                        (location_fields.get("agency") or "").strip()
                        or (description_fields.get("agency") or "").strip()
                        or (registry_item.agency or "").strip()
                    )
                    scheduled_at = _google_import_scheduled_at(
                        google_start=google_start,
                        appointment_type=appointment_type,
                        agency_hint=agency_hint,
                        has_summary_time=has_summary_time,
                        summary_hour=summary_hour if isinstance(summary_hour, int) else None,
                        summary_minute=summary_minute if isinstance(summary_minute, int) else None,
                        is_next_day_call_note=is_next_day_call_note,
                    )
                    time_unknown = not has_summary_time
                    should_close_days = _google_should_close_days_for_event(
                        calendar_registry_item=registry_item,
                        summary=summary_value,
                        description=description_value,
                        location=location_value,
                        start_day=event_start_day,
                        end_day=event_end_day,
                        is_next_day_call_note=is_next_day_call_note,
                        event_is_cancelled=event_is_cancelled,
                    )
                    if should_close_days and event_start_day is not None and event_end_day is not None:
                        closed_day_note = _google_closed_day_note_for_event(
                            summary=summary_value,
                            start_day=event_start_day,
                            end_day=event_end_day,
                            calendar_summary=registry_item.summary or calendar_id,
                        )
                        changed_closed_days = _upsert_google_closed_days_for_range(
                            db,
                            created_by_user_id=user.id,
                            start_day=event_start_day,
                            end_day=event_end_day,
                            note=closed_day_note,
                        )
                        if changed_closed_days > 0:
                            pending_write_count += changed_closed_days
                            if pending_write_count >= commit_batch_size:
                                db.commit()
                                pending_write_count = 0
                        existing_google_pairs.add(google_pair)
                        continue
                    description_patient_name = _strip_google_cancelled_prefix(
                        description_fields.get("patient_name")
                    )
                    summary_patient_name = _strip_google_cancelled_prefix(
                        str(summary_fields.get("patient_name") or "")
                    )
                    patient_name = description_patient_name or summary_patient_name
                    if _google_patient_name_looks_invalid(patient_name):
                        patient_name = (
                            summary_patient_name
                            if not _google_patient_name_looks_invalid(summary_patient_name)
                            else ""
                        )
                    if not patient_name:
                        patient_name = "Google Takvim Hastası"
                    if is_next_day_call_note:
                        patient_name = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
                    procedure_raw = _build_google_procedure_raw(
                        appointment_type=appointment_type,
                        summary_appointment_type=str(
                            summary_fields.get("appointment_type") or ""
                        ),
                        summary_procedure=str(summary_fields.get("procedure") or ""),
                        description_procedure=description_fields.get("procedure") or "",
                        location_procedure=location_fields.get("procedure") or "",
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
                    else:
                        procedure = _sanitize_google_procedure_patient_echo(
                            procedure,
                            patient_name=patient_name,
                            appointment_type=appointment_type,
                        )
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
                    if _should_skip_google_import_for_comfort(
                        agency=agency,
                        registry_agency=registry_item.agency,
                    ):
                        existing_google_pairs.add(google_pair)
                        skipped += 1
                        continue
                    if is_liv_calendar and not agency:
                        agency = "IM Klinik"
                    if is_next_day_call_note:
                        agency = ""
                    suppress_agency_fields = _is_reem_agency(agency)
                    advisor = (
                        (location_fields.get("patient_advisor") or "").strip()
                        or (description_fields.get("patient_advisor") or "").strip()
                    )
                    if not advisor:
                        advisor = _google_infer_advisor_from_location(location_value)
                    advisor = _normalize_google_import_advisor(advisor)
                    if suppress_agency_fields:
                        advisor = ""
                        interpreter = ""
                        hotel = ""
                        transfer = ""
                    else:
                        if not advisor and registry_item.default_patient_advisor:
                            advisor = _normalize_google_import_advisor(
                                registry_item.default_patient_advisor
                            )
                        interpreter = (description_fields.get("interpreter") or "").strip()
                        if not interpreter and registry_item.default_interpreter:
                            interpreter = registry_item.default_interpreter.strip()
                        hotel = _normalize_optional_scope_text(
                            description_fields.get("hotel")
                        )
                        if not hotel and registry_item.default_hotel:
                            hotel = _normalize_optional_scope_text(
                                registry_item.default_hotel
                            )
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

                    resolved_advisor_owner = _resolve_advisor_user_for_appointment(
                        db,
                        advisor_name=advisor,
                        agency=agency,
                    )
                    advisor_user_id = (
                        resolved_advisor_owner.id
                        if resolved_advisor_owner is not None
                        else None
                    )
                    if resolved_advisor_owner is not None:
                        advisor = _compact_text(resolved_advisor_owner.advisor_name)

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
                    else:
                        status_value = _normalize_google_status(
                            description_fields.get("status"),
                            fallback="planned",
                        )
                    import_created_at = _parse_google_import_created_at(
                        description_fields.get("import_created_at")
                    )
                    google_created_at = _google_event_created_at_naive_utc(event)
                    scheduled_anchor_for_created_at = scheduled_at
                    move_source_item = _find_recent_cancelled_move_source(
                        db,
                        patient_name=patient_name,
                        appointment_type=appointment_type,
                        scheduled_anchor=scheduled_anchor_for_created_at,
                        target_calendar_id=calendar_id,
                        target_event_id=event_id,
                        target_ical_uid=event_ical_uid,
                        target_original_start_key=event_original_start_key,
                        include_non_cancelled=True,
                    )
                    deleted_move_source = None
                    if move_source_item is None:
                        deleted_move_source = _find_recent_deleted_move_source(
                            db,
                            patient_name=patient_name,
                            appointment_type=appointment_type,
                            scheduled_anchor=scheduled_anchor_for_created_at,
                            target_calendar_id=calendar_id,
                            target_event_id=event_id,
                            target_ical_uid=event_ical_uid,
                            target_original_start_key=event_original_start_key,
                        )
                    inherited_created_at = (
                        move_source_item.created_at
                        if move_source_item is not None
                        else (
                            deleted_move_source.get("created_at")
                            if isinstance(deleted_move_source, dict)
                            else None
                        )
                    )
                    created_at = _resolve_google_logical_created_at(
                        existing_created_at=inherited_created_at,
                        google_created_at=google_created_at,
                        import_created_at=_to_utc_naive(import_created_at),
                        audit_created_at=None,
                        scheduled_anchor=scheduled_anchor_for_created_at,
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
                    google_updated_dt = _parse_google_datetime(str(event.get("updated") or ""))
                    note_value = _google_import_note_from_event(
                        event,
                        extra_lines=note_extra_lines,
                    )
                    original_scheduled_at: datetime | None = None
                    cancelled_at_value: datetime | None = None
                    if status_value == "cancelled":
                        original_scheduled_at = scheduled_at
                        scheduled_at = _move_datetime_to_current_week_sunday(
                            scheduled_at
                        )
                        if event_status_cancelled:
                            cancelled_at_value = (
                                _to_utc_naive(google_updated_dt) or _now_utc_naive()
                            )
                        if cancelled_at_value is not None:
                            note_value = _upsert_cancelled_date_note(
                                note_value,
                                cancelled_at=cancelled_at_value,
                            )

                    metadata_match = _google_find_existing_appointment_by_private_metadata(
                        db,
                        private_metadata=private_metadata,
                        patient_name=patient_name,
                        appointment_type=appointment_type,
                        scheduled_at=scheduled_at,
                        procedure=procedure,
                    )
                    if metadata_match is not None:
                        has_identity_changes = False
                        if (
                            _expand_google_calendar_id(metadata_match.google_calendar_id or "")
                            != calendar_id
                        ):
                            metadata_match.google_calendar_id = calendar_id
                            has_identity_changes = True
                        if (metadata_match.google_event_id or "").strip() != event_id:
                            metadata_match.google_event_id = event_id
                            has_identity_changes = True
                        desired_google_sync_source = _compact_text(
                            str(private_metadata.get("google_sync_source") or "")
                        ).lower()
                        if desired_google_sync_source not in {"google_app_created", "google_import"}:
                            desired_google_sync_source = (
                                "google_app_created"
                                if _compact_text(
                                    str(private_metadata.get("local_appointment_id") or "")
                                )
                                else "google_import"
                            )
                        if (
                            (metadata_match.google_sync_source or "").strip().lower()
                            != desired_google_sync_source
                        ):
                            metadata_match.google_sync_source = desired_google_sync_source
                            has_identity_changes = True
                        if (
                            (metadata_match.google_ical_uid or "").strip()
                            != event_ical_uid
                        ):
                            metadata_match.google_ical_uid = event_ical_uid
                            has_identity_changes = True
                        if (
                            (metadata_match.google_original_start or "").strip()
                            != event_original_start_key
                        ):
                            metadata_match.google_original_start = event_original_start_key
                            has_identity_changes = True
                        metadata_crm_patient_id = _compact_text(
                            str(private_metadata.get("crm_patient_id") or "")
                        )
                        if (
                            metadata_crm_patient_id
                            and _compact_text(metadata_match.crm_patient_id)
                            != metadata_crm_patient_id
                        ):
                            metadata_match.crm_patient_id = metadata_crm_patient_id
                            has_identity_changes = True
                        if has_identity_changes:
                            db.add(metadata_match)
                        if metadata_match.id not in row_id_set:
                            rows.append(metadata_match)
                            row_id_set.add(metadata_match.id)
                        existing_google_pairs.add(google_pair)
                        existing_google_rows_by_pair[google_pair] = metadata_match
                        if event_identity_key:
                            mapped = identity_to_existing.get(event_identity_key)
                            if (
                                mapped is None
                                or _status_text(mapped.status) == "cancelled"
                                and _status_text(metadata_match.status) != "cancelled"
                            ):
                                identity_to_existing[event_identity_key] = metadata_match
                        continue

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
                        advisor_user_id=advisor_user_id,
                        interpreter=interpreter,
                        hotel=hotel,
                        transfer=transfer,
                        google_sync_source="google_import",
                        google_calendar_id=calendar_id,
                        google_event_id=event_id,
                        google_ical_uid=event_ical_uid,
                        google_original_start=event_original_start_key,
                        google_created_at=google_created_at,
                        scheduled_at=scheduled_at,
                        original_scheduled_at=original_scheduled_at,
                        cancelled_at=cancelled_at_value,
                        time_unknown=time_unknown,
                        deposit=0.0,
                        currency="TRY",
                        status=status_value,
                        revenue=0.0,
                        cost=0.0,
                        payment_status=(
                            "pending" if appointment_type == "operation" else "paid"
                        ),
                        created_by_name=_actor_display_name(user),
                        note=note_value,
                        crm_note_raw="",
                        created_at=created_at,
                    )
                    sync_appointment_institutions(
                        db,
                        item,
                        resolver=institution_resolver,
                    )
                    _enforce_operation_cancel_date_rule(item)
                    _sync_appointment_advisor_link(db, item)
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
                    created_log_details: dict[str, Any] = {
                        "source": "google_sync_auto_import",
                        "calendar_id": calendar_id,
                        "google_event_id": event_id,
                        "changes": created_changes,
                    }
                    move_source_id = (
                        (move_source_item.id or "").strip()
                        if move_source_item is not None
                        else str(
                            (deleted_move_source or {}).get("appointment_id") or ""
                        ).strip()
                    )
                    move_source_calendar_id = (
                        _expand_google_calendar_id(move_source_item.google_calendar_id or "")
                        if move_source_item is not None
                        else str(
                            (deleted_move_source or {}).get("calendar_id") or ""
                        ).strip()
                    )
                    move_source_google_event_id = (
                        (move_source_item.google_event_id or "").strip()
                        if move_source_item is not None
                        else str(
                            (deleted_move_source or {}).get("google_event_id") or ""
                        ).strip()
                    )
                    if (
                        move_source_id
                        and move_source_id != (item.id or "").strip()
                    ):
                        created_log_details.update(
                            {
                                "moved_from_appointment_id": move_source_id,
                                "moved_to_appointment_id": item.id,
                                "moved_from_calendar_id": move_source_calendar_id,
                                "moved_to_calendar_id": calendar_id,
                                "moved_from_google_event_id": move_source_google_event_id,
                                "moved_to_google_event_id": event_id,
                            }
                        )
                    _record_audit_log(
                        db,
                        actor=user,
                        action="appointment.created",
                        entity_type="appointment",
                        entity_id=item.id,
                        entity_label=item.patient_name,
                        details=created_log_details,
                    )
                    _sync_appointment_to_crm_doctorbooking(
                        db,
                        actor=user,
                        item=item,
                        source="google_import_created",
                        commit_after=False,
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

    if not rows and imported_new == 0 and skipped == 0 and not auto_import_errors:
        return GoogleCalendarSyncOut()

    scanned = len(rows)
    synced = 0
    updated = 0
    cancelled = 0
    unchanged = 0
    missing = 0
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

        registry_hint = registry_item_by_id(calendar_id)
        if _should_skip_google_import_for_comfort(
            registry_agency=(registry_hint.agency if registry_hint is not None else ""),
            item_agency=item.agency,
        ):
            skipped += 1
            continue

        try:
            event = api.events().get(calendarId=calendar_id, eventId=event_id).execute()
        except Exception as exc:
            http_status = getattr(getattr(exc, "resp", None), "status", None)
            if http_status == 404:
                # Event no longer exists on Google side; remove stale local mirror
                # rows that were created by google import.
                if (item.google_sync_source or "").strip().lower() == "google_import":
                    db.delete(item)
                    has_changes = True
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
        google_created_at_target = _google_event_created_at_naive_utc(event)
        google_created_changed = False
        if (
            google_created_at_target is not None
            and item.google_created_at != google_created_at_target
        ):
            item.google_created_at = google_created_at_target
            db.add(item)
            google_created_changed = True

        # When local->google writes are disabled, unchanged Google events should
        # not overwrite manual local edits. If signature is identical to the
        # last synced version, skip mutation and keep local state as-is.
        if (
            signature_matches_previous
            and not _google_local_writes_enabled()
            and not force_reparse
        ):
            if google_created_changed:
                has_changes = True
                pending_write_count += 1
                if pending_write_count >= commit_batch_size:
                    db.commit()
                    pending_write_count = 0
            unchanged += 1
            continue

        before_snapshot = _appointment_snapshot(item)
        calendar_registry_item = registry_item_by_id(calendar_id)
        fallback_type = (
            calendar_registry_item.appointment_type
            if calendar_registry_item is not None
            else item.appointment_type
        )
        summary_value, description_value, location_value = (
            _google_sanitize_event_text_fields(event)
        )
        private_metadata = (
            ((event.get("extendedProperties") or {}).get("private") or {})
        )
        event_ical_uid = _google_event_ical_uid(event)
        event_original_start_key = _google_event_original_start_key(event)
        if (item.google_ical_uid or "").strip() != event_ical_uid:
            item.google_ical_uid = event_ical_uid
        if (item.google_original_start or "").strip() != event_original_start_key:
            item.google_original_start = event_original_start_key
        event_crm_patient_id = _compact_text(
            str(private_metadata.get("crm_patient_id") or "")
        )
        if event_crm_patient_id and _compact_text(item.crm_patient_id) != event_crm_patient_id:
            item.crm_patient_id = event_crm_patient_id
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
        event_start_day, event_end_day = _google_event_date_range(event)
        event_status_cancelled = _google_event_status_is_cancelled(event)
        event_is_cancelled = event_status_cancelled or _google_event_is_cancelled(event)

        google_start = _google_event_start_to_local_naive(event.get("start"))
        next_appointment_type = _normalize_google_appointment_type(
            description_fields.get("appointment_type")
            or (location_fields.get("appointment_type") or "").strip()
            or str(summary_fields.get("appointment_type") or "")
            or fallback_type,
            fallback=fallback_type,
        )
        if is_next_day_call_note:
            next_appointment_type = "note"
        if google_start is not None:
            summary_hour = summary_fields.get("summary_hour")
            summary_minute = summary_fields.get("summary_minute")
            has_summary_time = isinstance(summary_hour, int) and isinstance(
                summary_minute, int
            )
            agency_hint = (
                (location_fields.get("agency") or "").strip()
                or (description_fields.get("agency") or "").strip()
                or (item.agency or "").strip()
                or (
                    (calendar_registry_item.agency or "").strip()
                    if calendar_registry_item is not None
                    else ""
                )
            )
            item.scheduled_at = _google_import_scheduled_at(
                google_start=google_start,
                appointment_type=next_appointment_type,
                agency_hint=agency_hint,
                has_summary_time=has_summary_time,
                summary_hour=summary_hour if isinstance(summary_hour, int) else None,
                summary_minute=summary_minute if isinstance(summary_minute, int) else None,
                is_next_day_call_note=is_next_day_call_note,
            )
            item.time_unknown = not has_summary_time

        item.appointment_type = next_appointment_type
        should_close_days = _google_should_close_days_for_event(
            calendar_registry_item=calendar_registry_item,
            summary=summary_value,
            description=description_value,
            location=location_value,
            start_day=event_start_day,
            end_day=event_end_day,
            is_next_day_call_note=is_next_day_call_note,
            event_is_cancelled=event_is_cancelled,
        )
        if should_close_days and event_start_day is not None and event_end_day is not None:
            closed_day_note = _google_closed_day_note_for_event(
                summary=summary_value,
                start_day=event_start_day,
                end_day=event_end_day,
                calendar_summary=(
                    calendar_registry_item.summary
                    if calendar_registry_item is not None
                    else calendar_id
                ),
            )
            changed_closed_days = _upsert_google_closed_days_for_range(
                db,
                created_by_user_id=user.id,
                start_day=event_start_day,
                end_day=event_end_day,
                note=closed_day_note,
            )
            if changed_closed_days > 0:
                pending_write_count += changed_closed_days
                has_changes = True
                if pending_write_count >= commit_batch_size:
                    db.commit()
                    pending_write_count = 0
            if (item.google_sync_source or "").strip().lower() in {"", "google_import"}:
                db.delete(item)
                skipped += 1
                has_changes = True
                pending_write_count += 1
                if pending_write_count >= commit_batch_size:
                    db.commit()
                    pending_write_count = 0
            continue

        description_patient_name = _strip_google_cancelled_prefix(
            description_fields.get("patient_name")
        )
        summary_patient_name = _strip_google_cancelled_prefix(
            str(summary_fields.get("patient_name") or "")
        )
        patient_name_value = description_patient_name or summary_patient_name
        if _google_patient_name_looks_invalid(patient_name_value):
            patient_name_value = (
                summary_patient_name
                if not _google_patient_name_looks_invalid(summary_patient_name)
                else ""
            )
        if is_next_day_call_note:
            item.patient_name = _GOOGLE_NEXT_DAY_CALL_NOTE_LABEL
        elif patient_name_value:
            item.patient_name = " ".join(patient_name_value.split())

        procedure_raw_value = _build_google_procedure_raw(
            appointment_type=item.appointment_type,
            summary_appointment_type=str(
                summary_fields.get("appointment_type") or ""
            ),
            summary_procedure=str(summary_fields.get("procedure") or ""),
            description_procedure=description_fields.get("procedure") or "",
            location_procedure=location_fields.get("procedure") or "",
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
        else:
            procedure_value = _sanitize_google_procedure_patient_echo(
                procedure_value,
                patient_name=item.patient_name,
                appointment_type=item.appointment_type,
            )
            if procedure_value:
                normalized_procedure_value = " ".join(procedure_value.split())
                if item.appointment_type == "operation":
                    merged_procedure = _merge_google_operation_procedure(
                        item.procedure,
                        normalized_procedure_value,
                    )
                    item.procedure = merged_procedure
                else:
                    item.procedure = normalized_procedure_value
            else:
                existing_sanitized = _sanitize_google_procedure_patient_echo(
                    item.procedure,
                    patient_name=item.patient_name,
                    appointment_type=item.appointment_type,
                )
                if not existing_sanitized:
                    item.procedure = ""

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
        suppress_agency_fields = _is_reem_agency(item.agency)
        advisor_value = (
            (location_fields.get("patient_advisor") or "").strip()
            or (description_fields.get("patient_advisor") or "").strip()
        )
        if not advisor_value:
            advisor_value = _google_infer_advisor_from_location(location_value)
        advisor_value = _normalize_google_import_advisor(advisor_value)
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
                advisor_value = _normalize_google_import_advisor(
                    calendar_registry_item.default_patient_advisor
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

            hotel_value = _normalize_optional_scope_text(
                description_fields.get("hotel")
            )
            if not hotel_value and calendar_registry_item is not None:
                hotel_value = _normalize_optional_scope_text(
                    calendar_registry_item.default_hotel
                )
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
        sync_appointment_institutions(
            db,
            item,
            resolver=institution_resolver,
        )
        _sync_appointment_advisor_link(db, item)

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
        google_updated_dt = _parse_google_datetime(str(event.get("updated") or ""))
        import_created_at = _parse_google_import_created_at(
            description_fields.get("import_created_at")
        )
        created_at_target = _resolve_google_logical_created_at(
            existing_created_at=item.created_at,
            google_created_at=google_created_at_target,
            import_created_at=_to_utc_naive(import_created_at),
            audit_created_at=created_audit_at_by_appointment.get(item.id),
            scheduled_anchor=item.scheduled_at,
        )
        if item.created_at != created_at_target:
            item.created_at = created_at_target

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

        move_target_item: Appointment | None = None
        if is_next_day_call_note:
            if _status_text(item.status) != "planned":
                item.status = "planned"
        elif event_is_cancelled:
            cancel_anchor = item.original_scheduled_at or item.scheduled_at
            move_target_item = _find_recent_active_move_target_appointment(
                db,
                source_item=item,
                scheduled_anchor=cancel_anchor,
            )
            if (
                move_target_item is not None
                and (move_target_item.id or "").strip() != (item.id or "").strip()
            ):
                inherited_target_created_at = _resolve_google_logical_created_at(
                    existing_created_at=move_target_item.created_at,
                    google_created_at=move_target_item.google_created_at,
                    import_created_at=item.created_at,
                    audit_created_at=created_audit_at_by_appointment.get(
                        move_target_item.id
                    ),
                    scheduled_anchor=move_target_item.scheduled_at,
                )
                if move_target_item.created_at != inherited_target_created_at:
                    move_target_item.created_at = inherited_target_created_at
                    db.add(move_target_item)
            if item.original_scheduled_at is None:
                item.original_scheduled_at = cancel_anchor
            item.scheduled_at = _move_datetime_to_current_week_sunday(cancel_anchor)
            if _status_text(item.status) != "cancelled":
                item.status = "cancelled"
                cancelled += 1
            # Keep original cancellation timestamp for already-cancelled items.
            # This prevents summary-only edits (e.g. "İptal." prefix normalization)
            # from rewriting historical cancellation dates on every sync pass.
            if item.cancelled_at is None and event_status_cancelled:
                item.cancelled_at = _to_utc_naive(google_updated_dt) or _now_utc_naive()
            if item.cancelled_at is not None:
                item.note = _upsert_cancelled_date_note(
                    item.note,
                    cancelled_at=item.cancelled_at,
                )
        else:
            status_from_description = _normalize_google_status(
                description_fields.get("status"),
                fallback=item.status,
            )
            if status_from_description != item.status:
                item.status = status_from_description
            elif _status_text(item.status) == "cancelled":
                item.status = "planned"
            if _status_text(item.status) != "cancelled":
                item.cancelled_at = None
                item.original_scheduled_at = None

        _enforce_operation_cancel_date_rule(item)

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
            (item.hospital or "").strip()
            if _google_local_writes_enabled() and _is_comfort_agency(item.agency)
            else ""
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
            if google_created_changed:
                has_changes = True
                pending_write_count += 1
                if pending_write_count >= commit_batch_size:
                    db.commit()
                    pending_write_count = 0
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
            google_sync_details: dict[str, Any] = {
                "calendar_id": calendar_id,
                "google_event_id": event_id,
                "google_status": str(event.get("status") or ""),
                "google_summary": str(event.get("summary") or ""),
                "google_updated": str(event.get("updated") or ""),
                "google_signature": signature,
                "metadata_changed_only": not bool(changes),
                "google_description_reconciled": google_description_reconciled,
                "changes": changes,
            }
            if (
                move_target_item is not None
                and (move_target_item.id or "").strip() != (item.id or "").strip()
            ):
                google_sync_details.update(
                    {
                        "moved_from_appointment_id": item.id,
                        "moved_to_appointment_id": move_target_item.id,
                        "moved_from_calendar_id": _expand_google_calendar_id(
                            before_snapshot.get("google_calendar_id") or calendar_id
                        ),
                        "moved_to_calendar_id": _expand_google_calendar_id(
                            move_target_item.google_calendar_id or ""
                        ),
                        "moved_from_google_event_id": event_id,
                        "moved_to_google_event_id": (
                            move_target_item.google_event_id or ""
                        ).strip(),
                    }
                )
            _record_audit_log(
                db,
                actor=user,
                action="appointment.google_synced",
                entity_type="appointment",
                entity_id=item.id,
                entity_label=item.patient_name,
                details=google_sync_details,
            )
            _sync_appointment_to_crm_doctorbooking(
                db,
                actor=user,
                item=item,
                source="google_import_updated",
                previous_patient_name=str(before_snapshot.get("patient_name") or ""),
                previous_scheduled_at=_audit_datetime_like_to_datetime(
                    before_snapshot.get("scheduled_at")
                ),
                commit_after=False,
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


@router.post("/crm/doctor/sync")
def run_crm_doctor_sync(
    months_back: int | None = Query(default=None, ge=0, le=24),
    months_forward: int | None = Query(default=None, ge=0, le=24),
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        return sync_crm_doctor_changes(
            user=admin_user,
            db=db,
            months_back=months_back,
            months_forward=months_forward,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
    if not _is_google_write_eligible(item):
        raise HTTPException(
            status_code=409,
            detail="Google Takvim'e yalnızca ComfortZone acentalı kayıtlar yazılabilir",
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
    item.google_created_at = _google_event_created_at_naive_utc(created)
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


@router.get("/agency-catalog", response_model=list[AgencyCatalogItemOut])
def list_agency_catalog(
    include_inactive: bool = Query(default=False),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if _sync_agency_catalog_from_known_sources(db):
        db.commit()
    query = db.query(AgencyCatalogItem)
    include_all = include_inactive and _can_manage_agencies(user)
    if not include_all:
        query = query.filter(AgencyCatalogItem.is_active == True)  # noqa: E712
    rows = query.order_by(AgencyCatalogItem.name.asc()).all()
    return rows


@router.get("/institutions", response_model=list[InstitutionOut])
def list_institutions(
    role: str | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    normalized_role = (role or "").strip().upper()
    valid_roles = {member.value for member in InstitutionRoleType}
    if normalized_role and normalized_role not in valid_roles:
        raise HTTPException(
            status_code=400,
            detail=f"role must be one of: {', '.join(sorted(valid_roles))}",
        )

    query = db.query(Institution)
    if not include_inactive:
        query = query.filter(Institution.is_active == True)  # noqa: E712
    rows = query.order_by(Institution.name.asc()).all()
    if not rows:
        return []

    institution_ids = [row.id for row in rows]
    role_rows = (
        db.query(InstitutionRole)
        .filter(InstitutionRole.institution_id.in_(institution_ids))
        .all()
    )
    roles_by_institution_id: dict[str, set[str]] = {}
    for role_row in role_rows:
        role_value = role_row.role.value if hasattr(role_row.role, "value") else str(role_row.role)
        roles_by_institution_id.setdefault(role_row.institution_id, set()).add(role_value)

    result: list[InstitutionOut] = []
    for row in rows:
        role_values = sorted(roles_by_institution_id.get(row.id, set()))
        if normalized_role and normalized_role not in role_values:
            continue
        result.append(
            InstitutionOut(
                id=row.id,
                name=row.name,
                normalized_name=row.normalized_name,
                is_active=bool(row.is_active),
                roles=role_values,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return result


@router.post(
    "/agency-catalog",
    response_model=AgencyCatalogItemOut,
    status_code=status.HTTP_201_CREATED,
)
def create_agency_catalog_item(
    payload: AgencyCatalogItemCreate,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _ensure_admin_can_manage_agencies(admin_user)
    institution_resolver = InstitutionResolver(db)
    name = _normalize_agency_catalog_name(payload.name)
    if not name:
        raise HTTPException(status_code=400, detail="Acenta adı gerekli")
    normalized_name = _appointment_agency_scope_key(name)
    if not normalized_name:
        raise HTTPException(status_code=400, detail="Geçersiz acenta adı")
    existing = (
        db.query(AgencyCatalogItem)
        .filter(AgencyCatalogItem.normalized_name == normalized_name)
        .first()
    )
    if existing is not None:
        before_snapshot = {
            "name": existing.name,
            "is_active": bool(existing.is_active),
        }
        changed = False
        if existing.name != name:
            existing.name = name
            changed = True
        if not existing.is_active:
            existing.is_active = True
            changed = True
        if changed:
            db.add(existing)
            institution_resolver.ensure(existing.name, InstitutionRoleType.AGENCY)
            changes = _build_changes(
                before_snapshot,
                {"name": existing.name, "is_active": bool(existing.is_active)},
            )
            _record_audit_log(
                db,
                actor=admin_user,
                action="agency_catalog_item.updated",
                entity_type="agency_catalog_item",
                entity_id=existing.id,
                entity_label=existing.name,
                details={"changes": changes},
            )
            db.commit()
            db.refresh(existing)
        return existing

    row = AgencyCatalogItem(
        name=name,
        normalized_name=normalized_name,
        is_active=True,
    )
    institution_resolver.ensure(name, InstitutionRoleType.AGENCY)
    db.add(row)
    db.flush()
    _record_audit_log(
        db,
        actor=admin_user,
        action="agency_catalog_item.created",
        entity_type="agency_catalog_item",
        entity_id=row.id,
        entity_label=row.name,
        details={},
    )
    db.commit()
    db.refresh(row)
    return row


@router.patch("/agency-catalog/{agency_id}", response_model=AgencyCatalogItemOut)
def update_agency_catalog_item(
    agency_id: str,
    payload: AgencyCatalogItemUpdate,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _ensure_admin_can_manage_agencies(admin_user)
    institution_resolver = InstitutionResolver(db)
    row = db.query(AgencyCatalogItem).filter(AgencyCatalogItem.id == agency_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Agency catalog item not found")

    before_snapshot = {
        "name": row.name,
        "normalized_name": row.normalized_name,
        "is_active": bool(row.is_active),
    }

    if payload.name is not None:
        next_name = _normalize_agency_catalog_name(payload.name)
        if not next_name:
            raise HTTPException(status_code=400, detail="Acenta adı gerekli")
        next_key = _appointment_agency_scope_key(next_name)
        if not next_key:
            raise HTTPException(status_code=400, detail="Geçersiz acenta adı")
        duplicate = (
            db.query(AgencyCatalogItem)
            .filter(
                AgencyCatalogItem.normalized_name == next_key,
                AgencyCatalogItem.id != row.id,
            )
            .first()
        )
        if duplicate:
            raise HTTPException(status_code=400, detail="Acenta adı zaten kayıtlı")
        row.name = next_name
        row.normalized_name = next_key
        institution_resolver.ensure(next_name, InstitutionRoleType.AGENCY)

    if payload.is_active is not None:
        row.is_active = bool(payload.is_active)

    after_snapshot = {
        "name": row.name,
        "normalized_name": row.normalized_name,
        "is_active": bool(row.is_active),
    }
    changes = _build_changes(before_snapshot, after_snapshot)
    if not changes:
        return row

    db.add(row)
    _record_audit_log(
        db,
        actor=admin_user,
        action="agency_catalog_item.updated",
        entity_type="agency_catalog_item",
        entity_id=row.id,
        entity_label=row.name,
        details={"changes": changes},
    )
    db.commit()
    db.refresh(row)
    return row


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
    event_group: str = Query(default="all"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    normalized_group = _normalize_notification_event_group(event_group)
    raw_scan_limit = max(limit * 8, 600)
    if normalized_group != "all":
        raw_scan_limit = max(raw_scan_limit, 5000)
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == "appointment",
            AuditLog.action.in_(
                [
                    "appointment.created",
                    "appointment.updated",
                    "appointment.google_synced",
                    "appointment.deleted",
                    "appointment.crm_doctor_created",
                    "appointment.crm_doctor_updated",
                    "appointment.crm_doctor_linked",
                    "appointment.crm_doctor_skipped_non_comfort",
                    "appointment.crm_doctor_missing_cancelled",
                ]
            ),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(raw_scan_limit)
        .all()
    )
    parsed_rows: list[tuple[AuditLog, dict[str, Any]]] = [
        (row, _parse_audit_details(row.details_json)) for row in rows
    ]
    move_created_rows = [
        (row, details)
        for row, details in parsed_rows
        if row.action == "appointment.created"
        and _notification_is_move_created_candidate(details)
    ]
    actor_user_ids = {
        str(row.actor_user_id or "").strip()
        for row, _ in parsed_rows
        if str(row.actor_user_id or "").strip()
    }
    actor_profile_image_by_id: dict[str, str] = {}
    if actor_user_ids:
        actor_rows = (
            db.query(User.id, User.profile_image_data)
            .filter(User.id.in_(actor_user_ids))
            .all()
        )
        actor_profile_image_by_id = {
            str(actor_id): str(profile_image_data or "")
            for actor_id, profile_image_data in actor_rows
        }
    result: list[ClinicNotificationOut] = []
    for row, original_details in parsed_rows:
        can_view, item = _can_view_notification_for_audit(user, row, db)
        if not can_view:
            continue
        details = _notification_effective_details(
            db,
            row=row,
            item=item,
            details=original_details,
        )
        event = _audit_notification_event(row, details)
        if event is None:
            continue
        if _should_skip_notification_noise(
            row=row,
            details=details,
            event=event,
            move_created_rows=move_created_rows,
        ):
            continue
        if not _notification_event_matches_group(event, normalized_group):
            continue
        actor_id_key = str(row.actor_user_id or "").strip()
        result.append(
            _serialize_notification(
                row,
                details,
                db=db,
                user=user,
                item=item,
                actor_profile_image_data=actor_profile_image_by_id.get(
                    actor_id_key,
                    "",
                ),
            )
        )
        if len(result) >= limit:
            break
    return result


@router.get("/notifications-summary", response_model=ClinicNotificationCountsOut)
def get_notifications_summary(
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
                    "appointment.deleted",
                    "appointment.crm_doctor_created",
                    "appointment.crm_doctor_updated",
                    "appointment.crm_doctor_linked",
                    "appointment.crm_doctor_skipped_non_comfort",
                    "appointment.crm_doctor_missing_cancelled",
                ]
            ),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(5000)
        .all()
    )
    parsed_rows: list[tuple[AuditLog, dict[str, Any]]] = [
        (row, _parse_audit_details(row.details_json)) for row in rows
    ]
    move_created_rows = [
        (row, details)
        for row, details in parsed_rows
        if row.action == "appointment.created"
        and _notification_is_move_created_candidate(details)
    ]
    counts = {
        "all": 0,
        "updated": 0,
        "created": 0,
        "cancelled_deleted": 0,
    }
    for row, original_details in parsed_rows:
        can_view, item = _can_view_notification_for_audit(user, row, db)
        if not can_view:
            continue
        details = _notification_effective_details(
            db,
            row=row,
            item=item,
            details=original_details,
        )
        event = _audit_notification_event(row, details)
        if event is None:
            continue
        if _should_skip_notification_noise(
            row=row,
            details=details,
            event=event,
            move_created_rows=move_created_rows,
        ):
            continue
        counts["all"] += 1
        if event == "updated":
            counts["updated"] += 1
        elif event == "created":
            counts["created"] += 1
        elif event in {"cancelled", "deleted"}:
            counts["cancelled_deleted"] += 1
    return ClinicNotificationCountsOut(**counts)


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
    _ensure_manageable_appointment_type(user, payload.appointment_type)

    is_operation = payload.appointment_type == "operation"
    normalized_agency = _normalize_agency_value(payload.agency or "")
    _ensure_agency_is_active_for_appointment(db, normalized_agency)
    patient_advisor = _canonicalize_advisor_name(payload.patient_advisor)
    advisor_user_id = (payload.advisor_user_id or "").strip() or None
    if _is_advisor(user):
        advisor_name = (user.advisor_name or "").strip()
        if not advisor_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Danışman hesabı için danışman adı tanımlı değil",
            )
        patient_advisor = _compact_text(advisor_name)
        patient_advisor = _canonicalize_advisor_name(patient_advisor)
        advisor_user_id = user.id
    else:
        resolved_owner = _resolve_advisor_user_for_appointment(
            db,
            advisor_name=patient_advisor,
            agency=normalized_agency,
            current_advisor_user_id=advisor_user_id,
        )
        if resolved_owner is not None:
            if not resolved_owner.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Seçilen danışman pasif durumda",
                )
            advisor_user_id = resolved_owner.id
            patient_advisor = _canonicalize_advisor_name(resolved_owner.advisor_name)
        elif _is_unknown_scope_value(patient_advisor):
            patient_advisor = ""
            advisor_user_id = None
    _ensure_patient_advisor_is_active(db, patient_advisor)
    effective_scheduled_at = payload.scheduled_at
    is_cancelled = payload.status == "cancelled"
    note_value = payload.note or ""
    original_scheduled_at: datetime | None = None
    cancelled_at_value: datetime | None = None
    if is_cancelled:
        original_scheduled_at = effective_scheduled_at
        effective_scheduled_at = _move_datetime_to_current_week_sunday(
            effective_scheduled_at
        )
        cancelled_at_value = _now_utc_naive()
        note_value = _upsert_cancelled_date_note(
            note_value,
            cancelled_at=cancelled_at_value,
        )
    elif _should_auto_slot_comfort_operation(
        appointment_type=payload.appointment_type,
        agency=normalized_agency,
        time_unknown=bool(payload.time_unknown if is_operation else False),
    ):
        effective_scheduled_at = _next_comfort_operation_slot(
            db,
            surgery_date=effective_scheduled_at.date(),
        )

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
    hotel_value = _normalize_optional_scope_text(payload.hotel)
    is_note = payload.appointment_type == "note"
    item = Appointment(
        user_id=user.id,
        patient_name=payload.patient_name,
        phone=payload.phone,
        doctor=payload.doctor,
        hospital=payload.hospital or "",
        appointment_type=payload.appointment_type,
        procedure=payload.procedure,
        agency=normalized_agency,
        patient_advisor=patient_advisor,
        advisor_user_id=advisor_user_id,
        interpreter=payload.interpreter or "",
        hotel=hotel_value,
        transfer=payload.transfer or "",
        google_sync_source=payload.google_sync_source,
        google_calendar_id=(payload.google_calendar_id or "").strip(),
        google_event_id=(payload.google_event_id or "").strip(),
        scheduled_at=effective_scheduled_at,
        original_scheduled_at=original_scheduled_at,
        cancelled_at=cancelled_at_value,
        time_unknown=payload.time_unknown if is_operation else False,
        deposit=payload.deposit if is_operation else 0.0,
        currency=payload.currency if is_operation else "TRY",
        status=payload.status,
        revenue=payload.revenue if is_operation else 0.0,
        cost=payload.cost if is_operation else 0.0,
        payment_status=payload.payment_status if is_operation else "paid",
        note_visibility=payload.note_visibility if is_note else "public",
        created_by_name=_actor_display_name(user),
        note=_compose_appointment_note("", note_value),
        crm_note_raw="",
        images_json=_images_to_json(images),
    )
    sync_appointment_institutions(db, item)
    _sync_appointment_advisor_link(db, item)
    if payload.import_created_at is not None:
        item.created_at = payload.import_created_at
    _enforce_operation_cancel_date_rule(item)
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

    _sync_appointment_to_google_calendar(
        db,
        actor=user,
        item=item,
        source="appointment_created",
        changes=changes,
    )
    layout_day = _google_layout_day_for_values(
        appointment_type=item.appointment_type,
        procedure=item.procedure,
        status=item.status,
        scheduled_at=item.scheduled_at,
    )
    if layout_day is not None:
        _reflow_google_day_layout(
            db,
            actor=user,
            target_date=layout_day,
            source="appointment_created",
        )
        db.refresh(item)
    _sync_appointment_to_crm_doctorbooking(
        db,
        actor=user,
        item=item,
        source="appointment_created",
    )
    return _serialize_appointment_for_user(user, item)


@router.patch("/appointments/{appointment_id}/note", response_model=AppointmentOut)
def update_appointment_note(
    appointment_id: str,
    payload: AppointmentNoteUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    _ensure_manageable_appointment_type(user, item.appointment_type)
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
    _ensure_manageable_appointment_type(user, item.appointment_type)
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
    previous_crm_patient_name = item.patient_name
    previous_crm_scheduled_at = _crm_booking_target_datetime(item)
    original_layout_day = _google_layout_day_for_values(
        appointment_type=item.appointment_type,
        procedure=item.procedure,
        status=item.status,
        scheduled_at=item.scheduled_at,
    )
    before_snapshot = _appointment_snapshot(item)
    original_day = item.scheduled_at.date()
    data = payload.model_dump(exclude_unset=True)
    if "patient_name" in data:
        incoming_patient_name = _compact_text(data.get("patient_name"))
        if (
            not incoming_patient_name
            or _normalize_export_key(incoming_patient_name)
            == _normalize_export_key(_ADVISOR_MASKED_PATIENT_LABEL)
        ):
            data.pop("patient_name", None)
        else:
            data["patient_name"] = incoming_patient_name

    if not data:
        return _serialize_appointment_for_user(admin_user, item)

    next_appointment_type = data.get("appointment_type", item.appointment_type)
    _ensure_manageable_appointment_type(admin_user, next_appointment_type)
    next_patient_name = data.get("patient_name", item.patient_name)
    next_status = data.get("status", item.status)
    next_status_text = _status_text(next_status)
    _restore_pre_cancel_scheduled_at_if_applicable(
        db,
        item=item,
        next_status=next_status_text,
        data=data,
    )
    is_cancelled = next_status_text == "cancelled"
    current_status_text = _status_text(item.status)
    is_transition_to_cancelled = is_cancelled and current_status_text != "cancelled"
    is_transition_from_cancelled = (
        not is_cancelled and current_status_text == "cancelled"
    )

    if "note" in data and data["note"] is None:
        data["note"] = ""
    if is_transition_to_cancelled:
        cancel_base_datetime = data.get("scheduled_at", item.scheduled_at)
        if item.original_scheduled_at is None:
            data["original_scheduled_at"] = cancel_base_datetime
        data["scheduled_at"] = _move_datetime_to_current_week_sunday(
            cancel_base_datetime
        )
        cancelled_at_value = _now_utc_naive()
        data["cancelled_at"] = cancelled_at_value
        base_note = data["note"] if "note" in data else item.note
        data["note"] = _upsert_cancelled_date_note(
            base_note,
            cancelled_at=cancelled_at_value,
        )
    elif is_transition_from_cancelled:
        if "scheduled_at" not in data and item.original_scheduled_at is not None:
            data["scheduled_at"] = item.original_scheduled_at
        data["cancelled_at"] = None
        data["original_scheduled_at"] = None
        base_note = data["note"] if "note" in data else item.note
        data["note"] = _strip_cancelled_date_note(base_note)

    target_scheduled_at = data.get("scheduled_at", item.scheduled_at)
    target_day = target_scheduled_at.date()
    target_agency = data.get("agency", item.agency)
    target_time_unknown = bool(data.get("time_unknown", item.time_unknown))
    schedule_fields_touched = any(
        key in data for key in ("scheduled_at", "status", "time_unknown", "agency", "appointment_type")
    )
    if (
        not is_cancelled
        and schedule_fields_touched
        and _should_auto_slot_comfort_operation(
            appointment_type=next_appointment_type,
            agency=target_agency,
            time_unknown=target_time_unknown,
        )
    ):
        target_scheduled_at = _next_comfort_operation_slot(
            db,
            surgery_date=target_day,
            exclude_appointment_id=item.id,
        )
        data["scheduled_at"] = target_scheduled_at
        target_day = target_scheduled_at.date()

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
        _ensure_agency_is_active_for_appointment(db, data["agency"])
    if "patient_advisor" in data:
        data["patient_advisor"] = _canonicalize_advisor_name(data["patient_advisor"])
    if "hotel" in data:
        data["hotel"] = _normalize_optional_scope_text(data["hotel"])
    if "advisor_user_id" in data:
        advisor_user_id_value = (data.get("advisor_user_id") or "").strip()
        if advisor_user_id_value:
            owner = db.query(User).filter(User.id == advisor_user_id_value).first()
            if owner is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Seçilen danışman kullanıcısı bulunamadı",
                )
            if not owner.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Seçilen danışman pasif durumda",
                )
            if "patient_advisor" not in data:
                data["patient_advisor"] = _canonicalize_advisor_name(owner.advisor_name)
            data["advisor_user_id"] = owner.id
        else:
            data["advisor_user_id"] = None
    if "patient_advisor" in data or (
        "advisor_user_id" in data and data.get("advisor_user_id") is not None
    ):
        _ensure_patient_advisor_is_active(
            db,
            data.get("patient_advisor", item.patient_advisor),
        )
    if "images" in data:
        data["images_json"] = _images_to_json(
            _normalize_appointment_images(data.pop("images"))
        )
    if "note" in data:
        data["note"] = _compose_appointment_note(
            item.crm_note_raw,
            _strip_crm_owned_note(data["note"], item.crm_note_raw),
        )
    for key, value in data.items():
        setattr(item, key, value)
    sync_appointment_institutions(db, item)
    _sync_appointment_advisor_link(db, item)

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
    _enforce_operation_cancel_date_rule(item)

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

    if changes:
        _sync_appointment_to_google_calendar(
            db,
            actor=admin_user,
            item=item,
            source="appointment_updated",
            changes=changes,
        )
        layout_days = {
            value
            for value in (
                original_layout_day,
                _google_layout_day_for_values(
                    appointment_type=item.appointment_type,
                    procedure=item.procedure,
                    status=item.status,
                    scheduled_at=item.scheduled_at,
                ),
            )
            if value is not None
        }
        for layout_day in sorted(layout_days):
            _reflow_google_day_layout(
                db,
                actor=admin_user,
                target_date=layout_day,
                source="appointment_updated",
            )
        db.refresh(item)
    _sync_appointment_to_crm_doctorbooking(
        db,
        actor=admin_user,
        item=item,
        source="appointment_updated",
        previous_patient_name=previous_crm_patient_name,
        previous_scheduled_at=previous_crm_scheduled_at,
    )
    return _serialize_appointment_for_user(admin_user, item)


@router.delete("/appointments/{appointment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_appointment(
    appointment_id: str,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = _get_appointment_or_404(db, appointment_id)
    _ensure_manageable_appointment_type(admin_user, item.appointment_type)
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
