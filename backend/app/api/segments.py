from datetime import datetime, timedelta
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import Customer, CustomerActivity, CustomerSegment, Order, AuditEvent, User
from ..security import require_roles

router = APIRouter(prefix="/admin/crm/segments", tags=["customer segmentation"])
ROLES = ("super_admin", "admin", "staff")
MAX_CUSTOMERS_SCANNED = 10000

class SegmentRules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_orders: int | None = Field(default=None, ge=0, le=100000)
    max_orders: int | None = Field(default=None, ge=0, le=100000)
    min_spend: float | None = Field(default=None, ge=0, le=100000000)
    max_spend: float | None = Field(default=None, ge=0, le=100000000)
    last_order_days: int | None = Field(default=None, ge=0, le=3650)
    no_order_days: int | None = Field(default=None, ge=1, le=3650)
    last_activity_days: int | None = Field(default=None, ge=0, le=3650)
    no_activity_days: int | None = Field(default=None, ge=1, le=3650)
    source: Literal["website", "phone", "showroom", "import"] | None = None
    lifecycle_status: str | None = Field(default=None, min_length=1, max_length=30)
    activity_type: Literal["page_view", "product_view", "search", "try_on_started", "cart_added", "cart_updated", "cart_removed"] | None = None
    intent_activity_days: int | None = Field(default=None, ge=1, le=3650)

class SegmentCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)
    rules: SegmentRules

BUILT_INS = {
 "new_customers":{"name":"New customers","description":"Customer profiles created in the last 30 days.","rules":{"created_days":30}},
 "repeat_buyers":{"name":"Repeat buyers","description":"Customers with at least two non-cancelled orders.","rules":{"min_orders":2}},
 "high_value":{"name":"High-value customers","description":"Customers with at least ₹25,000 in non-cancelled order value.","rules":{"min_spend":25000}},
 "inactive_90d":{"name":"Inactive for 90 days","description":"Customers with no recorded activity in the last 90 days.","rules":{"no_activity_days":90}},
 "engaged_30d":{"name":"Recently engaged","description":"Customers with activity in the last 30 days.","rules":{"last_activity_days":30}},
 "high_intent":{"name":"High purchase intent","description":"Customers with recent cart or virtual try-on activity.","rules":{"intent_activity_days":30}},
}

def _matches(customer, rules, stats, now):
    count, spend, last_order, last_activity, activity_map = stats
    if rules.get("created_days") is not None and customer.created_at < now-timedelta(days=rules["created_days"]): return False
    if rules.get("min_orders") is not None and count < rules["min_orders"]: return False
    if rules.get("max_orders") is not None and count > rules["max_orders"]: return False
    if rules.get("min_spend") is not None and float(spend or 0) < rules["min_spend"]: return False
    if rules.get("max_spend") is not None and float(spend or 0) > rules["max_spend"]: return False
    if rules.get("last_order_days") is not None and (last_order is None or last_order < now-timedelta(days=rules["last_order_days"])): return False
    if rules.get("no_order_days") is not None and last_order is not None and last_order >= now-timedelta(days=rules["no_order_days"]): return False
    if rules.get("last_activity_days") is not None and (last_activity is None or last_activity < now-timedelta(days=rules["last_activity_days"])): return False
    if rules.get("no_activity_days") is not None and last_activity is not None and last_activity >= now-timedelta(days=rules["no_activity_days"]): return False
    if rules.get("source") and customer.source != rules["source"]: return False
    if rules.get("lifecycle_status") and customer.lifecycle_status != rules["lifecycle_status"]: return False
    if rules.get("activity_type") and rules["activity_type"] not in activity_map: return False
    if rules.get("intent_activity_days") is not None:
        cutoff=now-timedelta(days=rules["intent_activity_days"])
        if not any(k in ("cart_added","try_on_started") and v and v>=cutoff for k,v in activity_map.items()): return False
    return True

