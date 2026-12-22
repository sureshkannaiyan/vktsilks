"""Razorpay order creation, checkout signature verification and webhook handling."""
import hashlib
import hmac
import json
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models_platform import Customer, Order, Payment, User, InventoryReservation
from ..security import get_current_user
from ..services.email import send_order_email

router = APIRouter(tags=["payments"])


def _configured() -> None:
    if not settings.razorpay_enabled:
        raise HTTPException(status_code=503, detail="Online payments are not enabled.")
    if not settings.razorpay_key_id or not settings.razorpay_key_secret:
        raise HTTPException(status_code=503, detail="Online payments are not configured.")


def _paise(amount: Decimal) -> int:
    value = (Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    if value <= 0:
        raise HTTPException(status_code=422, detail="Order amount must be greater than zero.")
    return int(value)


def _signature_valid(secret: str, message: str, signature: str) -> bool:
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _gateway_request(payload: dict) -> dict:
    body = json.dumps(payload).encode()
    credentials = (settings.razorpay_key_id + ":" + settings.razorpay_key_secret).encode()
    import base64
    request = urllib.request.Request(
        "https://api.razorpay.com/v1/orders",
        data=body,
        headers={
            "Authorization": "Basic " + base64.b64encode(credentials).decode(),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Payment gateway is temporarily unavailable.") from exc


class VerifyPaymentIn(BaseModel):
    razorpay_order_id: str = Field(min_length=5, max_length=120)
    razorpay_payment_id: str = Field(min_length=5, max_length=120)
    razorpay_signature: str = Field(min_length=20, max_length=256)


def _customer_for_user(db: Session, user: User) -> Customer:
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found.")
    return customer


@router.post("/api/v1/payments/orders/{order_id}/razorpay")
def create_razorpay_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _configured()
    customer = _customer_for_user(db, user)
    order = db.scalar(select(Order).where(
        Order.id == order_id, Order.customer_id == customer.id
    ).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.payment_status == "paid":
        raise HTTPException(status_code=409, detail="This order is already paid.")
    payment = db.scalar(select(Payment).where(
        Payment.order_id == order.id
    ).order_by(Payment.id.desc()).with_for_update())
    if (
        payment is None
        or payment.gateway != "razorpay"
        or order.payment_method != "razorpay"
        or payment.currency != "INR"
        or payment.status in {"captured", "failed", "refunded", "expired"}
    ):
        raise HTTPException(status_code=409, detail="No active Razorpay payment attempt exists for this order.")
    reservations = db.scalars(select(InventoryReservation).where(
        InventoryReservation.order_id == order.id
    ).with_for_update()).all()
    if not reservations or any(
        row.status != "reserved" or row.expires_at <= __import__("datetime").datetime.utcnow()
        for row in reservations
    ):
        raise HTTPException(status_code=409, detail="The inventory reservation has expired. Please place the order again.")
    amount = _paise(Decimal(order.grand_total))
    if payment.gateway_order_id and payment.gateway == "razorpay":
        db.rollback()
        return {
            "key_id": settings.razorpay_key_id,
            "razorpay_order_id": payment.gateway_order_id,
            "amount": amount,
            "currency": "INR",
            "order_number": order.order_number,
        }
    gateway_order = _gateway_request({
        "amount": amount,
        "currency": "INR",
        "receipt": order.order_number,
        "notes": {"vkt_order_id": str(order.id)},
    })
    gateway_id = gateway_order.get("id")
    if not gateway_id:
        raise HTTPException(status_code=502, detail="Payment gateway did not return an order reference.")
    payment.gateway = "razorpay"
    payment.gateway_order_id = gateway_id
    payment.amount = order.grand_total
    payment.currency = "INR"
    payment.status = "created"
    payment.gateway_response = {"order_status": gateway_order.get("status", "created")}
    order.payment_method = "razorpay"
    db.commit()
    return {
        "key_id": settings.razorpay_key_id,
        "razorpay_order_id": gateway_id,
        "amount": amount,
        "currency": "INR",
        "order_number": order.order_number,
    }


@router.post("/api/v1/payments/verify")
def verify_razorpay_payment(
    payload: VerifyPaymentIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _configured()
    customer = _customer_for_user(db, user)
    payment = db.scalar(select(Payment).join(Order, Payment.order_id == Order.id).where(
        Order.customer_id == customer.id,
        Payment.gateway == "razorpay",
        Payment.gateway_order_id == payload.razorpay_order_id,
    ).with_for_update())
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment attempt not found.")
    if payment.status == "captured" and payment.signature_verified:
        return {"status": "paid", "order_id": payment.order_id}
    message = payload.razorpay_order_id + "|" + payload.razorpay_payment_id
    if not _signature_valid(settings.razorpay_key_secret, message, payload.razorpay_signature):
        raise HTTPException(status_code=400, detail="Payment signature verification failed.")
    if payment.currency != "INR":
        raise HTTPException(status_code=409, detail="Payment currency does not match this order.")
    if payment.gateway_payment_id and payment.gateway_payment_id != payload.razorpay_payment_id:
        raise HTTPException(status_code=409, detail="A different payment attempt is already associated with this order.")
    payment.gateway_payment_id = payload.razorpay_payment_id
    payment.signature_verified = True
    payment.status = "authorized"
    payment.gateway_response = {"verification": "checkout_signature_valid"}
    db.commit()
    return {"status": "verification_pending_capture", "order_id": payment.order_id}


@router.post("/api/v1/payments/razorpay/webhook")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default=""),
    db: Session = Depends(get_db),
):
    if not settings.razorpay_webhook_secret:
        raise HTTPException(status_code=503, detail="Payment webhook is not configured.")
    raw = await request.body()
    expected = hmac.new(
        settings.razorpay_webhook_secret.encode(), raw, hashlib.sha256
    ).hexdigest()
    if not x_razorpay_signature or not hmac.compare_digest(expected, x_razorpay_signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")
    try:
        event = json.loads(raw.decode())
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")
    event_type = event.get("event")
    entity = event.get("payload", {}).get("payment", {}).get("entity", {})
    if event_type not in {"payment.captured", "payment.failed"} or not entity:
        return {"received": True, "processed": False}
    gateway_order_id = entity.get("order_id")
    gateway_payment_id = entity.get("id")
    if not gateway_order_id or not gateway_payment_id:
        raise HTTPException(status_code=400, detail="Webhook payment reference is incomplete.")
    # Use the same lock order as the expiry worker: order, payment, reservations.
    # This prevents a webhook/expiry deadlock when capture arrives at the expiry boundary.
    payment_ref = db.scalar(select(Payment).where(
        Payment.gateway == "razorpay",
        Payment.gateway_order_id == gateway_order_id,
    ))
    if payment_ref is None:
        return {"received": True, "processed": False}
    order = db.scalar(select(Order).where(Order.id == payment_ref.order_id).with_for_update())
    payment = db.scalar(select(Payment).where(Payment.id == payment_ref.id).with_for_update())
    if payment is None:
        return {"received": True, "processed": False}
    if payment.status == "captured":
        return {"received": True, "processed": True}
    if event_type == "payment.failed":
        if payment.status == "failed":
            return {"received": True, "processed": True}
        payment.gateway_payment_id = gateway_payment_id or payment.gateway_payment_id
        payment.status = "failed"
        payment.gateway_response = {"failed": True, "event": event_type}
        if order and order.payment_status != "paid":
            previous_status = order.payment_status
            order.payment_status = "failed"
        else:
            previous_status = None
        db.commit()
        if order and previous_status != "failed":
            try:
                from ..services.email import send_order_status_email
                send_order_status_email(db, order.id, previous_status=previous_status or "pending",
                    new_status="payment_failed")
            except Exception:
                pass
        return {"received": True, "processed": True, "payment_status": order.payment_status if order else "failed"}
    if entity.get("currency") != "INR" or payment.currency != "INR":
        raise HTTPException(status_code=400, detail="Captured currency does not match the order.")
    if int(entity.get("amount", -1)) != _paise(Decimal(payment.amount)):
        raise HTTPException(status_code=400, detail="Captured amount does not match the order.")
    if payment.gateway_payment_id and payment.gateway_payment_id != gateway_payment_id:
        raise HTTPException(status_code=409, detail="Captured payment ID does not match the verified checkout attempt.")
    reservations = db.scalars(select(InventoryReservation).where(
        InventoryReservation.order_id == payment.order_id
    ).with_for_update()).all()
    payment.gateway_payment_id = gateway_payment_id
    payment.status = "captured"
    payment.signature_verified = True
    payment.gateway_response = {"captured": True, "event": event_type}
    if order:
        order.payment_method = "razorpay"
        if reservations and any(row.status == "released" for row in reservations):
            # Money arrived after the reservation expired. Do not make the order fulfillable.
            # Flag for refund/manual reconciliation instead.
            payment.gateway_response = {"captured": True, "event": event_type, "late_capture": True}
            order.payment_status = "refund_required"
            order.status = "payment_review"
        else:
            for row in reservations:
                if row.status == "reserved":
                    row.status = "committed"
                    row.committed_at = __import__("datetime").datetime.utcnow()
            # Successful capture moves the order into the existing fulfilment workflow.
            order.payment_status = "paid"
            order.status = "placed"
    db.commit()
    if order and order.payment_status == "paid":
        try:
            send_order_email(db, order.id, invoice=True)
        except Exception:
            # Do not roll back a verified payment because email delivery is unavailable.
            pass
    return {"received": True, "processed": True, "payment_status": order.payment_status if order else "captured"}
