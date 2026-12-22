from decimal import Decimal
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Product
from app.models_platform import BackInStockSubscription
from app.api import back_in_stock


@pytest.fixture
def db_session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Session()
    product = Product(
        sku="VKT-BIS-001", slug="vkt-back-in-stock-test", name="Test Silk Saree",
        category="Silk Sarees", description="Test product", price=Decimal("1500.00"),
        stock_quantity=0, is_active=True,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    try:
        yield db, product
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_customer_can_subscribe_and_duplicate_email_is_normalized(db_session):
    db, product = db_session
    payload = back_in_stock.BackInStockSubscribeIn(email=" Shopper@Example.com ", customer_name="Shopper")
    first = back_in_stock.subscribe_back_in_stock(product.id, payload, db)
    second = back_in_stock.subscribe_back_in_stock(
        product.id, back_in_stock.BackInStockSubscribeIn(email="shopper@example.com"), db
    )
    rows = db.scalars(select(BackInStockSubscription)).all()
    assert first["status"] == "subscribed"
    assert second["id"] == first["id"]
    assert len(rows) == 1
    assert rows[0].email == "shopper@example.com"


def test_subscription_rejects_invalid_email_and_in_stock_product(db_session):
    db, product = db_session
    with pytest.raises(HTTPException) as invalid:
        back_in_stock.subscribe_back_in_stock(
            product.id, back_in_stock.BackInStockSubscribeIn(email="not-an-email"), db
        )
    assert invalid.value.status_code == 422
    product.stock_quantity = 2
    db.commit()
    with pytest.raises(HTTPException) as available:
        back_in_stock.subscribe_back_in_stock(
            product.id, back_in_stock.BackInStockSubscribeIn(email="shopper@example.com"), db
        )
    assert available.value.status_code == 409


def test_restock_dispatch_sends_one_time_email_and_records_history(db_session, monkeypatch):
    db, product = db_session
    row = BackInStockSubscription(product_id=product.id, email="shopper@example.com", status="subscribed")
    db.add(row)
    db.commit()
    sent = []
    monkeypatch.setattr(back_in_stock, "send_email", lambda *args, **kwargs: sent.append(kwargs) or {"status": "sent"})
    product.stock_quantity = 4
    db.commit()

    result = back_in_stock.dispatch_back_in_stock_notifications(db, product.id)
    db.refresh(row)
    assert result == {"matched": 1, "sent": 1}
    assert row.status == "notified"
    assert row.notified_at is not None
    assert row.notification_attempts == 1
    assert sent[0]["recipient"] == "shopper@example.com"
    assert sent[0]["category"] == "back_in_stock"

    again = back_in_stock.dispatch_back_in_stock_notifications(db, product.id)
    assert again == {"matched": 0, "sent": 0}
    assert len(sent) == 1


def test_failed_email_keeps_subscription_retryable(db_session, monkeypatch):
    db, product = db_session
    row = BackInStockSubscription(product_id=product.id, email="shopper@example.com", status="subscribed")
    db.add(row)
    product.stock_quantity = 1
    db.commit()
    monkeypatch.setattr(back_in_stock, "send_email", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("SMTP unavailable")))

    result = back_in_stock.dispatch_back_in_stock_notifications(db, product.id)
    db.refresh(row)
    assert result == {"matched": 1, "sent": 0}
    assert row.status == "subscribed"
    assert row.notification_attempts == 1
    assert "RuntimeError" in row.last_error


def test_back_in_stock_routes_are_registered():
    from app.main import app
    paths = {route.path for route in app.routes}
    assert "/api/v1/products/{product_id}/back-in-stock" in paths
    assert "/api/v1/admin/back-in-stock/subscriptions" in paths
    assert "/api/v1/admin/back-in-stock/subscriptions/{subscription_id}/retry" in paths
