from app.main import app
from app.api.chatbot import _my_orders, _sales_summary, _tool_definitions
from app.api.tryon import _normalise_image
from fastapi import HTTPException
from PIL import Image
import io


def test_chatbot_and_tryon_routes_are_registered():
    paths = {route.path for route in app.routes}
    assert "/api/v1/chatbot/status" in paths
    assert "/api/v1/chatbot/chat" in paths
    assert "/api/v1/virtual-tryon/jobs" in paths
    assert "/api/v1/virtual-tryon/jobs/{job_id}/result" in paths
    assert "/api/v1/admin/virtual-tryon/queue" in paths


def test_chatbot_tools_are_explicitly_allowlisted():
    names = {tool["name"] for tool in _tool_definitions()}
    assert names == {
        "search_products", "get_product_details", "get_active_offers",
        "get_my_orders", "get_store_sales_summary",
    }


def test_chatbot_customer_orders_require_authenticated_customer():
    result = _my_orders(None, None, None, {})
    assert "error" in result
    assert "orders" not in result


def test_chatbot_sales_summary_denies_non_admin():
    result = _sales_summary(None, "customer")
    assert "error" in result


def test_tryon_image_normalisation_returns_jpeg():
    source = io.BytesIO()
    Image.new("RGB", (32, 48), "red").save(source, format="PNG")
    output = _normalise_image(source.getvalue(), 1024 * 1024)
    with Image.open(io.BytesIO(output)) as image:
        assert image.format == "JPEG"
        assert image.size == (32, 48)


def test_tryon_image_rejects_non_image():
    try:
        _normalise_image(b"not an image", 1024)
        assert False, "Expected invalid image rejection"
    except HTTPException as exc:
        assert exc.status_code == 415



def test_virtual_tryon_endpoint_returns_jobs_without_running_provider_inline():
    import inspect
    from app.api.tryon import create_tryon_job

    assert not inspect.iscoroutinefunction(create_tryon_job)


def test_rq_worker_entrypoint_and_job_callable_are_available():
    from app.jobs import process_tryon_job
    from app.worker import main

    assert callable(process_tryon_job)
    assert callable(main)


def test_ai_credit_alert_detects_openai_quota_and_provider_balance_errors():
    import httpx
    from app.services.ai_credits import provider_credits_low, AICreditsLow

    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    quota = httpx.Response(429, json={"error": {"code": "insufficient_quota"}}, request=request)
    rate_limit = httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}, request=request)
    pruna_balance = httpx.Response(402, json={"detail": "Insufficient credits"}, request=request)

    assert provider_credits_low(httpx.HTTPStatusError("quota", request=request, response=quota))
    assert not provider_credits_low(httpx.HTTPStatusError("rate", request=request, response=rate_limit))
    assert provider_credits_low(httpx.HTTPStatusError("balance", request=request, response=pruna_balance))
    assert "add AI credits" in str(AICreditsLow(["Pruna AI", "GPT"]))


def test_checkout_requires_exactly_one_saved_or_new_address():
    from app.api.commerce import CheckoutIn
    from pydantic import ValidationError

    assert CheckoutIn(address_id=7).address_id == 7
    assert CheckoutIn(shipping_address={
        "full_name": "VKT Customer", "phone": "9876543210",
        "address_line1": "2 Main Road", "city": "Trichy",
        "state": "Tamil Nadu", "postal_code": "620003",
    }).shipping_address.city == "Trichy"
    try:
        CheckoutIn()
        assert False, "Expected address validation"
    except ValidationError:
        pass
