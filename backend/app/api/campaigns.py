from datetime import datetime, timezone
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..models import Product
from ..models_platform import Campaign
from ..services.pricing import quote_product_price

router = APIRouter(prefix="/campaigns", tags=["campaigns"])


class CampaignPublicOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    description: str
    discount_type: str
    discount_value: Decimal
    starts_at: datetime
    ends_at: datetime
    priority: int


class ProductPriceOut(BaseModel):
    product_id: int
    base_price: Decimal
    final_price: Decimal
    discount_amount: Decimal
    campaign_id: int | None
    campaign_name: str | None


@router.get("/active", response_model=list[CampaignPublicOut])
def list_active_campaigns(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    stmt = select(Campaign).where(
        Campaign.status == "active",
        Campaign.starts_at <= now,
        Campaign.ends_at > now,
    ).order_by(Campaign.priority.asc(), Campaign.id.asc())
    return db.scalars(stmt).all()


@router.get("/products/{product_id}/price", response_model=ProductPriceOut)
def get_campaign_price(product_id: int, db: Session = Depends(get_db)):
    product = db.scalar(select(Product).where(Product.id == product_id, Product.is_active.is_(True)))
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    quote = quote_product_price(db, product)
    return ProductPriceOut(
        product_id=quote.product_id,
        base_price=quote.base_price,
        final_price=quote.final_price,
        discount_amount=quote.discount_amount,
        campaign_id=quote.campaign_id,
        campaign_name=quote.campaign_name,
    )
