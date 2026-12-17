from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..models import Product
from ..models_platform import Campaign, CampaignCategory, CampaignProduct

CENT = Decimal("0.01")


@dataclass(frozen=True)
class PriceQuote:
    product_id: int
    base_price: Decimal
    final_price: Decimal
    discount_amount: Decimal
    campaign_id: int | None
    campaign_name: str | None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def quote_product_price(db: Session, product: Product, now: datetime | None = None) -> PriceQuote:
    """Apply one eligible campaign only; lower numeric priority wins, then lower ID.

    Product.sale_price is treated as the current selling price before campaigns.
    Campaigns never mutate catalogue prices or historical order snapshots.
    """
    instant = now or _utc_now()
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)

    base = Decimal(str(product.sale_price if product.sale_price is not None else product.price))
    base = max(base, Decimal("0.00")).quantize(CENT, rounding=ROUND_HALF_UP)
    stmt = select(Campaign).where(
        Campaign.status == "active",
        Campaign.starts_at <= instant,
        Campaign.ends_at > instant,
    ).order_by(Campaign.priority.asc(), Campaign.id.asc())
    candidates = db.scalars(stmt).all()

    eligible: list[Campaign] = []
    for campaign in candidates:
        if campaign.apply_to_all:
            eligible.append(campaign)
            continue
        product_match = db.scalar(select(CampaignProduct.id).where(
            CampaignProduct.campaign_id == campaign.id,
            CampaignProduct.product_id == product.id,
        ).limit(1))
        category_match = db.scalar(select(CampaignCategory.id).where(
            CampaignCategory.campaign_id == campaign.id,
            CampaignCategory.category == product.category,
        ).limit(1))
        if product_match or category_match:
            eligible.append(campaign)

    if not eligible or base <= 0:
        return PriceQuote(product.id, base, base, Decimal("0.00"), None, None)

    campaign = eligible[0]
    value = Decimal(str(campaign.discount_value))
    if campaign.discount_type == "percentage":
        discount = (base * value / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
    elif campaign.discount_type == "fixed":
        discount = value.quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        discount = Decimal("0.00")

    if campaign.max_discount_amount is not None:
        discount = min(discount, Decimal(str(campaign.max_discount_amount)))
    discount = min(max(discount, Decimal("0.00")), base)
    final = (base - discount).quantize(CENT, rounding=ROUND_HALF_UP)
    return PriceQuote(product.id, base, final, discount, campaign.id, campaign.name)
