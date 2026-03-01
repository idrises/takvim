import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from ...core.deps import get_db, require_super_admin
from ...core.security import hash_password
from ...models.user import User, UserRole
from ...schemas.user import UserCreate, UserOut, UserUpdate

router = APIRouter(prefix="/admin/users", tags=["admin"])


def _default_advisor_name(email: str) -> str:
    local_part = email.split("@", 1)[0]
    normalized = re.sub(r"[._-]+", " ", local_part).strip()
    if not normalized:
        return ""
    return " ".join(part.capitalize() for part in normalized.split())


def _parse_user_role(value: str | None) -> UserRole:
    raw = (value or "ADVISOR").strip().upper()
    aliases = {
        "SUPERADMIN": UserRole.SUPER_ADMIN,
        "SUPER_ADMIN": UserRole.SUPER_ADMIN,
        "ADMIN": UserRole.ADMIN,
        "ADVISOR": UserRole.ADVISOR,
        "DANISMAN": UserRole.ADVISOR,
        "CONSULTANT": UserRole.ADVISOR,
        "DOCTOR": UserRole.DOCTOR,
        "DOKTOR": UserRole.DOCTOR,
        "PATIENT": UserRole.PATIENT,
        "HASTA": UserRole.PATIENT,
        "KULLANICI": UserRole.PATIENT,
        "USER": UserRole.ADVISOR,
    }
    role = aliases.get(raw)
    if role is None:
        raise HTTPException(status_code=400, detail="Invalid role")
    return role


def _clean_text(value: str | None) -> str:
    return (value or "").strip()


@router.post("", response_model=UserOut, dependencies=[Depends(require_super_admin)])
def create_user(payload: UserCreate, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.email == payload.email).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email already exists")
    role = _parse_user_role(payload.role)
    default_name = _default_advisor_name(payload.email)

    advisor_name = _clean_text(payload.advisor_name)
    doctor_name = _clean_text(payload.doctor_name)
    patient_name = _clean_text(payload.patient_name)

    if role in {UserRole.ADMIN, UserRole.ADVISOR} and not advisor_name:
        advisor_name = default_name
    if role == UserRole.DOCTOR and not doctor_name:
        doctor_name = default_name
    if role == UserRole.PATIENT and not patient_name:
        patient_name = default_name

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        role=role,
        advisor_name=advisor_name,
        doctor_name=doctor_name,
        patient_name=patient_name,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role.value,
        advisor_name=(user.advisor_name or "").strip() or None,
        doctor_name=(user.doctor_name or "").strip() or None,
        patient_name=(user.patient_name or "").strip() or None,
    )


@router.get("", response_model=list[UserOut], dependencies=[Depends(require_super_admin)])
def list_users(db: Session = Depends(get_db)):
    users = db.query(User).all()
    return [
        UserOut(
            id=u.id,
            email=u.email,
            role=u.role.value,
            advisor_name=(u.advisor_name or "").strip() or None,
            doctor_name=(u.doctor_name or "").strip() or None,
            patient_name=(u.patient_name or "").strip() or None,
        )
        for u in users
    ]


@router.patch("/{user_id}", response_model=UserOut, dependencies=[Depends(require_super_admin)])
def update_user(user_id: str, payload: UserUpdate, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    role = _parse_user_role(payload.role)
    default_name = _default_advisor_name(user.email)
    current_advisor = (user.advisor_name or "").strip()
    current_doctor = (user.doctor_name or "").strip()
    current_patient = (user.patient_name or "").strip()

    advisor_name = _clean_text(payload.advisor_name)
    doctor_name = _clean_text(payload.doctor_name)
    patient_name = _clean_text(payload.patient_name)

    if role in {UserRole.ADMIN, UserRole.ADVISOR}:
        advisor_name = advisor_name or current_advisor or default_name
        doctor_name = ""
        patient_name = ""
    elif role == UserRole.DOCTOR:
        doctor_name = doctor_name or current_doctor or default_name
        advisor_name = ""
        patient_name = ""
    elif role == UserRole.PATIENT:
        patient_name = patient_name or current_patient or default_name
        advisor_name = ""
        doctor_name = ""
    else:
        advisor_name = ""
        doctor_name = ""
        patient_name = ""

    user.role = role
    new_password = (payload.password or "").strip()
    if new_password:
        if len(new_password) < 6:
            raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
        user.hashed_password = hash_password(new_password)
    user.advisor_name = advisor_name
    user.doctor_name = doctor_name
    user.patient_name = patient_name
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role.value,
        advisor_name=(user.advisor_name or "").strip() or None,
        doctor_name=(user.doctor_name or "").strip() or None,
        patient_name=(user.patient_name or "").strip() or None,
    )


@router.delete("/{user_id}", status_code=204, dependencies=[Depends(require_super_admin)])
def delete_user(user_id: str, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    db.delete(user)
    db.commit()
    return None
