from datetime import datetime, timedelta
import hashlib, hmac, secrets
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..config import settings
from ..db import get_db
from ..models_platform import User, Customer, EmailOTP
from ..services.email import send_email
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

def _send_otp(db: Session, email: str, code: str, purpose: str) -> None:
    action = "complete your account creation" if purpose == "register" else "reset your password"
    subject = "Verify your VKT Silks account" if purpose == "register" else "VKT Silks password reset"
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


