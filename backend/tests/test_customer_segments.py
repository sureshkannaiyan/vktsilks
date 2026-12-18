import pytest
from pydantic import ValidationError
from datetime import datetime, timedelta
from app.api.segments import SegmentRules, SegmentCreate, BUILT_INS, _matches

def test_segment_rules_reject_unknown_fields():
    with pytest.raises(ValidationError):
        SegmentRules.model_validate({"min_orders":2,"raw_sql":"drop table customers"})

def test_segment_rules_bounds():
    assert SegmentRules(min_orders=2,max_orders=5).max_orders == 5

def test_system_segments_exist():
    assert {"new_customers","repeat_buyers","high_value","inactive_90d","engaged_30d","high_intent"} <= set(BUILT_INS)

def test_high_intent_requires_recent_cart_or_tryon():
    now=datetime.utcnow()
    customer=type("C",(),{"created_at":now,"source":"website","lifecycle_status":"new"})()
    assert _matches(customer,{"intent_activity_days":30},(0,0,None,now,{"cart_added":now-timedelta(days=2)}),now)
    assert not _matches(customer,{"intent_activity_days":30},(0,0,None,now,{"try_on_started":now-timedelta(days=40)}),now)

def test_saved_segment_requires_rule_schema():
    assert SegmentCreate(name="Repeat buyers",rules=SegmentRules(min_orders=2)).rules.min_orders==2
