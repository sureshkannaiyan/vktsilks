from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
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
    password: str = Field(min_length=12, max_length=200)
    phone: str | None = None


@router.post("/register", status_code=201, response_model=TokenOut)
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(
        full_name=payload.full_name.strip(), email=email,
        password_hash=hash_password(payload.password), role="customer", is_active=True,
    )
    db.add(user)
    db.flush()
    customer = Customer(
        user_id=user.id, full_name=user.full_name, email=user.email,
        phone=payload.phone, source="website", communication_consent=False,
    )
    db.add(customer)
    db.commit()
    db.refresh(user)
    return TokenOut(
        access_token=create_access_token(user),
        user=UserOut(id=user.id, full_name=user.full_name, email=user.email, role=user.role),
    )
