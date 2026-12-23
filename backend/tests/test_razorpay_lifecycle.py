from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import Product, ProductVariant
from app.models_platform import (
    Cart, CartItem, Customer, CustomerAddress, InventoryReservation, Order, OrderItem, Payment, Shipment, User,
)
from app.security import create_access_token
from app.api import payments as payments_api
from app.scripts import expire_inventory_reservations as expiry


@pytest.fixture
def lifecycle():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        user = User(
            full_name="Lifecycle Test", email="lifecycle@example.test",
            password_hash="not-used", role="customer", is_active=True,
        )
        db.add(user)
        db.flush()
        admin_user = User(
            full_name="Lifecycle Admin", email="admin-lifecycle@example.test",
            password_hash="not-used", role="admin", is_active=True,
        )
        db.add(admin_user)
        db.flush()
        admin_id = admin_user.id
        customer = Customer(
            user_id=user.id, full_name=user.full_name, email=user.email,
            phone="9000000000", source="website",
        )
        product = Product(
            sku="LIFE-001", slug="lifecycle-test-product",
            name="Lifecycle Test Saree", category="Silk Sarees",
            description="Test product", price=Decimal("100.00"),
            sale_price=None, stock_quantity=5, is_active=True,
        )
        db.add_all([customer, product])
        db.flush()
        cart = Cart(customer_id=customer.id)
        db.add(cart)
        db.flush()
        db.add(CartItem(cart_id=cart.id, product_id=product.id, quantity=2))
        db.commit()
        user_id, customer_id, product_id = user.id, customer.id, product.id

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    token = create_access_token(User(id=user_id, role="customer"))
    client = TestClient(app)
    yield {
        "client": client, "Session": TestingSession,
        "user_id": user_id, "customer_id": customer_id, "product_id": product_id,
        "token": token,
        "admin_token": create_access_token(User(id=admin_id, role="admin")),
    }
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def razorpay_config(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_enabled", True)
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_key")
    monkeypatch.setattr(settings, "razorpay_key_secret", "checkout-secret")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "webhook-secret")


def _headers(ctx):
    return {"Authorization": f"Bearer {ctx['token']}"}


def _start_checkout(ctx, monkeypatch, expected_total=Decimal("200.00")):
    monkeypatch.setattr(
        payments_api, "_gateway_request",
        lambda payload: {
            "id": "order_gateway_123",
            "status": "created",
            "amount": payload["amount"],
            "currency": payload["currency"],
        },
    )
    response = ctx["client"].post(
        "/api/v1/checkout/razorpay",
        headers=_headers(ctx),
        json={"shipping_address": {
            "full_name": "Lifecycle Test", "phone": "9000000000",
            "address_line1": "1 Test Street", "city": "Trichy",
            "state": "Tamil Nadu", "postal_code": "620001",
            "country": "India",
        }},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "pending_payment"
    assert Decimal(str(body["grand_total"])) == expected_total
    gateway = ctx["client"].post(
        f"/api/v1/payments/orders/{body['order_id']}/razorpay",
        headers=_headers(ctx),
    )
    assert gateway.status_code == 200, gateway.text
    assert gateway.json()["amount"] == int(expected_total * 100)
    return body["order_id"]


def _capture_webhook(client, payment_id="pay_gateway_123", amount=20000):
    event = {
        "event": "payment.captured",
        "payload": {"payment": {"entity": {
            "id": payment_id, "order_id": "order_gateway_123",
            "amount": amount, "currency": "INR", "status": "captured",
        }}},
    }
    raw = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
    return client.post(
        "/api/v1/payments/razorpay/webhook",
        content=raw,
        headers={"X-Razorpay-Signature": signature, "Content-Type": "application/json"},
    )


def test_checkout_to_capture_commits_stock_and_is_idempotent(lifecycle, razorpay_config, monkeypatch):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)

    with ctx["Session"]() as db:
        product = db.get(Product, ctx["product_id"])
        order = db.get(Order, order_id)
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        assert product.stock_quantity == 3
        assert order.status == "pending_payment"
        assert order.payment_status == "pending"
        assert reservation.status == "reserved"
        assert payment.status == "created"

    # Browser signature verification only authorizes the attempt; it is not proof of capture.
        signature_message = "order_gateway_123|pay_gateway_123"
    checkout_signature = hmac.new(
        b"checkout-secret", signature_message.encode(), hashlib.sha256
    ).hexdigest()
    verified = ctx["client"].post(
        "/api/v1/payments/verify", headers=_headers(ctx),
        json={
            "razorpay_order_id": "order_gateway_123",
            "razorpay_payment_id": "pay_gateway_123",
            "razorpay_signature": checkout_signature,
        },
    )
    assert verified.status_code == 200
    assert verified.json()["status"] == "verification_pending_capture"
    with ctx["Session"]() as db:
        assert db.get(Order, order_id).payment_status == "pending"

    captured = _capture_webhook(ctx["client"])
    assert captured.status_code == 200, captured.text
    assert captured.json()["payment_status"] == "paid"
    duplicate = _capture_webhook(ctx["client"])
    assert duplicate.status_code == 200, duplicate.text

    with ctx["Session"]() as db:
        order = db.get(Order, order_id)
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        assert order.status == "placed"
        assert order.payment_status == "paid"
        assert payment.status == "captured"
        assert payment.signature_verified is True
        assert reservation.status == "committed"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3


