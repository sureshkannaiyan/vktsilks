"""Central outbound email delivery and encrypted archive for VKT.

SMTP delivery and IMAP Sent-folder archival are tracked independently. Message
bodies are encrypted at rest using a Fernet key derived from the existing
JWT_SECRET with domain separation; no additional archive secret is required.
"""
from datetime import datetime, timezone
from decimal import Decimal
from email import policy
from email.message import EmailMessage
from email.utils import formatdate
import base64
import hashlib
import html
import re
import imaplib
import logging
import secrets
import smtplib
import ssl

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Product, ProductColourMedia
from ..models_platform import OutboundEmail, Order, OrderItem, Customer

logger = logging.getLogger(__name__)


def _cipher() -> Fernet:
    secret = settings.jwt_secret
    if not secret or secret == "local-development-only-change-me-32-bytes":
        raise RuntimeError("Set a strong production JWT_SECRET before using encrypted email archives.")
    # Domain-separated derivation keeps the archive key distinct from JWT signing use.
    key_material = hashlib.sha256(b"vkt-outbound-email-archive-v1:" + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key_material))


def decrypt_message(row: OutboundEmail) -> bytes:
    try:
        return _cipher().decrypt(row.encrypted_message.encode())
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("Archived email could not be decrypted; verify that JWT_SECRET has not changed.") from exc


def _smtp_send(message: EmailMessage) -> None:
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
        typ, _ = mailbox.select(folder)
        if typ != "OK":
            mailbox.create(folder)
            typ, _ = mailbox.select(folder)
        if typ != "OK":
            raise RuntimeError("Unable to open configured IMAP Sent folder.")
        safe_id = message_id.replace('"', "")
        typ, found = mailbox.search(None, "HEADER", "Message-ID", f'"{safe_id}"')
        if typ == "OK" and found and found[0].strip():
            return
        typ, _ = mailbox.append(
            folder, "\\Seen", imaplib.Time2Internaldate(datetime.now(timezone.utc)), raw
        )
        if typ != "OK":
            raise RuntimeError("IMAP server rejected Sent-folder archive.")



def _email_content_fragment(value: str) -> str:
    """Extract the body fragment from legacy full-document templates before wrapping."""
    match = re.search(r"<body\b[^>]*>(.*?)</body\s*>", value or "", flags=re.IGNORECASE | re.DOTALL)
    return match.group(1) if match else (value or "")


