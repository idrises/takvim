import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, String

from ..db.base import Base


class PatientCard(Base):
    __tablename__ = "patient_cards"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    full_name = Column(String, nullable=False)
    normalized_name = Column(String, unique=True, index=True, nullable=False)
    phone = Column(String, default="", nullable=False)
    created_by_user_id = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )
