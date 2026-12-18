from app.api.emails import _redact_otp_codes
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app.db import Base
from app.models_platform import OutboundEmail
from app.services import email as email_service
from app.config import settings

def test_outbound_email_is_encrypted_and_statuses_are_tracked(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    monkeypatch.setattr(settings, "email_archive_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "smtp_username", "contact@vktsilksandsarees.in")
    monkeypatch.setattr(settings, "smtp_password", "mailbox-test-secret")
    monkeypatch.setattr(settings, "smtp_from_email", "contact@vktsilksandsarees.in")
    monkeypatch.setattr(email_service, "_smtp_send", lambda message: None)
    monkeypatch.setattr(email_service, "_append_sent", lambda raw, message_id: None)
    try:
        result = email_service.send_email(
            db,
            recipient="customer@example.com",
            subject="VKT test notice",
            text_body="Private order information",
            html_body="<p>Private order information</p>",
            category="notification",
            dedupe_key="test-notification-once",
        )
        row = db.get(OutboundEmail, result["id"])
        assert row.status == "sent"
        assert row.message_id.startswith("<vkt-")
        assert row.smtp_status == "sent"
        assert row.imap_status == "saved"
        assert "Private order information" not in row.encrypted_message
        raw = email_service.decrypt_message(row)
        assert b"Private order information" in raw
        duplicate = email_service.send_email(
            db, recipient="customer@example.com", subject="VKT test notice",
            text_body="Private order information", category="notification",
            dedupe_key="test-notification-once",
        )
        assert duplicate["duplicate"] is True
        assert db.query(OutboundEmail).count() == 1
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_otp_codes_are_redacted_from_dashboard_content():
    assert _redact_otp_codes("Your code is 004271 and expires soon.") == "Your code is [REDACTED] and expires soon."
    assert _redact_otp_codes("<b>004271</b> / order 1234567") == "<b>[REDACTED]</b> / order 1234567"
