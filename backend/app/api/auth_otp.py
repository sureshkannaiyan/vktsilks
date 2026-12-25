from datetime import datetime, timedelta
import hashlib
import hmac
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models_platform import User, Customer, EmailOTP
from ..security import hash_password, create_access_token, require_roles
from ..services.email import send_email
from .auth import TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["authentication"])
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_SECONDS = 90


def _validate_password_strength(value: str) -> str:
    if not 8 <= len(value) <= 12:
        raise ValueError("Password must be 8–12 characters long.")
    if not any(char.isupper() for char in value):
        raise ValueError("Password must contain at least one uppercase letter.")
    if not any(char.islower() for char in value):
        raise ValueError("Password must contain at least one lowercase letter.")
    if not any(char.isdigit() for char in value):
        raise ValueError("Password must contain at least one number.")
    if not any(not char.isalnum() for char in value):
        raise ValueError("Password must contain at least one special character.")
    return value


def _digest(email: str, purpose: str, code: str) -> str:
    key = settings.jwt_secret.encode()
    return hmac.new(key, f"{email}:{purpose}:{code}".encode(), hashlib.sha256).hexdigest()


def _fingerprint(request: Request) -> str | None:
    # Persist only a keyed digest of the network address, never the raw address.
    ip = request.client.host if request.client else ""
    if not ip:
        return None
    return hmac.new(settings.jwt_secret.encode(), ip.encode(), hashlib.sha256).hexdigest()


def _send_otp(db: Session, email: str, code: str, purpose: str) -> None:
    if purpose == "register":
        action, subject = "complete your account creation", "Verify your VKT Silks account"
    elif purpose == "payment_reconciliation":
        action, subject = "authorize a COD payment reconciliation", "VKT Silks payment reconciliation verification"
    elif purpose == "refund":
        action, subject = "authorize a Razorpay refund", "VKT Silks refund authorization"
    else:
        action, subject = "reset your password", "VKT Silks password reset"
    text_body = (
        f"Your VKT Silks verification code is {code}. "
        f"Use it to {action}. It expires in {OTP_TTL_MINUTES} minutes. "
        "If you did not request this, ignore this email."
    )
    html_body = (
        "<html><body style='font-family:Arial,sans-serif;color:#19314a'>"
        "<h2>VKT Silks &amp; Sarees</h2>"
        f"<p>Your verification code is <strong style='font-size:26px;letter-spacing:5px'>{code}</strong></p>"
        f"<p>Use this code to {action}. It expires in {OTP_TTL_MINUTES} minutes.</p>"
        "<p>If you did not request this, please ignore this email.</p></body></html>"
    )
    try:
        send_email(db, recipient=email, subject=subject, text_body=text_body,
                   html_body=html_body, category="otp")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to send verification email right now.") from exc


class RegisterOTPRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr
    password: str = Field(min_length=8, max_length=12)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return _validate_password_strength(value)

    phone: str | None = Field(default=None, max_length=30)


class EmailRequest(BaseModel):
    email: EmailStr


class OTPVerify(BaseModel):
    email: EmailStr
    otp: str = Field(pattern=r"^[0-9]{6}$")


class RegisterVerify(RegisterOTPRequest):
    otp: str = Field(pattern=r"^[0-9]{6}$")


class ResetVerify(OTPVerify):
    new_password: str = Field(min_length=8, max_length=12)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return _validate_password_strength(value)


