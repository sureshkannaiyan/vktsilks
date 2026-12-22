from email import policy
from email.parser import BytesParser
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import OutboundEmail, OutboundMessage, User, Customer, SiteSetting
from ..security import require_roles
from ..services.email import decrypt_message, retry_sent_archive, retry_delivery, send_email
from ..services.msg91 import normalize_indian_mobile
from ..services.multichannel import send_sms_campaign, send_whatsapp_template

router = APIRouter(prefix="/admin/emails", tags=["outbound-email"])

class CustomerEmailSend(BaseModel):
    customer_id: int | None = None
    customer_ids: list[int] = Field(default_factory=list, max_length=250)
    lifecycle_status: str | None = None
    source: str | None = None
    subject: str = Field(min_length=2, max_length=998)
    message: str = Field(min_length=1, max_length=12000)
    html_message: str | None = Field(default=None, max_length=30000)
    signature_id: str | None = None
    recipient_emails: list[str] = Field(default_factory=list, max_length=250)
    confirm_external_consent: bool = False
    channels: list[str] = Field(default_factory=lambda: ["email"], min_length=1, max_length=3)
    recipient_phones: list[str] = Field(default_factory=list, max_length=250)
    sms_template_id: str | None = Field(default=None, max_length=120)
    whatsapp_template_name: str | None = Field(default=None, max_length=120)
    whatsapp_language: str = Field(default="en", max_length=20)
    whatsapp_variables: list[str] = Field(default_factory=list, max_length=20)
    confirm_external_phone_consent: bool = False



class EmailSignaturePayload(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=80)
    full_name: str = Field(default="", max_length=120)
    designation: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=40)
    website: str = Field(default="", max_length=300)
    email: str = Field(default="", max_length=254)
    social_links: list[dict] = Field(default_factory=list, max_length=8)
    image_path: str = Field(default="", max_length=500)


