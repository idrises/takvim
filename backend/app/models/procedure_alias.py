import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String

from ..db.base import Base


class ProcedureAlias(Base):
    __tablename__ = "procedure_aliases"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    raw_procedure = Column(String, nullable=False)
    normalized_raw_procedure = Column(String, nullable=False, unique=True, index=True)
    canonical_procedure = Column(String, nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    seen_count = Column(Integer, nullable=False, default=0)
    last_seen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_source_calendar_id = Column(String, nullable=False, default="")
    last_source_calendar_summary = Column(String, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
