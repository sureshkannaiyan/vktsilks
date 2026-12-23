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
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-that-is-long-enough-for-tests")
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



def test_vkt_email_shell_uses_current_brand_logo_and_contact_details():
    rendered = email_service._vkt_branded_email_html(
        subject="Order confirmation",
        content_html="<p>Your order is confirmed.</p>",
    )
    assert "https://vktsilksandsarees.in/assets/images/vkt-brand-logo.webp" in rendered
    assert "#2, Nawab Thottam Main Rd, Woraiyur, Tiruchirappalli, Tamil Nadu 620003" in rendered
    assert "tel:+919515518080" in rendered
    assert "+91 95155 18080" in rendered
    assert "contact@vktsilksandsarees.in" in rendered
    assert "+91 82200 33325" not in rendered
