import pytest
from pydantic import ValidationError
from app.api.auth_otp import RegisterOTPRequest, RegisterVerify, ResetVerify, _digest
from app.config import settings

def test_registration_password_length_policy():
    valid_password = "Abcd" + "123@"
    valid = RegisterOTPRequest(full_name="Test Customer", email="customer@example.com", password=valid_password)
    assert len(valid.password) == 8
    with pytest.raises(ValidationError):
        RegisterOTPRequest(full_name="Test Customer", email="customer@example.com", password="Abcdefg@")
    with pytest.raises(ValidationError):
        RegisterOTPRequest(full_name="Test Customer", email="customer@example.com", password=("Abc" + "123"))
    with pytest.raises(ValidationError):
        RegisterOTPRequest(full_name="Test Customer", email="test@example.com", password=("Abcd" + "12345678@"))

def test_reset_password_length_policy():
    with pytest.raises(ValidationError):
        ResetVerify(email="test@example.com", otp="123456", new_password="Abcdefg@")
    with pytest.raises(ValidationError):
        ResetVerify(email="test@example.com", otp="123456", new_password=("sh" + "ort"))
    with pytest.raises(ValidationError):
        ResetVerify(email="test@example.com", otp="123456", new_password=("Abcd" + "12345678@"))

def test_otp_digest_is_keyed_and_purpose_bound():
    email = "test@example.com"
    code = "012345"
    assert _digest(email, "register", code) == _digest(email, "register", code)
    assert _digest(email, "register", code) != _digest(email, "reset", code)
    assert _digest(email, "register", code) != _digest("other@example.com", "register", code)

def test_otp_is_not_stored_as_plaintext():
    digest = _digest("customer@example.com", "register", "012345")
    assert digest != "012345"
    assert len(digest) == 64


def test_payment_reconciliation_otp_has_distinct_email_purpose(monkeypatch):
    from app.api import auth_otp

    sent = []
    monkeypatch.setattr(auth_otp, "send_email", lambda db, **kwargs: sent.append(kwargs))
    auth_otp._send_otp(None, "admin@example.com", "123456", "payment_reconciliation")
    assert len(sent) == 1
    assert sent[0]["recipient"] == "admin@example.com"
    assert sent[0]["subject"] == "VKT Silks payment reconciliation verification"
    assert "authorize a COD payment reconciliation" in sent[0]["text_body"]
    assert "123456" in sent[0]["text_body"]


def test_payment_reconciliation_otp_is_purpose_bound(monkeypatch):
    from datetime import datetime, timedelta
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from app.db import Base
    from app.models_platform import EmailOTP
    from app.api import auth_otp

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            email = "admin@example.com"
            code = "123456"
            db.add(EmailOTP(
                email=email, purpose="payment_reconciliation",
                otp_digest=auth_otp._digest(email, "payment_reconciliation", code),
                expires_at=datetime.utcnow() + timedelta(minutes=10),
            ))
            db.commit()
            try:
                auth_otp._consume(db, email, "reset", code)
                assert False, "A password-reset OTP must not authorize payment reconciliation."
            except Exception as exc:
                assert getattr(exc, "status_code", None) == 400
            auth_otp._consume(db, email, "payment_reconciliation", code)
            assert db.query(EmailOTP).filter_by(email=email).one().consumed_at is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
