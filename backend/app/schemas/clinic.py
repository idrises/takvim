from datetime import date, datetime
from typing import Literal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

AppointmentStatus = Literal["planned", "completed", "cancelled"]
GoogleSyncSource = Literal["none", "google_import", "google_app_created"]
AppointmentType = Literal[
    "operation",
    "consultation",
    "filler_botox",
    "control",
    "local",
    "transfer",
    "note",
    "task",
]
PaymentStatus = Literal["paid", "pending"]
CurrencyCode = Literal["TRY", "USD", "EUR", "GBP"]
NoteVisibility = Literal["public", "private"]


class AppointmentCreate(BaseModel):
    patient_name: str
    phone: str
    doctor: str
    hospital: str | None = None
    appointment_type: AppointmentType = "consultation"
    procedure: str
    agency: str | None = None
    patient_advisor: str | None = None
    interpreter: str | None = None
    hotel: str | None = None
    transfer: str | None = None
    google_sync_source: GoogleSyncSource = "none"
    google_calendar_id: str | None = None
    google_event_id: str | None = None
    scheduled_at: datetime
    time_unknown: bool = False
    deposit: float = Field(default=0, ge=0)
    currency: CurrencyCode = "TRY"
    status: AppointmentStatus = "planned"
    revenue: float = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    payment_status: PaymentStatus = "paid"
    note_visibility: NoteVisibility = "public"
    note: str | None = None
    images: list[str] = Field(default_factory=list)
    skip_control_history_check: bool = False
    import_created_at: datetime | None = None


class AppointmentUpdate(BaseModel):
    patient_name: str | None = None
    phone: str | None = None
    doctor: str | None = None
    hospital: str | None = None
    appointment_type: AppointmentType | None = None
    procedure: str | None = None
    agency: str | None = None
    patient_advisor: str | None = None
    interpreter: str | None = None
    hotel: str | None = None
    transfer: str | None = None
    google_sync_source: GoogleSyncSource | None = None
    google_calendar_id: str | None = None
    google_event_id: str | None = None
    scheduled_at: datetime | None = None
    time_unknown: bool | None = None
    deposit: float | None = Field(default=None, ge=0)
    currency: CurrencyCode | None = None
    status: AppointmentStatus | None = None
    revenue: float | None = Field(default=None, ge=0)
    cost: float | None = Field(default=None, ge=0)
    payment_status: PaymentStatus | None = None
    note_visibility: NoteVisibility | None = None
    note: str | None = None
    images: list[str] | None = None


class AppointmentNoteUpdate(BaseModel):
    note: str = ""


class AppointmentImagesUpdate(BaseModel):
    images: list[str] = Field(default_factory=list)


class AppointmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    patient_name: str
    phone: str
    doctor: str
    hospital: str
    appointment_type: AppointmentType
    procedure: str
    agency: str
    patient_advisor: str
    interpreter: str
    hotel: str
    transfer: str
    google_sync_source: GoogleSyncSource = "none"
    google_calendar_id: str = ""
    google_event_id: str = ""
    scheduled_at: datetime
    time_unknown: bool
    deposit: float
    currency: CurrencyCode
    status: AppointmentStatus
    revenue: float
    cost: float
    payment_status: PaymentStatus
    note_visibility: NoteVisibility = "public"
    created_by_name: str = ""
    can_view_finance: bool = True
    can_edit_note: bool = False
    can_edit_images: bool = False
    note: str
    images: list[str] = Field(default_factory=list)
    created_at: datetime


class PatientCardOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    full_name: str
    phone: str
    operation_count: int = 0
    last_operation_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AuditLogOut(BaseModel):
    id: str
    actor_user_id: str | None = None
    actor_email: str
    actor_role: str
    action: str
    entity_type: str
    entity_id: str
    entity_label: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ClinicNotificationOut(BaseModel):
    id: str
    event: Literal["created", "updated", "cancelled"]
    entity_id: str
    entity_label: str
    actor_email: str
    actor_role: str
    appointment_type: str = ""
    appointment_status: str = ""
    created_at: datetime


