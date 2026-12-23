"""MSG91 DLT SMS delivery for transactional VKT order notifications."""
from datetime import datetime
import re

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models_platform import Customer, Order, OutboundSMS


STATUS_LABELS = {
    "placed": "Order placed",
    "confirmed": "Order confirmed",
    "processing": "Order processing",
    "shipped": "Order shipped",
    "delivered": "Order delivered",
    "cancelled": "Order cancelled",
    "payment_failed": "Payment failed",
    "payment_review": "Payment under review",
    "paid": "Payment received",
    "shipment_packed": "Shipment packed",
    "shipment_dispatched": "Shipment dispatched",
    "shipment_in_transit": "Shipment in transit",
    "shipment_out_for_delivery": "Out for delivery",
    "shipment_delivered": "Shipment delivered",
    "shipment_failed_delivery": "Delivery attempt unsuccessful",
    "shipment_returned": "Shipment returned",
}


def normalize_indian_mobile(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10:
        digits = "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return digits
    return None


def send_order_sms(
    db: Session, order_id: int, *, event: str, dedupe_key: str | None = None
) -> dict:
    """Send one DLT-approved MSG91 Flow SMS and persist provider outcome.

    The configured Flow must use VAR1=order number, VAR2=event label,
    VAR3=amount. A missing template or phone is a safe no-op.
    """
    if not settings.msg91_enabled or not settings.msg91_authkey or not settings.msg91_sms_template_id:
        return {"status": "disabled"}
    order = db.get(Order, order_id)
    if order is None:
        return {"status": "skipped", "reason": "order_not_found"}
    customer = db.get(Customer, order.customer_id)
    address = order.shipping_address_snapshot or {}
    mobile = normalize_indian_mobile(
        (customer.phone if customer else None) or address.get("phone")
    )
    if not mobile:
        return {"status": "skipped", "reason": "valid_mobile_not_available"}

    key = dedupe_key or f"order-sms:{order.id}:{event}"
    existing = db.scalar(select(OutboundSMS).where(OutboundSMS.dedupe_key == key))
    if existing and existing.status in {"accepted", "sent"}:
        return {"id": existing.id, "status": existing.status, "duplicate": True}

    row = existing or OutboundSMS(
        dedupe_key=key, order_id=order.id, recipient=mobile,
        template_id=settings.msg91_sms_template_id, status="queued",
    )
    row.recipient = mobile
    row.status = "queued"
    row.error_message = ""
    if existing is None:
        db.add(row)
    db.commit()
    db.refresh(row)

    payload = {
        "template_id": settings.msg91_sms_template_id,
        "short_url": "0",
        "recipients": [{
            "mobiles": mobile,
            "VAR1": order.order_number,
            "VAR2": STATUS_LABELS.get(event, event.replace("_", " ").title()),
            "VAR3": f"{order.grand_total:.2f}",
        }],
    }
    try:
        response = httpx.post(
            settings.msg91_sms_url,
            headers={
                "accept": "application/json",
                "authkey": settings.msg91_authkey,
                "content-type": "application/json",
            },
            json=payload,
            timeout=settings.msg91_timeout_seconds,
        )
        response.raise_for_status()
        result = response.json() if response.content else {}
        if isinstance(result, dict) and result.get("type") == "error":
            raise RuntimeError("MSG91 rejected the SMS request")
        row.status = "accepted"
        row.provider_request_id = str(result.get("message", ""))[:120] if isinstance(result, dict) else ""
        row.error_message = ""
    except Exception as exc:
        row.status = "failed"
        row.error_message = f"MSG91 request failed: {type(exc).__name__}"[:500]
    row.updated_at = datetime.utcnow()
    db.commit()
    return {"id": row.id, "status": row.status, "provider_request_id": row.provider_request_id}
