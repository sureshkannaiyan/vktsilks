from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.config import settings
from app.models_platform import Customer, Order, OutboundSMS
from app.services import msg91


class FakeResponse:
    content = b'{"type":"success","message":"request-123"}'

    def raise_for_status(self):
        return None

    def json(self):
        return {"type": "success", "message": "request-123"}


def test_msg91_order_sms_is_normalized_and_deduplicated(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    monkeypatch.setattr(settings, "msg91_enabled", True)
    monkeypatch.setattr(settings, "msg91_authkey", "test-authkey")
    monkeypatch.setattr(settings, "msg91_sms_template_id", "approved-flow-id")
    calls = []
    monkeypatch.setattr(msg91.httpx, "post", lambda *args, **kwargs: (calls.append((args, kwargs)) or FakeResponse()))
    try:
        customer = Customer(full_name="Test Customer", phone="9876543210")
        db.add(customer)
        db.flush()
        order = Order(
            order_number="VKT-TEST-123", customer_id=customer.id,
            shipping_address_snapshot={}, status="placed", payment_method="cod",
            payment_status="pending", subtotal=100, discount_total=0,
            shipping_fee=0, grand_total=100, customer_notes="",
        )
        db.add(order)
        db.commit()

        result = msg91.send_order_sms(db, order.id, event="placed")
        assert result["status"] == "accepted"
        assert result["provider_request_id"] == "request-123"
        assert len(calls) == 1
        args, kwargs = calls[0]
        assert args[0] == settings.msg91_sms_url
        assert kwargs["json"]["recipients"][0]["mobiles"] == "919876543210"
        assert kwargs["json"]["recipients"][0]["VAR1"] == "VKT-TEST-123"
        assert db.query(OutboundSMS).count() == 1

        duplicate = msg91.send_order_sms(db, order.id, event="placed")
        assert duplicate["duplicate"] is True
        assert len(calls) == 1
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_msg91_mobile_normalization():
    assert msg91.normalize_indian_mobile("98765 43210") == "919876543210"
    assert msg91.normalize_indian_mobile("+91-98765-43210") == "919876543210"
    assert msg91.normalize_indian_mobile("12345") is None
