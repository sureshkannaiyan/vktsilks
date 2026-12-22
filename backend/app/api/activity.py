from typing import Literal
from datetime import datetime, timedelta
from sqlalchemy import select, func
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import Product
from ..models_platform import Customer, CustomerActivity, User
from ..security import require_roles
from ..security import get_optional_current_user
from ..services.customer_activity import hash_session_id, link_visitor_activity

router = APIRouter(tags=["customer-activity"])

class ActivityEventIn(BaseModel):
    event_type: Literal["page_view", "product_view", "search", "heartbeat"]
    product_id: int | None = Field(default=None, ge=1)
    page_key: Literal["home", "shop", "product", "cart", "account"] | None = None
    query_length: int | None = Field(default=None, ge=0, le=120)
    result_count: int | None = Field(default=None, ge=0, le=10000)

    @model_validator(mode="after")
    def validate_event_fields(self):
        if self.event_type == "product_view" and self.product_id is None:
            raise ValueError("product_id is required for product_view")
        if self.event_type == "search" and self.query_length is None:
            raise ValueError("query_length is required for search")
        return self

@router.post("/activity", status_code=202)
def record_storefront_activity(
    payload: ActivityEventIn,
    session_id: str | None = Header(default=None, alias="X-VKT-Session"),
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_current_user),
):
    digest = hash_session_id(session_id)
    if session_id and digest is None:
        raise HTTPException(status_code=422, detail="Invalid visitor session identifier")
    if user and user.role != "customer":
        raise HTTPException(status_code=403, detail="Storefront activity is only available to customer accounts")
    customer = db.query(Customer).filter(Customer.user_id == user.id).first() if user else None
    if customer and digest:
        link_visitor_activity(db, customer, session_id)
    if customer is None and digest is None:
        raise HTTPException(status_code=422, detail="A visitor session identifier is required")

    details: dict = {}
    reference_type = None
    reference_id = None
    if payload.event_type == "product_view":
        product = db.get(Product, payload.product_id)
        if product is None or not product.is_active:
            raise HTTPException(status_code=404, detail="Product not found")
        reference_type, reference_id = "product", product.id
        details = {"product_name": product.name, "category": product.category}
    elif payload.event_type == "search":
        # Deliberately store search length and result count, never the raw search text.
        details = {"query_length": payload.query_length, "result_count": payload.result_count}
    elif payload.page_key:
        details = {"page_key": payload.page_key}

    db.add(CustomerActivity(
        customer_id=customer.id if customer else None,
        session_hash=digest,
        activity_type=payload.event_type,
        reference_type=reference_type,
        reference_id=reference_id,
        details=details,
    ))
    db.commit()
    return {"accepted": True}


@router.get("/admin/crm/live-users")
def list_live_customer_sessions(
    window_minutes: int = 3,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Return recent storefront sessions; only pseudonymous session hashes are stored."""
    window_minutes = min(max(window_minutes, 1), 15)
    cutoff = datetime.utcnow() - timedelta(minutes=window_minutes)
    grouped = db.execute(
        select(CustomerActivity.session_hash, func.max(CustomerActivity.occurred_at).label("last_seen"))
        .where(CustomerActivity.session_hash.is_not(None), CustomerActivity.occurred_at >= cutoff)
        .group_by(CustomerActivity.session_hash)
        .order_by(func.max(CustomerActivity.occurred_at).desc())
        .limit(200)
    ).all()
    sessions = []
    for digest, last_seen in grouped:
        latest = db.scalar(
            select(CustomerActivity)
            .where(CustomerActivity.session_hash == digest, CustomerActivity.occurred_at == last_seen)
            .order_by(CustomerActivity.id.desc()).limit(1)
        )
        if latest is None:
            continue
        customer = db.get(Customer, latest.customer_id) if latest.customer_id else None
        details = latest.details or {}
        sessions.append({
            "visitor_type": "customer" if customer else "anonymous",
            "customer_name": customer.full_name if customer else "Anonymous visitor",
            "email": customer.email if customer else None,
            "phone": customer.phone if customer else None,
            "page": details.get("page_key") or "Storefront",
            "activity": latest.activity_type,
            "product_name": details.get("product_name"),
            "last_seen": last_seen,
        })
    return {"active_count": len(sessions), "window_minutes": window_minutes, "items": sessions}
