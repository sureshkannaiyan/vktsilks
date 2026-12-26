from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only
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
    bulk_discount_amount: Decimal = Decimal("0.00")
    pricing_mode: str = "retail"
    minimum_order_quantity: int = 1
    campaign_discount_type: str | None = None
    campaign_discount_value: Decimal | None = None
    campaign_max_discount_amount: Decimal | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def quote_product_prices(db: Session, products: list[Product], now: datetime | None = None, quantities: dict[int, int] | None = None, pricing_modes: dict[int, str] | None = None) -> dict[int, PriceQuote]:
    """Batch price calculation. One eligible campaign applies; lower priority number wins.

    Product.sale_price is the selling price before campaigns. Catalogue prices are
    never mutated. Checkout must call this same service again on the server.
    """
    if not products:
        return {}
    instant = now or _utc_now()
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)

    candidates = db.scalars(select(Campaign).options(load_only(Campaign.id, Campaign.name, Campaign.discount_type, Campaign.discount_value, Campaign.max_discount_amount, Campaign.starts_at, Campaign.ends_at, Campaign.priority, Campaign.status, Campaign.apply_to_all, Campaign.campaign_type, Campaign.daily_start_time, Campaign.daily_end_time, Campaign.weekdays)).where(
        Campaign.status == "active",
        Campaign.starts_at <= instant,
        Campaign.ends_at > instant,
    ).order_by(Campaign.priority.asc(), Campaign.id.asc())).all()
    local_now = instant.astimezone(ZoneInfo("Asia/Kolkata"))
    candidates = [c for c in candidates if (
        c.campaign_type != "hourly"
        or (
            c.daily_start_time and c.daily_end_time
            and c.daily_start_time <= local_now.strftime("%H:%M") < c.daily_end_time
            and (c.weekdays is None or local_now.weekday() in c.weekdays)
        )
    )]
    campaign_ids = [c.id for c in candidates]
    product_ids = [p.id for p in products]
    categories = {p.category for p in products}

    product_targets: dict[int, set[int]] = {}
    category_targets: dict[int, set[str]] = {}
    if campaign_ids:
        for campaign_id, product_id in db.execute(select(
            CampaignProduct.campaign_id, CampaignProduct.product_id
        ).where(CampaignProduct.campaign_id.in_(campaign_ids), CampaignProduct.product_id.in_(product_ids))):
            product_targets.setdefault(campaign_id, set()).add(product_id)
        for campaign_id, category in db.execute(select(
            CampaignCategory.campaign_id, CampaignCategory.category
        ).where(CampaignCategory.campaign_id.in_(campaign_ids), CampaignCategory.category.in_(categories))):
            category_targets.setdefault(campaign_id, set()).add(category)

    quotes: dict[int, PriceQuote] = {}
    for product in products:
        mode = (pricing_modes or {}).get(product.id, "retail")
        quantity = int((quantities or {}).get(product.id, 1))
        if mode not in {"retail", "wholesale"}:
            mode = "retail"
        selected_price = product.wholesale_price if mode == "wholesale" else product.retail_price
        if selected_price is None:
            selected_price = product.sale_price if product.sale_price is not None else product.price
        base = Decimal(str(selected_price))
        minimum = int(product.wholesale_min_order_qty or 1) if mode == "wholesale" else int(product.retail_min_order_qty or 1)
        bulk_discount = Decimal("0.00")
        if product.bulk_min_quantity and quantity >= int(product.bulk_min_quantity) and product.bulk_discount_type and product.bulk_discount_value:
            value = Decimal(str(product.bulk_discount_value))
            if product.bulk_discount_type == "percentage":
                bulk_discount = (base * value / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
            elif product.bulk_discount_type == "fixed":
                bulk_discount = value.quantize(CENT, rounding=ROUND_HALF_UP)
            bulk_discount = min(max(bulk_discount, Decimal("0.00")), base)
        base = max(base, Decimal("0.00")).quantize(CENT, rounding=ROUND_HALF_UP)
        chosen = next((campaign for campaign in candidates if (
            campaign.apply_to_all
            or product.id in product_targets.get(campaign.id, set())
            or product.category in category_targets.get(campaign.id, set())
        )), None)
        if chosen is None or base <= 0:
            final = max(Decimal("0.00"), base - bulk_discount).quantize(CENT, rounding=ROUND_HALF_UP)
            quotes[product.id] = PriceQuote(product.id, base, final, Decimal("0.00"), None, None, bulk_discount, mode, minimum)
            continue

        value = Decimal(str(chosen.discount_value))
        if chosen.discount_type == "percentage":
            discount = (base * value / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
        elif chosen.discount_type == "fixed":
            discount = value.quantize(CENT, rounding=ROUND_HALF_UP)
        else:
            discount = Decimal("0.00")
        if chosen.max_discount_amount is not None:
            discount = min(discount, Decimal(str(chosen.max_discount_amount)))
        discount = min(max(discount, Decimal("0.00")), base)
        campaign_discount = min(discount, max(Decimal("0.00"), base - bulk_discount))
        total_discount = min(base, bulk_discount + campaign_discount)
        final = (base - total_discount).quantize(CENT, rounding=ROUND_HALF_UP)
        quotes[product.id] = PriceQuote(product.id, base, final, campaign_discount, chosen.id, chosen.name, bulk_discount, mode, minimum, chosen.discount_type, value, Decimal(str(chosen.max_discount_amount)) if chosen.max_discount_amount is not None else None)
    return quotes


def quote_product_price(db: Session, product: Product, now: datetime | None = None) -> PriceQuote:
    return quote_product_prices(db, [product], now)[product.id]
