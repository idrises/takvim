import enum
import uuid
from sqlalchemy import Column, String, Boolean, Enum
from ..db.base import Base


class UserRole(str, enum.Enum):
    SUPER_ADMIN = "SUPER_ADMIN"
    ADMIN = "ADMIN"
    ADVISOR = "ADVISOR"
    DOCTOR = "DOCTOR"
    PATIENT = "PATIENT"
    # Legacy role value kept for backward compatibility with old rows.
    USER = "USER"


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    role = Column(Enum(UserRole), default=UserRole.ADVISOR, nullable=False)
    advisor_name = Column(String, default="", nullable=False)
    doctor_name = Column(String, default="", nullable=False)
    patient_name = Column(String, default="", nullable=False)
    is_active = Column(Boolean, default=True)
