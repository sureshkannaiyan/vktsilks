"""Razorpay order creation, checkout signature verification and webhook handling."""
import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models_platform import Cart, CartItem, Customer, Order, Payment, PaymentRefund, User, InventoryReservation, AuditEvent
from ..security import get_current_user, require_roles
from .auth_otp import _consume
from ..services.email import send_order_email

router = APIRouter(tags=["payments"])
logger = logging.getLogger(__name__)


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


def _gateway_refund_api(method: str, path: str, payload: dict | None = None, idempotency_key: str | None = None) -> dict:
    body = json.dumps(payload or {}).encode() if method.upper() != "GET" else None
    credentials = (settings.razorpay_key_id + ":" + settings.razorpay_key_secret).encode()
    headers = {
        "Authorization": "Basic " + __import__("base64").b64encode(credentials).decode(),
        "Content-Type": "application/json",
    }
    if idempotency_key:
        headers["X-Refund-Idempotency"] = idempotency_key
    request = urllib.request.Request("https://api.razorpay.com/v1" + path,
        data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Razorpay could not complete the refund request. Check the refund record before retrying.") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Razorpay refund status is not confirmed yet. Refresh the refund record before retrying.") from exc


def _refund_payload(refund: PaymentRefund) -> dict:
    return {"id": refund.id, "payment_id": refund.payment_id,
        "gateway_refund_id": refund.gateway_refund_id, "amount": refund.amount,
        "currency": refund.currency, "status": refund.status, "reason": refund.reason,
        "created_at": refund.created_at, "processed_at": refund.processed_at}


def _sync_order_refund_status(db: Session, payment: Payment, order: Order) -> None:
    refunds = db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment.id)).all()
    processed = sum((Decimal(row.amount) for row in refunds if row.status == "processed"), Decimal("0.00"))
    pending = any(row.status == "pending" for row in refunds)
    paid_amount = Decimal(payment.amount)
    if processed >= paid_amount:
        order.payment_status = "refunded"
    elif processed > 0:
        order.payment_status = "partially_refunded"
    elif pending:
        order.payment_status = "refund_pending"
    elif order.payment_status not in {"refund_required", "payment_review"}:
        order.payment_status = "paid"


def _apply_refund_gateway_state(db: Session, refund: PaymentRefund, gateway_data: dict) -> None:
    if gateway_data.get("id"):
        refund.gateway_refund_id = gateway_data["id"]
    gateway_status = str(gateway_data.get("status") or "pending").lower()
    if gateway_status in {"processed", "failed"}:
        if refund.status != "processed" or gateway_status == "processed":
            refund.status = gateway_status
    else:
        refund.status = "pending"
    refund.gateway_response = {
        "status": gateway_status, "amount": gateway_data.get("amount"),
        "currency": gateway_data.get("currency"),
        "acquirer_data": gateway_data.get("acquirer_data") or {},
        "speed_requested": gateway_data.get("speed_requested"),
        "speed_processed": gateway_data.get("speed_processed"),
    }
    if refund.status == "processed" and refund.processed_at is None:
        refund.processed_at = datetime.utcnow()
    payment = db.get(Payment, refund.payment_id)
    order = db.get(Order, payment.order_id) if payment else None
    if payment and order:
        _sync_order_refund_status(db, payment, order)


def _gateway_payment_details(payment_id: str) -> dict:
    """Read the authoritative payment state from Razorpay after checkout signature verification."""
    import base64
    credentials = (settings.razorpay_key_id + ":" + settings.razorpay_key_secret).encode()
    request = urllib.request.Request(
        "https://api.razorpay.com/v1/payments/" + payment_id,
        headers={
            "Authorization": "Basic " + base64.b64encode(credentials).decode(),
            "Content-Type": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not confirm payment status with Razorpay. Please refresh your order shortly.") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Payment status is temporarily unavailable from Razorpay. Please refresh your order shortly.") from exc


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
        or payment.status in {"captured", "refunded", "expired"}
    ):
        raise HTTPException(status_code=409, detail="No active Razorpay payment attempt exists for this order.")
    if payment.status == "failed":
        # Older failed attempts may still be retried while their stock reservation is active.
        payment.status = "created"
        payment.gateway_payment_id = None
        payment.signature_verified = False
        payment.gateway_response = {
            **(payment.gateway_response or {}),
            "retry_available": True,
        }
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
        db.commit()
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