def _vkt_branded_email_html(*, subject: str, content_html: str, include_logo: bool = True) -> str:
    """Wrap every transactional/customer HTML email in the responsive VKT brand shell."""
    safe_subject = html.escape(subject)
    logo_url = "https://vktsilksandsarees.in/assets/images/vkt-brand-logo.webp"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{safe_subject}</title></head>"
        "<body style='margin:0;padding:0;background:#f7f0e5;font-family:Arial,Helvetica,sans-serif;color:#342433;'>"
        "<table role='presentation' width='100%' cellspacing='0' cellpadding='0' border='0' "
        "style='background:#f7f0e5;padding:26px 10px;'><tr><td align='center'>"
        "<table role='presentation' width='600' cellspacing='0' cellpadding='0' border='0' "
        "style='width:100%;max-width:600px;background:#fffdf8;border:1px solid #eadbc4;border-radius:16px;overflow:hidden;'>"
        "<tr><td align='center' style='padding:22px 24px;background:#fffdf8;'>"
        + (f"<img src='{logo_url}' width='190' alt='VKT Silks &amp; Sarees' "
           "style='display:block;width:190px;max-width:70%;height:auto;border:0;background-color:transparent;margin:0 auto 10px;'>" if include_logo else "")
        + "<div style='font-family:Georgia,serif;font-size:22px;font-weight:bold;color:#4a1732;'>VKT Silks &amp; Sarees</div>"
        "<div style='font-size:12px;letter-spacing:1px;color:#8b1748;margin-top:5px;'>TRADITION IN EVERY THREAD</div>"
        "</td></tr>"
        "<tr><td style='padding:30px 28px;font-size:15px;line-height:1.7;color:#3e3440;'>"
        f"<h1 style='margin:0 0 20px;font-family:Georgia,serif;font-size:23px;line-height:1.25;color:#71183f;'>{safe_subject}</h1>"
        f"{content_html}"
        "</td></tr>"
        "<tr><td style='padding:22px 24px;background:#4a1732;color:#f8ead8;text-align:center;font-size:12px;line-height:1.7;'>"
        "<strong style='font-family:Georgia,serif;font-size:16px;color:#fff7e9;'>VKT Silks &amp; Sarees</strong><br>"
        "#2, Nawab Thottam Main Rd, Woraiyur, Tiruchirappalli, Tamil Nadu 620003<br>"
        "Customer Support: <a href='tel:+919515518080' style='color:#f5d18b;text-decoration:none;'>+91 95155 18080</a>"
        " &nbsp;|&nbsp; <a href='mailto:contact@vktsilksandsarees.in' style='color:#f5d18b;text-decoration:none;'>contact@vktsilksandsarees.in</a><br>"
        "<a href='https://vktsilksandsarees.in' style='color:#f5d18b;text-decoration:none;'>vktsilksandsarees.in</a>"
        "<div style='margin-top:12px;color:#d9c1b0;font-size:11px;'>You are receiving this message because it relates to your VKT account, order or support request.</div>"
        "</td></tr></table></td></tr></table></body></html>"
    )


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
    message["Message-ID"] = existing.message_id if existing else f"<vkt-{secrets.token_hex(16)}@vktsilksandsarees.in>"
    message["Date"] = formatdate(localtime=False)
    message.set_content(text_body)
    include_logo = category not in {"order", "invoice"}
    if html_body:
        message.add_alternative(_vkt_branded_email_html(subject=subject, content_html=_email_content_fragment(html_body), include_logo=include_logo), subtype="html")
    else:
        message.add_alternative(_vkt_branded_email_html(subject=subject, content_html='<p style="margin:0;white-space:pre-line">' + html.escape(text_body) + "</p>", include_logo=include_logo), subtype="html")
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
            dedupe_key=dedupe_key, message_id=message["Message-ID"],
            recipient=recipient, subject=subject[:998], category=category,
            status="queued", smtp_status="pending", imap_status="pending",
            encrypted_message=encrypted, related_order_id=related_order_id,
            related_customer_id=related_customer_id, created_by=created_by,
        )
        db.add(row)
    db.commit()
    db.refresh(row)

    try:
        _smtp_send(message)
        row.smtp_status = "sent"
        row.sent_at = datetime.utcnow()
        row.status = "sent_archive_pending"
        db.commit()
    except Exception as exc:
        row.smtp_status = "failed"
        row.status = "failed"
        row.error_message = f"SMTP delivery failed: {type(exc).__name__}"[:500]
        db.commit()
        raise RuntimeError("Email could not be delivered through the configured mailbox.") from exc

    try:
        _append_sent(raw, row.message_id)
        row.imap_status = "saved"
        row.imap_saved_at = datetime.utcnow()
        row.status = "sent"
        row.error_message = ""
    except Exception as exc:
        row.imap_status = "pending"
        row.status = "sent_archive_pending"
        row.error_message = f"SMTP sent; IMAP Sent-folder save pending: {type(exc).__name__}"[:500]
    db.commit()
    return {"id": row.id, "status": row.status, "message_id": row.message_id}


def retry_delivery(db: Session, row: OutboundEmail) -> dict:
    if row.smtp_status != "failed":
        raise ValueError("Only failed SMTP deliveries can be retried.")
    raw = decrypt_message(row)
    context = ssl.create_default_context()
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=20) as server:
                server.login(settings.smtp_username, settings.smtp_password)
                refused = server.sendmail(settings.smtp_from_email, [row.recipient], raw)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(settings.smtp_username, settings.smtp_password)
                refused = server.sendmail(settings.smtp_from_email, [row.recipient], raw)
        if refused:
            raise RuntimeError("SMTP recipient was refused.")
        row.smtp_status = "sent"
        row.sent_at = datetime.utcnow()
        row.status = "sent_archive_pending"
        row.error_message = ""
        db.commit()
    except Exception as exc:
        row.error_message = f"SMTP retry failed: {type(exc).__name__}"[:500]
        db.commit()
        raise RuntimeError("Email delivery retry failed.") from exc
    try:
        _append_sent(raw, row.message_id)
        row.imap_status = "saved"
        row.imap_saved_at = datetime.utcnow()
        row.status = "sent"
        row.error_message = ""
    except Exception as exc:
        row.imap_status = "pending"
        row.status = "sent_archive_pending"
        row.error_message = f"SMTP sent; IMAP Sent-folder save pending: {type(exc).__name__}"[:500]
    db.commit()
    return {"id": row.id, "status": row.status}


