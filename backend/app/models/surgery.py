import uuid
from datetime import date, datetime

from sqlalchemy import Column, Date, DateTime, Float, ForeignKey, String

from ..db.base import Base


class Surgery(Base):
    __tablename__ = "surgeries"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    patient_name = Column(String, nullable=False)
    surgery_type = Column(String, nullable=False)
    surgeon = Column(String, nullable=False)
    surgery_date = Column(Date, nullable=False, default=date.today)
    revenue = Column(Float, default=0.0, nullable=False)
    cost = Column(Float, default=0.0, nullable=False)
    payment_status = Column(String, default="paid", nullable=False)
    note = Column(String, default="", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
