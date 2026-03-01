import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, String, Text

from ..db.base import Base


class Appointment(Base):
    __tablename__ = "appointments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    patient_name = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    doctor = Column(String, nullable=False)
    hospital = Column(String, default="", nullable=False)
    appointment_type = Column(String, default="consultation", nullable=False)
    procedure = Column(String, nullable=False)
    agency = Column(String, default="", nullable=False)
    patient_advisor = Column(String, default="", nullable=False)
    interpreter = Column(String, default="", nullable=False)
    hotel = Column(String, default="", nullable=False)
    transfer = Column(String, default="", nullable=False)
    google_sync_source = Column(String, default="none", nullable=False)
    google_calendar_id = Column(String, default="", nullable=False)
    google_event_id = Column(String, default="", nullable=False)
    google_ical_uid = Column(String, default="", nullable=False)
    google_original_start = Column(String, default="", nullable=False)
    scheduled_at = Column(DateTime, nullable=False)
    time_unknown = Column(Boolean, default=False, nullable=False)
    deposit = Column(Float, default=0.0, nullable=False)
    currency = Column(String, default="TRY", nullable=False)
    status = Column(String, default="planned", nullable=False)
    revenue = Column(Float, default=0.0, nullable=False)
    cost = Column(Float, default=0.0, nullable=False)
    payment_status = Column(String, default="paid", nullable=False)
    note = Column(String, default="", nullable=False)
    note_visibility = Column(String, default="public", nullable=False)
    created_by_name = Column(String, default="", nullable=False)
    images_json = Column(Text, default="[]", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
