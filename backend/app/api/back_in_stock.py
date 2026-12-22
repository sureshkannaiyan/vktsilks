import html
import re
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Product, ProductVariant
from ..models_platform import BackInStockSubscription, User
from ..security import require_roles
from ..services.email import send_email

router = APIRouter(tags=["back-in-stock"])


class BackInStockSubscribeIn(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    customer_name: str = Field(default="", max_length=180)
    phone: str = Field(default="", max_length=30)
    variant_id: int | None = Field(default=None, gt=0)


def _available(product: Product, variant: ProductVariant | None) -> int:
    return int((variant.stock_quantity if variant else product.stock_quantity) or 0)


def _notify_subscription(db: Session, row: BackInStockSubscription, product: Product, variant: ProductVariant | None, actor_id: int | None = None) -> bool:
    row.status = "notifying"
    row.notification_attempts = int(row.notification_attempts or 0) + 1
    row.last_error = ""
    db.commit()
    item_name = product.name + ((" · " + variant.variant_type + ": " + variant.variant_value) if variant else "")
    subject = "Back in stock: " + item_name
    link = "https://vktsilksandsarees.in/#shop"
    price = product.sale_price if product.sale_price is not None else product.price
    image = next((photo for photo in product.images if photo.is_primary), product.images[0] if product.images else None)
    image_path = image.image_path if image else ""
    image_url = image_path if image_path.startswith("http") else ("https://vktsilksandsarees.in" + image_path if image_path.startswith("/") else "")
    safe_name = html.escape(row.customer_name or "Customer")
    safe_item = html.escape(item_name)
    safe_link = html.escape(link, quote=True)
    text_body = (
        "Dear " + (row.customer_name or "Customer") + ",\n\n"
        + item_name + " is now back in stock at VKT Silks & Sarees.\n"
        + "Visit " + link + " to shop while stock is available.\n\n"
        + "You are receiving this one-time alert because you requested a back-in-stock notification."
    )
    html_body = (
        "<html><body style='font-family:Arial,sans-serif;color:#4c2638'>"
        "<h2 style='color:#7b173f'>VKT Silks &amp; Sarees</h2>"
        "<p>Dear " + safe_name + ",</p>"
        + (("<p><img src='" + html.escape(image_url, quote=True) + "' alt='" + safe_item + "' style='max-width:260px;height:auto;border-radius:10px'></p>") if image_url else "")
        + "<p><strong>" + safe_item + "</strong> is now back in stock.</p>"
        + "<p>Current price: <strong>₹" + html.escape(str(price)) + "</strong></p>"
        + "<p><a href='" + safe_link + "' style='display:inline-block;padding:12px 20px;background:#8e174b;color:#fff;text-decoration:none;border-radius:24px'>Shop now</a></p>"
        "<p style='color:#766b67;font-size:12px'>You are receiving this one-time alert because you requested a back-in-stock notification.</p>"
        "</body></html>"
    )
    try:
        send_email(
            db, recipient=row.email, subject=subject, text_body=text_body,
            html_body=html_body, category="back_in_stock",
            dedupe_key="back-in-stock:" + str(row.id) + ":" + row.created_at.isoformat(),
            created_by=actor_id,
        )
        row.status = "notified"
        row.notified_at = datetime.utcnow()
        row.last_error = ""
        db.commit()
        return True
    except Exception as exc:
        row.status = "subscribed"
        row.last_error = ("Email delivery failed: " + type(exc).__name__)[:500]
        db.commit()
        return False


def dispatch_back_in_stock_notifications(db: Session, product_id: int, variant_id: int | None = None, actor_id: int | None = None) -> dict:
    product = db.get(Product, product_id)
    if product is None:
        return {"matched": 0, "sent": 0}
    variant = db.get(ProductVariant, variant_id) if variant_id else None
    if variant_id and (variant is None or variant.product_id != product_id):
        return {"matched": 0, "sent": 0}
    if _available(product, variant) <= 0:
        return {"matched": 0, "sent": 0}
    stmt = select(BackInStockSubscription).where(
        BackInStockSubscription.product_id == product_id,
        BackInStockSubscription.variant_id == variant_id,
        BackInStockSubscription.status == "subscribed",
    ).order_by(BackInStockSubscription.created_at.asc())
    rows = db.scalars(stmt).all()
    sent = sum(1 for row in rows if _notify_subscription(db, row, product, variant, actor_id))
    return {"matched": len(rows), "sent": sent}


@router.post("/api/v1/products/{product_id}/back-in-stock", status_code=201)
def subscribe_back_in_stock(product_id: int, payload: BackInStockSubscribeIn, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=404, detail="Product not found.")
    variant = None
    if payload.variant_id is not None:
        variant = db.get(ProductVariant, payload.variant_id)
        if variant is None or variant.product_id != product.id:
            raise HTTPException(status_code=422, detail="Selected variant does not belong to this product.")
    if _available(product, variant) > 0:
        raise HTTPException(status_code=409, detail="This item is already in stock. Please add it to your cart.")
    row = db.scalar(select(BackInStockSubscription).where(
        BackInStockSubscription.product_id == product.id,
        BackInStockSubscription.variant_id == payload.variant_id,
        BackInStockSubscription.email == email,
    ))
    if row is None:
        row = BackInStockSubscription(
            product_id=product.id, variant_id=payload.variant_id, email=email,
            customer_name=payload.customer_name.strip(), phone=payload.phone.strip(),
            status="subscribed",
        )
        db.add(row)
    else:
        row.customer_name = payload.customer_name.strip()
        row.phone = payload.phone.strip()
        row.status = "subscribed"
        row.notified_at = None
        row.last_error = ""
        row.notification_attempts = 0
        row.created_at = datetime.utcnow()
        row.updated_at = datetime.utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="You are already subscribed to this item.")
    db.refresh(row)
    return {"id": row.id, "status": row.status, "message": "You are subscribed. We will email you when this item is back in stock."}


