from datetime import datetime, timedelta
import hashlib, hmac, secrets, smtplib, ssl
from email.message import EmailMessage
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..config import settings
from ..db import get_db
from ..models_platform import User, Customer, EmailOTP
from ..security import hash_password, create_access_token
from .auth import TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["authentication"])
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_SECONDS = 60

def _digest(email: str, purpose: str, code: str) -> str:
    key = settings.jwt_secret.encode()
    return hmac.new(key, f"{email}:{purpose}:{code}".encode(), hashlib.sha256).hexdigest()

def _fingerprint(request: Request) -> str | None:
    # Store only a keyed digest of the network address, never the raw address.
    ip = request.client.host if request.client else ""
    if not ip: return None
    return hmac.new(settings.jwt_secret.encode(), ip.encode(), hashlib.sha256).hexdigest()

def _send_otp(email: str, code: str, purpose: str) -> None:
    if not all([settings.smtp_host, settings.smtp_from_email]):
        raise HTTPException(status_code=503, detail="Email verification is temporarily unavailable.")
    msg = EmailMessage()
    msg["Subject"] = "Verify your VKT Silks account" if purpose == "register" else "VKT Silks password reset"
    msg["From"] = f"{settings.smtp_from_name} <{settings.smtp_from_email}>"
    msg["To"] = email
    action = "complete your account creation" if purpose == "register" else "reset your password"
    msg.set_content(f"Your VKT Silks verification code is {code}. Use it to {action}. It expires in {OTP_TTL_MINUTES} minutes. If you did not request this, ignore this email.")
    context = ssl.create_default_context()
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=15) as server:
                if settings.smtp_username: server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                server.ehlo()
                if settings.smtp_use_tls: server.starttls(context=context); server.ehlo()
                if settings.smtp_username: server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
    except (OSError, smtplib.SMTPException):
        raise HTTPException(status_code=503, detail="Unable to send verification email right now.")

class RegisterOTPRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr
    password: str = Field(min_length=8, max_length=12)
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
        email=email,
        purpose=purpose,
        otp_digest=_digest(email, purpose, code),
        expires_at=now + timedelta(minutes=OTP_TTL_MINUTES),
        request_fingerprint=fingerprint,
    )
    db.add(row)
    db.commit()
    try:
        _send_otp(email, code, purpose)
    except Exception:
        db.delete(row)
        db.commit()
        raise
    return {"message": "If the address is eligible, a verification code has been sent.", "expires_in_seconds": OTP_TTL_MINUTES * 60}


def _consume(db: Session, email: str, purpose: str, code: str):
    now=datetime.utcnow()
    row=db.scalar(select(EmailOTP).where(EmailOTP.email==email,EmailOTP.purpose==purpose,
        EmailOTP.consumed_at.is_(None)).order_by(EmailOTP.created_at.desc()).with_for_update().limit(1))
    if row is None or row.expires_at < now or row.attempts >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=400,detail="The verification code is invalid or expired.")
    row.attempts += 1
    if not hmac.compare_digest(row.otp_digest,_digest(email,purpose,code)):
        db.commit()
        raise HTTPException(status_code=400,detail="The verification code is invalid or expired.")
    row.consumed_at=now
    db.flush()
    return row

@router.post("/register/request-otp")
def request_registration_otp(payload:RegisterOTPRequest, request:Request, db:Session=Depends(get_db)):
    email=str(payload.email).lower()
    if db.scalar(select(User.id).where(User.email==email)):
        # Same response shape to avoid account enumeration.
        return {"message":"If the address is eligible, a verification code has been sent.","expires_in_seconds":OTP_TTL_MINUTES*60}
    return _issue(db,email,"register",request)

@router.post("/register/verify",response_model=TokenOut)
def verify_registration(payload:RegisterVerify,db:Session=Depends(get_db)):
    email=str(payload.email).lower()
    if db.scalar(select(User.id).where(User.email==email)):
        raise HTTPException(status_code=409,detail="Unable to create this account. Please sign in or reset your password.")
    _consume(db,email,"register",payload.otp)
    user=User(full_name=payload.full_name.strip(),email=email,password_hash=hash_password(payload.password),role="customer",is_active=True)
    db.add(user);db.flush()
    db.add(Customer(user_id=user.id,full_name=user.full_name,email=email,phone=payload.phone,source="website",communication_consent=False))
    db.commit();db.refresh(user)
    return TokenOut(access_token=create_access_token(user),user=UserOut(id=user.id,full_name=user.full_name,email=user.email,role=user.role))

@router.post("/password/forgot")
def forgot_password(payload:EmailRequest,request:Request,db:Session=Depends(get_db)):
    email=str(payload.email).lower()
    user=db.scalar(select(User.id).where(User.email==email,User.is_active.is_(True)))
    if user is not None: _issue(db,email,"reset",request)
    return {"message":"If an active account exists for this address, a verification code has been sent.","expires_in_seconds":OTP_TTL_MINUTES*60}

@router.post("/password/reset")
def reset_password(payload:ResetVerify,db:Session=Depends(get_db)):
    email=str(payload.email).lower()
    _consume(db,email,"reset",payload.otp)
    user=db.scalar(select(User).where(User.email==email,User.is_active.is_(True)))
    if user is None: raise HTTPException(status_code=400,detail="The verification code is invalid or expired.")
    user.password_hash=hash_password(payload.new_password)
    db.commit()
    return {"message":"Password updated. You can now sign in."}
