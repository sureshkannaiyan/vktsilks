from fastapi.testclient import TestClient
from app.main import app


def test_health_endpoint():
    response = TestClient(app).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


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
        "/api/v1/payments/verify",
        "/api/v1/payments/razorpay/webhook",
        "/api/v1/orders",
        "/api/v1/account/addresses",
        "/api/v1/admin/orders",
        "/api/v1/admin/dashboard/summary",
        "/api/v1/admin/products",
        "/api/v1/admin/media/products",
        "/api/v1/admin/media/brand",
        "/api/v1/admin/campaigns",
        "/api/v1/admin/crm/customers",
        "/api/v1/admin/crm/leads",
        "/api/v1/admin/crm/follow-ups",
        "/api/v1/admin/site-settings/{key}",
        "/api/v1/admin/homepage/sections/{section_key}",
        "/api/v1/storefront/homepage",
        "/api/v1/products",
    }
    assert expected.issubset(paths)