@router.post("/api/v1/payments/orders/{order_id}/cod")
def convert_unpaid_order_to_cod(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Convert an active unpaid Razorpay order to COD without losing its items."""
    customer = _customer_for_user(db, user)
    order = db.scalar(select(Order).where(
        Order.id == order_id, Order.customer_id == customer.id
    ).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.payment_status == "paid":
        raise HTTPException(status_code=409, detail="This order is already paid.")
    if order.status not in {"pending_payment", "payment_review"}:
        raise HTTPException(status_code=409, detail="This order can no longer be changed to Cash on Delivery.")
    payment = db.scalar(select(Payment).where(
        Payment.order_id == order.id
    ).order_by(Payment.id.desc()).with_for_update())
    if payment is None or payment.gateway != "razorpay" or payment.status in {"captured", "refunded", "expired"}:
        raise HTTPException(status_code=409, detail="No active unpaid online payment exists for this order.")
    # A customer may close the Razorpay modal without generating a payment.failed
    # callback. Verify the gateway order before converting to COD so a late/active
    # authorized or captured payment cannot be converted into a duplicate COD order.
    if not payment.gateway_order_id:
        raise HTTPException(status_code=409, detail="The online payment reference is unavailable. Please contact support.")
    import base64
    credentials = (settings.razorpay_key_id + ":" + settings.razorpay_key_secret).encode()
    request = urllib.request.Request(
        "https://api.razorpay.com/v1/orders/" + payment.gateway_order_id + "/payments",
        headers={"Authorization": "Basic " + base64.b64encode(credentials).decode()},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            gateway_payments = json.loads(response.read().decode()).get("items", [])
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Unable to verify the online payment status. Please try again.") from exc
    if any(item.get("status") in {"authorized", "captured"} for item in gateway_payments):
        raise HTTPException(status_code=409, detail="A payment is already authorized or completed. Please wait for payment verification before choosing COD.")
    if any(item.get("status") in {"created"} for item in gateway_payments):
        raise HTTPException(status_code=409, detail="A payment attempt is still processing. Please wait a moment and try COD again.")
    reservations = db.scalars(select(InventoryReservation).where(
        InventoryReservation.order_id == order.id
    ).with_for_update()).all()
    if not reservations or any(
        row.status != "reserved" or row.expires_at <= datetime.utcnow()
        for row in reservations
    ):
        raise HTTPException(status_code=409, detail="The stock reservation has expired. Please return to your cart and place the order again.")
    for reservation in reservations:
        reservation.status = "committed"
        reservation.committed_at = datetime.utcnow()
    payment.gateway = "cod"
    payment.gateway_order_id = None
    payment.gateway_payment_id = None
    payment.status = "pending"
    payment.signature_verified = False
    payment.gateway_response = {"converted_from": "razorpay", "reason": "customer_selected_cod"}
    order.payment_method = "cod"
    order.payment_status = "pending"
    order.status = "placed"
    cart = db.scalar(select(Cart).where(Cart.customer_id == customer.id).with_for_update())
    if cart is not None:
        for row in db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).with_for_update()).all():
            db.delete(row)
    db.commit()
    try:
        send_order_email(db, order.id, invoice=False)
    except Exception:
        logger.exception("COD order confirmation email failed for order_id=%s", order.id)
    return {"order_id": order.id, "order_number": order.order_number,
            "status": order.status, "payment_method": "cod",
            "payment_status": order.payment_status, "grand_total": order.grand_total}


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
    # A valid checkout signature proves the callback belongs to this order, but
    # does not prove that Razorpay captured the funds. Read the authoritative state
    # now so the customer and staff dashboards do not have to wait for webhook delivery.
    gateway_payment = _gateway_payment_details(payload.razorpay_payment_id)
    if gateway_payment.get("order_id") != payload.razorpay_order_id:
        raise HTTPException(status_code=409, detail="Razorpay payment is linked to a different gateway order.")
    if gateway_payment.get("currency") != "INR" or int(gateway_payment.get("amount", -1)) != _paise(Decimal(payment.amount)):
        raise HTTPException(status_code=400, detail="Razorpay payment amount or currency does not match this order.")
    payment.gateway_payment_id = payload.razorpay_payment_id
    payment.signature_verified = True
    payment.gateway_response = {
        "verification": "checkout_signature_valid",
        "gateway_status": gateway_payment.get("status"),
        "method": gateway_payment.get("method"),
    }
    order = db.scalar(select(Order).where(Order.id == payment.order_id).with_for_update())
    if gateway_payment.get("status") == "captured":
        reservations = db.scalars(select(InventoryReservation).where(
            InventoryReservation.order_id == payment.order_id
        ).with_for_update()).all()
        payment.status = "captured"
        if order:
            order.payment_method = "razorpay"
            if reservations and any(row.status == "released" for row in reservations):
                payment.gateway_response = {**payment.gateway_response, "late_capture": True}
                order.payment_status = "refund_required"
                order.status = "payment_review"
            else:
                for row in reservations:
                    if row.status == "reserved":
                        row.status = "committed"
                        row.committed_at = datetime.utcnow()
                order.payment_status = "paid"
                order.status = "placed"
        if order and order.payment_status == "paid":
            cart = db.scalar(select(Cart).where(Cart.customer_id == order.customer_id).with_for_update())
            if cart is not None:
                for cart_item in db.scalars(select(CartItem).where(
                    CartItem.cart_id == cart.id
                ).with_for_update()).all():
                    db.delete(cart_item)
        db.commit()
        if order and order.payment_status == "paid":
            try:
                send_order_email(db, order.id, invoice=False)
            except Exception:
                pass
        return {"status": order.payment_status if order else "captured", "order_id": payment.order_id}
    payment.status = "authorized" if gateway_payment.get("status") == "authorized" else "created"
    db.commit()
    return {"status": "verification_pending_capture", "gateway_status": gateway_payment.get("status"), "order_id": payment.order_id}


class RefundCreateIn(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=3, max_length=500)
    request_key: str = Field(min_length=10, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    otp: str = Field(pattern=r"^[0-9]{6}$")


@router.post("/api/v1/admin/orders/{order_id}/refund", status_code=202)
def admin_create_order_refund(order_id: int, payload: RefundCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin"))):
    _configured()
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    payment = db.scalar(select(Payment).where(
        Payment.order_id == order.id, Payment.gateway == "razorpay"
    ).order_by(Payment.id.desc()).with_for_update())
    if payment is None or payment.status != "captured" or not payment.gateway_payment_id:
        raise HTTPException(status_code=409, detail="Only captured Razorpay payments can be refunded.")
    existing = db.scalar(select(PaymentRefund).where(
        PaymentRefund.idempotency_key == payload.request_key
    ).with_for_update())
    if existing is not None:
        if (existing.payment_id != payment.id
            or Decimal(existing.amount) != (payload.amount or Decimal(existing.amount))
            or existing.reason != payload.reason.strip()):
            raise HTTPException(status_code=409, detail="This refund request key was already used with different details.")
        refund = existing
        if refund.gateway_refund_id:
            _consume(db, actor.email.lower(), "refund", payload.otp)
            db.commit()
            return {**_refund_payload(refund), "reused": True}
    else:
        refunds = db.scalars(select(PaymentRefund).where(
            PaymentRefund.payment_id == payment.id
        ).with_for_update()).all()
        committed = sum((Decimal(row.amount) for row in refunds if row.status in {"pending", "processed"}), Decimal("0.00"))
        remaining = Decimal(payment.amount) - committed
        amount = payload.amount if payload.amount is not None else remaining
        if amount <= 0 or amount > remaining:
            raise HTTPException(status_code=409, detail=f"Refund amount exceeds the remaining refundable balance of ₹{remaining:.2f}.")
        refund = PaymentRefund(payment_id=payment.id, idempotency_key=payload.request_key,
            amount=amount.quantize(Decimal("0.01")), currency="INR",
            status="pending", reason=payload.reason.strip(), requested_by=actor.id)
        db.add(refund)
        db.flush()
        db.add(AuditEvent(actor_user_id=actor.id, action="payment.refund_requested",
            entity_type="order", entity_id=str(order.id),
            details={"refund_id": refund.id, "amount": str(refund.amount), "reason": refund.reason}))
        order.payment_status = "refund_pending"
    # Consume the OTP for the currently authenticated administrator before
    # persisting the refund request or issuing the gateway refund.
    _consume(db, actor.email.lower(), "refund", payload.otp)
    db.commit()
    db.refresh(refund)
    gateway_payload = {"amount": _paise(Decimal(refund.amount)),
        "receipt": "VKT-RF-" + refund.idempotency_key,
        "notes": {"order_number": order.order_number, "reason": refund.reason[:200]}}
    result = _gateway_refund_api("POST",
        f"/payments/{payment.gateway_payment_id}/refund", gateway_payload, refund.idempotency_key)
    _apply_refund_gateway_state(db, refund, result)
    db.add(AuditEvent(actor_user_id=actor.id, action="payment.refund_gateway_response",
        entity_type="order", entity_id=str(order.id),
        details={"refund_id": refund.id, "gateway_refund_id": refund.gateway_refund_id, "status": refund.status}))
    db.commit()
    return _refund_payload(refund)


@router.get("/api/v1/admin/payments/refunds")
def admin_list_refunds(status: str | None = None, limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin"))):
    stmt = select(PaymentRefund).order_by(PaymentRefund.created_at.desc()).limit(min(max(limit, 1), 200))
    if status:
        stmt = stmt.where(PaymentRefund.status == status)
    rows = db.scalars(stmt).all()
    result = []
    for refund in rows:
        payment = db.get(Payment, refund.payment_id)
        order = db.get(Order, payment.order_id) if payment else None
        result.append({**_refund_payload(refund), "order_id": order.id if order else None,
            "order_number": order.order_number if order else None,
            "gateway_payment_id": payment.gateway_payment_id if payment else None})
    return result


@router.post("/api/v1/admin/payments/refunds/{refund_id}/refresh")
def admin_refresh_refund(refund_id: int, db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin"))):
    _configured()
    refund = db.scalar(select(PaymentRefund).where(PaymentRefund.id == refund_id).with_for_update())
    if refund is None:
        raise HTTPException(status_code=404, detail="Refund record not found.")
    if not refund.gateway_refund_id:
        payment = db.get(Payment, refund.payment_id)
        order = db.get(Order, payment.order_id) if payment else None
        if payment is None or order is None or not payment.gateway_payment_id:
            raise HTTPException(status_code=409, detail="The original payment reference is unavailable.")
        result = _gateway_refund_api("POST", f"/payments/{payment.gateway_payment_id}/refund",
            {"amount": _paise(Decimal(refund.amount)), "receipt": "VKT-RF-" + refund.idempotency_key,
             "notes": {"order_number": order.order_number, "reason": refund.reason[:200]}}, refund.idempotency_key)
    else:
        result = _gateway_refund_api("GET", f"/refunds/{refund.gateway_refund_id}")
    _apply_refund_gateway_state(db, refund, result)
    db.add(AuditEvent(actor_user_id=actor.id, action="payment.refund_reconciled",
        entity_type="refund", entity_id=str(refund.id),
        details={"gateway_refund_id": refund.gateway_refund_id, "status": refund.status}))
    db.commit()
    return _refund_payload(refund)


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
    payload_data = event.get("payload", {})
    if event_type in {"refund.created", "refund.processed", "refund.failed"}:
        refund_entity = payload_data.get("refund", {}).get("entity", {})
        gateway_refund_id = refund_entity.get("id")
        if not gateway_refund_id:
            raise HTTPException(status_code=400, detail="Webhook refund reference is incomplete.")
        refund = db.scalar(select(PaymentRefund).where(
            PaymentRefund.gateway_refund_id == gateway_refund_id
        ).with_for_update())
        if refund is None:
            receipt = str(refund_entity.get("receipt") or "")
            if receipt.startswith("VKT-RF-"):
                refund = db.scalar(select(PaymentRefund).where(
                    PaymentRefund.idempotency_key == receipt[7:]
                ).with_for_update())
        if refund is None:
            return {"received": True, "processed": False}
        _apply_refund_gateway_state(db, refund, {
            **refund_entity,
            "status": {"refund.created": "pending", "refund.processed": "processed", "refund.failed": "failed"}[event_type],
        })
        db.commit()
        return {"received": True, "processed": True, "refund_status": refund.status}
    entity = payload_data.get("payment", {}).get("entity", {})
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
        # A failed attempt does not mean the customer's order is abandoned. Razorpay
        # permits another payment attempt against the same gateway order while the
        # inventory reservation is active. Keep the order pending and the payment
        # record retryable; the expiry worker remains responsible for releasing stock.
        if payment.status == "captured":
            return {"received": True, "processed": True, "payment_status": "paid"}
        previous_status = order.payment_status if order else "pending"
        response_data = dict(payment.gateway_response or {})
        response_data["last_failed_attempt"] = {
            "payment_id": gateway_payment_id,
            "method": entity.get("method"),
            "error_code": entity.get("error_code"),
            "error_description": entity.get("error_description"),
            "error_reason": entity.get("error_reason"),
            "occurred_at": entity.get("created_at"),
        }
        response_data["retry_available"] = True
        payment.gateway_response = response_data
        payment.gateway_payment_id = None
        payment.signature_verified = False
        payment.status = "created"
        if order and order.payment_status != "paid":
            order.payment_status = "pending"
        db.commit()
        if order and previous_status != "failed":
            try:
                from ..services.email import send_order_status_email
                send_order_status_email(db, order.id, previous_status=previous_status or "pending",
                    new_status="payment_failed")
            except Exception:
                pass
        return {"received": True, "processed": True, "payment_status": order.payment_status if order else "pending",
                "retry_available": True}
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
    if order and order.payment_status == "paid":
        cart = db.scalar(select(Cart).where(Cart.customer_id == order.customer_id).with_for_update())
        if cart is not None:
            for cart_item in db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).with_for_update()).all():
                db.delete(cart_item)
    db.commit()
    if order and order.payment_status == "paid":
        try:
            send_order_email(db, order.id, invoice=False)
        except Exception:
            # Do not roll back a verified payment; retain the failure in server logs and OutboundEmail.
            logger.exception("Razorpay order invoice email failed for order_id=%s", order.id)
    return {"received": True, "processed": True, "payment_status": order.payment_status if order else "captured"}