def retry_sent_archive(db: Session, row: OutboundEmail) -> dict:
    if row.smtp_status != "sent":
        raise ValueError("Only successfully sent messages can be archived to the Sent folder.")
    _append_sent(decrypt_message(row), row.message_id)
    row.imap_status = "saved"
    row.status = "sent"
    row.imap_saved_at = datetime.utcnow()
    row.error_message = ""
    db.commit()
    return {"id": row.id, "status": row.status}



def _review_links_for_order(db: Session, items: list[OrderItem]) -> tuple[str, str]:
    """Build customer-facing product review links for every item in an eligible order."""
    text_links, html_links = [], []
    seen = set()
    for item in items:
        if item.product_id in seen:
            continue
        seen.add(item.product_id)
        product = db.get(Product, item.product_id)
        if product is None:
            continue
        url = f"https://vktsilksandsarees.in/?review_product={product.id}"
        name = html.escape(item.product_name_snapshot or product.name)
        text_links.append(f"Rate and share feedback for {item.product_name_snapshot or product.name}: {url}")
        html_links.append(
            f"<li style='margin:8px 0'><a href='{html.escape(url, quote=True)}' "
            "style='display:inline-block;padding:10px 16px;background:#71183f;color:#fff7e9;"
            "text-decoration:none;border-radius:6px;font-weight:bold'>Rate &amp; share feedback</a> "
            f"<span>{name}</span></li>"
        )
    return "\\n".join(text_links), "".join(html_links)


