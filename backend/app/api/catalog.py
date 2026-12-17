from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from ..db import get_db
from ..models import Product
from ..schemas import ProductOut

router = APIRouter(prefix="/products", tags=["catalog"])

@router.get("", response_model=list[ProductOut])
def list_products(category: str | None = None, q: str | None = None, skip: int = 0, limit: int = 24, db: Session = Depends(get_db)):
    limit = min(max(limit, 1), 100)
    stmt = select(Product).options(selectinload(Product.images)).where(Product.is_active.is_(True))
    if category:
        stmt = stmt.where(Product.category == category)
    if q:
        stmt = stmt.where(Product.name.ilike(f"%{q.strip()}%"))
    return db.scalars(stmt.order_by(Product.created_at.desc()).offset(max(skip, 0)).limit(limit)).all()

@router.get("/{slug}", response_model=ProductOut)
def get_product(slug: str, db: Session = Depends(get_db)):
    stmt = select(Product).options(selectinload(Product.images)).where(Product.slug == slug, Product.is_active.is_(True))
    product = db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
