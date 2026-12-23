from fastapi.testclient import TestClient
from app.main import app


def test_health_endpoint():
    response = TestClient(app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


from fastapi.testclient import TestClient
from app.main import app


def test_coupon_routes_are_registered():
    paths = {route.path for route in app.routes}
    assert "/api/v1/admin/coupons" in paths
    assert "/api/v1/admin/coupons/{coupon_id}/status" in paths
    assert "/api/v1/coupons/validate" in paths


def test_crm_live_activity_and_report_routes_are_registered():
    paths = {route.path for route in app.routes}
    assert "/api/v1/admin/crm/live-users" in paths
    assert "/api/v1/admin/crm/reports" in paths
    assert "/api/v1/activity" in paths


def test_expected_platform_routes_are_registered():
    paths = {route.path for route in app.routes}
    expected = {
        "/api/v1/auth/login",
        "/api/v1/auth/me",
        "/api/v1/auth/register",
        "/api/v1/cart",
        "/api/v1/wishlist",
        "/api/v1/products/categories",
        "/api/v1/cart/items",
        "/api/v1/checkout/cod",
        "/api/v1/payments/orders/{order_id}/razorpay",
        "/api/v1/virtual-tryon/history",
        "/api/v1/virtual-tryon/jobs/{job_id}/input",
        "/api/v1/virtual-tryon/jobs/{job_id}",
        "/api/v1/payments/verify",
        "/api/v1/payments/razorpay/webhook",
        "/api/v1/admin/orders/{order_id}/refund",
        "/api/v1/admin/payments/refunds",
        "/api/v1/admin/payments/refunds/{refund_id}/refresh",
        "/api/v1/orders",
        "/api/v1/account/addresses",
        "/api/v1/account/profile",
        "/api/v1/account/addresses/{address_id}",
        "/api/v1/admin/orders",
        "/api/v1/admin/shipping",
        "/api/v1/admin/shipping/reports",
        "/api/v1/admin/orders/{order_id}/shipment",
        "/api/v1/admin/orders/{order_id}/shipment/status",
        "/api/v1/admin/dashboard/summary",
        "/api/v1/admin/reports/sales-forecast",
        "/api/v1/admin/reports/customer-engagement",
        "/api/v1/admin/products",
        "/api/v1/admin/products/catalogue",
        "/api/v1/admin/products/bulk-status",
        "/api/v1/admin/media/products",
        "/api/v1/admin/media/brand",
        "/api/v1/admin/cms/ai-design",
        "/api/v1/admin/cms/generate-image",
        "/api/v1/admin/cms/upload-image",
        "/api/v1/admin/cms/designs",
        "/api/v1/admin/cms/designs/{section_key}/activate",
        "/api/v1/admin/campaigns",
        "/api/v1/admin/crm/customers",
        "/api/v1/admin/crm/leads",
        "/api/v1/admin/crm/follow-ups",
        "/api/v1/admin/site-settings/{key}",
        "/api/v1/admin/homepage/sections/{section_key}",
        "/api/v1/storefront/homepage",
        "/api/v1/products",
        "/api/v1/products/{product_id}/back-in-stock",
        "/api/v1/admin/back-in-stock/subscriptions",
        "/api/v1/admin/back-in-stock/subscriptions/{subscription_id}/retry",
        "/api/v1/products/{product_id}/reviews",
        "/api/v1/products/{product_id}/reviews/{review_id}",
        "/api/v1/admin/reviews",
        "/api/v1/admin/reviews/{review_id}",
    }
    assert expected.issubset(paths)


def test_razorpay_checkout_route_is_registered():
    from app.main import app
    paths = {route.path for route in app.routes}
    assert "/api/v1/checkout/razorpay" in paths
    assert "/api/v1/payments/orders/{order_id}/razorpay" in paths


def test_inventory_reservation_model_has_expiry_and_terminal_states():
    from app.models_platform import InventoryReservation
    columns = InventoryReservation.__table__.columns
    assert "expires_at" in columns
    assert "status" in columns
    assert "released_at" in columns
    assert "committed_at" in columns


def test_product_review_model_has_moderation_and_verified_purchase_fields():
    from app.models_platform import ProductReview
    columns = ProductReview.__table__.columns
    assert {"product_id", "customer_id", "order_id", "rating", "body", "status", "moderated_by", "moderated_at"}.issubset(set(columns.keys()))
    constraints = [c for c in ProductReview.__table__.constraints if c.__class__.__name__ == "UniqueConstraint"]
    assert any(set(c.columns.keys()) == {"customer_id", "product_id"} for c in constraints)
