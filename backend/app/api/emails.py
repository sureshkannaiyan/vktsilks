from email import policy
from email.parser import BytesParser
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import OutboundEmail, User, Customer
from ..security import require_roles
from ..services.email import decrypt_message, retry_sent_archive, retry_delivery, send_email

router = APIRouter(prefix="/admin/emails", tags=["outbound-email"])

class CustomerEmailSend(BaseModel):
    customer_id: int | None = None
    lifecycle_status: str | None = None
    source: str | None = None
    subject: str = Field(min_length=2, max_length=998)
    message: str = Field(min_length=1, max_length=12000)
    recipient_emails: list[str] = Field(default_factory=list, max_length=250)
    confirm_external_consent: bool = False


@router.get("/recipients")
def list_email_recipients(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    rows = db.scalars(select(Customer).where(Customer.communication_consent.is_(True), Customer.email.is_not(None)).order_by(Customer.full_name).limit(500)).all()
    result = []
    for customer in rows:
        linked = db.get(User, customer.user_id) if customer.user_id else None
        if linked and linked.role != "customer":
            continue
        staff = db.scalar(select(User.id).where(func.lower(User.email) == func.lower(customer.email), User.role.in_(["super_admin", "admin", "staff"])))
        if not staff:
            result.append({"id": customer.id, "name": customer.full_name, "email": customer.email})
    return result


@router.post("/send")
def send_customer_email(payload: CustomerEmailSend, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    stmt = select(Customer).where(Customer.communication_consent.is_(True), Customer.email.is_not(None))
    if payload.customer_id:
        stmt = stmt.where(Customer.id == payload.customer_id)
    else:
        if payload.lifecycle_status:
            stmt = stmt.where(Customer.lifecycle_status == payload.lifecycle_status)
        if payload.source:
            stmt = stmt.where(Customer.source == payload.source)
    recipients = db.scalars(stmt.order_by(Customer.id).limit(251)).all()
    safe = []
    for customer in recipients:
        linked = db.get(User, customer.user_id) if customer.user_id else None
        if linked and linked.role != "customer":
            continue
        staff = db.scalar(select(User.id).where(func.lower(User.email) == func.lower(customer.email), User.role.in_(["super_admin", "admin", "staff"])))
        if not staff:
            safe.append(customer)
    if not payload.customer_id and not (payload.lifecycle_status or payload.source):
        safe = []
    external = []
    for raw in payload.recipient_emails:
        value = raw.strip().lower()
        if not value or "@" not in value or "." not in value.rsplit("@", 1)[-1] or len(value) > 254:
            raise HTTPException(status_code=422, detail=f"Invalid email address: {raw}")
        if value not in external:
            external.append(value)
    if external and not payload.confirm_external_consent:
        raise HTTPException(status_code=422, detail="Confirm that every manually entered or imported recipient has consented to receive these emails.")
    if payload.customer_id and not safe and not external:
        raise HTTPException(status_code=400, detail="Customer not found, has no email address, or has not consented to marketing emails.")
    if not payload.customer_id and not (payload.lifecycle_status or payload.source) and not external:
        raise HTTPException(status_code=422, detail="Choose a customer filter or provide recipient email addresses.")
    recipients = [(c.email, c.id) for c in safe]
    existing = {address.lower() for address, _ in recipients}
    recipients.extend((address, None) for address in external if address not in existing)
    if len(recipients) > 250:
        raise HTTPException(status_code=422, detail="Please narrow the audience to 250 recipients or fewer.")
    sent = failed = 0
    for address, customer_id in recipients:
        try:
            send_email(db, recipient=address, subject=payload.subject.strip(), text_body=payload.message, category="marketing", related_customer_id=customer_id, created_by=actor.id)
            sent += 1
        except Exception:
            failed += 1
    return {"matched": len(recipients), "sent": sent, "failed": failed}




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
        text_body = re.sub(r"(?<!\d)\d{6}(?!\d)", "[REDACTED]", text_body)
        html_body = re.sub(r"(?<!\d)\d{6}(?!\d)", "[REDACTED]", html_body)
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
