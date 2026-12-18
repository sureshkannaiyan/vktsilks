from email import policy
from email.parser import BytesParser
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import OutboundEmail, User
from ..security import require_roles
from ..services.email import decrypt_message, retry_sent_archive, retry_delivery

router = APIRouter(prefix="/admin/emails", tags=["outbound-email"])

@router.get("")
def list_outbound_emails(
    category: str | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(OutboundEmail).order_by(OutboundEmail.created_at.desc())
    count_stmt = select(func.count(OutboundEmail.id))
    if category:
        stmt = stmt.where(OutboundEmail.category == category)
        count_stmt = count_stmt.where(OutboundEmail.category == category)
    if status:
        stmt = stmt.where(OutboundEmail.status == status)
        count_stmt = count_stmt.where(OutboundEmail.status == status)
    total = db.scalar(count_stmt) or 0
    rows = db.scalars(stmt.offset(offset).limit(limit)).all()
    return {
        "total": total,
        "items": [{
            "id": row.id, "recipient": row.recipient, "subject": row.subject,
            "category": row.category, "status": row.status,
            "smtp_status": row.smtp_status, "imap_status": row.imap_status,
            "message_id": row.message_id, "related_order_id": row.related_order_id,
            "created_at": row.created_at, "sent_at": row.sent_at,
            "imap_saved_at": row.imap_saved_at, "error_message": row.error_message,
        } for row in rows],
    }

@router.get("/{email_id}")
def get_outbound_email(
    email_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    row = db.get(OutboundEmail, email_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Email record not found.")
    try:
        message = BytesParser(policy=policy.default).parsebytes(decrypt_message(row))
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Email archive key is unavailable or invalid.")
    text_body = ""
    html_body = ""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and not text_body:
                text_body = part.get_content()
            elif part.get_content_type() == "text/html" and not html_body:
                html_body = part.get_content()
    else:
        text_body = message.get_content()
    if row.category == "otp":
        # OTP messages remain archived encrypted, but the dashboard never reveals live codes.
        import re
        text_body = re.sub(r"(?<![0-9])[0-9]{6}(?![0-9])", "[REDACTED]", text_body)
        html_body = re.sub(r"(?<![0-9])[0-9]{6}(?![0-9])", "[REDACTED]", html_body)
    return {
        "id": row.id, "recipient": row.recipient, "subject": row.subject,
        "category": row.category, "status": row.status,
        "text_body": text_body, "html_body": html_body,
        "created_at": row.created_at, "sent_at": row.sent_at,
        "smtp_status": row.smtp_status, "imap_status": row.imap_status,
        "error_message": row.error_message,
    }

@router.post("/{email_id}/retry-send")
def retry_outbound_email_delivery(
    email_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    row = db.get(OutboundEmail, email_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Email record not found.")
    try:
        return retry_delivery(db, row)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to retry this email delivery.") from exc


@router.post("/{email_id}/retry-sent-sync")
def retry_email_sent_sync(
    email_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    row = db.get(OutboundEmail, email_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Email record not found.")
    try:
        return retry_sent_archive(db, row)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to save this message to the mailbox Sent folder.") from exc