class _SafeEmailHTML(HTMLParser):
    ALLOWED = {"p", "br", "strong", "b", "em", "i", "u", "ul", "ol", "li", "h2", "h3", "blockquote", "a"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag not in self.ALLOWED:
            return
        if tag == "a":
            href = dict(attrs).get("href", "")
            if urlparse(href).scheme in {"https", "http", "mailto", "tel"}:
                self.parts.append(f'<a href="{escape(href, quote=True)}" rel="noopener noreferrer">')
                return
        self.parts.append(f"<{tag}>")
    def handle_endtag(self, tag):
        if tag in self.ALLOWED:
            self.parts.append(f"</{tag}>")
    def handle_data(self, data):
        self.parts.append(escape(data))


def _safe_html(value: str) -> str:
    parser = _SafeEmailHTML()
    parser.feed(value or "")
    return "".join(parser.parts)


def _signature_settings(db: Session):
    return db.scalar(select(SiteSetting).where(SiteSetting.key == "email_signatures"))


@router.get("/signatures")
def list_email_signatures(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    row = _signature_settings(db)
    return row.value if row and isinstance(row.value, list) else []


@router.post("/signatures")
def save_email_signature(payload: EmailSignaturePayload, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    import secrets
    row = _signature_settings(db)
    items = list(row.value) if row and isinstance(row.value, list) else []
    item = payload.model_dump()
    item["id"] = payload.id or secrets.token_hex(8)
    if any(x.get("id") == item["id"] for x in items):
        items = [item if x.get("id") == item["id"] else x for x in items]
    else:
        items.append(item)
    if row is None:
        row = SiteSetting(key="email_signatures", value=items, updated_by=actor.id)
        db.add(row)
    else:
        row.value, row.updated_by = items, actor.id
    db.commit()
    return item


@router.delete("/signatures/{signature_id}")
def delete_email_signature(signature_id: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    row = _signature_settings(db)
    items = list(row.value) if row and isinstance(row.value, list) else []
    updated = [x for x in items if x.get("id") != signature_id]
    if len(updated) == len(items):
        raise HTTPException(status_code=404, detail="Signature not found.")
    row.value, row.updated_by = updated, actor.id
    db.commit()
    return {"deleted": True}


def _signature_html(item: dict) -> str:
    fields = []
    image_path = str(item.get("image_path") or "").strip()
    if image_path.startswith("/media/") and ".." not in image_path:
        fields.append(f'<img src="{escape(image_path, quote=True)}" alt="VKT signature logo" style="max-width:180px;max-height:90px;display:block;margin-bottom:8px" />')
    for key in ("full_name", "designation", "phone", "email"):
        value = str(item.get(key) or "").strip()
        if value:
            fields.append(f"<div>{escape(value)}</div>")
    website = str(item.get("website") or "").strip()
    if website:
        url = website if website.startswith(("https://", "http://")) else "https://" + website
        fields.append(f'<div><a href="{escape(url, quote=True)}">{escape(website)}</a></div>')
    icons = {"instagram": "◎", "facebook": "f", "youtube": "▶", "linkedin": "in", "twitter": "𝕏", "whatsapp": "◉", "pinterest": "p", "telegram": "➤"}
    socials = []
    for social in item.get("social_links", []):
        if not isinstance(social, dict):
            continue
        label = str(social.get("label") or "").strip()
        href = str(social.get("url") or "").strip()
        if label and urlparse(href).scheme in {"https", "http"}:
            glyph = next((value for key, value in icons.items() if key in label.lower()), "↗")
            socials.append(f'<a href="{escape(href, quote=True)}" aria-label="{escape(label, quote=True)}" title="{escape(label, quote=True)}" style="display:inline-block;margin-right:8px;text-decoration:none">{glyph}</a>')
    if socials:
        fields.append("<div>" + " ".join(socials) + "</div>")
    return '<div style="margin-top:20px;padding-top:12px;border-top:1px solid #ddd;font-family:Arial,sans-serif;font-size:13px;line-height:1.6">' + "".join(fields) + "</div>"

@router.get("/recipients")
def list_email_recipients(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    rows = db.scalars(select(Customer).where(Customer.communication_consent.is_(True), (Customer.email.is_not(None) | Customer.phone.is_not(None))).order_by(Customer.full_name).limit(500)).all()
    result = []
    for customer in rows:
        linked = db.get(User, customer.user_id) if customer.user_id else None
        if linked and linked.role != "customer":
            continue
        staff = db.scalar(select(User.id).where(func.lower(User.email) == func.lower(customer.email), User.role.in_(["super_admin", "admin", "staff"])))
        if not staff:
            result.append({"id": customer.id, "name": customer.full_name, "email": customer.email, "phone": customer.phone})
    return result


@router.post("/send")
def send_customer_email(payload: CustomerEmailSend, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    channels = list(dict.fromkeys(str(x).lower().strip() for x in payload.channels))
    if not channels or any(x not in {"email", "sms", "whatsapp"} for x in channels):
        raise HTTPException(status_code=422, detail="Choose Email, SMS and/or WhatsApp.")
    if "email" in channels and not payload.subject.strip():
        raise HTTPException(status_code=422, detail="Email requires a subject.")
    if ("sms" in channels or "whatsapp" in channels) and not payload.message.strip():
        raise HTTPException(status_code=422, detail="Enter a message.")
    if "whatsapp" in channels and not payload.whatsapp_template_name:
        raise HTTPException(status_code=422, detail="Enter the approved MSG91 WhatsApp template name.")
    if "whatsapp" in channels and not payload.whatsapp_language:
        raise HTTPException(status_code=422, detail="Enter the WhatsApp template language code.")

    stmt = select(Customer).where(Customer.communication_consent.is_(True))
    if payload.customer_id:
        stmt = stmt.where(Customer.id == payload.customer_id)
    elif payload.customer_ids:
        stmt = stmt.where(Customer.id.in_(payload.customer_ids))
    elif payload.lifecycle_status:
        stmt = stmt.where(Customer.lifecycle_status == payload.lifecycle_status)
    elif payload.source:
        stmt = stmt.where(Customer.source == payload.source)
    else:
        stmt = None
    customers = db.scalars(stmt.order_by(Customer.id).limit(251)).all() if stmt is not None else []
    safe = []
    for customer in customers:
        linked = db.get(User, customer.user_id) if customer.user_id else None
        if linked and linked.role != "customer":
            continue
        if customer.email:
            staff = db.scalar(select(User.id).where(func.lower(User.email) == func.lower(customer.email), User.role.in_(["super_admin", "admin", "staff"])))
            if staff:
                continue
        safe.append(customer)

    external_emails = []
    for raw in payload.recipient_emails:
        value = raw.strip().lower()
        if not value or "@" not in value or "." not in value.rsplit("@", 1)[-1] or len(value) > 254:
            raise HTTPException(status_code=422, detail=f"Invalid email address: {raw}")
        if value not in external_emails:
            external_emails.append(value)
    external_phones = []
    for raw in payload.recipient_phones:
        value = normalize_indian_mobile(raw)
        if not value:
            raise HTTPException(status_code=422, detail=f"Invalid Indian mobile number: {raw}")
        if value not in external_phones:
            external_phones.append(value)
    if external_emails and not payload.confirm_external_consent:
        raise HTTPException(status_code=422, detail="Confirm consent for manually entered email recipients.")
    if external_phones and not payload.confirm_external_phone_consent:
        raise HTTPException(status_code=422, detail="Confirm consent for manually entered SMS/WhatsApp recipients.")
    if not (payload.customer_id or payload.customer_ids or payload.lifecycle_status or payload.source or external_emails or external_phones):
        raise HTTPException(status_code=422, detail="Choose customers or enter recipient email/mobile numbers.")
    if payload.customer_id and not safe:
        raise HTTPException(status_code=400, detail="Customer not found or has not consented to marketing communication.")

    recipients = []
    by_phone = {}
    for c in safe:
        phone = normalize_indian_mobile(c.phone)
        recipients.append({"email": c.email, "phone": phone, "customer_id": c.id})
        if phone:
            by_phone[phone] = True
    for address in external_emails:
        if not any(x["email"] and x["email"].lower() == address for x in recipients):
            recipients.append({"email": address, "phone": None, "customer_id": None})
    for phone in external_phones:
        if not by_phone.get(phone):
            recipients.append({"email": None, "phone": phone, "customer_id": None})
    if len(recipients) > 250:
        raise HTTPException(status_code=422, detail="Please narrow the audience to 250 recipients or fewer.")

    signature_html = ""
    if "email" in channels and payload.signature_id:
        signature_row = _signature_settings(db)
        signatures = signature_row.value if signature_row and isinstance(signature_row.value, list) else []
        selected = next((x for x in signatures if x.get("id") == payload.signature_id), None)
        if selected is None:
            raise HTTPException(status_code=422, detail="Selected email signature was not found.")
        signature_html = _signature_html(selected)
    safe_html = _safe_html(payload.html_message) if payload.html_message else "<p>" + escape(payload.message).replace("\\n", "<br>") + "</p>"
    html_body = '<div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#292929">' + safe_html + signature_html + "</div>"

    result = {"matched": len(recipients), "channels": {}}
    for channel in channels:
        sent = failed = skipped = 0
        for recipient in recipients:
            address = recipient["email"] if channel == "email" else recipient["phone"]
            if not address:
                skipped += 1
                continue
            try:
                if channel == "email":
                    send_email(db, recipient=address, subject=payload.subject.strip(), text_body=payload.message,
                        html_body=html_body, category="marketing", related_customer_id=recipient["customer_id"], created_by=actor.id)
                    status, provider_id, template = "sent", "", ""
                elif channel == "sms":
                    outcome = send_sms_campaign(db, recipient=address, message=payload.message,
                        template_id=payload.sms_template_id, created_by=actor.id)
                    status, provider_id, template = outcome["status"], outcome.get("provider_request_id", ""), outcome.get("template_id", "")
                    if status not in {"accepted", "sent"}:
                        failed += 1
                        continue
                else:
                    outcome = send_whatsapp_template(db, recipient=address, template_name=payload.whatsapp_template_name,
                        language=payload.whatsapp_language, variables=payload.whatsapp_variables, created_by=actor.id)
                    status, provider_id, template = outcome["status"], outcome.get("provider_request_id", ""), payload.whatsapp_template_name
                    if status not in {"accepted", "sent"}:
                        failed += 1
                        continue
                sent += 1
            except Exception:
                failed += 1
                status, provider_id, template = "failed", "", ""
            if channel == "email":
                log = OutboundMessage(channel=channel, recipient=address, subject=payload.subject[:998],
                    template_id=template, status=status, provider_request_id=provider_id,
                    error_message="" if status in {"sent","accepted"} else "Provider delivery failed", created_by=actor.id)
                db.add(log)
        db.commit()
        result["channels"][channel] = {"sent": sent, "failed": failed, "skipped_no_contact": skipped}
    return result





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
