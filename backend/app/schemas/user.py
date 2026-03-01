from pydantic import BaseModel, EmailStr


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    role: str | None = None
    advisor_name: str | None = None
    doctor_name: str | None = None
    patient_name: str | None = None


class UserOut(BaseModel):
    id: str
    email: EmailStr
    role: str
    advisor_name: str | None = None
    doctor_name: str | None = None
    patient_name: str | None = None


class UserUpdate(BaseModel):
    role: str
    password: str | None = None
    advisor_name: str | None = None
    doctor_name: str | None = None
    patient_name: str | None = None