def send_order_email(
    db: Session, order_id: int, *, invoice: bool = False, created_by: int | None = None
) -> dict | None:
    order = db.get(Order, order_id)
    if order is None:
        return None
    customer = db.get(Customer, order.customer_id)
    from .msg91 import send_order_sms
    sms_event = "paid" if invoice else "placed"
    try:
        send_order_sms(db, order.id, event=sms_event, dedupe_key=f"order:{order.id}:sms:{sms_event}")
    except Exception:
        # SMS provider issues must never interrupt checkout or payment capture.
        pass
    if customer is None or not customer.email:
        return None
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    label = "Payment invoice" if invoice else "Order confirmation"
    review_text, review_html = _review_links_for_order(db, items)
    subject = f"VKT Silks & Sarees {label} · {order.order_number}"
    lines = []
    for item in items:
        extra = Decimal(str(item.variant_extra_price or 0))
        base = Decimal(str(item.unit_price or 0)) - extra
        bulk = Decimal(str(item.bulk_discount_amount or 0))
        campaign = max(Decimal("0.00"), Decimal(str(item.discount_amount or 0)) - bulk)
        preference = item.variant_snapshot or "Not specified"
        preference_parts = [part.strip() for part in re.split(r"[|;,]+", preference) if part.strip()]
        preference_text = ", ".join(preference_parts) or "Not specified"
        gst_amount = Decimal(str(item.gst_amount or 0))
        parts = [f"Original product price INR {base:.2f} each", f"Qty {item.quantity}", f"Unit price INR {item.unit_price:.2f}"]
        preference = ", ".join(part.strip() for part in re.split(r"[|;,]+", item.variant_snapshot or "") if part.strip())
        if preference:
            parts.append(f"Selected colour / size: {preference}")
        if extra != 0:
            parts.append(f"Variant extra INR {extra:.2f}")
        if campaign != 0:
            parts.append(f"Campaign discount INR {campaign:.2f}")
        if bulk != 0:
            parts.append(f"Bulk discount INR {bulk:.2f}")
        if gst_amount != 0:
            parts.append(f"GST ({Decimal(str(item.gst_percentage or 0)):.2f}%): INR {gst_amount:.2f}")
        parts.append(f"Line total INR {item.line_total:.2f}")
        lines.append(f"{item.product_name_snapshot} | " + " | ".join(parts))
    address = order.shipping_address_snapshot or {}
    address_text = ", ".join(
        str(address.get(key, "")) for key in
        ("full_name", "address_line1", "address_line2", "city", "state", "postal_code", "country")
        if address.get(key)
    )
    text_body = (
        f"Dear {customer.full_name},\\n\\n{label} for order {order.order_number}.\\n\\n"
        + "\\n".join(lines)
        + ("\\n\\nRate and share your feedback for the purchased items:\\n" + review_text if review_text else "")
        + f"\\n\\nSubtotal: INR {order.subtotal:.2f}\\nDiscount: INR {order.discount_total:.2f}"
        + f"\\nGST: INR {Decimal(str(order.tax_total or 0)):.2f}\\nShipping: INR {order.shipping_fee:.2f}\\nTotal: INR {order.grand_total:.2f}"
        + f"\\nPayment: {order.payment_method} / {order.payment_status}\\nShip to: {address_text}"
        + "\\n\\nThank you for shopping with VKT Silks & Sarees."
    )
    item_rows_list = []
    for item in items:
        extra = Decimal(str(item.variant_extra_price or 0))
        bulk = Decimal(str(item.bulk_discount_amount or 0))
        campaign = max(Decimal("0.00"), Decimal(str(item.discount_amount or 0)) - bulk)
        details = [f"Original product price: ₹{(Decimal(str(item.unit_price or 0)) - extra):.2f} per unit"]
        preference_parts = [part.strip() for part in re.split(r"[|;,]+", item.variant_snapshot or "") if part.strip()]
        preference_html = "".join(
            f"<div><strong>{html.escape(part.split(':', 1)[0].strip())}:</strong> {html.escape(part.split(':', 1)[1].strip())}</div>"
            if ":" in part else f"<div><strong>Selected option:</strong> {html.escape(part)}</div>"
            for part in preference_parts
        )
        if preference_html:
            details.append(preference_html)
        # Prefer the uploaded image for the selected colour. Size-only variants
        # currently use the product image because ProductVariant has no image field.
        variant_image = None
        product = db.get(Product, item.product_id) if item.product_id else None
        selected_colour = next(
            (part.split(":", 1)[1].strip() for part in preference_parts
             if ":" in part and part.split(":", 1)[0].strip().lower() in {"colour", "color"}),
            "",
        )
        if product and selected_colour:
            media = db.scalars(select(ProductColourMedia).where(
                ProductColourMedia.product_id == product.id,
                ProductColourMedia.media_type == "image",
                ProductColourMedia.colour.ilike(selected_colour),
            ).order_by(ProductColourMedia.is_primary.desc(), ProductColourMedia.sort_order.asc(), ProductColourMedia.id.asc())).first()
            if media:
                variant_image = media.media_path
        if product and not variant_image:
            primary = next((image for image in product.images if image.is_primary), None)
            primary = primary or (product.images[0] if product.images else None)
            variant_image = primary.image_path if primary else None
        image_html = ""
        if variant_image:
            image_src = str(variant_image)
            if image_src.startswith("/"):
                image_src = "https://vktsilksandsarees.in" + image_src
            elif not image_src.startswith(("https://", "http://")):
                image_src = "https://vktsilksandsarees.in/media/" + image_src.lstrip("/")
            image_html = (
                f"<img src=\"{html.escape(image_src, quote=True)}\" "
                f"alt=\"{html.escape(item.product_name_snapshot)} selected variant\" "
                "width=\"104\" style=\"display:block;width:104px;height:auto;max-height:140px;object-fit:contain;border:1px solid #eadfcf;border-radius:8px;margin:4px 0 8px\">"
            )
        if extra != 0:
            details.append(f"Variant extra: ₹{extra:.2f}")
        if campaign != 0:
            details.append(f"Campaign discount: ₹{campaign:.2f}")
        if bulk != 0:
            details.append(f"Bulk discount: ₹{bulk:.2f}")
        gst_amount = Decimal(str(item.gst_amount or 0))
        if gst_amount != 0:
            details.append(f"GST ({Decimal(str(item.gst_percentage or 0)):.2f}%): ₹{gst_amount:.2f}")
        item_rows_list.append(
            f"<tr><td>{image_html}{html.escape(item.product_name_snapshot)}</td>"
            f"<td>{'<br>'.join(details)}</td>"
            f"<td>{item.quantity}</td><td>₹{item.line_total:.2f}</td></tr>"
        )
    item_rows = "".join(item_rows_list)
    html_body = (
        "<html><body style='font-family:Arial,sans-serif;color:#19314a'>"
        f"<p>Dear {html.escape(customer.full_name)},</p>"
        f"<p>Order reference: <strong>{html.escape(order.order_number)}</strong></p>"
        "<table cellpadding='8' cellspacing='0' border='1' style='border-collapse:collapse'>"
        "<thead><tr><th>Product</th><th>Price breakdown</th><th>Qty</th><th>Final amount</th></tr></thead>"
        f"<tbody>{item_rows}</tbody></table>"
        f"<p>Subtotal: ₹{order.subtotal:.2f}<br>Discount: ₹{order.discount_total:.2f}"
        f"<br>GST: ₹{Decimal(str(order.tax_total or 0)):.2f}<br>Shipping: ₹{order.shipping_fee:.2f}<br><strong>Total: ₹{order.grand_total:.2f}</strong></p>"
        f"<p>Payment: {html.escape(order.payment_method)} / {html.escape(order.payment_status)}</p>"
        f"<p>Shipping address: {html.escape(address_text)}</p>"
        + (f"<h3 style='color:#71183f'>Share your product review</h3><p>You can review your purchase now—no need to wait for delivery.</p><ul style='padding-left:20px'>{review_html}</ul>" if review_html else "")
        + "<p>Thank you for shopping with VKT Silks &amp; Sarees.</p></body></html>"
    )
    return send_email(
        db, recipient=customer.email, subject=subject, text_body=text_body,
        html_body=html_body, category="invoice" if invoice else "order",
        related_order_id=order.id, related_customer_id=customer.id,
        dedupe_key=f"order-invoice:{order.id}" if invoice else f"order-confirmation:{order.id}",
        created_by=created_by,
    )


