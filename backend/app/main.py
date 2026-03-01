from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import inspect, text
from .core.config import settings
from .core.security import hash_password
from .db.base import Base
from .db.session import engine, SessionLocal
from .models.user import User, UserRole
from .models.document import Document
from .models.chunk import Chunk
from .models.appointment import Appointment
from .models.surgery import Surgery
from .models.audit_log import AuditLog
from .models.calendar_closed_day import CalendarClosedDay
from .models.patient_card import PatientCard
from .models.procedure_catalog_item import ProcedureCatalogItem
from .models.procedure_alias import ProcedureAlias
from .api.routes import auth, admin_users, qa, docs, clinic
from .core.google_auto_sync import start_google_auto_sync, stop_google_auto_sync

app = FastAPI(title=settings.app_name)

_DEFAULT_CORS_ORIGINS = [
    "http://localhost:49822",
    "http://127.0.0.1:49822",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def _configured_cors_origins() -> list[str]:
    extra = [
        origin.strip()
        for origin in settings.cors_origins.split(",")
        if origin.strip()
    ]
    merged: list[str] = []
    for origin in [*_DEFAULT_CORS_ORIGINS, *extra]:
        if origin not in merged:
            merged.append(origin)
    return merged


app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins(),
    allow_origin_regex=(
        r"^https?://("
        r"localhost|127\.0\.0\.1|"
        r"\d{1,3}(?:\.\d{1,3}){3}"
        r")(:\d+)?$"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(admin_users.router)
app.include_router(qa.router)
app.include_router(docs.router)
app.include_router(clinic.router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.on_event("startup")
def on_startup():
    Base.metadata.create_all(bind=engine)
    _run_lightweight_migrations()
    _seed_admin()
    _sync_patient_cards()
    start_google_auto_sync()


@app.on_event("shutdown")
def on_shutdown():
    stop_google_auto_sync()


def _run_lightweight_migrations():
    inspector = inspect(engine)
    if "appointments" not in inspector.get_table_names():
        existing_columns = set()
    else:
        existing_columns = {column["name"] for column in inspector.get_columns("appointments")}

    with engine.begin() as conn:
        if existing_columns:
            if "appointment_type" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN appointment_type VARCHAR NOT NULL DEFAULT 'consultation'"
                    )
                )
            if "revenue" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN revenue FLOAT NOT NULL DEFAULT 0"
                    )
                )
            if "cost" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN cost FLOAT NOT NULL DEFAULT 0"
                    )
                )
            if "payment_status" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN payment_status VARCHAR NOT NULL DEFAULT 'paid'"
                    )
                )
            if "hospital" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN hospital VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "agency" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN agency VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "patient_advisor" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN patient_advisor VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "interpreter" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN interpreter VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "hotel" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN hotel VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "transfer" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN transfer VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "google_sync_source" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN google_sync_source VARCHAR NOT NULL DEFAULT 'none'"
                    )
                )
            if "google_calendar_id" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN google_calendar_id VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "google_event_id" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN google_event_id VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "google_ical_uid" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN google_ical_uid VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "google_original_start" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN google_original_start VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "time_unknown" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN time_unknown BOOLEAN NOT NULL DEFAULT 0"
                    )
                )
            if "currency" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN currency VARCHAR NOT NULL DEFAULT 'TRY'"
                    )
                )
            if "images_json" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]'"
                    )
                )
            if "note_visibility" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN note_visibility VARCHAR NOT NULL DEFAULT 'public'"
                    )
                )
            if "created_by_name" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE appointments "
                        "ADD COLUMN created_by_name VARCHAR NOT NULL DEFAULT ''"
                    )
                )

        if "users" in inspector.get_table_names():
            user_columns = {column["name"] for column in inspector.get_columns("users")}
            if "advisor_name" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users "
                        "ADD COLUMN advisor_name VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "doctor_name" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users "
                        "ADD COLUMN doctor_name VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            if "patient_name" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users "
                        "ADD COLUMN patient_name VARCHAR NOT NULL DEFAULT ''"
                    )
                )
            conn.execute(text("UPDATE users SET role = 'ADVISOR' WHERE role = 'USER'"))


def _seed_admin():
    db: Session = SessionLocal()
    try:
        existing = db.query(User).filter(User.email == settings.admin_email).first()
        if not existing:
            admin = User(
                email=settings.admin_email,
                hashed_password=hash_password(settings.admin_password),
                role=UserRole.SUPER_ADMIN,
            )
            db.add(admin)
            db.commit()
        elif existing.role != UserRole.SUPER_ADMIN:
            existing.role = UserRole.SUPER_ADMIN
            db.add(existing)
            db.commit()
    finally:
        db.close()


def _normalize_patient_name(value: str | None) -> str:
    compact = " ".join((value or "").strip().split())
    return compact.casefold()


def _sync_patient_cards():
    db: Session = SessionLocal()
    try:
        cards = db.query(PatientCard).all()
        cards_by_name = {card.normalized_name: card for card in cards}
        rows = (
            db.query(Appointment)
            .filter(
                Appointment.appointment_type.in_(
                    [
                        "operation",
                        "consultation",
                        "filler_botox",
                        "control",
                        "local",
                    ]
                )
            )
            .order_by(Appointment.created_at.asc())
            .all()
        )

        changed = False
        for row in rows:
            patient_name = " ".join((row.patient_name or "").strip().split())
            normalized_name = _normalize_patient_name(patient_name)
            if not normalized_name:
                continue
            card = cards_by_name.get(normalized_name)
            if card is None:
                card = PatientCard(
                    full_name=patient_name,
                    normalized_name=normalized_name,
                    phone=(row.phone or "").strip(),
                    created_by_user_id=row.user_id,
                )
                db.add(card)
                cards_by_name[normalized_name] = card
                changed = True
                continue

            updated = False
            if patient_name and card.full_name != patient_name:
                card.full_name = patient_name
                updated = True
            phone_value = (row.phone or "").strip()
            if phone_value and card.phone != phone_value:
                card.phone = phone_value
                updated = True
            if updated:
                db.add(card)
                changed = True

        if changed:
            db.commit()
    finally:
        db.close()
