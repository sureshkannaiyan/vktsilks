from pydantic import ValidationError
import pytest
from app.api.activity import ActivityEventIn
from app.services.customer_activity import hash_session_id
from app.models_platform import CustomerActivity
from app.main import app


def test_activity_event_requires_product_id_for_product_view():
    with pytest.raises(ValidationError):
        ActivityEventIn(event_type="product_view")


def test_search_event_does_not_retain_raw_search_text():
    event = ActivityEventIn(event_type="search", query_length=8, result_count=3, search_text="not stored")
    assert event.query_length == 8
    assert not hasattr(event, "search_text")


def test_visitor_session_ids_are_hashed_and_validated():
    raw = "a1234567-b123-4cde-8fgh-123456789012"
    digest = hash_session_id(raw)
    assert digest and len(digest) == 64 and raw not in digest
    assert hash_session_id("short") is None


def test_customer_activity_supports_anonymous_sessions():
    assert CustomerActivity.__table__.columns["customer_id"].nullable is True
    assert CustomerActivity.__table__.columns["session_hash"].nullable is True


def test_activity_endpoint_is_registered():
    assert "/api/v1/activity" in {route.path for route in app.routes}
