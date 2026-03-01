import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, String

from ..db.base import Base


class ProcedureCatalogItem(Base):
    __tablename__ = "procedure_catalog_items"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String, nullable=False, unique=True, index=True)
    normalized_name = Column(String, nullable=False, unique=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
