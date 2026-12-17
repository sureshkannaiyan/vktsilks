from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from ..db import get_db
from ..models import Product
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
            "campaign_price": quote.final_price,
            "discount_amount": quote.discount_amount,
            "campaign_id": quote.campaign_id,
            "campaign_name": quote.campaign_name,
        })
        output.append(item)
    return output


@router.get("", response_model=list[ProductOut])
def list_products(category: str | None = None, q: str | None = None, skip: int = 0, limit: int = 24, db: Session = Depends(get_db)):
    limit = min(max(limit, 1), 100)
    stmt = select(Product).options(selectinload(Product.images), selectinload(Product.variants)).where(Product.is_active.is_(True))
    if category:
        stmt = stmt.where(Product.category == category)
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q.strip()}%"))
    products = db.scalars(stmt.order_by(Product.created_at.desc()).offset(max(skip, 0)).limit(limit)).all()
    return _with_campaign_prices(products, db)


@router.get("/{slug}", response_model=ProductOut)
def get_product(slug: str, db: Session = Depends(get_db)):
    stmt = select(Product).options(selectinload(Product.images), selectinload(Product.variants)).where(Product.slug == slug, Product.is_active.is_(True))
    product = db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return _with_campaign_prices([product], db)[0]