def send_order_status_email(
    db: Session, order_id: int, *, previous_status: str, new_status: str,
    created_by: int | None = None,
) -> dict | None:
    """Send a deduplicated customer notification after an order status transition."""
    labels = {
        "placed": "Order placed",
        "confirmed": "Order confirmed",
        "processing": "Order is being prepared",
        "shipped": "Order shipped",
        "delivered": "Order delivered",
        "cancelled": "Order cancelled",
        "payment_review": "Payment requires review",
        "payment_failed": "Payment failed",
        "shipment_packed": "Shipment packed",
        "shipment_dispatched": "Shipment dispatched",
        "shipment_in_transit": "Shipment in transit",
        "shipment_out_for_delivery": "Shipment out for delivery",
        "shipment_delivered": "Shipment delivered",
        "shipment_failed_delivery": "Delivery attempt unsuccessful",
        "shipment_returned": "Shipment returned",
    }
    if new_status not in labels or previous_status == new_status:
        return None
    order = db.get(Order, order_id)
    if order is None:
        return None
    customer = db.get(Customer, order.customer_id)
    from .msg91 import send_order_sms
    try:
        send_order_sms(
            db, order.id, event=new_status,
            dedupe_key=f"order:{order.id}:sms:{previous_status}:{new_status}",
        )
    except Exception:
        # SMS provider issues must never interrupt an order/payment state change.
        pass
    if customer is None or not customer.email:
        return None
    title = labels[new_status]
    review_text = review_html = ""
    if new_status in {"delivered", "shipment_delivered"}:
        items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        review_text, review_html = _review_links_for_order(db, items)
    subject = f"VKT Silks & Sarees · {title} · {order.order_number}"
    message = (
        f"Dear {customer.full_name},\\n\\n"
        f"{title} for your order {order.order_number}.\\n"
        f"Current order status: {new_status.replace('_', ' ').title()}.\\n"
        f"Payment: {order.payment_method} / {order.payment_status}.\\n"
        f"Order total: INR {order.grand_total:.2f}.\\n"
        + (f"\\nYou can also review your products:\\n{review_text}\\n" if review_text else "")
        + "\\nThank you for shopping with VKT Silks & Sarees."
    )
    safe_name = html.escape(customer.full_name)
    safe_number = html.escape(order.order_number)
    safe_status = html.escape(new_status.replace("_", " ").title())
    html_body = (
        "<html><body style='font-family:Arial,sans-serif;color:#19314a'>"
        f"<h2>VKT Silks &amp; Sarees · {html.escape(title)}</h2>"
        f"<p>Dear {safe_name},</p><p>Order <strong>{safe_number}</strong> has been updated.</p>"
        f"<p>Current status: <strong>{safe_status}</strong></p>"
        f"<p>Payment: {html.escape(order.payment_method)} / {html.escape(order.payment_status)}</p>"
        f"<p>Order total: ₹{order.grand_total:.2f}</p>"
        + (f"<h3 style='color:#71183f'>Share your product review</h3><ul style='padding-left:20px'>{review_html}</ul>" if review_html else "")
        + "<p>Thank you for shopping with VKT Silks &amp; Sarees.</p></body></html>"
    )
    return send_email(
        db, recipient=customer.email, subject=subject, text_body=message,
        html_body=html_body, category="order_status", related_order_id=order.id,
        related_customer_id=customer.id,
        dedupe_key=f"order-status:{order.id}:{previous_status}:{new_status}",
        created_by=created_by,
    )
