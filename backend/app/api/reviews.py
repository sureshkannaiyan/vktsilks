from datetime import date, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Product
from ..models_platform import AuditEvent, Customer, Order, OrderItem, ProductReview, Shipment, User
from ..security import get_current_user, require_roles

router = APIRouter(tags=["product-reviews"])


class ProductReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    title: str = Field(default="", max_length=140)
    body: str = Field(min_length=10, max_length=3000)


class ReviewModerationIn(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")
    admin_note: str = Field(default="", max_length=500)


def _review_payload(review: ProductReview, customer: Customer) -> dict:
    parts = (customer.full_name or "VKT Customer").strip().split()
    display_name = parts[0] if parts else "VKT Customer"
    if len(parts) > 1:
        display_name += " " + parts[-1][0].upper() + "."
    return {
        "id": review.id, "rating": review.rating, "title": review.title,
        "body": review.body, "customer_name": display_name,
        "verified_purchase": True, "created_at": review.created_at,
    }


@router.get("/api/v1/products/{product_id}/reviews")
def list_product_reviews(
    product_id: int,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=404, detail="Product not found")
    summary = db.execute(select(
        func.count(ProductReview.id), func.avg(ProductReview.rating)
    ).where(ProductReview.product_id == product_id, ProductReview.status == "approved")).one()
    rows = db.execute(
        select(ProductReview, Customer)
        .join(Customer, Customer.id == ProductReview.customer_id)
        .where(ProductReview.product_id == product_id, ProductReview.status == "approved")
        .order_by(ProductReview.created_at.desc(), ProductReview.id.desc())
        .offset(skip).limit(limit)
    ).all()
    return {
        "average_rating": round(float(summary[1] or 0), 2),
        "review_count": int(summary[0] or 0),
        "items": [_review_payload(review, customer) for review, customer in rows],
        "skip": skip, "limit": limit,
    }


@router.post("/api/v1/products/{product_id}/reviews", status_code=201)
def create_product_review(
    product_id: int,
    payload: ProductReviewIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found")
    product = db.get(Product, product_id)
    if product is None or not product.is_active:
        raise HTTPException(status_code=404, detail="Product not found")
    existing = db.scalar(select(ProductReview).where(
        ProductReview.customer_id == customer.id, ProductReview.product_id == product_id
    ))
    if existing is not None:
        raise HTTPException(status_code=409, detail="You have already reviewed this product.")
    eligible_order = db.scalar(
        select(Order)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .where(
            Order.customer_id == customer.id,
            OrderItem.product_id == product_id,
            Order.status.notin_({"cancelled", "payment_review", "payment_failed"}),
            or_(
                Order.payment_method == "cod",
                (Order.payment_method == "razorpay") & (Order.payment_status == "paid"),
            ),
        )
        .order_by(Order.created_at.desc())
    )
    if eligible_order is None:
        raise HTTPException(status_code=403, detail="You can review this product after placing a COD order or completing online payment.")
    review = ProductReview(
        product_id=product_id, customer_id=customer.id, order_id=eligible_order.id,
        rating=payload.rating, title=payload.title.strip(), body=payload.body.strip(),
        status="approved",
    )
    db.add(review)
    db.add(AuditEvent(
        actor_user_id=user.id, action="product.review_submitted",
        entity_type="product_review", details={"product_id": product_id, "order_id": eligible_order.id},
    ))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A review for this product already exists.")
    db.refresh(review)
    return {"id": review.id, "status": review.status, "message": "Thank you. Your review is now published."}


@router.put("/api/v1/products/{product_id}/reviews/{review_id}")
def update_product_review(
    product_id: int,
    review_id: int,
    payload: ProductReviewIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found")
    review = db.scalar(select(ProductReview).where(
        ProductReview.id == review_id, ProductReview.product_id == product_id,
        ProductReview.customer_id == customer.id,
    ))
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    review.rating = payload.rating
    review.title = payload.title.strip()
    review.body = payload.body.strip()
    review.status = "approved"
    review.admin_note = ""
    review.moderated_by = None
    review.moderated_at = None
    review.updated_at = datetime.utcnow()
    db.add(AuditEvent(actor_user_id=user.id, action="product.review_updated",
        entity_type="product_review", entity_id=str(review.id), details={"product_id": product_id}))
    db.commit()
    return {"id": review.id, "status": review.status, "message": "Your updated review is now published."}


@router.get("/api/v1/admin/reviews")
def admin_list_product_reviews(
    status: str = Query(default="all", pattern="^(pending|approved|hidden|rejected|all)$"),
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=10, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    if date_from and date_to and date_to < date_from:
        raise HTTPException(status_code=422, detail="To date must be on or after From date.")
    stmt = select(ProductReview, Product, Customer, Order).join(
        Product, Product.id == ProductReview.product_id
    ).join(Customer, Customer.id == ProductReview.customer_id).join(
        Order, Order.id == ProductReview.order_id
    )
    count_stmt = select(func.count(ProductReview.id)).select_from(ProductReview).join(
        Product, Product.id == ProductReview.product_id
    ).join(Customer, Customer.id == ProductReview.customer_id).join(
        Order, Order.id == ProductReview.order_id
    )
    filters = []
    if status != "all":
        filters.append(ProductReview.status == status)
    if date_from:
        filters.append(ProductReview.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        filters.append(ProductReview.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if q and q.strip():
        term = f"%{q.strip()}%"
        filters.append(or_(
            ProductReview.title.ilike(term), ProductReview.body.ilike(term),
            Product.name.ilike(term), Customer.full_name.ilike(term),
            Customer.email.ilike(term), Order.order_number.ilike(term),
        ))
    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)
    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        stmt.order_by(ProductReview.created_at.desc(), ProductReview.id.desc())
        .offset(offset).limit(limit)
    ).all()
    items = [{
        "id": review.id, "product_id": product.id, "product_name": product.name,
        "customer_name": customer.full_name, "customer_email": customer.email,
        "order_number": order.order_number, "rating": review.rating,
        "title": review.title, "body": review.body, "status": review.status,
        "admin_note": review.admin_note, "created_at": review.created_at,
    } for review, product, customer, order in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.patch("/api/v1/admin/reviews/{review_id}")
def moderate_product_review(
    review_id: int,
    payload: ReviewModerationIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    review = db.get(ProductReview, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    previous = review.status
    review.status = payload.status
    review.admin_note = payload.admin_note.strip()
    review.moderated_by = actor.id
    review.moderated_at = datetime.utcnow()
    db.add(AuditEvent(
        actor_user_id=actor.id, action="product.review_moderated",
        entity_type="product_review", entity_id=str(review.id),
        details={"from": previous, "to": review.status, "product_id": review.product_id},
    ))
    db.commit()
    return {"id": review.id, "status": review.status}


@router.get("/api/v1/public/customer-reviews")
def list_landing_customer_reviews(db: Session = Depends(get_db)):
    """Return up to 20 newest approved reviews for the public landing page."""
    rows = db.execute(
        select(ProductReview, Customer, Product)
        .join(Customer, Customer.id == ProductReview.customer_id)
        .join(Product, Product.id == ProductReview.product_id)
        .where(
            ProductReview.status == "approved",
            Product.is_active.is_(True),
        )
        .order_by(ProductReview.created_at.desc(), ProductReview.id.desc())
        .limit(20)
    ).all()
    items = []
    for review, customer, product in rows:
        payload = _review_payload(review, customer)
        items.append({
            "id": payload["id"],
            "rating": payload["rating"],
            "title": payload["title"],
            "body": payload["body"],
            "customer_name": payload["customer_name"],
            "verified_purchase": True,
            "created_at": payload["created_at"],
            "product_name": product.name,
        })
    return {"items": items, "count": len(items)}

class SuperAdminReviewEditIn(BaseModel):
    title: str = Field(default="", max_length=140)
    body: str = Field(min_length=10, max_length=3000)

class SuperAdminReviewVisibilityIn(BaseModel):
    hidden: bool

@router.patch("/api/v1/admin/reviews/{review_id}/content")
def super_admin_edit_review(review_id: int, payload: SuperAdminReviewEditIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin"))):
    review = db.get(ProductReview, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    review.title, review.body, review.updated_at = payload.title.strip(), payload.body.strip(), datetime.utcnow()
    db.add(AuditEvent(actor_user_id=actor.id, action="product.review_content_edited", entity_type="product_review", entity_id=str(review.id), details={"product_id": review.product_id}))
    db.commit()
    return {"id": review.id, "updated": True}

@router.patch("/api/v1/admin/reviews/{review_id}/visibility")
def super_admin_set_review_visibility(review_id: int, payload: SuperAdminReviewVisibilityIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin"))):
    review = db.get(ProductReview, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    previous = review.status
    review.status = "hidden" if payload.hidden else "approved"
    review.moderated_by, review.moderated_at = actor.id, datetime.utcnow()
    db.add(AuditEvent(actor_user_id=actor.id, action="product.review_visibility_changed", entity_type="product_review", entity_id=str(review.id), details={"from": previous, "to": review.status, "product_id": review.product_id}))
    db.commit()
    return {"id": review.id, "status": review.status}

@router.delete("/api/v1/admin/reviews/{review_id}")
def super_admin_delete_review(review_id: int, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin"))):
    review = db.get(ProductReview, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    db.add(AuditEvent(actor_user_id=actor.id, action="product.review_deleted", entity_type="product_review", entity_id=str(review.id), details={"product_id": review.product_id, "rating": review.rating}))
    db.delete(review)
    db.commit()
    return {"id": review_id, "deleted": True}
