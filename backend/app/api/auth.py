from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import User, Customer
from ..security import hash_password
from ..security import create_access_token, verify_password, get_current_user

router = APIRouter(prefix="/auth", tags=["authentication"])


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: int
    full_name: str
    email: EmailStr
    role: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


@router.post("/login", response_model=TokenOut)
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == str(payload.email).lower()))
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    token = create_access_token(user)
    return TokenOut(access_token=token, user=UserOut(
        id=user.id, full_name=user.full_name, email=user.email, role=user.role
    ))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return UserOut(id=user.id, full_name=user.full_name, email=user.email, role=user.role)


class RegisterIn(BaseModel):
    full_name: str
    email: EmailStr
    password: str = Field(min_length=8, max_length=12)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not any(c.isupper() for c in value) or not any(c.islower() for c in value) or not any(c.isdigit() for c in value) or not any(not c.isalnum() for c in value):
            raise ValueError("Password must contain uppercase, lowercase, a number and a special character.")
        return value

    phone: str | None = None


@router.post("/register", status_code=410)
def register():
    raise HTTPException(status_code=410, detail="Email OTP verification is required. Use /auth/register/request-otp and /auth/register/verify.")
