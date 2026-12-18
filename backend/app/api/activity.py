from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import Product
from ..models_platform import Customer, CustomerActivity, User
from ..security import get_optional_current_user
from ..services.customer_activity import hash_session_id, link_visitor_activity

router = APIRouter(tags=["customer-activity"])

class ActivityEventIn(BaseModel):
    event_type: Literal["page_view", "product_view", "search"]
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