class CalendarClosedDayCreate(BaseModel):
    day: date
    note: str | None = None


class CalendarClosedDayOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    day: date
    note: str
    created_by_user_id: str
    created_at: datetime


class GoogleCalendarEventOut(BaseModel):
    id: str
    status: str = ""
    summary: str = ""
    description: str | None = None
    location: str | None = None
    start: str
    end: str | None = None
    all_day: bool = False
    html_link: str | None = None
    recurring_event_id: str | None = None
    organizer_email: str | None = None
    creator_email: str | None = None


class GoogleCalendarEventsOut(BaseModel):
    calendar_id: str
    calendar_summary: str | None = None
    time_zone: str | None = None
    next_sync_token: str | None = None
    events: list[GoogleCalendarEventOut] = Field(default_factory=list)


class GoogleCalendarListItemOut(BaseModel):
    id: str
    summary: str = ""
    time_zone: str | None = None
    access_role: str | None = None
    primary: bool = False
    agency: str | None = None
    appointment_type: str | None = None
    configured: bool = False


class GoogleCalendarListOut(BaseModel):
    calendars: list[GoogleCalendarListItemOut] = Field(default_factory=list)


class GoogleCalendarExportOut(BaseModel):
    appointment_id: str
    calendar_id: str
    calendar_summary: str | None = None
    google_event_id: str
    html_link: str | None = None
    summary: str = ""
    location: str | None = None
    description: str | None = None
    start: str
    end: str | None = None


class GoogleCalendarSyncOut(BaseModel):
    scanned: int = 0
    imported_new: int = 0
    synced: int = 0
    updated: int = 0
    cancelled: int = 0
    unchanged: int = 0
    missing: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)


class GoogleCalendarSyncRangeIn(BaseModel):
    start: date
    end: date


class GoogleCalendarSyncJobStartIn(BaseModel):
    ranges: list[GoogleCalendarSyncRangeIn] = Field(default_factory=list)
    calendar_ids: list[str] = Field(default_factory=list)
    # 0 means unlimited.
    max_appointments: int = Field(default=0, ge=0)
    auto_import_new: bool = True


class GoogleCalendarSyncJobStartOut(BaseModel):
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    created_at: datetime


class GoogleCalendarSyncJobOut(BaseModel):
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    progress_message: str = ""
    total_ranges: int = 0
    processed_ranges: int = 0
    result: GoogleCalendarSyncOut | None = None
    error: str | None = None


class ProcedureCatalogItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    normalized_name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ProcedureCatalogItemCreate(BaseModel):
    name: str


class ProcedureAliasOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    raw_procedure: str
    normalized_raw_procedure: str
    canonical_procedure: str
    is_active: bool
    seen_count: int
    last_seen_at: datetime
    last_source_calendar_id: str
    last_source_calendar_summary: str
    created_at: datetime
    updated_at: datetime


class ProcedureAliasRegisterItem(BaseModel):
    raw_procedure: str
    source_calendar_id: str | None = None
    source_calendar_summary: str | None = None


class ProcedureAliasRegisterRequest(BaseModel):
    items: list[ProcedureAliasRegisterItem] = Field(default_factory=list)


class ProcedureAliasResolveRequest(BaseModel):
    canonical_procedure: str
    add_to_catalog_if_missing: bool = True
    is_active: bool = True


class SurgeryCreate(BaseModel):
    patient_name: str
    surgery_type: str
    surgeon: str
    surgery_date: date
    revenue: float = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    payment_status: PaymentStatus = "paid"
    note: str | None = None


class SurgeryUpdate(BaseModel):
    patient_name: str | None = None
    surgery_type: str | None = None
    surgeon: str | None = None
    surgery_date: date | None = None
    revenue: float | None = Field(default=None, ge=0)
    cost: float | None = Field(default=None, ge=0)
    payment_status: PaymentStatus | None = None
    note: str | None = None


class SurgeryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    patient_name: str
    surgery_type: str
    surgeon: str
    surgery_date: date
    revenue: float
    cost: float
    payment_status: PaymentStatus
    note: str
    created_at: datetime
