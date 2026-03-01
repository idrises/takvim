import uuid
from datetime import datetime

from sqlalchemy import Column, Date, DateTime, ForeignKey, String

from ..db.base import Base


class CalendarClosedDay(Base):
    __tablename__ = "calendar_closed_days"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    day = Column(Date, nullable=False, unique=True, index=True)
    note = Column(String, default="", nullable=False)
    created_by_user_id = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
