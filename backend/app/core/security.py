from datetime import datetime, timedelta, timezone
from jose import jwt
from passlib.context import CryptContext
from .config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return pwd_context.verify(password, hashed)


def create_access_token(
    subject: str,
    email: str,
    role: str,
    advisor_name: str | None = None,
    doctor_name: str | None = None,
    patient_name: str | None = None,
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expires_minutes)
    to_encode = {"sub": subject, "email": email, "role": role, "exp": expire}
    if advisor_name:
        to_encode["advisor_name"] = advisor_name
    if doctor_name:
        to_encode["doctor_name"] = doctor_name
    if patient_name:
        to_encode["patient_name"] = patient_name
    return jwt.encode(to_encode, settings.jwt_secret, algorithm=settings.jwt_algorithm)