def _issue(db: Session, email: str, purpose: str, request: Request):
    now = datetime.utcnow()
    db.query(EmailOTP).filter(
        EmailOTP.expires_at < now - timedelta(days=1)
    ).delete(synchronize_session=False)
    recent = db.scalar(select(func.count(EmailOTP.id)).where(
        EmailOTP.email == email,
        EmailOTP.purpose == purpose,
        EmailOTP.created_at >= now - timedelta(hours=1)
    )) or 0
    latest = db.scalar(select(EmailOTP).where(
        EmailOTP.email == email,
        EmailOTP.purpose == purpose,
        EmailOTP.consumed_at.is_(None)
    ).order_by(EmailOTP.created_at.desc()).limit(1))
    if latest and (now - latest.created_at).total_seconds() < OTP_RESEND_SECONDS:
        raise HTTPException(status_code=429, detail="Please wait before requesting another code.")
    if recent >= 5:
        raise HTTPException(status_code=429, detail="Too many verification requests. Try again later.")
    fingerprint = _fingerprint(request)
    if fingerprint:
        ip_recent = db.scalar(select(func.count(EmailOTP.id)).where(
            EmailOTP.request_fingerprint == fingerprint,
            EmailOTP.created_at >= now - timedelta(hours=1)
        )) or 0
        if ip_recent >= 20:
            raise HTTPException(status_code=429, detail="Too many verification requests. Try again later.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    row = EmailOTP(
        email=email, purpose=purpose,
        otp_digest=_digest(email, purpose, code),
        expires_at=now + timedelta(minutes=OTP_TTL_MINUTES),
        request_fingerprint=fingerprint,
    )
    db.add(row)
    db.commit()
    try:
        _send_otp(db, email, code, purpose)
    except Exception:
        db.delete(row)
        db.commit()
        raise
    return {
        "message": "If the address is eligible, a verification code has been sent.",
        "expires_in_seconds": OTP_TTL_MINUTES * 60,
    }


def _consume(db: Session, email: str, purpose: str, code: str):
    now = datetime.utcnow()
    row = db.scalar(select(EmailOTP).where(
        EmailOTP.email == email,
        EmailOTP.purpose == purpose,
        EmailOTP.consumed_at.is_(None)
    ).order_by(EmailOTP.created_at.desc()).with_for_update().limit(1))
    if row is None or row.expires_at < now or row.attempts >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=400, detail="The verification code is invalid or expired.")
    row.attempts += 1
    if not hmac.compare_digest(row.otp_digest, _digest(email, purpose, code)):
        db.commit()
        raise HTTPException(status_code=400, detail="The verification code is invalid or expired.")
    row.consumed_at = now
    db.flush()
    return row


@router.post("/register/request-otp")
def request_registration_otp(
    payload: RegisterOTPRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    email = str(payload.email).lower()
    if db.scalar(select(User.id).where(User.email == email)):
        return {
            "message": "If the address is eligible, a verification code has been sent.",
            "expires_in_seconds": OTP_TTL_MINUTES * 60,
        }
    return _issue(db, email, "register", request)


@router.post("/register/verify", response_model=TokenOut)
def verify_registration(payload: RegisterVerify, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Unable to create this account. Please sign in or reset your password.")
    _consume(db, email, "register", payload.otp)
    user = User(
        full_name=payload.full_name.strip(), email=email,
        password_hash=hash_password(payload.password), role="customer", is_active=True,
    )
    db.add(user)
    db.flush()
    db.add(Customer(
        user_id=user.id, full_name=user.full_name, email=email,
        phone=payload.phone, source="website", communication_consent=False,
    ))
    db.commit()
    db.refresh(user)
    return TokenOut(
        access_token=create_access_token(user),
        user=UserOut(id=user.id, full_name=user.full_name, email=user.email, role=user.role),
    )


@router.post("/password/forgot")
def forgot_password(payload: EmailRequest, request: Request, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    user = db.scalar(select(User.id).where(User.email == email, User.is_active.is_(True)))
    if user is not None:
        _issue(db, email, "reset", request)
    return {
        "message": "If an active account exists for this address, a verification code has been sent.",
        "expires_in_seconds": OTP_TTL_MINUTES * 60,
    }


@router.post("/password/reset")
def reset_password(payload: ResetVerify, db: Session = Depends(get_db)):
    email = str(payload.email).lower()
    _consume(db, email, "reset", payload.otp)
    user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if user is None:
        raise HTTPException(status_code=400, detail="The verification code is invalid or expired.")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"message": "Password updated. You can now sign in."}


@router.post("/refunds/request-otp")
def request_refund_authorization_otp(
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Send a short-lived email OTP to the signed-in administrator authorizing a refund."""
    return _issue(db, actor.email.lower(), "refund", request)
