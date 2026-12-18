"""Central outbound email delivery and encrypted archive for VKT.

SMTP delivery and IMAP Sent-folder archival are tracked independently. Message
bodies are encrypted at rest using EMAIL_ARCHIVE_KEY (Fernet).
"""
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import imaplib
import smtplib
import ssl
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..config import settings
from ..models_platform import OutboundEmail, Order, OrderItem, Customer

def _cipher() -> Fernet:
    if not settings.email_archive_key:
        raise RuntimeError("EMAIL_ARCHIVE_KEY is required to archive outbound email securely.")
    try:
        return Fernet(settings.email_archive_key.encode())
    except (ValueError, TypeError) as exc:
        raise RuntimeError("EMAIL_ARCHIVE_KEY must be a valid Fernet key.") from exc

def decrypt_message(row: OutboundEmail) -> bytes:
    try:
        return _cipher().decrypt(row.encrypted_message.encode())
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("Archived email could not be decrypted; check EMAIL_ARCHIVE_KEY.") from exc

def _smtp_send(raw: bytes, message: EmailMessage) -> None:
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=20) as server:
            server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)

def _append_sent(raw: bytes, message_id: str) -> None:
    context = ssl.create_default_context()
    with imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port, ssl_context=context) as mailbox:
        mailbox.login(settings.smtp_username, settings.smtp_password)
        folder = settings.imap_sent_folder or "Sent"
        typ, data = mailbox.select(folder)
        if typ != "OK":
            mailbox.create(folder)
            typ, data = mailbox.select(folder)
        if typ != "OK":
            raise RuntimeError("Unable to open configured IMAP Sent folder.")
        # Avoid duplicate APPEND when retrying after an uncertain network response.
        safe_id = message_id.replace('"', "")
        typ, found = mailbox.search(None, "HEADER", "Message-ID", f'"{safe_id}"')
        if typ == "OK" and found and found[0].strip():
            return
        typ, _ = mailbox.append(folder, "\\Seen", imaplib.Time2Internaldate(datetime.now(timezone.utc)), raw)
        if typ != "OK":
            raise RuntimeError("IMAP server rejected Sent-folder archive.")

def send_email(
    db: Session, *, recipient: str, subject: str, text_body: str,
    html_body: str | None = None, category: str = "notification",
    related_order_id: int | None = None, related_customer_id: int | None = None,
    dedupe_key: str | None = None, created_by: int | None = None,
) -> dict:
    if not settings.smtp_password or not settings.smtp_username or not settings.smtp_from_email:
        raise RuntimeError("VKT outbound email mailbox credentials are not configured.")
    existing = None
    if dedupe_key:
        existing = db.scalar(select(OutboundEmail).where(OutboundEmail.dedupe_key == dedupe_key))
        if existing and existing.status in {"sent", "sent_archive_pending"}:
            return {"id": existing.id, "status": existing.status, "duplicate": True}
    message = EmailMessage()
    message["From"] = f"{settings.smtp_from_name} <{settings.smtp_from_email}>"
    message["To"] = recipient
    message["Subject"] = subject
    message["Message-ID"] = existing.message_id if existing else f"<vkt-{__import__('secrets').token_hex(16)}@vktsilksandsarees.in>"
    message["Date"] = __import__("email.utils", fromlist=["formatdate"]).formatdate(localtime=False)
    message.set_content(text_body)
    if html_body:
        message.add_alternative(html_body, subtype="html")
    raw = message.as_bytes(policy=policy.SMTP)
    encrypted = _cipher().encrypt(raw).decode()
    if existing:
        row = existing
        row.recipient = recipient
        row.subject = subject[:998]
        row.category = category
        row.status = "queued"
        row.smtp_status = "pending"
        row.imap_status = "pending"
        row.encrypted_message = encrypted
        row.related_order_id = related_order_id
        row.related_customer_id = related_customer_id
        row.created_by = created_by
        row.error_message = ""
        row.sent_at = None
        row.imap_saved_at = None
    else:
        row = OutboundEmail(
            dedupe_key=dedupe_key, message_id=message["Message-ID"], recipient=recipient,
            subject=subject[:998], category=category, status="queued",
            smtp_status="pending", imap_status="pending",
            encrypted_message=encrypted,
            related_order_id=related_order_id, related_customer_id=related_customer_id,
            created_by=created_by,
        )
        db.add(row)
    db.commit()
    db.refresh(row)