def _rows(db, rules):
    now=datetime.utcnow()
    customers=db.scalars(select(Customer).order_by(Customer.created_at.desc()).limit(MAX_CUSTOMERS_SCANNED)).all()
    order_stats=db.execute(select(Order.customer_id,func.count(Order.id),func.coalesce(func.sum(Order.grand_total),0),func.max(Order.created_at))
        .where(Order.status!="cancelled").group_by(Order.customer_id)).all()
    orders={cid:(count,spend,last) for cid,count,spend,last in order_stats}
    activity_stats=db.execute(select(CustomerActivity.customer_id,CustomerActivity.activity_type,func.max(CustomerActivity.occurred_at))
        .where(CustomerActivity.customer_id.is_not(None)).group_by(CustomerActivity.customer_id,CustomerActivity.activity_type)).all()
    activities={}
    for cid,kind,occurred in activity_stats:
        activities.setdefault(cid,{})[kind]=occurred
    result=[]
    for c in customers:
        count,spend,last_order=orders.get(c.id,(0,0,None))
        amap=activities.get(c.id,{})
        last_activity=max(amap.values()) if amap else None
        if _matches(c,rules,(count,spend,last_order,last_activity,amap),now):
            result.append({"id":c.id,"full_name":c.full_name,"email":c.email,"phone":c.phone,"source":c.source,
                "lifecycle_status":c.lifecycle_status,"order_count":count,"lifetime_order_value":float(spend or 0),
                "last_order_at":last_order,"last_activity_at":last_activity})
    return result

@router.get("")
def list_segments(db:Session=Depends(get_db),actor:User=Depends(require_roles(*ROLES))):
    saved=db.scalars(select(CustomerSegment).order_by(CustomerSegment.name)).all()
    result=[{"key":k,"name":v["name"],"description":v["description"],"is_system":True,"rules":v["rules"],"customer_count":len(_rows(db,v["rules"]))} for k,v in BUILT_INS.items()]
    result += [{"key":f"custom:{s.id}","id":s.id,"name":s.name,"description":s.description,"is_system":False,"rules":s.rules,"customer_count":len(_rows(db,s.rules))} for s in saved]
    return result

@router.post("",status_code=201)
def create_segment(payload:SegmentCreate,db:Session=Depends(get_db),actor:User=Depends(require_roles(*ROLES))):
    rules=payload.rules.model_dump(exclude_none=True)
    if not rules: raise HTTPException(status_code=422,detail="Add at least one segmentation rule.")
    if rules.get("min_orders") is not None and rules.get("max_orders") is not None and rules["min_orders"]>rules["max_orders"]: raise HTTPException(status_code=422,detail="Minimum orders cannot exceed maximum orders.")
    if rules.get("min_spend") is not None and rules.get("max_spend") is not None and rules["min_spend"]>rules["max_spend"]: raise HTTPException(status_code=422,detail="Minimum spend cannot exceed maximum spend.")
    if db.scalar(select(CustomerSegment.id).where(func.lower(CustomerSegment.name)==payload.name.strip().lower())): raise HTTPException(status_code=409,detail="A segment with this name already exists.")
    s=CustomerSegment(name=payload.name.strip(),description=payload.description.strip(),rules=rules,created_by=actor.id)
    db.add(s);db.flush()
    db.add(AuditEvent(actor_user_id=actor.id,action="crm.segment_created",entity_type="customer_segment",entity_id=str(s.id),details={"name":s.name,"rule_keys":sorted(rules)}))
    db.commit()
    return {"id":s.id,"key":f"custom:{s.id}","name":s.name,"customer_count":len(_rows(db,rules))}

@router.get("/members")
def segment_members(segment:str=Query(min_length=2,max_length=40),limit:int=Query(default=100,ge=1,le=200),offset:int=Query(default=0,ge=0),db:Session=Depends(get_db),actor:User=Depends(require_roles(*ROLES))):
    if segment in BUILT_INS: rules=BUILT_INS[segment]["rules"]
    elif segment.startswith("custom:") and segment[7:].isdigit():
        s=db.get(CustomerSegment,int(segment[7:]))
        if s is None: raise HTTPException(status_code=404,detail="Segment not found.")
        rules=s.rules
    else: raise HTTPException(status_code=404,detail="Segment not found.")
    rows=_rows(db,rules)
    return {"segment":segment,"total":len(rows),"items":rows[offset:offset+limit],"truncated":len(rows)>=MAX_CUSTOMERS_SCANNED}
