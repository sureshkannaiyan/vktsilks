from decimal import Decimal
import hashlib
import hmac

from app.api.payments import _paise, _signature_valid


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
