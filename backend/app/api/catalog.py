from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session, selectinload
from ..db import get_db
from ..models import Product, ProductCategory
from ..schemas import ProductOut
from ..services.pricing import quote_product_prices

router = APIRouter(prefix="/products", tags=["catalog"])


def _with_campaign_prices(products: list[Product], db: Session) -> list[dict]:
    quotes = quote_product_prices(db, products)
    output = []
    for product in products:
        item = ProductOut.model_validate(product).model_dump()
        quote = quotes[product.id]
        item.update({
            "campaign_base_price": quote.base_price,
            "campaign_price": quote.final_price,
            "discount_amount": quote.discount_amount,
            "campaign_id": quote.campaign_id,
            "campaign_name": quote.campaign_name,
            "campaign_discount_type": quote.campaign_discount_type,
            "campaign_discount_value": quote.campaign_discount_value,
            "stock_status": ("out_of_stock" if product.stock_quantity <= 0 else "limited_stock" if product.stock_quantity <= 5 else "available"),
        })
        output.append(item)
    return output


@router.get("", response_model=list[ProductOut])
def list_products(category: str | None = None, q: str | None = None, min_price: float | None = None, max_price: float | None = None, sort: str = "newest", skip: int = 0, limit: int = 24, db: Session = Depends(get_db)):
    limit = min(max(limit, 1), 100)
    stmt = select(Product).options(selectinload(Product.images), selectinload(Product.variants)).where(Product.is_active.is_(True))
    if category:
        stmt = stmt.where(Product.category == category)
    if q and q.strip():
        # Support AI-expanded comma-separated alternatives as OR terms while
        # keeping each term case-insensitive across all searchable fields.
        terms = [term.strip().casefold() for term in q.split(",") if term.strip()][:8]
        if terms:
            stmt = stmt.where(or_(*[
                or_(
                    func.lower(Product.name).like(f"%{term}%"),
                    func.lower(Product.sku).like(f"%{term}%"),
                    func.lower(Product.description).like(f"%{term}%"),
                )
                for term in terms
            ]))
    base_price = func.coalesce(Product.sale_price, Product.price)
    if min_price is not None:
        stmt = stmt.where(base_price >= min_price)
    if max_price is not None:
        stmt = stmt.where(base_price <= max_price)
    ordering = {
        "newest": Product.created_at.desc(),
        "price_asc": base_price.asc(),
        "price_desc": base_price.desc(),
        "name": Product.name.asc(),
    }.get(sort, Product.created_at.desc())
    products = db.scalars(stmt.order_by(ordering).offset(max(skip, 0)).limit(limit)).all()
    return _with_campaign_prices(products, db)


@router.get("/search-settings")
def public_search_settings(db: Session = Depends(get_db)):
    from ..models_platform import SiteSetting
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "ai_search_enabled"))
    enabled = bool(setting.value) if setting is not None else False
    return {"ai_search_enabled": enabled, "default_mode": "keyword", "model": "gpt-6.3-astra" if enabled else None}


@router.get("/categories")
def list_categories(db: Session = Depends(get_db)):
    names = set(db.scalars(select(ProductCategory.name).order_by(ProductCategory.name.asc())).all())
    names.update(db.scalars(select(Product.category).where(
        Product.is_active.is_(True)
    ).distinct()).all())
    return [{"name": name, "slug": name.lower().replace(" ", "-")} for name in sorted(names) if name]


@router.get("/{slug}", response_model=ProductOut)
def get_product(slug: str, db: Session = Depends(get_db)):
    stmt = select(Product).options(selectinload(Product.images), selectinload(Product.variants)).where(Product.slug == slug, Product.is_active.is_(True))
    product = db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return _with_campaign_prices([product], db)[0]
