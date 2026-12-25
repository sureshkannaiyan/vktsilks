from app.main import app
from app.api.chatbot import _redact_personal_data, _tool_definitions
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
    assert "/api/v1/admin/chat-interactions" in paths


def test_chatbot_enforces_fifteen_word_message_limit():
    import pytest
    from pydantic import ValidationError
    from app.api.chatbot import ChatRequest

    assert len(ChatRequest(message="Show me red silk sarees under five thousand rupees please").message.split()) == 10
    with pytest.raises(ValidationError):
        ChatRequest(message="one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen")


def test_chatbot_tools_are_explicitly_allowlisted():
    names = {tool["name"] for tool in _tool_definitions()}
    assert names == {
        "search_products", "get_product_details", "get_active_offers",
        "recommend_products",
    }
    assert not any("order" in name or "payment" in name or "customer" in name or
                   "wallet" in name or "staff" in name or "admin" in name
                   for name in names)


def test_chatbot_database_access_is_read_only_and_does_not_write_audit_events():
    import inspect
    from app.api import chatbot

    source = inspect.getsource(chatbot)
    assert 'SET TRANSACTION READ ONLY' in source
    assert '_persist_audit_event' not in source
    execute_source = inspect.getsource(chatbot._execute_tool)
    assert 'db.add(' not in execute_source
    assert 'db.commit(' not in execute_source
    assert 'db.delete(' not in execute_source
    assert 'get_chatbot_db' in source
    assert 'get_db' in source


def test_chatbot_public_tool_allowlist_has_no_private_data_tools():
    from app.api.chatbot import chat
    import inspect
    source = inspect.getsource(chat)
    assert "oauth2_scheme" not in source
    assert "get_my_orders" not in source
    assert "get_store_sales_summary" not in source


def test_chatbot_redacts_contact_and_payment_like_identifiers():
    safe = _redact_personal_data("Email person@example.com or call +91 9876543210, card 1234567890123456")
    assert "person@example.com" not in safe
    assert "9876543210" not in safe
    assert "1234567890123456" not in safe
    assert "[email redacted]" in safe
    assert "[phone redacted]" in safe
    assert "[number redacted]" in safe
    safe_sensitive = _redact_personal_data("PAN ABCDE1234F and UPI suresh@upi")
    assert "ABCDE1234F" not in safe_sensitive
    assert "suresh@upi" not in safe_sensitive
    assert "[tax id redacted]" in safe_sensitive
    assert "[UPI id redacted]" in safe_sensitive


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



def test_tryon_provider_wallet_exhaustion_is_reported_to_customer(monkeypatch):
    import httpx
    import pytest
    import app.jobs as jobs
    from app.services.ai_credits import AICreditsLow

    def failed_response(status, payload):
        request = httpx.Request("POST", "https://provider.example/predictions")
        response = httpx.Response(status, json=payload, request=request)
        return httpx.HTTPStatusError("provider failure", request=request, response=response)

    def run_coroutine(coro):
        try:
            coro.send(None)
        except StopIteration as result:
            return result.value

    async def pruna_low(*args, **kwargs):
        # _run_pruna is called with the kiosk prompt keyword even in non-kiosk mode.
        # Accept the production call signature so the test exercises the intended 402 response.
        raise failed_response(402, {"detail": "wallet balance insufficient"})

    async def gpt_low(*args):
        raise failed_response(429, {"error": {"code": "insufficient_quota"}})

    monkeypatch.setattr(jobs.asyncio, "run", run_coroutine)
    monkeypatch.setattr(jobs, "_run_pruna", pruna_low)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt_low)
    monkeypatch.setattr(jobs.settings, "tryon_provider", "pruna")
    monkeypatch.setattr(jobs.settings, "tryon_fallback_enabled", True)

    with pytest.raises(AICreditsLow) as exc:
        jobs._run_tryon_with_fallback(b"person", b"garment", "garment.jpg", "VKT saree")

    assert exc.value.providers == ["Pruna AI", "GPT"]
    assert "add AI credits" in str(exc.value)


def test_pruna_is_always_primary_even_if_legacy_provider_setting_says_openai(monkeypatch):
    import app.jobs as jobs

    calls = []
    def run_coroutine(coro):
        try:
            coro.send(None)
        except StopIteration as result:
            return result.value

    async def pruna_success(*args, **kwargs):
        calls.append("pruna")
        return b"pruna-image"

    async def gpt_should_not_run(*args, **kwargs):
        calls.append("gpt")
        raise AssertionError("GPT must only run when Pruna fails")

    monkeypatch.setattr(jobs.asyncio, "run", run_coroutine)
    monkeypatch.setattr(jobs, "_run_pruna", pruna_success)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt_should_not_run)
    monkeypatch.setattr(jobs.settings, "tryon_provider", "openai")
    monkeypatch.setattr(jobs.settings, "tryon_fallback_enabled", False)

    result, provider = jobs._run_tryon_with_fallback(b"person", b"garment", "garment.jpg", "VKT saree")
    assert result == b"pruna-image"
    assert provider == "primary"
    assert calls == ["pruna"]


def test_tryon_fallback_success_does_not_block_when_pruna_wallet_is_low(monkeypatch):
    import httpx
    import app.jobs as jobs

    request = httpx.Request("POST", "https://api.pruna.ai/v1/predictions")
    response = httpx.Response(402, json={"detail": "insufficient credits"}, request=request)
    error = httpx.HTTPStatusError("provider failure", request=request, response=response)

    def run_coroutine(coro):
        try:
            coro.send(None)
        except StopIteration as result:
            return result.value

    async def pruna_low(*args):
        raise error

    async def gpt_success(*args):
        return b"generated-image"

    monkeypatch.setattr(jobs.asyncio, "run", run_coroutine)
    monkeypatch.setattr(jobs, "_run_pruna", pruna_low)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt_success)
    monkeypatch.setattr(jobs.settings, "tryon_provider", "pruna")
    monkeypatch.setattr(jobs.settings, "tryon_fallback_enabled", True)

    result, provider = jobs._run_tryon_with_fallback(b"person", b"garment", "garment.jpg", "VKT saree")
    assert result == b"generated-image"
    assert provider == "fallback"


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


def test_kiosk_tryon_uses_gpt_only_without_calling_pruna(monkeypatch):
    import app.jobs as jobs

    calls = []
    def run_coroutine(coro):
        try:
            coro.send(None)
        except StopIteration as result:
            return result.value

    async def pruna_should_not_run(*args, **kwargs):
        calls.append("pruna")
        raise AssertionError("Kiosk must not call Pruna")

    async def gpt_success(*args, **kwargs):
        calls.append(("gpt", kwargs.get("kiosk_mode")))
        return b"kiosk-gpt-image"

    monkeypatch.setattr(jobs.asyncio, "run", run_coroutine)
    monkeypatch.setattr(jobs, "_run_pruna", pruna_should_not_run)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt_success)

    result, provider = jobs._run_tryon_with_fallback(
        b"customer-and-cloth", b"same-photo", "kiosk.jpg", "Kiosk camera cloth", kiosk_mode=True
    )
    assert result == b"kiosk-gpt-image"
    assert provider == "GPT"
    assert calls == [("gpt", True)]
