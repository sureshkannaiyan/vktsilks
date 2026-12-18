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
    Cart, CartItem, Customer, InventoryReservation, Order, Payment, User,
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
