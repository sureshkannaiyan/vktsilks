from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app
from app.models_platform import Customer, CustomerActivity, Order, OrderItem, User
from app.security import create_access_token


@pytest.fixture
def analytics_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    with TestingSession() as db:
        admin = User(
            full_name="Analytics Admin",
            email="analytics-admin@example.test",
            password_hash="not-used",
            role="admin",
            is_active=True,
        )
        customer = Customer(
            full_name="Analytics Customer",
            email="analytics-customer@example.test",
            source="website",
        )
        db.add_all([admin, customer])
        db.flush()
        order = Order(
            order_number="VKT-ANALYTICS-001",
            customer_id=customer.id,
            shipping_address_snapshot={"city": "Tiruchirappalli"},
            status="placed",
            payment_method="cod",
            payment_status="pending",
            subtotal=Decimal("150.00"),
            discount_total=Decimal("0.00"),
            shipping_fee=Decimal("0.00"),
            grand_total=Decimal("150.00"),
            created_at=datetime.utcnow() - timedelta(days=1),
        )
        db.add(order)
        db.flush()
        db.add(OrderItem(
            order_id=order.id, product_name_snapshot="Retail Silk Saree", sku_snapshot="RET-001",
            quantity=2, pricing_mode="retail", unit_price=Decimal("100.00"),
            unit_cost_snapshot=Decimal("60.00"), discount_amount=Decimal("0.00"),
            bulk_discount_amount=Decimal("0.00"), line_total=Decimal("200.00"),
        ))
        wholesale_order = Order(
            order_number="VKT-ANALYTICS-002", customer_id=customer.id,
            shipping_address_snapshot={"city": "Tiruchirappalli"}, status="placed",
            payment_method="razorpay", payment_status="paid",
            subtotal=Decimal("300.00"), discount_total=Decimal("30.00"),
            shipping_fee=Decimal("0.00"), grand_total=Decimal("270.00"),
            created_at=datetime.utcnow() - timedelta(days=2),
        )
        db.add(wholesale_order)
        db.flush()
        db.add(OrderItem(
            order_id=wholesale_order.id, product_name_snapshot="Wholesale Cotton Saree", sku_snapshot="WHO-001",
            quantity=5, pricing_mode="wholesale", unit_price=Decimal("60.00"),
            unit_cost_snapshot=Decimal("35.00"), discount_amount=Decimal("6.00"),
            bulk_discount_amount=Decimal("6.00"), line_total=Decimal("270.00"),
        ))
        db.add_all([
            CustomerActivity(
                customer_id=customer.id,
                session_hash="a" * 64,
                activity_type="page_view",
                details={"page_key": "home"},
            ),
            CustomerActivity(
                customer_id=customer.id,
                session_hash="a" * 64,
                activity_type="product_view",
                reference_type="product",
                reference_id=987654,
                details={"product_name": "Analytics Test Saree"},
            ),
            CustomerActivity(
                customer_id=customer.id,
                session_hash="a" * 64,
                activity_type="search",
                details={"query_length": 12, "result_count": 0},
            ),
        ])
        db.commit()
        admin_id = admin.id

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    token = create_access_token(User(id=admin_id, role="admin"))
    client = TestClient(app)
    yield client, {"Authorization": f"Bearer {token}"}
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_sales_forecast_returns_seven_day_projection_for_cod_and_paid_orders(analytics_client):
    client, headers = analytics_client
    response = client.get(
        "/api/v1/admin/reports/sales-forecast?days=7&history_days=30",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["horizon_days"] == 7
    assert payload["historical"]["orders"] == 2
    assert Decimal(str(payload["historical"]["revenue"])) == Decimal("420.00")
    assert len(payload["forecast"]["daily"]) == 7
    assert payload["confidence"] == "very_low"
    assert "not a guarantee" in payload["note"]


def test_customer_engagement_report_returns_aggregate_funnel_and_private_search_insights(analytics_client):
    client, headers = analytics_client
    response = client.get("/api/v1/admin/reports/customer-engagement", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["summary"]["total_events"] == 3
    assert payload["summary"]["unique_sessions"] == 1
    assert payload["summary"]["engaged_customers"] == 1
    assert payload["search_insights"]["searches"] == 1
    assert payload["search_insights"]["zero_result_searches"] == 1
    assert "Raw search phrases are not stored" in payload["search_insights"]["privacy_note"]
    assert all("search_text" not in item for item in payload["funnel"])


def test_analytics_report_parameters_are_bounded_and_require_admin_access(analytics_client):
    client, headers = analytics_client
    invalid = client.get(
        "/api/v1/admin/reports/sales-forecast?days=45&history_days=30",
        headers=headers,
    )
    assert invalid.status_code == 422
    denied = client.get("/api/v1/admin/reports/customer-engagement")
    assert denied.status_code == 401


def test_sales_report_includes_retail_wholesale_bulk_repeat_and_period_metrics(analytics_client):
    client, headers = analytics_client
    response = client.get("/api/v1/admin/reports/sales", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    mix = {item["pricing_mode"]: item for item in payload["sales_by_pricing_mode"]}
    assert mix["retail"]["units"] == 2
    assert mix["wholesale"]["units"] == 5
    assert Decimal(str(payload["bulk_offers"]["discount_saved"])) == Decimal("30.00")
    assert payload["bulk_offers"]["products"][0]["product"] == "Wholesale Cotton Saree"
    assert payload["customer_retention"]["repeat_customers"] == 1
    assert payload["customer_retention"]["repeat_customer_rate_pct"] == 100
    assert len(payload["period_comparison"]["weekly"]) >= 1
    assert len(payload["period_comparison"]["monthly"]) >= 1
    assert len(payload["period_comparison"]["yearly"]) >= 1


def test_delivery_report_tracks_courier_and_shipment_progression(analytics_client):
    client, headers = analytics_client
    saved = client.put(
        "/api/v1/admin/orders/1/shipment",
        headers=headers,
        json={"courier_name": "VKT Logistics", "awb_number": "VKT-AWB-1001",
              "tracking_url": "https://courier.example/track/VKT-AWB-1001", "notes": "Handle with care"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "packed"

    dispatched = client.patch(
        "/api/v1/admin/orders/1/shipment/status", headers=headers,
        json={"status": "dispatched", "description": "Handed to courier", "location": "Trichy"},
    )
    assert dispatched.status_code == 200, dispatched.text
    in_transit = client.patch(
        "/api/v1/admin/orders/1/shipment/status", headers=headers,
        json={"status": "in_transit", "description": "Moving to destination hub", "location": "Chennai"},
    )
    assert in_transit.status_code == 200, in_transit.text
    assert len(in_transit.json()["events"]) == 3

    report = client.get("/api/v1/admin/shipping/reports", headers=headers)
    assert report.status_code == 200, report.text
    payload = report.json()
    assert payload["summary"]["total_shipments"] == 1
    assert payload["summary"]["pending"] == 1
    assert payload["by_status"] == [{"status": "in_transit", "shipments": 1}]
    assert payload["by_courier"][0]["courier"] == "VKT Logistics"
    assert payload["recent_shipments"][0]["awb_number"] == "VKT-AWB-1001"

    invalid = client.patch(
        "/api/v1/admin/orders/1/shipment/status", headers=headers,
        json={"status": "packed"},
    )
    assert invalid.status_code == 409


def test_shipment_report_requires_admin_authentication(analytics_client):
    client, _ = analytics_client
    response = client.get("/api/v1/admin/shipping/reports")
    assert response.status_code == 401