@router.get("/api/v1/admin/back-in-stock/subscriptions")
def admin_back_in_stock_subscriptions(
    status: str = Query(default="all", pattern="^(all|subscribed|notified|notifying)$"),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(BackInStockSubscription, Product, ProductVariant).join(
        Product, Product.id == BackInStockSubscription.product_id
    ).outerjoin(ProductVariant, ProductVariant.id == BackInStockSubscription.variant_id)
    if status != "all":
        stmt = stmt.where(BackInStockSubscription.status == status)
    rows = db.execute(stmt.order_by(BackInStockSubscription.created_at.desc()).limit(limit)).all()
    return [{
        "id": sub.id, "product_id": product.id, "product_name": product.name,
        "sku": product.sku, "variant": (variant.variant_type + ": " + variant.variant_value) if variant else "",
        "email": sub.email, "customer_name": sub.customer_name, "phone": sub.phone,
        "status": sub.status, "notification_attempts": sub.notification_attempts,
        "notified_at": sub.notified_at, "last_error": sub.last_error, "created_at": sub.created_at,
    } for sub, product, variant in rows]


@router.post("/api/v1/admin/back-in-stock/subscriptions/{subscription_id}/retry")
def retry_back_in_stock_notification(
    subscription_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    row = db.get(BackInStockSubscription, subscription_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Subscription not found.")
    product = db.get(Product, row.product_id)
    variant = db.get(ProductVariant, row.variant_id) if row.variant_id else None
    if product is None or _available(product, variant) <= 0:
        raise HTTPException(status_code=409, detail="The item is not currently in stock.")
    if row.status == "notified":
        raise HTTPException(status_code=409, detail="This customer has already been notified.")
    sent = _notify_subscription(db, row, product, variant, actor.id)
    if not sent:
        raise HTTPException(status_code=502, detail="Email could not be sent. Check the email configuration and retry.")
    return {"id": row.id, "status": row.status, "message": "Back-in-stock email sent."}
