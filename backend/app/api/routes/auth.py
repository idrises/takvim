from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from ...core.deps import get_db
from ...core.security import verify_password, create_access_token
from ...models.user import User
from ...schemas.auth import LoginRequest, TokenResponse, TokenUser

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email).first()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    token = create_access_token(
        subject=user.id,
        email=user.email,
        role=user.role.value,
        advisor_name=(user.advisor_name or "").strip() or None,
        doctor_name=(user.doctor_name or "").strip() or None,
        patient_name=(user.patient_name or "").strip() or None,
    )
    return TokenResponse(
        access_token=token,
        user=TokenUser(
            id=user.id,
            email=user.email,
            role=user.role.value,
            advisor_name=(user.advisor_name or "").strip() or None,
            doctor_name=(user.doctor_name or "").strip() or None,
            patient_name=(user.patient_name or "").strip() or None,
        ),
    )


@router.post("/logout", status_code=204)
def logout():
    return None
