from decimal import Decimal
import hashlib
import hmac

from fastapi import HTTPException

from app.api.payments import _paise, _signature_valid
from app.api.commerce import _require_razorpay_checkout_ready
from app.config import settings


def test_rupees_are_converted_to_exact_paise():
    assert _paise(Decimal("1250.50")) == 125050
    assert _paise(Decimal("0.01")) == 1


def test_checkout_signature_uses_hmac_sha256():
    secret = "test-secret"
    message = "order_123|pay_456"
    signature = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    assert _signature_valid(secret, message, signature)
    assert not _signature_valid(secret, message, signature + "x")


def test_checkout_signature_rejects_wrong_secret():
    message = "order_123|pay_456"
    signature = hmac.new(b"correct-secret", message.encode(), hashlib.sha256).hexdigest()
    assert not _signature_valid("wrong-secret", message, signature)


def test_razorpay_checkout_requires_enabled_gateway_and_webhook(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_enabled", False)
    monkeypatch.setattr(settings, "razorpay_key_id", "key_test")
    monkeypatch.setattr(settings, "razorpay_key_secret", "secret")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "webhook")
    try:
        _require_razorpay_checkout_ready()
        assert False, "Expected disabled checkout to be rejected"
    except HTTPException as exc:
        assert exc.status_code == 503


def test_razorpay_checkout_requires_webhook_secret(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_enabled", True)
    monkeypatch.setattr(settings, "razorpay_key_id", "key_test")
    monkeypatch.setattr(settings, "razorpay_key_secret", "secret")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "")
    try:
        _require_razorpay_checkout_ready()
        assert False, "Expected missing webhook secret to be rejected"
    except HTTPException as exc:
        assert exc.status_code == 503


def test_razorpay_checkout_accepts_complete_configuration(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_enabled", True)
    monkeypatch.setattr(settings, "razorpay_key_id", "key_test")
    monkeypatch.setattr(settings, "razorpay_key_secret", "secret")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "webhook")
    _require_razorpay_checkout_ready()