def test_failed_payment_attempt_can_be_retried_without_releasing_inventory(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)

    event = {
        "event": "payment.failed",
        "payload": {"payment": {"entity": {
            "id": "pay_failed_123",
            "order_id": "order_gateway_123",
            "amount": 20000,
            "currency": "INR",
            "status": "failed",
            "method": "upi",
            "error_code": "BAD_REQUEST_ERROR",
            "error_description": "The payment was declined.",
        }}},
    }
    raw = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
    failed = ctx["client"].post(
        "/api/v1/payments/razorpay/webhook",
        content=raw,
        headers={"X-Razorpay-Signature": signature, "Content-Type": "application/json"},
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["retry_available"] is True
    assert failed.json()["payment_status"] == "pending"

    with ctx["Session"]() as db:
        order = db.get(Order, order_id)
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        assert order.status == "pending_payment"
        assert order.payment_status == "pending"
        assert payment.status == "created"
        assert payment.gateway_payment_id is None
        assert payment.gateway_response["last_failed_attempt"]["payment_id"] == "pay_failed_123"
        assert reservation.status == "reserved"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3

    retry = ctx["client"].post(
        f"/api/v1/payments/orders/{order_id}/razorpay",
        headers=_headers(ctx),
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["razorpay_order_id"] == "order_gateway_123"

    captured = _capture_webhook(ctx["client"], payment_id="pay_retry_success_123")
    assert captured.status_code == 200, captured.text
    assert captured.json()["payment_status"] == "paid"
    with ctx["Session"]() as db:
        assert db.get(Order, order_id).payment_status == "paid"
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        assert payment.status == "captured"
        assert payment.gateway_payment_id == "pay_retry_success_123"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3


def test_expiry_releases_stock_once_and_late_capture_requires_refund(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)
    monkeypatch.setattr(expiry, "SessionLocal", ctx["Session"])

    future = datetime.utcnow() + timedelta(minutes=16)
    assert expiry.expire_reservations(now=future) == 1
    assert expiry.expire_reservations(now=future + timedelta(minutes=1)) == 0

    with ctx["Session"]() as db:
        order = db.get(Order, order_id)
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        assert order.status == "payment_expired"
        assert order.payment_status == "expired"
        assert payment.status == "expired"
        assert reservation.status == "released"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 5

    late = _capture_webhook(ctx["client"])
    assert late.status_code == 200, late.text
    assert late.json()["payment_status"] == "refund_required"
    with ctx["Session"]() as db:
        order = db.get(Order, order_id)
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        assert order.status == "payment_review"
        assert order.payment_status == "refund_required"
        assert payment.status == "captured"
        assert payment.gateway_response["late_capture"] is True
        assert reservation.status == "released"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 5


def test_invalid_webhook_signature_does_not_change_payment_or_inventory(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)
    response = ctx["client"].post(
        "/api/v1/payments/razorpay/webhook",
        content=b'{"event":"payment.captured"}',
        headers={"X-Razorpay-Signature": "invalid"},
    )
    assert response.status_code == 400
    with ctx["Session"]() as db:
        assert db.get(Order, order_id).payment_status == "pending"
        assert db.scalar(select(Payment).where(Payment.order_id == order_id)).status == "created"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3


def test_insufficient_stock_checkout_rolls_back_without_creating_order(
    lifecycle, razorpay_config
):
    ctx = lifecycle
    with ctx["Session"]() as db:
        item = db.scalar(select(CartItem))
        item.quantity = 6
        db.commit()
    response = ctx["client"].post(
        "/api/v1/checkout/razorpay",
        headers=_headers(ctx),
        json={"shipping_address": {
            "full_name": "Lifecycle Test", "phone": "9000000000",
            "address_line1": "1 Test Street", "city": "Trichy",
            "state": "Tamil Nadu", "postal_code": "620001",
            "country": "India",
        }},
    )
    assert response.status_code == 409
    with ctx["Session"]() as db:
        assert db.get(Product, ctx["product_id"]).stock_quantity == 5
        assert db.scalar(select(Order)) is None
        assert db.scalar(select(InventoryReservation)) is None
        assert db.scalar(select(CartItem)).quantity == 6


def test_variant_inventory_is_reserved_and_released_independently(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    with ctx["Session"]() as db:
        cart_item = db.scalar(select(CartItem))
        db.delete(cart_item)
        variant = ProductVariant(
            product_id=ctx["product_id"], variant_type="colour",
            variant_value="Maroon", sku="LIFE-001-MAR",
            stock_quantity=4, additional_price=Decimal("25.00"),
        )
        db.add(variant)
        db.flush()
        db.add(CartItem(
            cart_id=db.scalar(select(Cart)).id,
            product_id=ctx["product_id"], variant_id=variant.id, quantity=2,
        ))
        db.commit()
        variant_id = variant.id

    order_id = _start_checkout(ctx, monkeypatch, expected_total=Decimal("250.00"))
    with ctx["Session"]() as db:
        assert db.get(Product, ctx["product_id"]).stock_quantity == 5
        assert db.get(ProductVariant, variant_id).stock_quantity == 2
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        assert reservation.variant_id == variant_id
        assert reservation.quantity == 2

    monkeypatch.setattr(expiry, "SessionLocal", ctx["Session"])
    assert expiry.expire_reservations(now=datetime.utcnow() + timedelta(minutes=16)) == 1
    with ctx["Session"]() as db:
        assert db.get(Product, ctx["product_id"]).stock_quantity == 5
        assert db.get(ProductVariant, variant_id).stock_quantity == 4
        reservation = db.scalar(select(InventoryReservation).where(
            InventoryReservation.order_id == order_id
        ))
        assert reservation.status == "released"


def test_cod_checkout_remains_available_when_razorpay_is_disabled(lifecycle, monkeypatch):
    ctx = lifecycle
    monkeypatch.setattr(settings, "razorpay_enabled", False)
    response = ctx["client"].post(
        "/api/v1/checkout/cod",
        headers=_headers(ctx),
        json={"shipping_address": {
            "full_name": "Lifecycle Test", "phone": "9000000000",
            "address_line1": "1 Test Street", "city": "Trichy",
            "state": "Tamil Nadu", "postal_code": "620001",
            "country": "India",
        }},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment_method"] == "cod"
    assert body["status"] == "placed"
    with ctx["Session"]() as db:
        payment = db.scalar(select(Payment).where(Payment.order_id == body["order_id"]))
        assert payment.gateway == "cod"
        assert payment.status == "pending"
        assert db.scalar(select(InventoryReservation)) is None
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3


def test_admin_refund_is_gateway_backed_idempotent_and_limited_to_captured_balance(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)
    _capture_webhook(ctx["client"])
    gateway_calls = []

    def fake_refund(method, path, payload=None, idempotency_key=None):
        gateway_calls.append((method, path, payload, idempotency_key))
        return {
            "id": "rfnd_test_123", "payment_id": "pay_gateway_123",
            "amount": payload["amount"], "currency": "INR",
            "status": "processed", "speed_requested": "normal",
            "acquirer_data": {"arn": "test-arn"},
        }

    monkeypatch.setattr(payments_api, "_gateway_refund_api", fake_refund)
    headers = {"Authorization": f"Bearer {ctx['admin_token']}"}
    payload = {"amount": 50, "reason": "Customer return", "request_key": "refundkey000000000001"}
    response = ctx["client"].post(
        f"/api/v1/admin/orders/{order_id}/refund", headers=headers, json=payload
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "processed"
    assert response.json()["gateway_refund_id"] == "rfnd_test_123"
    assert len(gateway_calls) == 1
    assert gateway_calls[0][2]["amount"] == 5000
    assert gateway_calls[0][3] == payload["request_key"]

    duplicate = ctx["client"].post(
        f"/api/v1/admin/orders/{order_id}/refund", headers=headers, json=payload
    )
    assert duplicate.status_code == 202
    assert duplicate.json()["reused"] is True
    assert len(gateway_calls) == 1

    with ctx["Session"]() as db:
        order = db.get(Order, order_id)
        assert order.payment_status == "partially_refunded"

    over_refund = ctx["client"].post(
        f"/api/v1/admin/orders/{order_id}/refund",
        headers=headers,
        json={"amount": 160, "reason": "Additional refund", "request_key": "refundkey000000000002"},
    )
    assert over_refund.status_code == 409
    assert "remaining refundable balance" in over_refund.json()["detail"]


def test_refund_requires_admin_and_cannot_be_manually_marked_refunded(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)
    _capture_webhook(ctx["client"])
    payload = {"amount": 100, "reason": "Return", "request_key": "refundkey000000000003"}
    denied = ctx["client"].post(
        f"/api/v1/admin/orders/{order_id}/refund",
        headers=_headers(ctx), json=payload,
    )
    assert denied.status_code == 403
    manual = ctx["client"].patch(
        f"/api/v1/admin/orders/{order_id}/payment-status",
        headers={"Authorization": f"Bearer {ctx['admin_token']}"},
        json={"payment_status": "refunded"},
    )
    assert manual.status_code == 422


def test_refund_webhook_updates_partial_refund_state(
    lifecycle, razorpay_config, monkeypatch
):
    ctx = lifecycle
    order_id = _start_checkout(ctx, monkeypatch)
    _capture_webhook(ctx["client"])
    monkeypatch.setattr(payments_api, "_gateway_refund_api", lambda *args, **kwargs: {
        "id": "rfnd_webhook_123", "amount": 10000, "currency": "INR",
        "status": "pending", "acquirer_data": {},
    })
    headers = {"Authorization": f"Bearer {ctx['admin_token']}"}
    created = ctx["client"].post(
        f"/api/v1/admin/orders/{order_id}/refund", headers=headers,
        json={"amount": 100, "reason": "Partial refund", "request_key": "refundkey000000000004"},
    )
    assert created.status_code == 202
    event = {
        "event": "refund.processed",
        "payload": {"refund": {"entity": {
            "id": "rfnd_webhook_123", "payment_id": "pay_gateway_123",
            "amount": 10000, "currency": "INR", "status": "processed",
            "receipt": "VKT-RF-refundkey000000000004",
        }}},
    }
    raw = json.dumps(event, separators=(",", ":")).encode()
    signature = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
    response = ctx["client"].post(
        "/api/v1/payments/razorpay/webhook", content=raw,
        headers={"X-Razorpay-Signature": signature, "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["refund_status"] == "processed"
    with ctx["Session"]() as db:
        assert db.get(Order, order_id).payment_status == "partially_refunded"



def _create_delivered_review_purchase(ctx):
    with ctx["Session"]() as db:
        order = Order(
            order_number="VKT-REVIEW-TEST-001", customer_id=ctx["customer_id"],
            shipping_address_snapshot={"city": "Tiruchirappalli"},
            status="delivered", payment_method="cod", payment_status="paid",
            subtotal=Decimal("200.00"), discount_total=Decimal("0.00"),
            shipping_fee=Decimal("0.00"), grand_total=Decimal("200.00"),
        )
        db.add(order)
        db.flush()
        db.add(OrderItem(
            order_id=order.id, product_id=ctx["product_id"],
            product_name_snapshot="Lifecycle Test Saree", sku_snapshot="LIFE-001",
            quantity=1, unit_price=Decimal("200.00"), line_total=Decimal("200.00"),
        ))
        db.add(Shipment(order_id=order.id, status="delivered"))
        db.commit()
        return order.id


def test_product_reviews_require_delivered_purchase_and_admin_approval(lifecycle):
    ctx = lifecycle
    headers = _headers(ctx)
    url = f"/api/v1/products/{ctx['product_id']}/reviews"
    payload = {"rating": 5, "title": "Beautiful silk saree", "body": "Excellent fabric and finishing. Very happy with this purchase."}

    blocked = ctx["client"].post(url, headers=headers, json=payload)
    assert blocked.status_code == 403
    assert "after your order has been delivered" in blocked.json()["detail"]

    _create_delivered_review_purchase(ctx)
    submitted = ctx["client"].post(url, headers=headers, json=payload)
    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["status"] == "pending"

    duplicate = ctx["client"].post(url, headers=headers, json=payload)
    assert duplicate.status_code == 409

    public_before = ctx["client"].get(url)
    assert public_before.status_code == 200
    assert public_before.json()["review_count"] == 0
    assert public_before.json()["items"] == []

    admin_headers = {"Authorization": f"Bearer {ctx['admin_token']}"}
    pending = ctx["client"].get("/api/v1/admin/reviews?status=pending", headers=admin_headers)
    assert pending.status_code == 200
    assert len(pending.json()) == 1
    review_id = pending.json()[0]["id"]

    approved = ctx["client"].patch(
        f"/api/v1/admin/reviews/{review_id}", headers=admin_headers,
        json={"status": "approved", "admin_note": "Verified order and content."},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    public_after = ctx["client"].get(url)
    assert public_after.status_code == 200
    assert public_after.json()["review_count"] == 1
    assert public_after.json()["average_rating"] == 5
    assert public_after.json()["items"][0]["verified_purchase"] is True
    assert public_after.json()["items"][0]["customer_name"] == "Lifecycle T."


def test_product_review_moderation_is_admin_only(lifecycle):
    ctx = lifecycle
    _create_delivered_review_purchase(ctx)
    url = f"/api/v1/products/{ctx['product_id']}/reviews"
    created = ctx["client"].post(url, headers=_headers(ctx), json={
        "rating": 4, "title": "Good quality", "body": "The material and design are lovely."
    })
    assert created.status_code == 201
    denied = ctx["client"].get("/api/v1/admin/reviews?status=pending", headers=_headers(ctx))
    assert denied.status_code == 403

def test_cod_checkout_with_one_time_address_completes_customer_order_and_payment_history(lifecycle):
    ctx = lifecycle
    response = ctx["client"].post(
        "/api/v1/checkout/cod",
        headers=_headers(ctx),
        json={"shipping_address": {
            "full_name": "Lifecycle Test",
            "phone": "9000000000",
            "address_line1": "1 Test Street",
            "address_line2": "Near Market",
            "city": "Tiruchirappalli",
            "state": "Tamil Nadu",
            "postal_code": "620001",
            "country": "India",
        }},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment_method"] == "cod"
    assert body["payment_status"] == "pending"
    assert body["grand_total"] == 200

    with ctx["Session"]() as db:
        order = db.get(Order, body["order_id"])
        payment = db.scalar(select(Payment).where(Payment.order_id == order.id))
        assert order.shipping_address_snapshot["address_line1"] == "1 Test Street"
        assert db.scalar(select(CustomerAddress)) is None
        assert payment.gateway == "cod"
        assert payment.status == "pending"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3
        assert db.scalar(select(CartItem)) is None

    orders = ctx["client"].get("/api/v1/orders", headers=_headers(ctx))
    assert orders.status_code == 200
    assert len(orders.json()) == 1
    assert orders.json()[0]["order_number"] == body["order_number"]

    detail = ctx["client"].get(f"/api/v1/orders/{body['order_id']}", headers=_headers(ctx))
    assert detail.status_code == 200
    assert detail.json()["shipping_address"]["city"] == "Tiruchirappalli"
    assert len(detail.json()["items"]) == 1

    history = ctx["client"].get("/api/v1/account/payments", headers=_headers(ctx))
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["gateway"] == "cod"
    assert history.json()[0]["amount"] == 200


def test_cod_checkout_with_saved_address_uses_customer_address_book(lifecycle):
    ctx = lifecycle
    with ctx["Session"]() as db:
        address = CustomerAddress(
            customer_id=ctx["customer_id"],
            full_name="Lifecycle Test",
            phone="9000000000",
            address_line1="2 Saved Street",
            address_line2="",
            city="Trichy",
            state="Tamil Nadu",
            postal_code="620002",
            country="India",
            is_default=True,
        )
        db.add(address)
        db.commit()
        address_id = address.id

    response = ctx["client"].post(
        "/api/v1/checkout/cod",
        headers=_headers(ctx),
        json={"address_id": address_id},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    with ctx["Session"]() as db:
        order = db.get(Order, body["order_id"])
        assert order.shipping_address_snapshot["address_line1"] == "2 Saved Street"
        assert order.shipping_address_snapshot["postal_code"] == "620002"
        assert db.get(Product, ctx["product_id"]).stock_quantity == 3


def test_checkout_rejects_missing_or_conflicting_address_sources(lifecycle):
    ctx = lifecycle
    missing = ctx["client"].post(
        "/api/v1/checkout/cod", headers=_headers(ctx), json={}
    )
    assert missing.status_code == 422

    conflicting = ctx["client"].post(
        "/api/v1/checkout/cod",
        headers=_headers(ctx),
        json={
            "address_id": 1,
            "shipping_address": {
                "full_name": "Lifecycle Test", "phone": "9000000000",
                "address_line1": "1 Test Street", "city": "Trichy",
                "state": "Tamil Nadu", "postal_code": "620001", "country": "India",
            },
        },
    )
    assert conflicting.status_code == 422
