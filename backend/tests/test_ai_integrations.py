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
