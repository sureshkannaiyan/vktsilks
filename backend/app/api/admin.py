from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import base64
import json
import logging
import httpx
from decimal import Decimal
from pathlib import Path
from io import BytesIO
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, EmailStr, Field, ConfigDict, field_validator
from sqlalchemy import select, func, or_, delete
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from redis import Redis
from rq import Queue
from rq.registry import FailedJobRegistry, ScheduledJobRegistry, StartedJobRegistry
from ..db import get_db
from ..config import settings
from ..models import Product, ProductVariant, ProductColourMedia, ProductColourOption, ProductCategory, TryOnJob
from ..models_platform import (
    AuditEvent, Campaign, CampaignCategory, CampaignProduct, ChatInteraction, Coupon, Customer, CustomerActivity,
    CRMLead, CRMFollowUp, SiteSetting, HomepageSection, User, CustomerAddress, WishlistItem, InventoryMovement, Order, OrderItem, Payment, OperatingExpense, OutboundSMS, Shipment, ShipmentEvent,
)
from ..security import require_roles
from ..services.email import send_email, send_order_email, send_order_status_email
from ..services.ai_credits import provider_credits_low, credits_message

router = APIRouter(prefix="/admin", tags=["administration"])
logger = logging.getLogger(__name__)

def _project_daily_values(values: list[float], horizon: int) -> list[float]:
    """Project daily totals using a 7-day baseline and a damped 14-day linear trend."""
    clean = [max(0.0, float(value or 0)) for value in values]
    if not clean:
        return [0.0] * horizon
    recent = clean[-14:]
    count = len(recent)
    mean_x = (count - 1) / 2
    mean_y = sum(recent) / count
    denominator = sum((index - mean_x) ** 2 for index in range(count))
    slope = (
        sum((index - mean_x) * (value - mean_y) for index, value in enumerate(recent)) / denominator
        if denominator else 0.0
    )
    baseline_values = clean[-7:]
    baseline = sum(baseline_values) / len(baseline_values)
    return [round(max(0.0, baseline + slope * 0.35 * step), 2) for step in range(1, horizon + 1)]


@router.get("/reports/sales-forecast")
def sales_forecast_report(
    days: int = 7,
    history_days: int = 30,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not 1 <= days <= 30:
        raise HTTPException(status_code=422, detail="Forecast horizon must be between 1 and 30 days.")
    if not 7 <= history_days <= 90:
        raise HTTPException(status_code=422, detail="Forecast history must be between 7 and 90 days.")

    # Use completed online payments and COD order intake; exclude cancelled, expired and refunded orders.
    end_date = datetime.utcnow().date() - timedelta(days=1)
    start_date = end_date - timedelta(days=history_days - 1)
    start_at = datetime.combine(start_date, datetime.min.time())
    end_at = datetime.combine(end_date + timedelta(days=1), datetime.min.time())
    eligible = [
        Order.created_at >= start_at,
        Order.created_at < end_at,
        Order.status.notin_(["cancelled", "payment_expired", "payment_review"]),
        or_(
            Order.payment_status == "paid",
            Order.payment_method == "cod",
        ),
        Order.payment_status.notin_([
            "expired", "refund_required", "refund_pending", "partially_refunded", "refunded",
        ]),
    ]
    rows = db.execute(
        select(
            func.date(Order.created_at),
            func.count(Order.id),
            func.coalesce(func.sum(Order.grand_total), 0),
        ).where(*eligible).group_by(func.date(Order.created_at))
    ).all()
    daily = {
        (row[0].isoformat() if hasattr(row[0], "isoformat") else str(row[0])):
        {"orders": int(row[1] or 0), "revenue": float(row[2] or 0)}
        for row in rows
    }
    history = []
    cursor = start_date
    while cursor <= end_date:
        point = daily.get(cursor.isoformat(), {"orders": 0, "revenue": 0.0})
        history.append({"date": cursor.isoformat(), **point})
        cursor += timedelta(days=1)

    revenue_values = [point["revenue"] for point in history]
    order_values = [point["orders"] for point in history]
    revenue_projection = _project_daily_values(revenue_values, days)
    order_projection = _project_daily_values(order_values, days)
    forecast = []
    for offset, (revenue_value, order_value) in enumerate(zip(revenue_projection, order_projection), start=1):
        forecast_date = end_date + timedelta(days=offset)
        forecast.append({
            "date": forecast_date.isoformat(),
            "revenue": Decimal(str(revenue_value)).quantize(Decimal("0.01")),
            "orders": max(0, int(round(order_value))),
        })

    active_days = sum(1 for point in history if point["orders"] > 0)
    if active_days >= 14 and history_days >= 28:
        confidence = "moderate"
    elif active_days >= 5:
        confidence = "low"
    else:
        confidence = "very_low"
    historical_revenue = sum((Decimal(str(point["revenue"])) for point in history), Decimal("0.00"))
    historical_orders = sum(point["orders"] for point in history)
    return {
        "period": {"start_date": start_date, "end_date": end_date, "history_days": history_days},
        "horizon_days": days,
        "method": "7-day moving baseline with a damped 14-day linear trend",
        "confidence": confidence,
        "historical": {
            "orders": historical_orders,
            "revenue": historical_revenue,
            "active_days": active_days,
            "average_daily_revenue": (historical_revenue / history_days).quantize(Decimal("0.01")),
        },
        "forecast": {
            "orders": sum(point["orders"] for point in forecast),
            "revenue": sum((point["revenue"] for point in forecast), Decimal("0.00")),
            "daily": forecast,
        },
        "note": "Indicative order-value projection based on recent paid online orders and COD bookings. It is not a guarantee; sparse history lowers confidence.",
    }


@router.get("/reports/product-activity")
def product_activity_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Timeline-based product create, edit and removal activity for management."""
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    if period_end < period_start:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    if (period_end - period_start).days > 366:
        raise HTTPException(status_code=422, detail="Choose a date range of 366 days or less.")
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    events = db.execute(
        select(AuditEvent, User.full_name, User.email)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(
            AuditEvent.entity_type == "product",
            AuditEvent.action.like("product.%"),
            AuditEvent.created_at >= start_at,
            AuditEvent.created_at < end_at,
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1000)
    ).all()
    daily = {}
    totals = {"added": 0, "edited": 0, "removed": 0, "unpublished": 0}
    activity = []
    for event, actor_name, actor_email in events:
        action = str(event.action or "")
        details = event.details or {}
        if action in {"product.created", "product.demo_created"}:
            kind = "added"
        elif action in {"product.updated"}:
            kind = "edited"
        elif "deleted" in action or "removed" in action:
            kind = "removed"
        elif action == "product.status_changed" and details.get("is_active") is False:
            kind = "unpublished"
        else:
            continue
        totals[kind] += 1
        day = event.created_at.date().isoformat()
        daily.setdefault(day, {"date": day, "added": 0, "edited": 0, "removed": 0, "unpublished": 0})
        daily[day][kind] += 1
        activity.append({
            "id": event.id, "date": event.created_at.isoformat(), "action": kind,
            "product_id": int(event.entity_id) if str(event.entity_id or "").isdigit() else None,
            "sku": details.get("sku", ""), "actor": actor_name or actor_email or "System",
            "actor_email": actor_email or "", "details": details,
        })
    return {
        "period": {"start_date": period_start.isoformat(), "end_date": period_end.isoformat()},
        "totals": totals,
        "daily": [daily[key] for key in sorted(daily)],
        "activity": activity,
        "truncated": len(events) == 1000,
        "note": "Added and edited counts come from product audit events. Unpublished counts are products removed from the public catalogue; permanent deletion is reported only when a product.deleted/product.removed audit event exists.",
    }


@router.get("/reports/customer-engagement")
def customer_engagement_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    if period_end < period_start:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    conditions = [CustomerActivity.occurred_at >= start_at, CustomerActivity.occurred_at < end_at]

    grouped = db.execute(
        select(
            CustomerActivity.activity_type,
            func.count(CustomerActivity.id),
            func.count(func.distinct(CustomerActivity.session_hash)),
            func.count(func.distinct(CustomerActivity.customer_id)),
        ).where(*conditions).group_by(CustomerActivity.activity_type)
    ).all()
    event_counts = {
        str(kind): {"events": int(events), "sessions": int(sessions), "customers": int(customers)}
        for kind, events, sessions, customers in grouped
    }
    unique_sessions = db.scalar(
        select(func.count(func.distinct(CustomerActivity.session_hash))).where(
            *conditions, CustomerActivity.session_hash.is_not(None)
        )
    ) or 0
    engaged_customers = db.scalar(
        select(func.count(func.distinct(CustomerActivity.customer_id))).where(
            *conditions, CustomerActivity.customer_id.is_not(None)
        )
    ) or 0
    total_events = sum(item["events"] for item in event_counts.values())

    product_rows = db.execute(
        select(CustomerActivity.reference_id, func.count(CustomerActivity.id))
        .where(
            *conditions,
            CustomerActivity.activity_type == "product_view",
            CustomerActivity.reference_type == "product",
            CustomerActivity.reference_id.is_not(None),
        )
        .group_by(CustomerActivity.reference_id)
        .order_by(func.count(CustomerActivity.id).desc())
        .limit(10)
    ).all()
    top_products = []
    for product_id, views in product_rows:
        product = db.get(Product, product_id)
        if product is not None:
            top_products.append({"product_id": product.id, "product": product.name, "views": int(views)})

    search_rows = db.scalars(
        select(CustomerActivity).where(*conditions, CustomerActivity.activity_type == "search")
        .order_by(CustomerActivity.occurred_at.desc()).limit(5000)
    ).all()
    search_count = len(search_rows)
    zero_result_searches = sum(1 for item in search_rows if int((item.details or {}).get("result_count", 0) or 0) == 0)
    query_lengths = [
        int((item.details or {}).get("query_length", 0) or 0)
        for item in search_rows if (item.details or {}).get("query_length") is not None
    ]

    funnel_types = ["page_view", "product_view", "search", "cart_added", "order_placed", "try_on_started"]
    funnel = [{
        "stage": kind,
        "events": event_counts.get(kind, {}).get("events", 0),
        "sessions": event_counts.get(kind, {}).get("sessions", 0),
        "customers": event_counts.get(kind, {}).get("customers", 0),
    } for kind in funnel_types]
    return {
        "period": {"start_date": period_start, "end_date": period_end},
        "summary": {
            "total_events": total_events,
            "unique_sessions": int(unique_sessions),
            "engaged_customers": int(engaged_customers),
            "product_views": event_counts.get("product_view", {}).get("events", 0),
            "cart_additions": event_counts.get("cart_added", {}).get("events", 0),
            "orders_placed": event_counts.get("order_placed", {}).get("events", 0),
            "try_on_started": event_counts.get("try_on_started", {}).get("events", 0),
        },
        "event_counts": event_counts,
        "funnel": funnel,
        "top_products": top_products,
        "search_insights": {
            "searches": search_count,
            "zero_result_searches": zero_result_searches,
            "average_query_length": round(sum(query_lengths) / len(query_lengths), 1) if query_lengths else 0,
            "privacy_note": "Raw search phrases are not stored or returned; only query length and result count are analysed.",
        },
    }




class CampaignCreate(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    description: str = ""
    discount_type: Literal["percentage", "fixed"]
    discount_value: Decimal = Field(gt=0)
    max_discount_amount: Decimal | None = Field(default=None, gt=0)
    starts_at: datetime
    ends_at: datetime
    priority: int = Field(default=100, ge=1, le=10000)
    apply_to_all: bool = False
    campaign_type: Literal["short_term", "hourly"] = "short_term"
    daily_start_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    daily_end_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[int] | None = None
    product_ids: list[int] = []
    categories: list[str] = []


class CouponCreate(BaseModel):
    code: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    description: str = Field(default="", max_length=300)
    discount_type: Literal["percentage", "fixed"]
    discount_value: Decimal = Field(gt=0)
    minimum_order_amount: Decimal = Field(default=0, ge=0)
    max_discount_amount: Decimal | None = Field(default=None, gt=0)
    starts_at: datetime
    ends_at: datetime
    usage_limit: int | None = Field(default=None, ge=1)
    per_customer_limit: int = Field(default=1, ge=1, le=100)


class CouponStatusIn(BaseModel):
    is_active: bool


class CampaignStatusIn(BaseModel):
    status: Literal["draft", "active", "paused", "ended"]


class SiteSettingIn(BaseModel):
    value: dict | list | str | int | bool | None


class DeliveryFeeIn(BaseModel):
    amount: Decimal = Field(ge=0, le=100000, decimal_places=2)


class HomepageSectionIn(BaseModel):
    section_key: str = Field(min_length=2, max_length=100)
    title: str = Field(default="", max_length=220)
    section_type: str = Field(min_length=2, max_length=60)
    section_data: dict = Field(default_factory=dict)
    image_path: str | None = None
    sort_order: int = 0
    is_visible: bool = True
    is_published: bool = False


class CustomerCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=30)
    source: Literal["website", "phone", "showroom", "import"] = "showroom"
    notes: str = ""


class LeadCreate(BaseModel):
    customer_id: int | None = None
    title: str = Field(min_length=2, max_length=220)
    enquiry_channel: Literal["website", "phone", "showroom", "social", "other"] = "showroom"
    assigned_to: int | None = None
    expected_value: Decimal | None = Field(default=None, ge=0)
    outcome_notes: str = ""


class FollowUpCreate(BaseModel):
    lead_id: int | None = None
    customer_id: int | None = None
    assigned_to: int | None = None
    due_at: datetime
    notes: str = ""


def _audit(db: Session, actor: User, action: str, entity_type: str, entity_id: str | None, details: dict | None = None):
    db.add(AuditEvent(
        actor_user_id=actor.id, action=action, entity_type=entity_type,
        entity_id=entity_id, details=details or {},
    ))


@router.post("/campaigns", status_code=201)
def create_campaign(
    payload: CampaignCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    start = payload.starts_at if payload.starts_at.tzinfo else payload.starts_at.replace(tzinfo=timezone.utc)
    end = payload.ends_at if payload.ends_at.tzinfo else payload.ends_at.replace(tzinfo=timezone.utc)
    if end <= start:
        raise HTTPException(status_code=422, detail="Campaign end must be after its start.")
    if payload.campaign_type == "hourly" and (not payload.daily_start_time or not payload.daily_end_time or payload.daily_start_time >= payload.daily_end_time):
        raise HTTPException(status_code=422, detail="Hourly campaigns require a valid daily start and end time.")
    if payload.weekdays is not None and (not payload.weekdays or any(day < 0 or day > 6 for day in payload.weekdays)):
        raise HTTPException(status_code=422, detail="Select valid weekdays (0=Monday through 6=Sunday).")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    if not payload.apply_to_all and not payload.product_ids and not payload.categories:
        raise HTTPException(status_code=422, detail="Select all products, specific products, or categories.")
    if payload.product_ids:
        found = set(db.scalars(select(Product.id).where(Product.id.in_(payload.product_ids))).all())
        if found != set(payload.product_ids):
            raise HTTPException(status_code=422, detail="One or more selected products do not exist.")
    campaign = Campaign(
        name=payload.name.strip(), description=payload.description,
        discount_type=payload.discount_type, discount_value=payload.discount_value,
        max_discount_amount=payload.max_discount_amount, starts_at=start, ends_at=end,
        priority=payload.priority, status="draft", apply_to_all=payload.apply_to_all,
        campaign_type=payload.campaign_type,
        daily_start_time=payload.daily_start_time if payload.campaign_type == "hourly" else None,
        daily_end_time=payload.daily_end_time if payload.campaign_type == "hourly" else None,
        weekdays=payload.weekdays if payload.campaign_type == "hourly" else None,
        created_by=actor.id,
    )
    db.add(campaign)
    db.flush()
    db.add_all([CampaignProduct(campaign_id=campaign.id, product_id=pid) for pid in set(payload.product_ids)])
    db.add_all([CampaignCategory(campaign_id=campaign.id, category=c.strip()) for c in set(payload.categories) if c.strip()])
    _audit(db, actor, "campaign.created", "campaign", str(campaign.id), {"name": campaign.name})
    db.commit()
    return {"id": campaign.id, "name": campaign.name, "status": campaign.status}


@router.put("/campaigns/{campaign_id}")
def update_campaign(
    campaign_id: int,
    payload: CampaignCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    start = payload.starts_at if payload.starts_at.tzinfo else payload.starts_at.replace(tzinfo=timezone.utc)
    end = payload.ends_at if payload.ends_at.tzinfo else payload.ends_at.replace(tzinfo=timezone.utc)
    if end <= start:
        raise HTTPException(status_code=422, detail="Campaign end must be after its start.")
    if payload.campaign_type == "hourly" and (not payload.daily_start_time or not payload.daily_end_time or payload.daily_start_time >= payload.daily_end_time):
        raise HTTPException(status_code=422, detail="Hourly campaigns require a valid daily start and end time.")
    if payload.weekdays is not None and (not payload.weekdays or any(day < 0 or day > 6 for day in payload.weekdays)):
        raise HTTPException(status_code=422, detail="Select valid weekdays (0=Monday through 6=Sunday).")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    if not payload.apply_to_all and not payload.product_ids and not payload.categories:
        raise HTTPException(status_code=422, detail="Select all products, specific products, or categories.")
    if payload.product_ids:
        found = set(db.scalars(select(Product.id).where(Product.id.in_(payload.product_ids))).all())
        if found != set(payload.product_ids):
            raise HTTPException(status_code=422, detail="One or more selected products do not exist.")
    previous_status = campaign.status
    campaign.name = payload.name.strip()
    campaign.description = payload.description
    campaign.discount_type = payload.discount_type
    campaign.discount_value = payload.discount_value
    campaign.max_discount_amount = payload.max_discount_amount
    campaign.starts_at = start
    campaign.ends_at = end
    campaign.priority = payload.priority
    campaign.apply_to_all = payload.apply_to_all
    campaign.campaign_type = payload.campaign_type
    campaign.daily_start_time = payload.daily_start_time if payload.campaign_type == "hourly" else None
    campaign.daily_end_time = payload.daily_end_time if payload.campaign_type == "hourly" else None
    campaign.weekdays = payload.weekdays if payload.campaign_type == "hourly" else None
    db.execute(delete(CampaignProduct).where(CampaignProduct.campaign_id == campaign.id))
    db.execute(delete(CampaignCategory).where(CampaignCategory.campaign_id == campaign.id))
    db.add_all([CampaignProduct(campaign_id=campaign.id, product_id=pid) for pid in set(payload.product_ids)])
    db.add_all([CampaignCategory(campaign_id=campaign.id, category=category.strip()) for category in set(payload.categories) if category.strip()])
    if previous_status == "active" and (end <= datetime.now(timezone.utc) or end <= start):
        campaign.status = "paused"
    _audit(db, actor, "campaign.updated", "campaign", str(campaign.id), {"name": campaign.name})
    db.commit()
    return {"id": campaign.id, "name": campaign.name, "status": campaign.status}


@router.delete("/campaigns/{campaign_id}")
def delete_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    _audit(db, actor, "campaign.deleted", "campaign", str(campaign.id), {"name": campaign.name, "status": campaign.status})
    db.execute(delete(CampaignProduct).where(CampaignProduct.campaign_id == campaign.id))
    db.execute(delete(CampaignCategory).where(CampaignCategory.campaign_id == campaign.id))
    db.delete(campaign)
    db.commit()
    return {"id": campaign_id, "deleted": True}


@router.patch("/campaigns/{campaign_id}/status")
def set_campaign_status(
    campaign_id: int,
    payload: CampaignStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if payload.status == "active":
        now = datetime.now(timezone.utc)
        start = campaign.starts_at
        end = campaign.ends_at
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        if end <= now or end <= start:
            raise HTTPException(status_code=422, detail="Cannot activate an expired or invalid campaign.")
    previous = campaign.status
    campaign.status = payload.status
    _audit(db, actor, "campaign.status_changed", "campaign", str(campaign.id), {"from": previous, "to": campaign.status})
    db.commit()
    return {"id": campaign.id, "status": campaign.status}


@router.get("/delivery-fee")
def get_delivery_fee(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "delivery_fee_per_product"))
    try:
        amount = Decimal(str(setting.value if setting and setting.value is not None else "0")).quantize(Decimal("0.01"))
    except Exception:
        amount = Decimal("0.00")
    return {"amount": amount, "currency": "INR", "basis": "per_product_quantity"}


@router.put("/delivery-fee")
def update_delivery_fee(
    payload: DeliveryFeeIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "delivery_fee_per_product"))
    value = str(payload.amount.quantize(Decimal("0.01")))
    if setting is None:
        setting = SiteSetting(key="delivery_fee_per_product", value=value, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = value
        setting.updated_by = actor.id
    _audit(db, actor, "delivery_fee.updated", "site_setting", "delivery_fee_per_product", {"amount": value})
    db.commit()
    return {"amount": Decimal(value), "currency": "INR", "basis": "per_product_quantity"}


@router.put("/site-settings/{key}")
def update_site_setting(
    key: str,
    payload: SiteSettingIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    allowed = {
        "business_name", "logo_path", "favicon_path", "brand_primary",
        "brand_secondary", "contact_phone", "contact_email", "social_links", "ai_search_enabled",
    }
    if key not in allowed:
        raise HTTPException(status_code=404, detail="Setting key is not editable through this endpoint.")
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == key))
    if setting is None:
        setting = SiteSetting(key=key, value=payload.value, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = payload.value
        setting.updated_by = actor.id
    _audit(db, actor, "site_setting.updated", "site_setting", key)
    db.commit()
    return {"key": key, "value": payload.value}


@router.put("/homepage/sections/{section_key}")
def upsert_homepage_section(
    section_key: str,
    payload: HomepageSectionIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    if section_key != payload.section_key:
        raise HTTPException(status_code=422, detail="Path and payload section keys must match.")
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key))
    values = payload.model_dump()
    values.pop("section_key")
    if section is None:
        section = HomepageSection(section_key=section_key, **values, updated_by=actor.id)
        db.add(section)
    else:
        for key, value in values.items():
            setattr(section, key, value)
        section.updated_by = actor.id
    _audit(db, actor, "homepage_section.saved", "homepage_section", section_key)
    db.commit()
    return {"section_key": section.section_key, "is_published": section.is_published}


@router.get("/registered-users")
def list_registered_users(
    q: str | None = None,
    is_active: bool | None = None,
    registered_from: date | None = None,
    registered_to: date | None = None,
    has_orders: bool | None = None,
    has_wishlist: bool | None = None,
    limit: int = 25,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Paginated customer-account directory with purchase and wishlist summaries."""
    order_counts = select(Order.customer_id.label("customer_id"), func.count(Order.id).label("order_count")).where(
        Order.status != "cancelled"
    ).group_by(Order.customer_id).subquery()
    wishlist_counts = select(WishlistItem.customer_id.label("customer_id"), func.count(WishlistItem.id).label("wishlist_count")).group_by(
        WishlistItem.customer_id
    ).subquery()
    stmt = select(
        User, Customer, func.coalesce(order_counts.c.order_count, 0), func.coalesce(wishlist_counts.c.wishlist_count)
    ).join(Customer, Customer.user_id == User.id).outerjoin(order_counts, order_counts.c.customer_id == Customer.id).outerjoin(
        wishlist_counts, wishlist_counts.c.customer_id == Customer.id
    ).where(User.role == "customer")
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(pattern), User.email.ilike(pattern), Customer.phone.ilike(pattern)))
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    if registered_from:
        stmt = stmt.where(User.created_at >= datetime.combine(registered_from, time.min))
    if registered_to:
        stmt = stmt.where(User.created_at < datetime.combine(registered_to + timedelta(days=1), time.min))
    if has_orders is True:
        stmt = stmt.where(func.coalesce(order_counts.c.order_count, 0) > 0)
    elif has_orders is False:
        stmt = stmt.where(func.coalesce(order_counts.c.order_count, 0) == 0)
    if has_wishlist is True:
        stmt = stmt.where(func.coalesce(wishlist_counts.c.wishlist_count, 0) > 0)
    elif has_wishlist is False:
        stmt = stmt.where(func.coalesce(wishlist_counts.c.wishlist_count, 0) == 0)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(User.created_at.desc(), User.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 100))).all()
    items = []
    for user, customer, order_count, wishlist_count in rows:
        addresses = db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == customer.id).order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc()).limit(1)).all()
        address = addresses[0] if addresses else None
        items.append({
            "user_id": user.id, "customer_id": customer.id, "full_name": user.full_name,
            "email": user.email, "phone": customer.phone, "is_active": user.is_active,
            "registered_at": user.created_at, "order_count": int(order_count or 0),
            "wishlist_count": int(wishlist_count or 0),
            "address": ({
                "full_name": address.full_name, "phone": address.phone,
                "address_line1": address.address_line1, "address_line2": address.address_line2,
                "city": address.city, "state": address.state, "postal_code": address.postal_code,
                "country": address.country, "is_default": address.is_default,
            } if address else None),
        })
    return {"items": items, "total": int(total), "limit": min(max(limit, 1), 100), "offset": max(offset, 0)}


@router.get("/registered-users/export")
def export_registered_users(
    q: str | None = None,
    is_active: bool | None = None,
    registered_from: date | None = None,
    registered_to: date | None = None,
    has_orders: bool | None = None,
    has_wishlist: bool | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Export the complete filtered registered-customer directory as an Excel workbook."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Registered Users"
    sheet.append(["Name", "Email", "Contact", "Address Name", "Address Contact", "Address Line 1", "Address Line 2", "City", "State", "Postal Code", "Country", "Orders", "Wishlist Items", "Account Status", "Registered At"])
    offset = 0
    while True:
        page = list_registered_users(
            q=q, is_active=is_active, registered_from=registered_from, registered_to=registered_to,
            has_orders=has_orders, has_wishlist=has_wishlist, limit=100, offset=offset, db=db, actor=actor,
        )
        for user in page["items"]:
            address = user.get("address") or {}
            sheet.append([
                user.get("full_name"), user.get("email"), user.get("phone"),
                address.get("full_name"), address.get("phone"), address.get("address_line1"),
                address.get("address_line2"), address.get("city"), address.get("state"),
                address.get("postal_code"), address.get("country"), user.get("order_count", 0),
                user.get("wishlist_count", 0), "Active" if user.get("is_active") else "Inactive",
                user.get("registered_at").replace(tzinfo=None) if user.get("registered_at") else None,
            ])
        offset += len(page["items"])
        if not page["items"] or offset >= page["total"]:
            break
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        letter = column[0].column_letter
        max_length = max((len(str(cell.value or "")) for cell in column), default=10)
        sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 42)
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="vkt-registered-users.xlsx"'},
    )


@router.post("/crm/customers", status_code=201)
def create_crm_customer(
    payload: CustomerCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    try:
        customer = Customer(
            full_name=payload.full_name.strip(),
            email=str(payload.email).strip().lower() if payload.email else None,
            phone=payload.phone.strip() if payload.phone else None,
            source=payload.source,
            notes=payload.notes.strip(),
        )
        db.add(customer)
        db.flush()
        _audit(db, actor, "crm.customer_created", "customer", str(customer.id))
        db.commit()
        db.refresh(customer)
        return {"id": customer.id, "full_name": customer.full_name, "email": customer.email, "phone": customer.phone}
    except IntegrityError:
        db.rollback()
        logger.exception("CRM customer creation failed due to a database constraint")
        raise HTTPException(
            status_code=409,
            detail="This customer enquiry could not be saved because it conflicts with an existing record. Check the details and try again.",
        )
    except SQLAlchemyError:
        db.rollback()
        logger.exception("CRM customer creation failed due to a database error")
        raise HTTPException(
            status_code=500,
            detail="The server could not save this customer enquiry. Please retry; if the problem continues, contact support.",
        )




@router.get("/crm/reports")
def crm_reports(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    now = datetime.utcnow()
    month_start = now - timedelta(days=30)
    customer_total = db.scalar(select(func.count(Customer.id))) or 0
    new_customers = db.scalar(select(func.count(Customer.id)).where(Customer.created_at >= month_start)) or 0
    lead_rows = db.execute(select(CRMLead.stage, func.count(CRMLead.id)).group_by(CRMLead.stage)).all()
    followup_pending = db.scalar(select(func.count(CRMFollowUp.id)).where(CRMFollowUp.status == "pending")) or 0
    followup_overdue = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending", CRMFollowUp.due_at < now
    )) or 0
    followup_due_soon = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending", CRMFollowUp.due_at >= now,
        CRMFollowUp.due_at <= now + timedelta(days=1)
    )) or 0
    source_rows = db.execute(select(Customer.source, func.count(Customer.id)).group_by(Customer.source)).all()
    active_sessions = db.scalar(select(func.count(func.distinct(CustomerActivity.session_hash))).where(
        CustomerActivity.session_hash.is_not(None),
        CustomerActivity.occurred_at >= now - timedelta(minutes=3)
    )) or 0
    activity_rows = db.execute(select(CustomerActivity.activity_type, func.count(CustomerActivity.id))
        .where(CustomerActivity.occurred_at >= month_start)
        .group_by(CustomerActivity.activity_type)).all()
    top_views = db.execute(select(CustomerActivity.reference_id, func.count(CustomerActivity.id).label("views"))
        .where(CustomerActivity.reference_type == "product", CustomerActivity.occurred_at >= month_start)
        .group_by(CustomerActivity.reference_id).order_by(func.count(CustomerActivity.id).desc()).limit(5)).all()
    top_products = []
    for product_id, views in top_views:
        product = db.get(Product, product_id) if product_id else None
        if product:
            top_products.append({"product_id": product.id, "name": product.name, "views": views})
    due_rows = db.scalars(select(CRMFollowUp).where(
        CRMFollowUp.status == "pending",
        CRMFollowUp.due_at <= now + timedelta(hours=24)
    ).order_by(CRMFollowUp.due_at.asc()).limit(30)).all()
    due_reminders = []
    for item in due_rows:
        customer = db.get(Customer, item.customer_id) if item.customer_id else None
        lead = db.get(CRMLead, item.lead_id) if item.lead_id else None
        assignee = db.get(User, item.assigned_to) if item.assigned_to else None
        due_value = item.due_at.replace(tzinfo=None) if item.due_at.tzinfo else item.due_at
        due_reminders.append({
            "id": item.id, "due_at": item.due_at, "notes": item.notes,
            "customer_name": customer.full_name if customer else None,
            "lead_title": lead.title if lead else None,
            "assigned_to_name": assignee.full_name if assignee else None,
            "overdue": due_value < now,
        })
    return {
        "generated_at": now,
        "customers": {"total": customer_total, "new_last_30_days": new_customers},
        "leads_by_stage": {stage: count for stage, count in lead_rows},
        "follow_ups": {"pending": followup_pending, "overdue": followup_overdue, "due_next_24_hours": followup_due_soon},
        "due_reminders": due_reminders,
        "active_storefront_sessions": active_sessions,
        "activity_last_30_days": {kind: count for kind, count in activity_rows},
        "top_viewed_products": top_products,
        "customers_by_source": {source: count for source, count in source_rows},
    }


@router.get("/crm/customers")
def list_crm_customers(
    q: str | None = None,
    lifecycle_status: str | None = None,
    source: str | None = None,
    consent: bool | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(
        Customer,
        func.count(Order.id).label("order_count"),
        func.coalesce(func.sum(Order.grand_total), 0).label("lifetime_value"),
        func.max(Order.created_at).label("last_order_at"),
    ).outerjoin(Order, (Order.customer_id == Customer.id) & (Order.status != "cancelled")).outerjoin(User, Customer.user_id == User.id)
    stmt = stmt.where(or_(Customer.user_id.is_(None), User.role == "customer"))
    staff_email_match = (
        select(User.id)
        .where(
            func.lower(User.email) == func.lower(Customer.email),
            User.role.in_(["super_admin", "admin", "staff"]),
        )
        # User is also joined by the outer customer query; keep it local to this
        # EXISTS subquery and correlate only the Customer row being evaluated.
        .correlate(Customer)
        .exists()
    )
    stmt = stmt.where(~staff_email_match)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(Customer.full_name.ilike(pattern) | Customer.email.ilike(pattern) | Customer.phone.ilike(pattern))
    if lifecycle_status:
        stmt = stmt.where(Customer.lifecycle_status == lifecycle_status)
    if source:
        stmt = stmt.where(Customer.source == source)
    if consent is not None:
        stmt = stmt.where(Customer.communication_consent.is_(consent))
    if created_after:
        stmt = stmt.where(Customer.created_at >= created_after)
    if created_before:
        stmt = stmt.where(Customer.created_at < created_before + timedelta(days=1))
    stmt = stmt.group_by(Customer.id).order_by(Customer.created_at.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 200))
    rows = db.execute(stmt).all()
    return [{
        "id": c.id, "full_name": c.full_name, "email": c.email, "phone": c.phone,
        "source": c.source, "lifecycle_status": c.lifecycle_status,
        "communication_consent": c.communication_consent, "created_at": c.created_at,
        "order_count": int(order_count or 0), "lifetime_value": float(lifetime_value or 0),
        "last_order_at": last_order_at,
    } for c, order_count, lifetime_value, last_order_at in rows]


@router.post("/crm/leads", status_code=201)
def create_crm_lead(
    payload: LeadCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if payload.customer_id and db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    if payload.assigned_to and db.get(User, payload.assigned_to) is None:
        raise HTTPException(status_code=404, detail="Assigned staff account not found")
    lead = CRMLead(**payload.model_dump())
    db.add(lead)
    db.flush()
    _audit(db, actor, "crm.lead_created", "lead", str(lead.id))
    db.commit()
    return {"id": lead.id, "title": lead.title, "stage": lead.stage}


@router.post("/crm/follow-ups", status_code=201)
def create_crm_follow_up(
    payload: FollowUpCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not payload.customer_id and not payload.lead_id:
        raise HTTPException(status_code=422, detail="A customer or lead must be linked.")
    if payload.customer_id and db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    if payload.lead_id and db.get(CRMLead, payload.lead_id) is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if payload.assigned_to and db.get(User, payload.assigned_to) is None:
        raise HTTPException(status_code=404, detail="Assigned staff account not found")
    follow_up = CRMFollowUp(**payload.model_dump())
    db.add(follow_up)
    db.flush()
    _audit(db, actor, "crm.follow_up_created", "follow_up", str(follow_up.id))
    db.commit()
    return {"id": follow_up.id, "status": follow_up.status, "due_at": follow_up.due_at}



class LeadStageIn(BaseModel):
    stage: Literal["new", "contacted", "interested", "converted", "lost"]
    outcome_notes: str | None = None


class FollowUpStatusIn(BaseModel):
    status: Literal["pending", "completed", "cancelled"]


@router.get("/coupons")
def admin_list_coupons(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    rows = db.scalars(select(Coupon).order_by(Coupon.created_at.desc())).all()
    return [{
        "id": c.id, "code": c.code, "description": c.description,
        "discount_type": c.discount_type, "discount_value": c.discount_value,
        "minimum_order_amount": c.minimum_order_amount, "max_discount_amount": c.max_discount_amount,
        "starts_at": c.starts_at, "ends_at": c.ends_at, "usage_limit": c.usage_limit,
        "per_customer_limit": c.per_customer_limit, "used_count": c.used_count,
        "is_active": c.is_active, "created_at": c.created_at,
    } for c in rows]


@router.post("/coupons", status_code=201)
def admin_create_coupon(payload: CouponCreate, db: Session = Depends(get_db),
                         actor: User = Depends(require_roles("super_admin", "admin"))):
    start = payload.starts_at if payload.starts_at.tzinfo is None else payload.starts_at.astimezone(timezone.utc).replace(tzinfo=None)
    end = payload.ends_at if payload.ends_at.tzinfo is None else payload.ends_at.astimezone(timezone.utc).replace(tzinfo=None)
    if end <= start:
        raise HTTPException(status_code=422, detail="Coupon end date must be after its start date.")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    code = payload.code.strip().upper()
    if db.scalar(select(Coupon.id).where(Coupon.code == code)):
        raise HTTPException(status_code=409, detail="This coupon code already exists.")
    coupon = Coupon(code=code, description=payload.description.strip(),
                    discount_type=payload.discount_type, discount_value=payload.discount_value,
                    minimum_order_amount=payload.minimum_order_amount,
                    max_discount_amount=payload.max_discount_amount, starts_at=start, ends_at=end,
                    usage_limit=payload.usage_limit, per_customer_limit=payload.per_customer_limit,
                    is_active=False, created_by=actor.id)
    db.add(coupon)
    db.commit()
    db.refresh(coupon)
    return {"id": coupon.id, "code": coupon.code, "is_active": coupon.is_active}


@router.patch("/coupons/{coupon_id}/status")
def admin_update_coupon_status(coupon_id: int, payload: CouponStatusIn,
                               db: Session = Depends(get_db),
                               actor: User = Depends(require_roles("super_admin", "admin"))):
    coupon = db.get(Coupon, coupon_id)
    if coupon is None:
        raise HTTPException(status_code=404, detail="Coupon not found.")
    coupon.is_active = payload.is_active
    db.commit()
    return {"id": coupon.id, "is_active": coupon.is_active}


@router.get("/campaigns")
def admin_list_campaigns(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    rows = db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return [{
        "id": c.id, "name": c.name, "description": c.description,
        "discount_type": c.discount_type, "discount_value": c.discount_value,
        "starts_at": c.starts_at, "ends_at": c.ends_at, "priority": c.priority,
        "status": c.status, "apply_to_all": c.apply_to_all,
        "campaign_type": c.campaign_type, "daily_start_time": c.daily_start_time,
        "daily_end_time": c.daily_end_time, "weekdays": c.weekdays,
        "max_discount_amount": c.max_discount_amount,
        "product_ids": db.scalars(select(CampaignProduct.product_id).where(CampaignProduct.campaign_id == c.id)).all(),
        "categories": db.scalars(select(CampaignCategory.category).where(CampaignCategory.campaign_id == c.id)).all(),
    } for c in rows]


@router.get("/homepage/sections")
def admin_list_homepage_sections(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(HomepageSection).order_by(HomepageSection.sort_order, HomepageSection.id)).all()
    return [{
        "section_key": s.section_key, "title": s.title, "section_type": s.section_type,
        "section_data": s.section_data, "image_path": s.image_path,
        "sort_order": s.sort_order, "is_visible": s.is_visible, "is_published": s.is_published,
    } for s in rows]


@router.get("/site-settings")
def admin_list_site_settings(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(SiteSetting).order_by(SiteSetting.key)).all()
    return {row.key: row.value for row in rows}


@router.get("/crm/leads")
def list_crm_leads(
    stage: str | None = None,
    assigned_to: int | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(CRMLead).order_by(CRMLead.created_at.desc()).limit(min(max(limit, 1), 100))
    if stage:
        stmt = stmt.where(CRMLead.stage == stage)
    if assigned_to:
        stmt = stmt.where(CRMLead.assigned_to == assigned_to)
    if created_after:
        stmt = stmt.where(CRMLead.created_at >= created_after)
    if created_before:
        stmt = stmt.where(CRMLead.created_at < created_before + timedelta(days=1))
    stmt = stmt.offset(max(offset, 0))
    return [{
        "id": lead.id, "customer_id": lead.customer_id, "title": lead.title,
        "enquiry_channel": lead.enquiry_channel, "stage": lead.stage,
        "assigned_to": lead.assigned_to, "expected_value": lead.expected_value,
        "outcome_notes": lead.outcome_notes, "created_at": lead.created_at,
    } for lead in db.scalars(stmt).all()]


@router.patch("/crm/leads/{lead_id}/stage")
def update_crm_lead_stage(
    lead_id: int,
    payload: LeadStageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    lead = db.get(CRMLead, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    previous = lead.stage
    lead.stage = payload.stage
    if payload.outcome_notes is not None:
        lead.outcome_notes = payload.outcome_notes
    _audit(db, actor, "crm.lead_stage_changed", "lead", str(lead.id), {"from": previous, "to": lead.stage})
    db.commit()
    return {"id": lead.id, "stage": lead.stage}


@router.get("/crm/follow-ups")
def list_crm_follow_ups(
    status: str | None = None,
    assigned_to: int | None = None,
    limit: int = 50,
    offset: int = 0,
    overdue_only: bool = False,
    due_before: datetime | None = None,
    due_after: datetime | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(CRMFollowUp).order_by(CRMFollowUp.due_at.asc()).limit(min(max(limit, 1), 100))
    if status:
        stmt = stmt.where(CRMFollowUp.status == status)
    if assigned_to:
        stmt = stmt.where(CRMFollowUp.assigned_to == assigned_to)
    if overdue_only:
        stmt = stmt.where(CRMFollowUp.status == "pending", CRMFollowUp.due_at < datetime.now(timezone.utc))
    if due_before:
        stmt = stmt.where(CRMFollowUp.due_at <= due_before)
    if due_after:
        stmt = stmt.where(CRMFollowUp.due_at >= due_after)
    stmt = stmt.offset(max(offset, 0))
    return [{
        "id": item.id, "lead_id": item.lead_id, "customer_id": item.customer_id,
        "assigned_to": item.assigned_to, "due_at": item.due_at, "status": item.status,
        "notes": item.notes, "completed_at": item.completed_at,
    } for item in db.scalars(stmt).all()]


class FollowUpUpdate(BaseModel):
    due_at: datetime | None = None
    assigned_to: int | None = None
    notes: str | None = Field(default=None, max_length=2000)

@router.patch("/crm/follow-ups/{follow_up_id}")
def edit_crm_follow_up(
    follow_up_id: int,
    payload: FollowUpUpdate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    item = db.get(CRMFollowUp, follow_up_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    if payload.assigned_to is not None:
        assignee = db.get(User, payload.assigned_to)
        if assignee is None or assignee.role not in ("admin", "staff", "super_admin"):
            raise HTTPException(status_code=404, detail="Assigned staff account not found")
        if actor.role == "staff" and assignee.id != actor.id:
            raise HTTPException(status_code=403, detail="Staff can assign follow-ups only to themselves.")
        item.assigned_to = assignee.id
    if payload.due_at is not None:
        item.due_at = payload.due_at
    if payload.notes is not None:
        item.notes = payload.notes.strip()
    _audit(db, actor, "crm.follow_up_updated", "follow_up", str(item.id))
    db.commit()
    return {"id": item.id, "due_at": item.due_at, "assigned_to": item.assigned_to, "notes": item.notes}

@router.patch("/crm/follow-ups/{follow_up_id}/status")
def update_crm_follow_up_status(
    follow_up_id: int,
    payload: FollowUpStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    item = db.get(CRMFollowUp, follow_up_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    item.status = payload.status
    item.completed_at = datetime.now(timezone.utc) if payload.status == "completed" else None
    _audit(db, actor, "crm.follow_up_status_changed", "follow_up", str(item.id), {"status": item.status})
    db.commit()
    return {"id": item.id, "status": item.status}


class UserCreateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr
    password: str = Field(min_length=8, max_length=12)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not any(c.isupper() for c in value) or not any(c.islower() for c in value) or not any(c.isdigit() for c in value) or not any(not c.isalnum() for c in value):
            raise ValueError("Password must contain uppercase, lowercase, a number and a special character.")
        return value

    role: Literal["admin", "staff"]


class UserActiveIn(BaseModel):
    is_active: bool


@router.get("/users")
def list_users(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(User).order_by(User.created_at.desc())).all()
    return [{
        "id": row.id, "full_name": row.full_name, "email": row.email,
        "role": row.role, "is_active": row.is_active, "created_at": row.created_at,
    } for row in rows]


@router.post("/users", status_code=201)
def create_staff_user(
    payload: UserCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    email = str(payload.email).lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    from ..security import hash_password
    user = User(
        full_name=payload.full_name.strip(), email=email,
        password_hash=hash_password(payload.password), role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.flush()
    _audit(db, actor, "user.created", "user", str(user.id), {"role": user.role})
    db.commit()

    # Deliver the initial login details only after the account has been committed.
    email_status = "sent"
    email_error = None
    credential_message = (
        f"Hello {user.full_name},\\n\\n"
        "Your VKT Silks & Sarees staff account has been created.\\n\\n"
        f"Login ID: {user.email}\\n"
        f"Temporary password: {payload.password}\\n"
        "Login page: https://vktsilksandsarees.in/login\\n\\n"
        "Please sign in and change your password immediately. Do not share these credentials.\\n\\n"
        "Regards,\\nVKT Silks & Sarees"
    )
    try:
        send_email(
            db, recipient=user.email,
            subject="Your VKT Silks & Sarees account login details",
            text_body=credential_message,
            category="account_credentials", created_by=actor.id,
        )
    except Exception:
        email_status = "failed"
        email_error = "Account was created, but the login email could not be delivered. Verify SMTP settings and resend the credentials securely."

    return {
        "id": user.id, "full_name": user.full_name, "email": user.email,
        "role": user.role, "email_status": email_status, "email_error": email_error,
    }


@router.patch("/users/{user_id}/active")
def set_user_active(
    user_id: int,
    payload: UserActiveIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == actor.id and not payload.is_active:
        raise HTTPException(status_code=422, detail="You cannot deactivate your own Super Admin account.")
    if user.role == "super_admin" and not payload.is_active:
        other_active = db.scalar(select(User.id).where(
            User.role == "super_admin", User.is_active.is_(True), User.id != user.id
        ).limit(1))
        if other_active is None:
            raise HTTPException(status_code=422, detail="At least one active Super Admin must remain.")
    user.is_active = payload.is_active
    _audit(db, actor, "user.active_changed", "user", str(user.id), {"is_active": user.is_active})
    db.commit()
    return {"id": user.id, "is_active": user.is_active}

import io
import uuid
from pathlib import Path
from fastapi import File, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from ..config import settings






class CMSDesignSaveIn(BaseModel):
    title: str = Field(min_length=1, max_length=220)
    html: str = Field(default="", max_length=30000)
    css: str = Field(default="", max_length=30000)
    javascript: str = Field(default="", max_length=20000)
    sort_order: int = Field(default=10, ge=0, le=10000)
    is_visible: bool = True
    publish: bool = False


@router.get("/cms/designs")
def cms_list_designs(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    active = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_active_design_key"))
    active_key = active.value if active else None
    rows = db.scalars(select(HomepageSection).where(
        HomepageSection.section_type == "custom_html"
    ).order_by(HomepageSection.updated_at.desc(), HomepageSection.id.desc())).all()
    return [{
        "section_key": row.section_key, "title": row.title,
        "section_data": row.section_data, "sort_order": row.sort_order,
        "is_visible": row.is_visible, "is_published": row.is_published,
        "is_active": row.section_key == active_key, "updated_at": row.updated_at,
    } for row in rows]


@router.post("/cms/designs", status_code=201)
def cms_save_design(payload: CMSDesignSaveIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    if not (payload.html.strip() or payload.css.strip() or payload.javascript.strip()):
        raise HTTPException(status_code=422, detail="Add HTML, CSS or JavaScript before saving a design.")
    key = "cms_design_" + uuid.uuid4().hex[:16]
    section = HomepageSection(
        section_key=key, title=payload.title.strip(), section_type="custom_html",
        section_data={"html": payload.html, "css": payload.css, "javascript": payload.javascript,
                      "editor_version": 2, "created_as_version": True},
        sort_order=payload.sort_order, is_visible=payload.is_visible,
        is_published=payload.publish, updated_by=actor.id,
    )
    db.add(section)
    _audit(db, actor, "cms.design_version_saved", "cms_design", key,
           {"title": section.title, "published": section.is_published})
    db.commit()
    return {"section_key": key, "title": section.title, "is_published": section.is_published, "is_active": False}


@router.put("/cms/designs/{section_key}")
def cms_update_design(section_key: str, payload: CMSDesignSaveIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    if not (payload.html.strip() or payload.css.strip() or payload.javascript.strip()):
        raise HTTPException(status_code=422, detail="Add HTML, CSS or JavaScript before saving a design.")
    section.title = payload.title.strip()
    section.section_data = {"html": payload.html, "css": payload.css, "javascript": payload.javascript, "editor_version": 2, "updated_existing_design": True}
    section.sort_order = payload.sort_order
    section.is_visible = payload.is_visible
    section.is_published = False
    section.updated_by = actor.id
    active = _cms_setting(db, "cms_active_design_key")
    if active and active.value == section_key:
        active.value = ""
        active.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try: saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError): saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_updated", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "title": section.title, "is_published": False, "is_active": False}


@router.delete("/cms/designs/{section_key}")
def cms_delete_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    for setting_key in ("cms_active_design_key", "cms_permanent_design_key"):
        setting = _cms_setting(db, setting_key)
        if setting and setting.value == section_key:
            setting.value = ""
            setting.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try: saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError): saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_deleted", "cms_design", section_key, {"title": section.title})
    db.delete(section)
    db.commit()
    return {"section_key": section_key, "deleted": True}


@router.post("/cms/designs/{section_key}/activate")
def cms_activate_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(
        HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"
    ))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design version not found.")
    if not section.is_published or not section.is_visible:
        raise HTTPException(status_code=409, detail="Publish and make this design visible before activating it.")
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_active_design_key"))
    if setting is None:
        setting = SiteSetting(key="cms_active_design_key", value=section_key, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = section_key
        setting.updated_by = actor.id
    _audit(db, actor, "cms.design_activated", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "is_active": True}


@router.post("/cms/designs/{section_key}/unpublish")
def cms_unpublish_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    section.is_published = False
    section.is_visible = False
    section.updated_by = actor.id
    for setting_key in ("cms_active_design_key", "cms_permanent_design_key"):
        setting = _cms_setting(db, setting_key)
        if setting and setting.value == section_key:
            setting.value = ""
            setting.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try:
            saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError):
            saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_unpublished", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "is_published": False, "is_active": False}


@router.post("/cms/upload-image", status_code=201)
async def cms_upload_image(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Upload a user-provided CMS image, validate its real image format and normalize it to WebP."""
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    await file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            has_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"cms-upload-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=88, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "cms.image_uploaded", "media", filename,
           {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {"path": f"/media/{filename}", "filename": filename, "content_type": "image/webp",
            "width": image.width, "height": image.height, "size_bytes": destination.stat().st_size}


class CMSDesignChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CMSAIDesignIn(BaseModel):
    prompt: str = Field(min_length=8, max_length=4000)
    html: str = Field(default="", max_length=30000)
    css: str = Field(default="", max_length=30000)
    javascript: str = Field(default="", max_length=20000)
    history: list[CMSDesignChatMessage] = Field(default_factory=list, max_length=12)
    images: list[str] = Field(default_factory=list, max_length=8)


class CMSImageGenerateIn(BaseModel):
    prompt: str = Field(min_length=8, max_length=3000)
    size: Literal["1536x1024", "1024x1536", "1024x1024"] = "1536x1024"


def _cms_response_text(payload: dict) -> str:
    return "\n".join(
        part.get("text", "")
        for item in payload.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    ).strip()


@router.post("/cms/ai-design")
async def cms_ai_design(
    payload: CMSAIDesignIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="AI design is not configured. Add OPENAI_API_KEY to the server environment.")
    instructions = (
        "You are the VKT Silks & Sarees senior web designer and frontend engineer. "
        "Create polished, production-minded responsive storefront code. Use the VKT heritage palette: "
        "deep maroon, warm beige, ivory and restrained antique gold. Avoid black-heavy or white-dominant designs. "
        "Support mobile, tablet and desktop. Use semantic accessible HTML, scoped CSS, and vanilla JavaScript only. "
        "Do not add checkout/payment forms, collect credentials, access parent-window storage, or call admin APIs. "
        "Return complete HTML, CSS and JavaScript in the required JSON schema. Preserve existing useful code unless "
        "the request clearly asks to replace it. Do not use external image URLs; use supplied media paths or placeholders."
    )
    conversation = [
        {"role": item.role, "content": [{"type": "input_text", "text": item.content[:4000]}]}
        for item in payload.history[-12:]
    ]
    user_content = [{
        "type": "input_text",
        "text": (
            "Design request:\\n" + payload.prompt.strip()
            + "\\n\\nCURRENT HTML:\\n" + payload.html
            + "\\n\\nCURRENT CSS:\\n" + payload.css
            + "\\n\\nCURRENT JAVASCRIPT:\\n" + payload.javascript
            + "\\n\\nThe user attached reference image(s). Inspect their visual content and use them as design references. "
              "When an attached image is intended as a page asset, use its exact supplied media path in the HTML/CSS; "
              "do not invent external image URLs."
        ),
    }]
    media_root = Path(settings.public_media_root).resolve()
    for media_path in payload.images:
        filename = Path(media_path).name
        if media_path != f"/media/{filename}" or not filename.startswith("cms-upload-") or not filename.endswith(".webp"):
            raise HTTPException(status_code=422, detail="One or more attached design images are invalid.")
        image_path = (media_root / filename).resolve()
        if image_path.parent != media_root or not image_path.is_file():
            raise HTTPException(status_code=404, detail="An attached design image could not be found. Please upload it again.")
        encoded_image = base64.b64encode(image_path.read_bytes()).decode("ascii")
        user_content.append({"type": "input_image", "image_url": f"data:image/webp;base64,{encoded_image}"})
    conversation.append({"role": "user", "content": user_content})
    body = {
        "model": settings.chatbot_model or "gpt-6.3-astra",
        "reasoning": {"effort": settings.chatbot_reasoning_effort or "high"},
        "instructions": instructions,
        "input": conversation,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "vkt_cms_design",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "html": {"type": "string"},
                        "css": {"type": "string"},
                        "javascript": {"type": "string"},
                        "summary": {"type": "string"},
                    },
                    "required": ["html", "css", "javascript", "summary"],
                    "additionalProperties": False,
                },
            }
        },
        "max_output_tokens": 10000,
        "store": False,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10)) as client:
            response = await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                json=body,
            )
            response.raise_for_status()
        result = response.json()
        design = json.loads(_cms_response_text(result))
        if not all(isinstance(design.get(key), str) for key in ("html", "css", "javascript", "summary")):
            raise ValueError("Incomplete design response")
        if len(design["html"]) > 30000 or len(design["css"]) > 30000 or len(design["javascript"]) > 20000:
            raise ValueError("Generated design exceeded the allowed size")
        _audit(db, actor, "cms.ai_design_generated", "cms", None, {"model": settings.chatbot_model})
        db.commit()
        return {"model": settings.chatbot_model, **design}
    except httpx.HTTPStatusError as exc:
        if provider_credits_low(exc):
            raise HTTPException(status_code=402, detail=credits_message("GPT")) from exc
        raise HTTPException(status_code=502, detail="The AI design service returned an error. Please retry.") from exc
    except (httpx.TimeoutException, httpx.RequestError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="The AI design service is temporarily unavailable or returned an invalid design.") from exc


@router.post("/cms/generate-image", status_code=201)
async def cms_generate_image(
    payload: CMSImageGenerateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="Image generation is not configured. Add OPENAI_API_KEY to the server environment.")
    prompt = (
        "Create a premium, photorealistic ecommerce website visual for VKT Silks & Sarees, "
        "an established South Indian silk saree retailer. Elegant textile styling, refined composition, "
        "deep maroon and warm beige brand atmosphere with subtle antique-gold accents. "
        "No logos, no watermarks, no fake text, no typography unless specifically requested. "
        + payload.prompt.strip()
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=10)) as client:
            response = await client.post(
                "https://api.openai.com/v1/images/generations",
                headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                json={
                    "model": settings.openai_image_model,
                    "prompt": prompt,
                    "size": payload.size,
                    "quality": "high",
                    "output_format": "webp",
                },
            )
            response.raise_for_status()
        encoded = response.json().get("data", [{}])[0].get("b64_json")
        if not encoded:
            raise ValueError("Image service returned no image data")
        raw = base64.b64decode(encoded, validate=True)
        if not raw or len(raw) > 25 * 1024 * 1024:
            raise ValueError("Generated image size is invalid")
        with Image.open(io.BytesIO(raw)) as source:
            image = source.convert("RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"cms-ai-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=88, method=6)
        _audit(db, actor, "cms.ai_image_generated", "media", filename, {"model": settings.openai_image_model, "size_bytes": destination.stat().st_size})
        db.commit()
        return {"path": f"/media/{filename}", "filename": filename, "content_type": "image/webp", "width": image.width, "height": image.height}
    except httpx.HTTPStatusError as exc:
        if provider_credits_low(exc):
            raise HTTPException(status_code=402, detail=credits_message("GPT")) from exc
        raise HTTPException(status_code=502, detail="The image generation service returned an error. Please retry.") from exc
    except (httpx.TimeoutException, httpx.RequestError, ValueError, OSError) as exc:
        raise HTTPException(status_code=502, detail="Image generation is temporarily unavailable or returned an invalid image.") from exc

@router.post("/media/brand", status_code=201)
async def upload_brand_media(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    """Validate and normalize a public brand image; private customer photos use a separate store."""
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = file.file.read(max_bytes + 1)
    file.file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            has_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"brand-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=86, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "brand_media.uploaded", "media", filename, {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {
        "path": f"/media/{filename}",
        "filename": filename,
        "content_type": "image/webp",
        "width": image.width,
        "height": image.height,
        "size_bytes": destination.stat().st_size,
    }


class CustomerActivityIn(BaseModel):
    activity_type: Literal["note", "call", "visit", "enquiry", "email", "whatsapp", "try_on"] = "note"
    details: dict = Field(default_factory=dict)


@router.get("/crm/customers/{customer_id}")
def get_crm_customer_360(
    customer_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    addresses = db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == customer_id).order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())).all()
    wishlist = db.execute(select(WishlistItem, Product).join(Product, Product.id == WishlistItem.product_id).where(WishlistItem.customer_id == customer_id).order_by(WishlistItem.created_at.desc()).limit(100)).all()
    leads = db.scalars(select(CRMLead).where(CRMLead.customer_id == customer_id).order_by(CRMLead.created_at.desc())).all()
    follow_ups = db.scalars(select(CRMFollowUp).where(CRMFollowUp.customer_id == customer_id).order_by(CRMFollowUp.due_at.desc()).limit(50)).all()
    orders = db.scalars(select(Order).where(Order.customer_id == customer_id).order_by(Order.created_at.desc()).limit(50)).all()
    activities = db.scalars(select(CustomerActivity).where(
        CustomerActivity.customer_id == customer_id
    ).order_by(CustomerActivity.occurred_at.desc()).limit(100)).all()
    local_day_start = datetime.combine(
        datetime.now(ZoneInfo("Asia/Kolkata")).date(), time.min,
        tzinfo=ZoneInfo("Asia/Kolkata"),
    ).astimezone(timezone.utc).replace(tzinfo=None)
    tryon_used_today = int(db.scalar(select(func.count(TryOnJob.id)).where(
        TryOnJob.customer_id == customer_id,
        TryOnJob.created_at >= local_day_start,
        TryOnJob.status.notin_(["failed", "deleted"]),
    )) or 0)
    return {
        "addresses": [{
            "id": address.id, "full_name": address.full_name, "phone": address.phone,
            "address_line1": address.address_line1, "address_line2": address.address_line2,
            "city": address.city, "state": address.state, "postal_code": address.postal_code,
            "country": address.country, "is_default": address.is_default,
        } for address in addresses],
        "wishlist": [{
            "id": item.id, "product_id": product.id, "product_name": product.name,
            "product_slug": product.slug, "price": float(product.price or 0),
            "created_at": item.created_at,
        } for item, product in wishlist],
        "customer": {
            "id": customer.id, "full_name": customer.full_name, "email": customer.email,
            "phone": customer.phone, "source": customer.source,
            "lifecycle_status": customer.lifecycle_status,
            "communication_consent": customer.communication_consent,
            "notes": customer.notes, "created_at": customer.created_at,
        },
        "leads": [{
            "id": lead.id, "title": lead.title, "stage": lead.stage,
            "channel": lead.enquiry_channel, "assigned_to": lead.assigned_to,
            "created_at": lead.created_at,
        } for lead in leads],
        "follow_ups": [{
            "id": item.id, "due_at": item.due_at, "status": item.status,
            "assigned_to": item.assigned_to, "notes": item.notes,
        } for item in follow_ups],
        "summary": {
            "total_orders": sum(1 for order in orders if order.status != "cancelled"),
            "lifetime_value": float(sum((order.grand_total or Decimal("0")) for order in orders if order.status != "cancelled")),
            "last_order_at": orders[0].created_at if orders else None,
            "repeat_customer": sum(1 for order in orders if order.status != "cancelled") > 1,
        },
        "orders": [{
            "id": order.id, "order_number": order.order_number, "status": order.status,
            "payment_status": order.payment_status, "grand_total": order.grand_total,
            "created_at": order.created_at,
        } for order in orders],
        "activities": [{
            "id": item.id, "activity_type": item.activity_type,
            "details": item.details, "occurred_at": item.occurred_at,
        } for item in activities],
    }


@router.post("/crm/customers/{customer_id}/activities", status_code=201)
def add_customer_activity(
    customer_id: int,
    payload: CustomerActivityIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if db.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    activity = CustomerActivity(
        customer_id=customer_id, activity_type=payload.activity_type,
        details=payload.details,
    )
    db.add(activity)
    db.flush()
    _audit(db, actor, "crm.customer_activity_added", "customer", str(customer_id), {"activity_type": payload.activity_type})
    db.commit()
    return {"id": activity.id, "customer_id": customer_id, "activity_type": activity.activity_type}


from ..models import ProductImage, ProductVariant
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError


class InventoryAdjustmentIn(BaseModel):
    product_id: int = Field(gt=0)
    variant_id: int | None = Field(default=None, gt=0)
    adjustment_type: Literal["add", "remove", "set"]
    quantity: int = Field(ge=0, le=1000000)
    reason: str = Field(min_length=3, max_length=500)


@router.get("/inventory/summary")
def inventory_summary(
    low_stock_threshold: int = 5,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    products = db.scalars(select(Product).options(selectinload(Product.variants)).order_by(Product.name)).all()
    rows = []
    for product in products:
        if product.variants:
            for variant in product.variants:
                rows.append({"product_id": product.id, "product_name": product.name, "sku": variant.sku or product.sku,
                    "variant_id": variant.id, "variant": f"{variant.variant_type}: {variant.variant_value}",
                    "stock_quantity": variant.stock_quantity, "is_low_stock": variant.stock_quantity <= max(0, low_stock_threshold)})
        else:
            rows.append({"product_id": product.id, "product_name": product.name, "sku": product.sku,
                "variant_id": None, "variant": "", "stock_quantity": product.stock_quantity,
                "is_low_stock": product.stock_quantity <= max(0, low_stock_threshold)})
    return {"items": rows, "total_skus": len(rows),
        "low_stock_count": sum(1 for row in rows if row["is_low_stock"]),
        "out_of_stock_count": sum(1 for row in rows if row["stock_quantity"] == 0),
        "low_stock_threshold": max(0, low_stock_threshold)}


@router.get("/inventory/movements")
def inventory_movements(
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    rows = db.execute(select(InventoryMovement, Product.name, Product.sku)
        .join(Product, Product.id == InventoryMovement.product_id)
        .order_by(InventoryMovement.created_at.desc())
        .limit(min(max(limit, 1), 200))).all()
    return [{"id": movement.id, "product_id": movement.product_id, "product_name": name,
        "sku": movement.sku, "variant_id": movement.variant_id, "movement_type": movement.movement_type,
        "quantity_delta": movement.quantity_delta, "stock_before": movement.stock_before,
        "stock_after": movement.stock_after, "reason": movement.reason,
        "actor_user_id": movement.actor_user_id, "created_at": movement.created_at}
        for movement, name, sku in rows]


@router.post("/inventory/adjustments", status_code=201)
def adjust_inventory(
    payload: InventoryAdjustmentIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.scalar(select(Product).where(Product.id == payload.product_id).with_for_update())
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    if payload.variant_id is not None:
        stock_item = db.scalar(select(ProductVariant).where(
            ProductVariant.id == payload.variant_id, ProductVariant.product_id == product.id
        ).with_for_update())
        if stock_item is None:
            raise HTTPException(status_code=404, detail="Variant not found for this product")
    else:
        stock_item = product
    before = int(stock_item.stock_quantity or 0)
    if payload.adjustment_type == "set":
        after = payload.quantity
    elif payload.adjustment_type == "add":
        if payload.quantity < 1:
            raise HTTPException(status_code=422, detail="Quantity must be greater than zero")
        after = before + payload.quantity
    else:
        if payload.quantity < 1:
            raise HTTPException(status_code=422, detail="Quantity must be greater than zero")
        after = before - payload.quantity
    if after < 0:
        raise HTTPException(status_code=409, detail="Insufficient stock for this adjustment")
    delta = after - before
    if delta == 0:
        raise HTTPException(status_code=422, detail="Adjustment does not change the stock quantity")
    stock_item.stock_quantity = after
    movement = InventoryMovement(product_id=product.id, variant_id=payload.variant_id,
        actor_user_id=actor.id, movement_type=payload.adjustment_type, quantity_delta=delta,
        stock_before=before, stock_after=after, reason=payload.reason.strip())
    db.add(movement)
    _audit(db, actor, "inventory.adjusted", "product", str(product.id), {
        "variant_id": payload.variant_id, "before": before, "after": after,
        "delta": delta, "reason": payload.reason.strip()})
    db.commit()
    db.refresh(movement)
    back_in_stock_result = {"matched": 0, "sent": 0}
    if before <= 0 < after:
        try:
            from .back_in_stock import dispatch_back_in_stock_notifications
            back_in_stock_result = dispatch_back_in_stock_notifications(db, product.id, payload.variant_id, actor.id)
        except Exception:
            pass
    return {"id": movement.id, "product_id": product.id, "variant_id": payload.variant_id,
        "stock_before": before, "stock_after": after, "quantity_delta": delta,
        "back_in_stock_notifications": back_in_stock_result}


class ProductImageIn(BaseModel):
    image_path: str = Field(min_length=8, max_length=500)
    alt_text: str = Field(default="", max_length=220)
    sort_order: int = 0
    is_primary: bool = False


class ProductColourOptionIn(BaseModel):
    colour: str = Field(min_length=1, max_length=100)
    stock_quantity: int = Field(default=0, ge=0)
    is_available: bool = True
    additional_price: Decimal = Field(default=Decimal("0.00"), ge=0)


class ProductColourMediaIn(BaseModel):
    colour: str = Field(min_length=1, max_length=100)
    media_type: Literal["image", "video"]
    media_path: str = Field(min_length=8, max_length=500)
    sort_order: int = Field(default=0, ge=0)
    is_primary: bool = False


class ProductVariantIn(BaseModel):
    variant_type: str = Field(min_length=2, max_length=40)
    variant_value: str = Field(min_length=1, max_length=100)
    sku: str | None = Field(default=None, max_length=80)
    stock_quantity: int = Field(default=0, ge=0)
    additional_price: Decimal = Field(default=Decimal("0.00"), ge=0)


class ProductColourMediaIn(BaseModel):
    colour: str = Field(min_length=1, max_length=100)
    media_type: Literal["image", "video"]
    media_path: str = Field(min_length=8, max_length=500)
    sort_order: int = Field(default=0, ge=0)
    is_primary: bool = False


class ProductManageIn(BaseModel):
    sku: str = Field(min_length=2, max_length=80)
    slug: str = Field(min_length=2, max_length=180)
    name: str = Field(min_length=2, max_length=220)
    category: str = Field(min_length=2, max_length=100)
    description: str = ""
    price: Decimal = Field(gt=0)
    sale_price: Decimal | None = Field(default=None, ge=0)
    retail_price: Decimal | None = Field(default=None, gt=0)
    wholesale_price: Decimal | None = Field(default=None, gt=0)
    retail_min_order_qty: int = Field(default=1, ge=1, le=100000)
    wholesale_min_order_qty: int = Field(default=1, ge=1, le=100000)
    bulk_min_quantity: int = Field(default=0, ge=0, le=100000)
    bulk_discount_type: Literal["percentage", "fixed"] | None = None
    bulk_discount_value: Decimal | None = Field(default=None, gt=0)
    delivery_fee: Decimal = Field(default=Decimal("0.00"), ge=0, le=100000, decimal_places=2)
    gst_percentage: Decimal = Field(ge=0, le=100, decimal_places=2)
    cost_price: Decimal | None = Field(default=None, ge=0)
    stock_quantity: int = Field(default=0, ge=0)
    is_active: bool = False
    is_new_arrival: bool = False
    images: list[ProductImageIn] = Field(default_factory=list)
    variants: list[ProductVariantIn] = Field(default_factory=list)
    colour_media: list[ProductColourMediaIn] = Field(default_factory=list)
    colour_options: list[ProductColourOptionIn] = Field(default_factory=list)
    colour_media: list[ProductColourMediaIn] = Field(default_factory=list)
    colour_options: list[ProductColourOptionIn] = Field(default_factory=list)


class ProductCategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)


class ProductStatusIn(BaseModel):
    is_active: bool


class ProductBulkStatusIn(BaseModel):
    product_ids: list[int] = Field(min_length=1, max_length=100)
    is_active: bool


def _validate_product_payload(payload: ProductManageIn):
    if payload.sale_price is not None and payload.sale_price > payload.price:
        raise HTTPException(status_code=422, detail="Sale price cannot exceed the regular price.")
    if payload.bulk_min_quantity == 0 and (payload.bulk_discount_type is not None or payload.bulk_discount_value is not None):
        raise HTTPException(status_code=422, detail="Set a bulk minimum quantity to enable a bulk discount.")
    if payload.bulk_min_quantity > 0 and (payload.bulk_discount_type is None or payload.bulk_discount_value is None):
        raise HTTPException(status_code=422, detail="Bulk minimum quantity requires a percentage or flat discount value.")
    if payload.bulk_discount_type == "percentage" and payload.bulk_discount_value is not None and payload.bulk_discount_value > 100:
        raise HTTPException(status_code=422, detail="Bulk percentage discount cannot exceed 100%.")
    if sum(1 for image in payload.images if image.is_primary) > 1:
        raise HTTPException(status_code=422, detail="Only one product image can be marked as primary.")
    if any(not image.image_path.startswith("/media/") for image in payload.images):
        raise HTTPException(status_code=422, detail="Product images must use a managed /media/ path.")
    option_keys = [item.colour.strip().casefold() for item in payload.colour_options]
    if len(option_keys) != len(set(option_keys)):
        raise HTTPException(status_code=422, detail="Colour options must be unique.")
    if any(not item.media_path.startswith("/media/products/") for item in payload.colour_media):
        raise HTTPException(status_code=422, detail="Variant media must use a managed /media/products/ path.")
    if any(item.media_type not in {"image", "video"} for item in payload.colour_media):
        raise HTTPException(status_code=422, detail="Unsupported product media type.")
    colour_names = {item.variant_type.strip().casefold() for item in payload.variants if item.variant_type.strip()} | {item.colour.strip().casefold() for item in payload.colour_options if item.colour.strip()}
    for media in payload.colour_media:
        if media.colour.strip().casefold() not in colour_names:
            raise HTTPException(status_code=422, detail=f"Media colour '{media.colour}' must match a configured product colour.")
    primary_by_colour = {}
    for media in payload.colour_media:
        if media.is_primary and media.media_type == "image":
            key = media.colour.strip().casefold()
            primary_by_colour[key] = primary_by_colour.get(key, 0) + 1
    if any(count > 1 for count in primary_by_colour.values()):
        raise HTTPException(status_code=422, detail="Only one primary image is allowed per colour.")
    variant_keys = [
        ("sku", item.sku) if item.sku else ("option", item.variant_type, item.variant_value)
        for item in payload.variants
    ]
    if len(variant_keys) != len(set(variant_keys)):
        raise HTTPException(status_code=422, detail="Product variants must be unique.")


def _replace_product_children(db: Session, product: Product, payload: ProductManageIn):
    # Images have no order/cart references, so replace their metadata as a set.
    product.images.clear()
    product.colour_media.clear()
    product.colour_options.clear()
    db.flush()

    existing = list(product.variants)
    lookup = {}
    for variant in existing:
        key = ("sku", variant.sku) if variant.sku else ("option", variant.variant_type, variant.variant_value)
        lookup[key] = variant

    keep_ids = set()
    for item in payload.variants:
        values = item.model_dump()
        key = ("sku", item.sku) if item.sku else ("option", item.variant_type, item.variant_value)
        variant = lookup.get(key)
        if variant is None:
            variant = ProductVariant(**values)
            product.variants.append(variant)
        else:
            for field, value in values.items():
                setattr(variant, field, value)
            keep_ids.add(variant.id)
    for variant in existing:
        if variant.id not in keep_ids:
            product.variants.remove(variant)
    db.flush()
    for image in payload.images:
        product.images.append(ProductImage(**image.model_dump()))
    for media in payload.colour_media:
        product.colour_media.append(ProductColourMedia(**media.model_dump()))
    for option in payload.colour_options:
        product.colour_options.append(ProductColourOption(**option.model_dump()))
def _admin_product_payload(p: Product):
    return {
        "id": p.id, "sku": p.sku, "slug": p.slug, "name": p.name,
        "category": p.category, "description": p.description,
        "price": p.price, "sale_price": p.sale_price, "cost_price": p.cost_price, "delivery_fee": p.delivery_fee, "gst_percentage": p.gst_percentage,
        "retail_price": p.retail_price, "wholesale_price": p.wholesale_price,
        "retail_min_order_qty": p.retail_min_order_qty, "wholesale_min_order_qty": p.wholesale_min_order_qty,
        "bulk_min_quantity": p.bulk_min_quantity, "bulk_discount_type": p.bulk_discount_type,
        "bulk_discount_value": p.bulk_discount_value,
        "stock_quantity": p.stock_quantity, "is_active": p.is_active, "is_new_arrival": p.is_new_arrival,
        "stock_status": ("out_of_stock" if p.stock_quantity <= 0 else "limited_stock" if p.stock_quantity <= 5 else "available"),
        "images": [{"image_path": i.image_path, "alt_text": i.alt_text, "sort_order": i.sort_order, "is_primary": i.is_primary} for i in p.images],
        "variants": [{"id": v.id, "variant_type": v.variant_type, "variant_value": v.variant_value, "sku": v.sku, "stock_quantity": v.stock_quantity, "additional_price": v.additional_price} for v in p.variants],
        "colour_media": [{"colour": m.colour, "media_type": m.media_type, "media_path": m.media_path, "sort_order": m.sort_order, "is_primary": m.is_primary} for m in getattr(p, "colour_media", [])],
        "colour_options": [{"colour": o.colour, "stock_quantity": o.stock_quantity, "is_available": o.is_available, "additional_price": o.additional_price} for o in getattr(p, "colour_options", [])],
    }


@router.post("/products/demo-seed", status_code=201)
def seed_demo_products(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Create a small, idempotent set of unpublished demo products."""
    samples = [
        ("VKT-DEMO-001", "demo-kanchipuram-bridal-silk", "[DEMO] Kanchipuram Bridal Silk Saree", "Silk Sarees", "Illustrative demo listing only. Silk zari bridal-style saree; replace description, images, fabric details and price with verified VKT inventory before publishing.", Decimal("12999.00"), Decimal("9999.00"), Decimal("8999.00"), 2, 10, 10, "percentage", Decimal("5.00")),
        ("VKT-DEMO-002", "demo-soft-silk-wedding", "[DEMO] Soft Silk Wedding Saree", "Silk Sarees", "Illustrative demo listing only. Soft silk wedding saree; verify fabric, measurements, images and pricing before publishing.", Decimal("5999.00"), Decimal("5499.00"), Decimal("4999.00"), 2, 6, 6, "fixed", Decimal("200.00")),
        ("VKT-DEMO-003", "demo-banarasi-silk", "[DEMO] Banarasi Silk Saree", "Silk Sarees", "Illustrative demo listing only. Banarasi-style silk saree; verify origin, weave, zari, images and pricing before publishing.", Decimal("8499.00"), Decimal("7999.00"), Decimal("7299.00"), 2, 8, 8, "percentage", Decimal("5.00")),
        ("VKT-DEMO-004", "demo-cotton-handloom", "[DEMO] Cotton Handloom Saree", "Cotton Sarees", "Illustrative demo listing only. Cotton handloom saree; verify yarn, weave, dimensions, images and pricing before publishing.", Decimal("1899.00"), Decimal("1699.00"), Decimal("1499.00"), 3, 12, 12, "fixed", Decimal("50.00")),
        ("VKT-DEMO-005", "demo-designer-kurti", "[DEMO] Designer Readymade Kurti", "Readymade", "Illustrative demo listing only. Designer kurti; add verified fabric, size chart, colour options, images and pricing before publishing.", Decimal("1499.00"), Decimal("1299.00"), Decimal("1199.00"), 2, 10, 10, "percentage", Decimal("5.00")),
        ("VKT-DEMO-006", "demo-silk-dhoti-set", "[DEMO] Traditional Silk Dhoti Set", "Traditional Wear", "Illustrative demo listing only. Traditional silk dhoti set; verify included pieces, dimensions, images and pricing before publishing.", Decimal("2499.00"), Decimal("2299.00"), Decimal("2099.00"), 2, 10, 10, "fixed", Decimal("75.00")),
    ]
    created, existing = [], []
    for sku, slug, name, category, description, price, retail, wholesale, retail_min, wholesale_min, bulk_min, discount_type, discount_value in samples:
        product = db.scalar(select(Product).where(Product.sku == sku))
        if product:
            existing.append(product.id)
            continue
        product = Product(
            sku=sku, slug=slug, name=name, category=category, description=description,
            price=price, retail_price=retail, wholesale_price=wholesale,
            retail_min_order_qty=retail_min, wholesale_min_order_qty=wholesale_min,
            bulk_min_quantity=bulk_min, bulk_discount_type=discount_type,
            bulk_discount_value=discount_value, stock_quantity=0,
            is_active=False, is_new_arrival=False,
        )
        db.add(product)
        db.flush()
        created.append(product.id)
        _audit(db, actor, "product.demo_created", "product", str(product.id), {"sku": sku, "published": False})
    db.commit()
    return {"created": len(created), "existing": len(existing), "product_ids": created + existing,
            "message": "Demo drafts created. They are unpublished, have zero stock and cannot appear in the public storefront until reviewed and deliberately published."}


@router.post("/product-categories", status_code=201)
def create_product_category(
    payload: ProductCategoryCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    name = " ".join(payload.name.strip().split())
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Category name must contain at least 2 characters.")
    existing = db.scalar(select(ProductCategory).where(func.lower(ProductCategory.name) == name.lower()))
    if existing:
        return {"id": existing.id, "name": existing.name, "created": False}
    category = ProductCategory(name=name)
    db.add(category)
    db.flush()
    _audit(db, actor, "product_category.created", "product_category", str(category.id), {"name": name})
    db.commit()
    return {"id": category.id, "name": category.name, "created": True}


@router.get("/products/catalogue")
def admin_product_catalogue(
    q: str | None = None,
    category: str | None = None,
    is_active: bool | None = None,
    stock_status: str | None = None,
    low_stock_threshold: int = 5,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    sort: str = "newest",
    skip: int = 0,
    limit: int = 30,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if stock_status not in {None, "out_of_stock", "low_stock", "available"}:
        raise HTTPException(status_code=422, detail="Invalid stock status filter.")
    if (min_price is not None and min_price < 0) or (max_price is not None and max_price < 0):
        raise HTTPException(status_code=422, detail="Price filters cannot be negative.")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(status_code=422, detail="Minimum price cannot exceed maximum price.")
    threshold = min(max(low_stock_threshold, 0), 1000000)
    conditions = []
    if category:
        conditions.append(Product.category == category)
    if is_active is not None:
        conditions.append(Product.is_active.is_(is_active))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        conditions.append(or_(Product.name.ilike(pattern), Product.sku.ilike(pattern), Product.description.ilike(pattern)))
    if stock_status == "out_of_stock":
        conditions.append(Product.stock_quantity <= 0)
    elif stock_status == "low_stock":
        conditions.extend([Product.stock_quantity > 0, Product.stock_quantity <= threshold])
    elif stock_status == "available":
        conditions.append(Product.stock_quantity > threshold)
    if min_price is not None:
        conditions.append(func.coalesce(Product.sale_price, Product.price) >= min_price)
    if max_price is not None:
        conditions.append(func.coalesce(Product.sale_price, Product.price) <= max_price)
    orderings = {
        "newest": Product.created_at.desc(),
        "name_asc": Product.name.asc(),
        "name_desc": Product.name.desc(),
        "price_asc": func.coalesce(Product.sale_price, Product.price).asc(),
        "price_desc": func.coalesce(Product.sale_price, Product.price).desc(),
        "stock_asc": Product.stock_quantity.asc(),
        "stock_desc": Product.stock_quantity.desc(),
    }
    if sort not in orderings:
        raise HTTPException(status_code=422, detail="Invalid product sort order.")
    total = db.scalar(select(func.count(Product.id)).where(*conditions)) or 0
    stmt = select(Product).options(
        selectinload(Product.images), selectinload(Product.variants), selectinload(Product.colour_media), selectinload(Product.colour_options)
    ).where(*conditions).order_by(orderings[sort], Product.id.desc())
    products = db.scalars(stmt.offset(max(skip, 0)).limit(min(max(limit, 1), 100))).all()
    category_names = set(db.scalars(select(Product.category).distinct()).all())
    category_names.update(db.scalars(select(ProductCategory.name)).all())
    categories = sorted(name for name in category_names if name)
    published_total = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    draft_total = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(False))) or 0
    return {
        "items": [_admin_product_payload(p) for p in products],
        "total": int(total), "skip": max(skip, 0), "limit": min(max(limit, 1), 100),
        "published_total": int(published_total), "draft_total": int(draft_total),
        "categories": categories,
    }


@router.get("/products")
def admin_list_products(
    q: str | None = None,
    category: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Product).options(
        selectinload(Product.images), selectinload(Product.variants), selectinload(Product.colour_media), selectinload(Product.colour_options)
    ).order_by(Product.created_at.desc()).limit(min(max(limit, 1), 200))
    if category:
        stmt = stmt.where(Product.category == category)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(Product.name.ilike(pattern) | Product.sku.ilike(pattern))
    products = db.scalars(stmt).all()
    return [_admin_product_payload(p) for p in products]


@router.post("/products", status_code=201)
def create_product(
    payload: ProductManageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    _validate_product_payload(payload)
    values = payload.model_dump(exclude={"images", "variants", "colour_media", "colour_options"})
    product = Product(**values)
    db.add(product)
    try:
        db.flush()
        _replace_product_children(db, product, payload)
        _audit(db, actor, "product.created", "product", str(product.id), {"sku": product.sku})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product SKU/slug/variant SKU conflict, or a variant is still referenced by a cart or order.")
    return {"id": product.id, "sku": product.sku, "slug": product.slug, "is_active": product.is_active}


@router.put("/products/{product_id}")
def update_product(
    product_id: int,
    payload: ProductManageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    _validate_product_payload(payload)
    product = db.scalar(select(Product).options(
        selectinload(Product.images), selectinload(Product.variants), selectinload(Product.colour_media), selectinload(Product.colour_options)
    ).where(Product.id == product_id))
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    previous_product_stock = int(product.stock_quantity or 0)
    previous_variant_stock = {
        (variant.sku or "", variant.variant_type, variant.variant_value): (variant.id, int(variant.stock_quantity or 0))
        for variant in product.variants
    }
    for key, value in payload.model_dump(exclude={"images", "variants", "colour_media", "colour_options"}).items():
        setattr(product, key, value)
    try:
        _replace_product_children(db, product, payload)
        _audit(db, actor, "product.updated", "product", str(product.id), {"sku": product.sku})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product SKU/slug/variant SKU conflict, or a variant is still referenced by a cart or order.")
    if previous_product_stock <= 0 < int(product.stock_quantity or 0):
        try:
            from .back_in_stock import dispatch_back_in_stock_notifications
            dispatch_back_in_stock_notifications(db, product.id, None, actor.id)
        except Exception:
            pass
    for variant in product.variants:
        key = (variant.sku or "", variant.variant_type, variant.variant_value)
        previous = previous_variant_stock.get(key)
        if previous and previous[1] <= 0 < int(variant.stock_quantity or 0):
            try:
                from .back_in_stock import dispatch_back_in_stock_notifications
                dispatch_back_in_stock_notifications(db, product.id, variant.id, actor.id)
            except Exception:
                pass
    return {"id": product.id, "sku": product.sku, "slug": product.slug, "is_active": product.is_active}


@router.patch("/products/{product_id}/status")
def set_product_status(
    product_id: int,
    payload: ProductStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    product.is_active = payload.is_active
    _audit(db, actor, "product.status_changed", "product", str(product.id), {"is_active": product.is_active})
    db.commit()
    return {"id": product.id, "is_active": product.is_active}


@router.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    order_usage = db.scalar(select(func.count()).select_from(OrderItem).where(OrderItem.product_id == product_id)) or 0
    tryon_usage = db.scalar(select(func.count()).select_from(TryOnJob).where(TryOnJob.product_id == product_id)) or 0
    if order_usage or tryon_usage:
        raise HTTPException(status_code=409, detail="This product is linked to order or try-on history and cannot be permanently deleted. Unpublish it instead.")
    db.delete(product)
    _audit(db, actor, "product.deleted", "product", str(product_id), {"sku": product.sku, "name": product.name})
    db.commit()
    return {"id": product_id, "deleted": True}

@router.patch("/products/bulk-status")
def bulk_set_product_status(
    payload: ProductBulkStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product_ids = list(dict.fromkeys(payload.product_ids))
    products = db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    if len(products) != len(product_ids):
        raise HTTPException(status_code=404, detail="One or more selected products were not found.")
    for product in products:
        previous = product.is_active
        product.is_active = payload.is_active
        if previous != product.is_active:
            _audit(db, actor, "product.status_changed", "product", str(product.id), {
                "from": previous, "to": product.is_active, "bulk": True,
            })
    db.commit()
    return {"updated": len(products), "is_active": payload.is_active}


@router.post("/media/products", status_code=201)
def upload_product_media(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = file.file.read(max_bytes + 1)
    file.file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"product-{uuid.uuid4().hex}.webp"
            folder = Path(settings.public_media_root).resolve() / "products"
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder / filename
            image.save(destination, "WEBP", quality=86, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "product_media.uploaded", "media", filename, {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {
        "path": f"/media/products/{filename}", "filename": filename,
        "content_type": "image/webp", "width": image.width,
        "height": image.height, "size_bytes": destination.stat().st_size,
    }


@router.post("/media/products/video", status_code=201)
def upload_product_video(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    allowed = {"video/mp4": ".mp4", "video/webm": ".webm"}
    content_type = (file.content_type or "").split(";")[0].lower()
    extension = allowed.get(content_type)
    if extension is None:
        raise HTTPException(status_code=415, detail="Only MP4 and WebM product videos are supported.")
    max_bytes = 100 * 1024 * 1024
    raw = file.file.read(max_bytes + 1)
    file.file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail="Product video must be smaller than 100 MB.")
    if extension == ".mp4" and (len(raw) < 12 or raw[4:8] != b"ftyp"):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid MP4 video.")
    if extension == ".webm" and not raw.startswith(b"\x1a\x45\xdf\xa3"):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid WebM video.")
    filename = f"product-{uuid.uuid4().hex}{extension}"
    folder = Path(settings.public_media_root).resolve() / "products"
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / filename
    destination.write_bytes(raw)
    _audit(db, actor, "product_media.uploaded", "media", filename, {"format": content_type, "size_bytes": len(raw)})
    db.commit()
    return {"path": f"/media/products/{filename}", "filename": filename, "content_type": content_type, "size_bytes": len(raw)}


from ..models_platform import Order, OrderItem, Payment, PaymentRefund


class OrderStatusIn(BaseModel):
    status: Literal[
        "confirmed", "processing", "packed", "ready_for_pickup", "shipped",
        "in_transit", "delivered", "collected", "returned", "cancelled",
    ]


class OrderPaymentStatusIn(BaseModel):
    payment_status: Literal["paid", "unpaid"]


class OrderNotesIn(BaseModel):
    customer_notes: str = Field(default="", max_length=2000)


@router.get("/orders")
def admin_list_orders(
    status: str | None = None,
    payment_status: str | None = None,
    payment_method: str | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Order, Customer).outerjoin(Customer, Customer.id == Order.customer_id)
    if status:
        stmt = stmt.where(Order.status == status)
    if payment_status:
        stmt = stmt.where(Order.payment_status == payment_status)
    if payment_method:
        stmt = stmt.where(Order.payment_method == payment_method)
    if date_from:
        stmt = stmt.where(Order.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(Order.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(Order.order_number.ilike(term), Customer.full_name.ilike(term), Customer.phone.ilike(term), Customer.email.ilike(term)))
    rows = db.execute(stmt.order_by(Order.created_at.desc()).limit(min(max(limit, 1), 300))).all()
    return [{
        "id": order.id, "order_number": order.order_number,
        "customer_id": order.customer_id, "customer_name": customer.full_name if customer else "Customer",
        "customer_phone": customer.phone if customer else "",
        "shipping_address": order.shipping_address_snapshot or {},
        "status": order.status, "payment_method": order.payment_method,
        "payment_status": order.payment_status, "grand_total": order.grand_total,
        "created_at": order.created_at,
    } for order, customer in rows]


@router.get("/orders/{order_id}")
def admin_get_order(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    payments = db.scalars(select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())).all()
    refunds = db.scalars(select(PaymentRefund).join(Payment, Payment.id == PaymentRefund.payment_id)
        .where(Payment.order_id == order.id).order_by(PaymentRefund.created_at.desc())).all()
    return {
        "id": order.id, "order_number": order.order_number, "customer_id": order.customer_id,
        "status": order.status, "payment_method": order.payment_method,
        "payment_status": order.payment_status, "shipping_address": order.shipping_address_snapshot,
        "subtotal": order.subtotal, "discount_total": order.discount_total,
        "shipping_fee": order.shipping_fee, "grand_total": order.grand_total,
        "customer_notes": order.customer_notes, "created_at": order.created_at,
        "activity_log": [{
            "id": event.id, "action": event.action, "details": event.details or {},
            "actor": db.get(User, event.actor_user_id).full_name if event.actor_user_id and db.get(User, event.actor_user_id) else "System",
            "role": db.get(User, event.actor_user_id).role if event.actor_user_id and db.get(User, event.actor_user_id) else "system",
            "created_at": event.created_at,
        } for event in db.scalars(select(AuditEvent).where(
            AuditEvent.entity_type == "order", AuditEvent.entity_id == str(order.id)
        ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(100)).all()],
        "shipment": _shipment_payload(db.scalar(select(Shipment).where(Shipment.order_id == order.id)),
            db.scalars(select(ShipmentEvent).join(Shipment, Shipment.id == ShipmentEvent.shipment_id)
                .where(Shipment.order_id == order.id)
                .order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all())
            if db.scalar(select(Shipment).where(Shipment.order_id == order.id)) else None,
        "payment_attempts": [{
            "id": payment.id, "gateway": payment.gateway,
            "gateway_order_id": payment.gateway_order_id,
            "gateway_payment_id": payment.gateway_payment_id,
            "amount": payment.amount, "currency": payment.currency,
            "status": payment.status, "signature_verified": payment.signature_verified,
            "created_at": payment.created_at,
        } for payment in payments],
        "refunds": [{
            "id": refund.id, "gateway_refund_id": refund.gateway_refund_id,
            "amount": refund.amount, "currency": refund.currency,
            "status": refund.status, "reason": refund.reason,
            "created_at": refund.created_at, "processed_at": refund.processed_at,
        } for refund in refunds],
        "items": [{
            "product_name": item.product_name_snapshot, "sku": item.sku_snapshot,
            "variant": item.variant_snapshot, "quantity": item.quantity,
            "unit_price": item.unit_price, "discount_amount": item.discount_amount,
            "line_total": item.line_total,
        } for item in items],
    }


@router.patch("/orders/{order_id}/status")
def admin_update_order_status(
    order_id: int,
    payload: OrderStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.status
    # Order status is an operational field controlled by authorized staff.
    # Permit any valid status value regardless of the previous status or payment state.
    # Only restock when first moving into cancelled to avoid duplicate stock credits.
    if payload.status == "cancelled" and previous != "cancelled":
        items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        for item in items:
            if item.variant_id:
                variant = db.scalar(select(ProductVariant).where(ProductVariant.id == item.variant_id).with_for_update())
                if variant is not None:
                    variant.stock_quantity += item.quantity
            elif item.product_id:
                product = db.scalar(select(Product).where(Product.id == item.product_id).with_for_update())
                if product is not None:
                    product.stock_quantity += item.quantity
    order.status = payload.status
    _audit(db, actor, "order.status_changed", "order", str(order.id), {"from": previous, "to": order.status})
    db.commit()
    try:
        send_order_status_email(db, order.id, previous_status=previous, new_status=order.status, created_by=actor.id)
    except Exception:
        # Email delivery is best-effort and must never undo an order status update.
        pass
    return {"id": order.id, "order_number": order.order_number, "status": order.status}


@router.patch("/orders/{order_id}/notes")
def admin_update_order_notes(
    order_id: int,
    payload: OrderNotesIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.customer_notes or ""
    updated = payload.customer_notes.strip()
    if previous == updated:
        return {"id": order.id, "customer_notes": order.customer_notes or ""}
    order.customer_notes = updated
    _audit(db, actor, "order.notes_updated", "order", str(order.id), {
        "from": previous, "to": updated,
    })
    db.commit()
    return {"id": order.id, "customer_notes": order.customer_notes or ""}


@router.post("/orders/{order_id}/payment-link")
def admin_create_order_payment_link(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.razorpay_enabled or not settings.razorpay_key_id or not settings.razorpay_key_secret:
        raise HTTPException(status_code=503, detail="Razorpay payment links are not configured.")
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.payment_status == "paid":
        raise HTTPException(status_code=409, detail="This order is already marked paid.")
    customer = db.get(Customer, order.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    amount = int((Decimal(order.grand_total) * 100).quantize(Decimal("1")))
    payload = {
        "amount": amount, "currency": "INR", "accept_partial": False,
        "description": "VKT Silks order " + order.order_number,
        "reference_id": order.order_number[:40],
        "customer": {"name": customer.full_name, **({"email": customer.email} if customer.email else {}), **({"contact": customer.phone} if customer.phone else {})},
        "notify": {"sms": False, "email": False},
        "reminder_enable": True,
        "notes": {"vkt_order_id": str(order.id), "order_number": order.order_number},
    }
    try:
        response = httpx.post(
            "https://api.razorpay.com/v1/payment_links", json=payload,
            auth=(settings.razorpay_key_id, settings.razorpay_key_secret), timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Razorpay could not create the payment link. Please retry.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Payment gateway is temporarily unavailable.") from exc
    short_url = data.get("short_url")
    if not short_url:
        raise HTTPException(status_code=502, detail="Razorpay did not return a shareable payment URL.")
    _audit(db, actor, "order.payment_link_created", "order", str(order.id), {
        "payment_link_id": data.get("id"), "amount": order.grand_total,
        "currency": "INR", "url": short_url,
    })
    db.commit()
    return {"order_id": order.id, "order_number": order.order_number, "payment_link_id": data.get("id"), "short_url": short_url, "amount": str(order.grand_total), "customer_phone": customer.phone, "customer_email": customer.email}


@router.patch("/orders/{order_id}/payment-status")
def admin_update_order_payment_status(
    order_id: int,
    payload: OrderPaymentStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.payment_status
    if previous == payload.payment_status:
        return {"id": order.id, "payment_status": order.payment_status}
    order.payment_status = payload.payment_status
    payments = db.scalars(select(Payment).where(Payment.order_id == order.id)).all()
    for payment in payments:
        payment.status = payload.payment_status
        if payment.gateway == "razorpay":
            payment.gateway_response = {**(payment.gateway_response or {}), "manually_reconciled": True, "reconciled_by": actor.id, "reconciled_at": datetime.utcnow().isoformat()}
    _audit(db, actor, "order.payment_status_changed", "order", str(order.id), {
        "from": previous, "to": payload.payment_status,
    })
    db.commit()
    if payload.payment_status == "paid":
        try:
            send_order_email(db, order.id, invoice=True, created_by=actor.id)
        except Exception:
            pass
    return {"id": order.id, "payment_status": order.payment_status}





class ShipmentCreateIn(BaseModel):
    courier_name: str = Field(default="", max_length=120)
    awb_number: str = Field(default="", max_length=120)
    tracking_url: str = Field(default="", max_length=1000)
    notes: str = Field(default="", max_length=2000)


class ShipmentStatusIn(BaseModel):
    status: Literal["packed", "dispatched", "in_transit", "out_for_delivery", "delivered", "failed_delivery", "returned"]
    description: str = Field(default="", max_length=500)
    location: str = Field(default="", max_length=180)
    event_time: datetime | None = None


def _shipment_payload(shipment: Shipment, events: list[ShipmentEvent] | None = None):
    return {
        "id": shipment.id, "order_id": shipment.order_id,
        "courier_name": shipment.courier_name, "awb_number": shipment.awb_number,
        "tracking_url": shipment.tracking_url, "status": shipment.status,
        "notes": shipment.notes, "shipped_at": shipment.shipped_at,
        "delivered_at": shipment.delivered_at, "created_at": shipment.created_at,
        "updated_at": shipment.updated_at,
        "events": [{
            "id": event.id, "status": event.status, "description": event.description,
            "location": event.location, "event_time": event.event_time,
        } for event in (events or [])],
    }


@router.get("/shipping")
def admin_list_shipments(
    status: str | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Order).order_by(Order.created_at.desc()).limit(min(max(limit, 1), 300))
    if status:
        stmt = stmt.join(Shipment, Shipment.order_id == Order.id).where(Shipment.status == status)
    orders = db.scalars(stmt).all()
    order_ids = [order.id for order in orders]
    shipments = db.scalars(select(Shipment).where(Shipment.order_id.in_(order_ids))).all() if order_ids else []
    by_order = {item.order_id: item for item in shipments}
    rows = []
    for order in orders:
        customer = db.get(Customer, order.customer_id)
        shipment = by_order.get(order.id)
        rows.append({
            "order_id": order.id, "order_number": order.order_number,
            "order_status": order.status, "payment_status": order.payment_status,
            "customer_name": customer.full_name if customer else "",
            "customer_phone": customer.phone if customer else "",
            "shipping_address": order.shipping_address_snapshot or {},
            "created_at": order.created_at,
            "shipment": _shipment_payload(shipment) if shipment else None,
        })
    return rows


@router.put("/orders/{order_id}/shipment")
def upsert_order_shipment(
    order_id: int,
    payload: ShipmentCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == "cancelled":
        raise HTTPException(status_code=409, detail="A cancelled order cannot be shipped.")
    tracking_url = payload.tracking_url.strip()
    if tracking_url and not tracking_url.lower().startswith(("https://", "http://")):
        raise HTTPException(status_code=422, detail="Tracking URL must start with http:// or https://.")
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id).with_for_update())
    created = shipment is None
    if created:
        shipment = Shipment(order_id=order.id, status="packed", created_by=actor.id)
        db.add(shipment)
        db.flush()
    if shipment.status in {"delivered", "returned"}:
        raise HTTPException(status_code=409, detail="Courier details cannot be changed after delivery or return.")
    shipment.courier_name = payload.courier_name.strip()
    shipment.awb_number = payload.awb_number.strip()
    shipment.tracking_url = tracking_url
    shipment.notes = payload.notes.strip()
    if created:
        db.add(ShipmentEvent(
            shipment_id=shipment.id, status="packed",
            description="Shipment record created and order packed.", created_by=actor.id,
        ))
    _audit(db, actor, "shipment.created" if created else "shipment.details_updated",
           "shipment", str(shipment.id), {"order_id": order.id, "courier_name": shipment.courier_name})
    db.commit()
    db.refresh(shipment)
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.patch("/orders/{order_id}/shipment/status")
def update_order_shipment_status(
    order_id: int,
    payload: ShipmentStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order_id).with_for_update())
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found. Save courier details first.")
    transitions = {
        "packed": {"dispatched"},
        "dispatched": {"in_transit", "failed_delivery", "returned"},
        "in_transit": {"out_for_delivery", "failed_delivery", "returned"},
        "out_for_delivery": {"delivered", "failed_delivery", "in_transit", "returned"},
        "failed_delivery": {"in_transit", "out_for_delivery", "returned"},
        "delivered": {"returned"},
        "returned": set(),
    }
    previous = shipment.status
    if payload.status not in transitions.get(previous, set()):
        raise HTTPException(status_code=409, detail=f"Invalid shipment status transition: {previous} -> {payload.status}.")
    event_time = payload.event_time or datetime.utcnow()
    shipment.status = payload.status
    if payload.status == "dispatched" and shipment.shipped_at is None:
        shipment.shipped_at = event_time
    if payload.status == "delivered":
        shipment.delivered_at = event_time
    event = ShipmentEvent(
        shipment_id=shipment.id, status=payload.status,
        description=payload.description.strip() or payload.status.replace("_", " ").title(),
        location=payload.location.strip(), event_time=event_time, created_by=actor.id,
    )
    db.add(event)
    order = db.get(Order, order_id)
    previous_order_status = order.status
    if payload.status in {"dispatched", "in_transit", "out_for_delivery"} and order.status == "processing":
        order.status = "shipped"
    elif payload.status == "delivered":
        order.status = "delivered"
    _audit(db, actor, "shipment.status_changed", "shipment", str(shipment.id), {
        "from": previous, "to": payload.status, "order_id": order_id,
        "location": payload.location.strip(),
    })
    db.add(CustomerActivity(
        customer_id=order.customer_id, activity_type="shipment_status_updated",
        reference_type="order", reference_id=order.id,
        details={"order_number": order.order_number, "shipment_status": payload.status,
                 "description": payload.description.strip() or payload.status.replace("_", " ").title(),
                 "location": payload.location.strip()},
    ))
    db.commit()
    # Every shipment milestone gets its own deduplicated transactional email/SMS.
    try:
        send_order_status_email(
            db, order.id, previous_status=f"shipment_{previous}",
            new_status=f"shipment_{payload.status}", created_by=actor.id,
        )
    except Exception:
        # Shipment progression must not be rolled back by a notification provider.
        pass
    db.refresh(shipment)
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.get("/orders/{order_id}/shipment")
def admin_get_order_shipment(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order_id))
    if shipment is None:
        return None
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.get("/shipping/reports")
def shipping_delivery_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    stmt = select(Shipment, Order).join(Order, Order.id == Shipment.order_id)
    if start_date:
        stmt = stmt.where(Shipment.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        stmt = stmt.where(Shipment.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    rows = db.execute(stmt.order_by(Shipment.created_at.desc())).all()
    statuses = {}
    couriers = {}
    delivered_durations = []
    for shipment, order in rows:
        statuses[shipment.status] = statuses.get(shipment.status, 0) + 1
        courier = shipment.courier_name.strip() or "Unassigned"
        couriers[courier] = couriers.get(courier, 0) + 1
        if shipment.shipped_at and shipment.delivered_at and shipment.delivered_at >= shipment.shipped_at:
            delivered_durations.append((shipment.delivered_at - shipment.shipped_at).total_seconds() / 3600)
    total = len(rows)
    delivered = statuses.get("delivered", 0)
    pending = sum(statuses.get(key, 0) for key in ("packed", "dispatched", "in_transit", "out_for_delivery"))
    exceptions = statuses.get("failed_delivery", 0) + statuses.get("returned", 0)
    return {
        "period": {"start_date": start_date, "end_date": end_date},
        "summary": {
            "total_shipments": total, "delivered": delivered, "pending": pending,
            "delivery_exceptions": exceptions,
            "delivery_rate_pct": round(delivered / total * 100, 2) if total else 0,
            "average_delivery_hours": round(sum(delivered_durations) / len(delivered_durations), 2) if delivered_durations else None,
        },
        "by_status": [{"status": key, "shipments": value} for key, value in sorted(statuses.items())],
        "by_courier": [{"courier": key, "shipments": value} for key, value in sorted(couriers.items(), key=lambda item: (-item[1], item[0]))],
        "recent_shipments": [{
            "order_id": order.id, "order_number": order.order_number,
            "courier_name": shipment.courier_name, "awb_number": shipment.awb_number,
            "status": shipment.status, "shipped_at": shipment.shipped_at,
            "delivered_at": shipment.delivered_at, "created_at": shipment.created_at,
        } for shipment, order in rows[:100]],
    }


@router.get("/notifications/sms")
def admin_list_sms_notifications(
    status: str | None = None,
    order_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(OutboundSMS).order_by(OutboundSMS.created_at.desc()).limit(min(max(limit, 1), 200))
    if status:
        stmt = stmt.where(OutboundSMS.status == status)
    if order_id:
        stmt = stmt.where(OutboundSMS.order_id == order_id)
    return [{
        "id": row.id, "order_id": row.order_id, "recipient": row.recipient,
        "template_id": row.template_id, "status": row.status,
        "provider_request_id": row.provider_request_id,
        "error_message": row.error_message, "created_at": row.created_at,
        "updated_at": row.updated_at,
    } for row in db.scalars(stmt).all()]


class CustomerConsentIn(BaseModel):
    communication_consent: bool


class GlobalCustomerTryOnLimitIn(BaseModel):
    daily_limit: int | None = Field(default=None, ge=0, le=1000)


@router.get("/tryon-settings/daily-limit")
def get_global_customer_tryon_limit(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "customer_daily_tryon_limit"))
    return {"daily_limit": setting.value if setting else None, "unlimited": setting is None or setting.value is None}


@router.put("/tryon-settings/daily-limit")
def update_global_customer_tryon_limit(
    payload: GlobalCustomerTryOnLimitIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "customer_daily_tryon_limit"))
    if setting is None:
        setting = SiteSetting(key="customer_daily_tryon_limit", value=payload.daily_limit, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = payload.daily_limit
        setting.updated_by = actor.id
    _audit(db, actor, "tryon.global_daily_limit_updated", "site_setting", "customer_daily_tryon_limit", {
        "daily_limit": payload.daily_limit,
    })
    db.commit()
    return {"daily_limit": payload.daily_limit, "unlimited": payload.daily_limit is None}


@router.patch("/crm/customers/{customer_id}/consent")
def update_customer_consent(
    customer_id: int,
    payload: CustomerConsentIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    customer.communication_consent = payload.communication_consent
    customer.consent_updated_at = datetime.now(timezone.utc)
    _audit(db, actor, "crm.customer_consent_updated", "customer", str(customer.id), {
        "communication_consent": customer.communication_consent,
    })
    db.commit()
    return {"customer_id": customer.id, "communication_consent": customer.communication_consent}


@router.get("/dashboard/summary")
def admin_dashboard_summary(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    period_days = (period_end - period_start).days + 1
    previous_start = start_at - timedelta(days=period_days)
    previous_end = start_at
    total_products = db.scalar(select(func.count(Product.id))) or 0
    active_products = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    total_customers = db.scalar(select(func.count(Customer.id))) or 0
    total_orders = db.scalar(select(func.count(Order.id))) or 0
    pending_orders = db.scalar(select(func.count(Order.id)).where(
        Order.status.in_(["placed", "confirmed", "processing"])
    )) or 0
    revenue = db.scalar(select(func.coalesce(func.sum(Order.grand_total), 0)).where(
        Order.status != "cancelled"
    )) or Decimal("0.00")
    open_leads = db.scalar(select(func.count(CRMLead.id)).where(
        CRMLead.stage.in_(["new", "contacted", "interested"])
    )) or 0
    pending_follow_ups = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending"
    )) or 0
    active_campaigns = db.scalar(select(func.count(Campaign.id)).where(
        Campaign.status == "active",
        Campaign.starts_at <= datetime.now(timezone.utc),
        Campaign.ends_at > datetime.now(timezone.utc),
    )) or 0
    recent_orders = db.scalars(select(Order).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    ).order_by(Order.created_at)).all()
    previous_orders = db.scalars(select(Order).where(
        Order.created_at >= previous_start, Order.created_at < previous_end, Order.status != "cancelled"
    )).all()
    new_customers = db.scalar(select(func.count(Customer.id)).where(
        Customer.created_at >= start_at, Customer.created_at < end_at
    )) or 0
    previous_revenue = sum((order.grand_total or Decimal("0")) for order in previous_orders)
    current_revenue = sum((order.grand_total or Decimal("0")) for order in recent_orders)
    previous_order_count = len(previous_orders)
    revenue_change_pct = (
        ((current_revenue - previous_revenue) / previous_revenue) * 100
        if previous_revenue else (Decimal("100") if current_revenue else Decimal("0"))
    )
    order_change_pct = (
        (Decimal(len(recent_orders) - previous_order_count) / previous_order_count) * 100
        if previous_order_count else (Decimal("100") if recent_orders else Decimal("0"))
    )
    daily_map = {}
    for order in recent_orders:
        key = order.created_at.date().isoformat()
        point = daily_map.setdefault(key, {"date": key, "orders": 0, "revenue": Decimal("0")})
        point["orders"] += 1
        point["revenue"] += order.grand_total or Decimal("0")
    stock_rows = db.scalars(select(Product)).all()
    stock = {"in_stock": sum(1 for p in stock_rows if p.stock_quantity > 5),
             "limited": sum(1 for p in stock_rows if 0 < p.stock_quantity <= 5),
             "out_of_stock": sum(1 for p in stock_rows if p.stock_quantity <= 0),
             "new_arrivals": sum(1 for p in stock_rows if p.is_new_arrival)}
    discounts = db.scalar(select(func.coalesce(func.sum(Order.discount_total), 0)).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    )) or Decimal("0")
    engagement = db.scalar(select(func.count(CustomerActivity.id)).where(
        CustomerActivity.occurred_at >= start_at, CustomerActivity.occurred_at < end_at
    )) or 0
    order_status_rows = db.execute(select(Order.status, func.count(Order.id)).where(
        Order.created_at >= start_at, Order.created_at < end_at
    ).group_by(Order.status).order_by(func.count(Order.id).desc())).all()
    payment_status_rows = db.execute(select(Order.payment_status, func.count(Order.id)).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    ).group_by(Order.payment_status).order_by(func.count(Order.id).desc())).all()
    category_rows = db.execute(select(Product.category, func.count(Product.id), func.coalesce(func.sum(Product.stock_quantity), 0)).group_by(Product.category).order_by(func.count(Product.id).desc()).limit(10)).all()
    recent_ids = [o.id for o in recent_orders]
    top_product_rows = []
    if recent_ids:
        top_product_rows = db.execute(select(OrderItem.product_name_snapshot, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total)).where(OrderItem.order_id.in_(recent_ids)).group_by(OrderItem.product_name_snapshot).order_by(func.sum(OrderItem.line_total).desc()).limit(8)).all()
    return {
        "products": {"total": total_products, "active": active_products},
        "customers": {"total": total_customers},
        "orders": {"total": total_orders, "pending": pending_orders},
        "revenue": revenue,
        "period": {"start_date": period_start, "end_date": period_end, "days": period_days},
        "period_summary": {
            "orders": len(recent_orders), "revenue": current_revenue,
            "paid_revenue": sum((o.grand_total or Decimal("0")) for o in recent_orders if o.payment_status == "paid"),
            "average_order_value": current_revenue / len(recent_orders) if recent_orders else Decimal("0"),
            "new_customers": int(new_customers), "discounts": discounts,
            "revenue_change_pct": revenue_change_pct, "orders_change_pct": order_change_pct,
            "previous_orders": previous_order_count, "previous_revenue": previous_revenue,
        },
        "crm": {"open_leads": open_leads, "pending_follow_ups": pending_follow_ups},
        "active_campaigns": active_campaigns,
        "trends": {"daily_sales": sorted(daily_map.values(), key=lambda x: x["date"]),
                   "discounts_given": discounts, "customer_engagements": engagement,
                   "order_status": [{"status": status or "unknown", "orders": int(count)} for status, count in order_status_rows],
                   "payment_status": [{"status": status or "unknown", "orders": int(count)} for status, count in payment_status_rows],
                   "stock": stock,
                   "category_inventory": [{"category": c or "Uncategorised", "products": int(n), "units_available": int(q or 0)} for c,n,q in category_rows],
                   "top_products": [{"product": name, "units": int(units or 0), "revenue": amount or Decimal("0")} for name,units,amount in top_product_rows],
                   "gross_profit": None, "profit_note": "Profitability is calculated from recorded cost snapshots in the profitability report."},
    }



class ExpenseIn(BaseModel):
    expense_date: date
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    amount: Decimal = Field(gt=0)
    reference: str = Field(default="", max_length=120)


@router.post("/finance/expenses", status_code=201)
def create_operating_expense(payload: ExpenseIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    item = OperatingExpense(expense_date=datetime.combine(payload.expense_date, datetime.min.time()), category=payload.category.strip(), description=payload.description.strip(), amount=payload.amount, reference=payload.reference.strip(), created_by=actor.id)
    db.add(item)
    _audit(db, actor, "finance.expense_created", "operating_expense", None, {"category": item.category, "amount": str(item.amount)})
    db.commit()
    db.refresh(item)
    return {"id": item.id, "expense_date": item.expense_date.date(), "category": item.category, "description": item.description, "amount": item.amount, "reference": item.reference}


@router.get("/finance/expenses")
def list_operating_expenses(start_date: date | None = None, end_date: date | None = None, limit: int = 100, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    stmt = select(OperatingExpense).order_by(OperatingExpense.expense_date.desc(), OperatingExpense.id.desc()).limit(min(max(limit, 1), 500))
    if start_date: stmt = stmt.where(OperatingExpense.expense_date >= datetime.combine(start_date, datetime.min.time()))
    if end_date: stmt = stmt.where(OperatingExpense.expense_date < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    rows = db.scalars(stmt).all()
    return [{"id": x.id, "expense_date": x.expense_date.date(), "category": x.category, "description": x.description, "amount": x.amount, "reference": x.reference} for x in rows]


@router.get("/reports/profitability")
def profitability_report(start_date: date | None = None, end_date: date | None = None, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    if start_date and end_date and end_date < start_date: raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    conditions = [Order.status != "cancelled"]
    if start_date: conditions.append(Order.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date: conditions.append(Order.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    orders = db.scalars(select(Order).where(*conditions)).all()
    ids = [o.id for o in orders]
    if ids:
        revenue, cogs = db.execute(select(func.coalesce(func.sum(OrderItem.line_total), 0), func.coalesce(func.sum(OrderItem.unit_cost_snapshot * OrderItem.quantity), 0)).where(OrderItem.order_id.in_(ids))).one()
        unknown_costs = db.scalar(select(func.count(OrderItem.id)).where(OrderItem.order_id.in_(ids), OrderItem.unit_cost_snapshot.is_(None))) or 0
    else:
        revenue, cogs, unknown_costs = Decimal("0"), Decimal("0"), 0
    expense_filters = []
    if start_date: expense_filters.append(OperatingExpense.expense_date >= datetime.combine(start_date, datetime.min.time()))
    if end_date: expense_filters.append(OperatingExpense.expense_date < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    expenses = db.scalar(select(func.coalesce(func.sum(OperatingExpense.amount), 0)).where(*expense_filters)) or Decimal("0")
    complete = int(unknown_costs) == 0
    gross = revenue - cogs if complete else None
    return {"period": {"start_date": start_date, "end_date": end_date}, "revenue": revenue, "cost_of_goods_sold": cogs if complete else None, "gross_profit": gross, "operating_expenses": expenses, "net_operating_profit": gross - expenses if gross is not None else None, "orders_included": len(orders), "order_lines_missing_cost": int(unknown_costs), "cost_data_complete": complete, "note": "Historical order lines without a cost snapshot are excluded from profit until costs are backfilled."}


@router.get("/reports/sales")
def sales_analytics_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    start_at = datetime.combine(start_date, datetime.min.time()) if start_date else None
    end_at = datetime.combine(end_date + timedelta(days=1), datetime.min.time()) if end_date else None
    conditions = [Order.status != "cancelled"]
    if start_at:
        conditions.append(Order.created_at >= start_at)
    if end_at:
        conditions.append(Order.created_at < end_at)
    orders = db.scalars(select(Order).where(*conditions)).all()
    order_ids = [o.id for o in orders]
    revenue = sum((o.grand_total or Decimal("0")) for o in orders)
    paid_revenue = sum((o.grand_total or Decimal("0")) for o in orders if o.payment_status == "paid")
    daily = {}
    for order in orders:
        key = order.created_at.date().isoformat()
        item = daily.setdefault(key, {"date": key, "orders": 0, "revenue": Decimal("0")})
        item["orders"] += 1
        item["revenue"] += order.grand_total or Decimal("0")
    product_rows = []
    category_rows = []
    if order_ids:
        product_rows = db.execute(
            select(OrderItem.product_name_snapshot, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total))
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(OrderItem.product_name_snapshot)
            .order_by(func.sum(OrderItem.line_total).desc()).limit(20)
        ).all()
        category_rows = db.execute(
            select(Product.category, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total))
            .join(OrderItem, OrderItem.product_id == Product.id)
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(Product.category).order_by(func.sum(OrderItem.line_total).desc())
        ).all()
    payment_methods = {}
    for order in orders:
        key = (order.payment_method or "unknown").lower()
        item = payment_methods.setdefault(key, {"method": key, "orders": 0, "revenue": Decimal("0")})
        item["orders"] += 1
        item["revenue"] += order.grand_total or Decimal("0")

    # Revenue and units by the price tier actually selected at checkout.
    pricing_mix = {"retail": {"orders": set(), "units": 0, "revenue": Decimal("0")},
                   "wholesale": {"orders": set(), "units": 0, "revenue": Decimal("0")}}
    bulk_discount_total = Decimal("0.00")
    bulk_lines = []
    if order_ids:
        line_rows = db.execute(
            select(OrderItem, Order.created_at).join(Order, Order.id == OrderItem.order_id)
            .where(OrderItem.order_id.in_(order_ids))
        ).all()
        for line, ordered_at in line_rows:
            mode = line.pricing_mode if line.pricing_mode in pricing_mix else "retail"
            bucket = pricing_mix[mode]
            bucket["orders"].add(line.order_id)
            bucket["units"] += int(line.quantity or 0)
            bucket["revenue"] += line.line_total or Decimal("0.00")
            saved = (line.bulk_discount_amount or Decimal("0.00")) * int(line.quantity or 0)
            if saved > 0:
                bulk_discount_total += saved
                bulk_lines.append((line, ordered_at, saved))
    pricing_mix_payload = [{
        "pricing_mode": mode, "orders": len(values["orders"]),
        "units": values["units"], "revenue": values["revenue"],
    } for mode, values in pricing_mix.items()]

    # Repeat-purchase metrics count customers with 2+ non-cancelled orders in the selected window.
    repeat_customers = 0
    repeat_order_count = 0
    if order_ids:
        customer_order_counts = db.execute(
            select(Order.customer_id, func.count(Order.id))
            .where(Order.id.in_(order_ids), Order.customer_id.is_not(None))
            .group_by(Order.customer_id)
        ).all()
        repeat_customers = sum(1 for _, count in customer_order_counts if int(count) >= 2)
        repeat_order_count = sum(int(count) for _, count in customer_order_counts if int(count) >= 2)

    bulk_product_map = {}
    for line, ordered_at, saved in bulk_lines:
        key = line.product_name_snapshot
        entry = bulk_product_map.setdefault(key, {"product": key, "units": 0, "orders": set(), "discount_saved": Decimal("0.00"), "revenue": Decimal("0.00")})
        entry["units"] += int(line.quantity or 0)
        entry["orders"].add(line.order_id)
        entry["discount_saved"] += saved
        entry["revenue"] += line.line_total or Decimal("0.00")
    bulk_products = [{
        "product": item["product"], "units": item["units"], "orders": len(item["orders"]),
        "discount_saved": item["discount_saved"], "revenue": item["revenue"],
    } for item in sorted(bulk_product_map.values(), key=lambda x: x["discount_saved"], reverse=True)[:10]]

    def grouped_sales(group_key):
        grouped = {}
        for order in orders:
            key = group_key(order.created_at)
            point = grouped.setdefault(key, {"period": key, "orders": 0, "revenue": Decimal("0.00")})
            point["orders"] += 1
            point["revenue"] += order.grand_total or Decimal("0.00")
        return sorted(grouped.values(), key=lambda item: item["period"])

    weekly_sales = grouped_sales(lambda value: f"{value.isocalendar().year}-W{value.isocalendar().week:02d}")
    monthly_sales = grouped_sales(lambda value: value.strftime("%Y-%m"))
    yearly_sales = grouped_sales(lambda value: value.strftime("%Y"))

    return {
        "period": {"start_date": start_date, "end_date": end_date},
        "summary": {"orders": len(orders), "revenue": revenue, "paid_revenue": paid_revenue,
            "average_order_value": revenue / len(orders) if orders else Decimal("0"),
            "pending_payment_orders": sum(1 for o in orders if o.payment_status != "paid")},
        "daily_sales": sorted(daily.values(), key=lambda x: x["date"]),
        "top_products": [{"product": name, "units": int(units or 0), "revenue": amount or Decimal("0")} for name, units, amount in product_rows],
        "category_sales": [{"category": category or "Uncategorised", "units": int(units or 0), "revenue": amount or Decimal("0")} for category, units, amount in category_rows],
        "payment_methods": list(payment_methods.values()),
        "sales_by_pricing_mode": pricing_mix_payload,
        "bulk_offers": {"discount_saved": bulk_discount_total, "products": bulk_products},
        "customer_retention": {"repeat_customers": repeat_customers, "orders_from_repeat_customers": repeat_order_count,
            "repeat_customer_rate_pct": (Decimal(repeat_customers) / Decimal(len(customer_order_counts)) * 100) if order_ids and customer_order_counts else Decimal("0.00")},
        "period_comparison": {"weekly": weekly_sales, "monthly": monthly_sales, "yearly": yearly_sales},
    }


@router.get("/reports/campaigns")
def campaign_performance_report(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    aggregates = db.execute(
        select(
            OrderItem.campaign_id,
            func.count(OrderItem.id),
            func.coalesce(func.sum(OrderItem.quantity), 0),
            func.coalesce(func.sum(OrderItem.line_total), 0),
            func.coalesce(func.sum((OrderItem.discount_amount - OrderItem.bulk_discount_amount) * OrderItem.quantity), 0),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status != "cancelled", OrderItem.campaign_id.is_not(None))
        .group_by(OrderItem.campaign_id)
    ).all()
    stats = {
        campaign_id: {
            "order_lines": int(lines), "units_sold": int(units),
            "revenue": revenue, "discount_given": discount,
        }
        for campaign_id, lines, units, revenue, discount in aggregates
    }
    campaigns = db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return [{
        "campaign_id": campaign.id, "name": campaign.name, "status": campaign.status,
        "priority": campaign.priority, **stats.get(campaign.id, {
            "order_lines": 0, "units_sold": 0,
            "revenue": Decimal("0.00"), "discount_given": Decimal("0.00"),
        }),
    } for campaign in campaigns]



@router.get("/virtual-tryon/queue")
def admin_virtual_tryon_queue(
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Expose aggregate queue health only; never expose customer job payloads."""
    connection = None
    try:
        connection = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        queue = Queue("tryon", connection=connection)
        return {
            "queue": "tryon",
            "queued": queue.count,
            "started": StartedJobRegistry(queue=queue).count,
            "scheduled_retries": ScheduledJobRegistry(queue=queue).count,
            "failed": FailedJobRegistry(queue=queue).count,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Virtual Try-On queue monitoring is temporarily unavailable.") from exc
    finally:
        if connection is not None:
            connection.close()


@router.get("/chat-interactions")
def list_chat_interactions(
    limit: int = 50,
    offset: int = 0,
    conversation_id: str | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Read-only access to PII-redacted public GPT chat transcripts."""
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    stmt = select(ChatInteraction)
    if conversation_id:
        stmt = stmt.where(ChatInteraction.conversation_id == conversation_id[:64])
    total = db.scalar(select(func.count(ChatInteraction.id)).where(
        ChatInteraction.conversation_id == conversation_id
    )) if conversation_id else db.scalar(select(func.count(ChatInteraction.id)))
    rows = db.scalars(stmt.order_by(ChatInteraction.created_at.desc()).offset(offset).limit(limit)).all()
    return {
        "total": int(total or 0),
        "items": [{
            "id": item.id,
            "conversation_id": item.conversation_id,
            "user_message": item.user_message,
            "assistant_response": item.assistant_response,
            "model_name": item.model_name,
            "tool_names": item.tool_names or [],
            "created_at": item.created_at.isoformat() if item.created_at else None,
        } for item in rows],
    }



@router.get("/reports/sales-forecast")
def sales_forecast_report(
    days: int = 7,
    history_days: int = 30,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not 1 <= days <= 30:
        raise HTTPException(status_code=422, detail="Forecast horizon must be between 1 and 30 days.")
    if not 7 <= history_days <= 90:
        raise HTTPException(status_code=422, detail="Forecast history must be between 7 and 90 days.")

    # Use completed online payments and COD order intake; exclude cancelled, expired and refunded orders.
    end_date = datetime.utcnow().date() - timedelta(days=1)
    start_date = end_date - timedelta(days=history_days - 1)
    start_at = datetime.combine(start_date, datetime.min.time())
    end_at = datetime.combine(end_date + timedelta(days=1), datetime.min.time())
    eligible = [
        Order.created_at >= start_at,
        Order.created_at < end_at,
        Order.status.notin_(["cancelled", "payment_expired", "payment_review"]),
        or_(
            Order.payment_status == "paid",
            Order.payment_method == "cod",
        ),
        Order.payment_status.notin_([
            "expired", "refund_required", "refund_pending", "partially_refunded", "refunded",
        ]),
    ]
    rows = db.execute(
        select(
            func.date(Order.created_at),
            func.count(Order.id),
            func.coalesce(func.sum(Order.grand_total), 0),
        ).where(*eligible).group_by(func.date(Order.created_at))
    ).all()
    daily = {
        (row[0].isoformat() if hasattr(row[0], "isoformat") else str(row[0])):
        {"orders": int(row[1] or 0), "revenue": float(row[2] or 0)}
        for row in rows
    }
    history = []
    cursor = start_date
    while cursor <= end_date:
        point = daily.get(cursor.isoformat(), {"orders": 0, "revenue": 0.0})
        history.append({"date": cursor.isoformat(), **point})
        cursor += timedelta(days=1)

    revenue_values = [point["revenue"] for point in history]
    order_values = [point["orders"] for point in history]
    revenue_projection = _project_daily_values(revenue_values, days)
    order_projection = _project_daily_values(order_values, days)
    forecast = []
    for offset, (revenue_value, order_value) in enumerate(zip(revenue_projection, order_projection), start=1):
        forecast_date = end_date + timedelta(days=offset)
        forecast.append({
            "date": forecast_date.isoformat(),
            "revenue": Decimal(str(revenue_value)).quantize(Decimal("0.01")),
            "orders": max(0, int(round(order_value))),
        })

    active_days = sum(1 for point in history if point["orders"] > 0)
    if active_days >= 14 and history_days >= 28:
        confidence = "moderate"
    elif active_days >= 5:
        confidence = "low"
    else:
        confidence = "very_low"
    historical_revenue = sum((Decimal(str(point["revenue"])) for point in history), Decimal("0.00"))
    historical_orders = sum(point["orders"] for point in history)
    return {
        "period": {"start_date": start_date, "end_date": end_date, "history_days": history_days},
        "horizon_days": days,
        "method": "7-day moving baseline with a damped 14-day linear trend",
        "confidence": confidence,
        "historical": {
            "orders": historical_orders,
            "revenue": historical_revenue,
            "active_days": active_days,
            "average_daily_revenue": (historical_revenue / history_days).quantize(Decimal("0.01")),
        },
        "forecast": {
            "orders": sum(point["orders"] for point in forecast),
            "revenue": sum((point["revenue"] for point in forecast), Decimal("0.00")),
            "daily": forecast,
        },
        "note": "Indicative order-value projection based on recent paid online orders and COD bookings. It is not a guarantee; sparse history lowers confidence.",
    }


@router.get("/reports/product-activity")
def product_activity_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Timeline-based product create, edit and removal activity for management."""
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    if period_end < period_start:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    if (period_end - period_start).days > 366:
        raise HTTPException(status_code=422, detail="Choose a date range of 366 days or less.")
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    events = db.execute(
        select(AuditEvent, User.full_name, User.email)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .where(
            AuditEvent.entity_type == "product",
            AuditEvent.action.like("product.%"),
            AuditEvent.created_at >= start_at,
            AuditEvent.created_at < end_at,
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1000)
    ).all()
    daily = {}
    totals = {"added": 0, "edited": 0, "removed": 0, "unpublished": 0}
    activity = []
    for event, actor_name, actor_email in events:
        action = str(event.action or "")
        details = event.details or {}
        if action in {"product.created", "product.demo_created"}:
            kind = "added"
        elif action in {"product.updated"}:
            kind = "edited"
        elif "deleted" in action or "removed" in action:
            kind = "removed"
        elif action == "product.status_changed" and details.get("is_active") is False:
            kind = "unpublished"
        else:
            continue
        totals[kind] += 1
        day = event.created_at.date().isoformat()
        daily.setdefault(day, {"date": day, "added": 0, "edited": 0, "removed": 0, "unpublished": 0})
        daily[day][kind] += 1
        activity.append({
            "id": event.id, "date": event.created_at.isoformat(), "action": kind,
            "product_id": int(event.entity_id) if str(event.entity_id or "").isdigit() else None,
            "sku": details.get("sku", ""), "actor": actor_name or actor_email or "System",
            "actor_email": actor_email or "", "details": details,
        })
    return {
        "period": {"start_date": period_start.isoformat(), "end_date": period_end.isoformat()},
        "totals": totals,
        "daily": [daily[key] for key in sorted(daily)],
        "activity": activity,
        "truncated": len(events) == 1000,
        "note": "Added and edited counts come from product audit events. Unpublished counts are products removed from the public catalogue; permanent deletion is reported only when a product.deleted/product.removed audit event exists.",
    }


@router.get("/reports/customer-engagement")
def customer_engagement_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    if period_end < period_start:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    conditions = [CustomerActivity.occurred_at >= start_at, CustomerActivity.occurred_at < end_at]

    grouped = db.execute(
        select(
            CustomerActivity.activity_type,
            func.count(CustomerActivity.id),
            func.count(func.distinct(CustomerActivity.session_hash)),
            func.count(func.distinct(CustomerActivity.customer_id)),
        ).where(*conditions).group_by(CustomerActivity.activity_type)
    ).all()
    event_counts = {
        str(kind): {"events": int(events), "sessions": int(sessions), "customers": int(customers)}
        for kind, events, sessions, customers in grouped
    }
    unique_sessions = db.scalar(
        select(func.count(func.distinct(CustomerActivity.session_hash))).where(
            *conditions, CustomerActivity.session_hash.is_not(None)
        )
    ) or 0
    engaged_customers = db.scalar(
        select(func.count(func.distinct(CustomerActivity.customer_id))).where(
            *conditions, CustomerActivity.customer_id.is_not(None)
        )
    ) or 0
    total_events = sum(item["events"] for item in event_counts.values())

    product_rows = db.execute(
        select(CustomerActivity.reference_id, func.count(CustomerActivity.id))
        .where(
            *conditions,
            CustomerActivity.activity_type == "product_view",
            CustomerActivity.reference_type == "product",
            CustomerActivity.reference_id.is_not(None),
        )
        .group_by(CustomerActivity.reference_id)
        .order_by(func.count(CustomerActivity.id).desc())
        .limit(10)
    ).all()
    top_products = []
    for product_id, views in product_rows:
        product = db.get(Product, product_id)
        if product is not None:
            top_products.append({"product_id": product.id, "product": product.name, "views": int(views)})

    search_rows = db.scalars(
        select(CustomerActivity).where(*conditions, CustomerActivity.activity_type == "search")
        .order_by(CustomerActivity.occurred_at.desc()).limit(5000)
    ).all()
    search_count = len(search_rows)
    zero_result_searches = sum(1 for item in search_rows if int((item.details or {}).get("result_count", 0) or 0) == 0)
    query_lengths = [
        int((item.details or {}).get("query_length", 0) or 0)
        for item in search_rows if (item.details or {}).get("query_length") is not None
    ]

    funnel_types = ["page_view", "product_view", "search", "cart_added", "order_placed", "try_on_started"]
    funnel = [{
        "stage": kind,
        "events": event_counts.get(kind, {}).get("events", 0),
        "sessions": event_counts.get(kind, {}).get("sessions", 0),
        "customers": event_counts.get(kind, {}).get("customers", 0),
    } for kind in funnel_types]
    return {
        "period": {"start_date": period_start, "end_date": period_end},
        "summary": {
            "total_events": total_events,
            "unique_sessions": int(unique_sessions),
            "engaged_customers": int(engaged_customers),
            "product_views": event_counts.get("product_view", {}).get("events", 0),
            "cart_additions": event_counts.get("cart_added", {}).get("events", 0),
            "orders_placed": event_counts.get("order_placed", {}).get("events", 0),
            "try_on_started": event_counts.get("try_on_started", {}).get("events", 0),
        },
        "event_counts": event_counts,
        "funnel": funnel,
        "top_products": top_products,
        "search_insights": {
            "searches": search_count,
            "zero_result_searches": zero_result_searches,
            "average_query_length": round(sum(query_lengths) / len(query_lengths), 1) if query_lengths else 0,
            "privacy_note": "Raw search phrases are not stored or returned; only query length and result count are analysed.",
        },
    }




class CampaignCreate(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    description: str = ""
    discount_type: Literal["percentage", "fixed"]
    discount_value: Decimal = Field(gt=0)
    max_discount_amount: Decimal | None = Field(default=None, gt=0)
    starts_at: datetime
    ends_at: datetime
    priority: int = Field(default=100, ge=1, le=10000)
    apply_to_all: bool = False
    campaign_type: Literal["short_term", "hourly"] = "short_term"
    daily_start_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    daily_end_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[int] | None = None
    product_ids: list[int] = []
    categories: list[str] = []


class CouponCreate(BaseModel):
    code: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    description: str = Field(default="", max_length=300)
    discount_type: Literal["percentage", "fixed"]
    discount_value: Decimal = Field(gt=0)
    minimum_order_amount: Decimal = Field(default=0, ge=0)
    max_discount_amount: Decimal | None = Field(default=None, gt=0)
    starts_at: datetime
    ends_at: datetime
    usage_limit: int | None = Field(default=None, ge=1)
    per_customer_limit: int = Field(default=1, ge=1, le=100)


class CouponStatusIn(BaseModel):
    is_active: bool


class CampaignStatusIn(BaseModel):
    status: Literal["draft", "active", "paused", "ended"]


class SiteSettingIn(BaseModel):
    value: dict | list | str | int | bool | None


class DeliveryFeeIn(BaseModel):
    amount: Decimal = Field(ge=0, le=100000, decimal_places=2)


class HomepageSectionIn(BaseModel):
    section_key: str = Field(min_length=2, max_length=100)
    title: str = Field(default="", max_length=220)
    section_type: str = Field(min_length=2, max_length=60)
    section_data: dict = Field(default_factory=dict)
    image_path: str | None = None
    sort_order: int = 0
    is_visible: bool = True
    is_published: bool = False


class CustomerCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=30)
    source: Literal["website", "phone", "showroom", "import"] = "showroom"
    notes: str = ""


class LeadCreate(BaseModel):
    customer_id: int | None = None
    title: str = Field(min_length=2, max_length=220)
    enquiry_channel: Literal["website", "phone", "showroom", "social", "other"] = "showroom"
    assigned_to: int | None = None
    expected_value: Decimal | None = Field(default=None, ge=0)
    outcome_notes: str = ""


class FollowUpCreate(BaseModel):
    lead_id: int | None = None
    customer_id: int | None = None
    assigned_to: int | None = None
    due_at: datetime
    notes: str = ""


def _audit(db: Session, actor: User, action: str, entity_type: str, entity_id: str | None, details: dict | None = None):
    db.add(AuditEvent(
        actor_user_id=actor.id, action=action, entity_type=entity_type,
        entity_id=entity_id, details=details or {},
    ))


@router.post("/campaigns", status_code=201)
def create_campaign(
    payload: CampaignCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    start = payload.starts_at if payload.starts_at.tzinfo else payload.starts_at.replace(tzinfo=timezone.utc)
    end = payload.ends_at if payload.ends_at.tzinfo else payload.ends_at.replace(tzinfo=timezone.utc)
    if end <= start:
        raise HTTPException(status_code=422, detail="Campaign end must be after its start.")
    if payload.campaign_type == "hourly" and (not payload.daily_start_time or not payload.daily_end_time or payload.daily_start_time >= payload.daily_end_time):
        raise HTTPException(status_code=422, detail="Hourly campaigns require a valid daily start and end time.")
    if payload.weekdays is not None and (not payload.weekdays or any(day < 0 or day > 6 for day in payload.weekdays)):
        raise HTTPException(status_code=422, detail="Select valid weekdays (0=Monday through 6=Sunday).")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    if not payload.apply_to_all and not payload.product_ids and not payload.categories:
        raise HTTPException(status_code=422, detail="Select all products, specific products, or categories.")
    if payload.product_ids:
        found = set(db.scalars(select(Product.id).where(Product.id.in_(payload.product_ids))).all())
        if found != set(payload.product_ids):
            raise HTTPException(status_code=422, detail="One or more selected products do not exist.")
    campaign = Campaign(
        name=payload.name.strip(), description=payload.description,
        discount_type=payload.discount_type, discount_value=payload.discount_value,
        max_discount_amount=payload.max_discount_amount, starts_at=start, ends_at=end,
        priority=payload.priority, status="draft", apply_to_all=payload.apply_to_all,
        campaign_type=payload.campaign_type,
        daily_start_time=payload.daily_start_time if payload.campaign_type == "hourly" else None,
        daily_end_time=payload.daily_end_time if payload.campaign_type == "hourly" else None,
        weekdays=payload.weekdays if payload.campaign_type == "hourly" else None,
        created_by=actor.id,
    )
    db.add(campaign)
    db.flush()
    db.add_all([CampaignProduct(campaign_id=campaign.id, product_id=pid) for pid in set(payload.product_ids)])
    db.add_all([CampaignCategory(campaign_id=campaign.id, category=c.strip()) for c in set(payload.categories) if c.strip()])
    _audit(db, actor, "campaign.created", "campaign", str(campaign.id), {"name": campaign.name})
    db.commit()
    return {"id": campaign.id, "name": campaign.name, "status": campaign.status}


@router.put("/campaigns/{campaign_id}")
def update_campaign(
    campaign_id: int,
    payload: CampaignCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    start = payload.starts_at if payload.starts_at.tzinfo else payload.starts_at.replace(tzinfo=timezone.utc)
    end = payload.ends_at if payload.ends_at.tzinfo else payload.ends_at.replace(tzinfo=timezone.utc)
    if end <= start:
        raise HTTPException(status_code=422, detail="Campaign end must be after its start.")
    if payload.campaign_type == "hourly" and (not payload.daily_start_time or not payload.daily_end_time or payload.daily_start_time >= payload.daily_end_time):
        raise HTTPException(status_code=422, detail="Hourly campaigns require a valid daily start and end time.")
    if payload.weekdays is not None and (not payload.weekdays or any(day < 0 or day > 6 for day in payload.weekdays)):
        raise HTTPException(status_code=422, detail="Select valid weekdays (0=Monday through 6=Sunday).")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    if not payload.apply_to_all and not payload.product_ids and not payload.categories:
        raise HTTPException(status_code=422, detail="Select all products, specific products, or categories.")
    if payload.product_ids:
        found = set(db.scalars(select(Product.id).where(Product.id.in_(payload.product_ids))).all())
        if found != set(payload.product_ids):
            raise HTTPException(status_code=422, detail="One or more selected products do not exist.")
    previous_status = campaign.status
    campaign.name = payload.name.strip()
    campaign.description = payload.description
    campaign.discount_type = payload.discount_type
    campaign.discount_value = payload.discount_value
    campaign.max_discount_amount = payload.max_discount_amount
    campaign.starts_at = start
    campaign.ends_at = end
    campaign.priority = payload.priority
    campaign.apply_to_all = payload.apply_to_all
    campaign.campaign_type = payload.campaign_type
    campaign.daily_start_time = payload.daily_start_time if payload.campaign_type == "hourly" else None
    campaign.daily_end_time = payload.daily_end_time if payload.campaign_type == "hourly" else None
    campaign.weekdays = payload.weekdays if payload.campaign_type == "hourly" else None
    db.execute(delete(CampaignProduct).where(CampaignProduct.campaign_id == campaign.id))
    db.execute(delete(CampaignCategory).where(CampaignCategory.campaign_id == campaign.id))
    db.add_all([CampaignProduct(campaign_id=campaign.id, product_id=pid) for pid in set(payload.product_ids)])
    db.add_all([CampaignCategory(campaign_id=campaign.id, category=category.strip()) for category in set(payload.categories) if category.strip()])
    if previous_status == "active" and (end <= datetime.now(timezone.utc) or end <= start):
        campaign.status = "paused"
    _audit(db, actor, "campaign.updated", "campaign", str(campaign.id), {"name": campaign.name})
    db.commit()
    return {"id": campaign.id, "name": campaign.name, "status": campaign.status}


@router.delete("/campaigns/{campaign_id}")
def delete_campaign(
    campaign_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    _audit(db, actor, "campaign.deleted", "campaign", str(campaign.id), {"name": campaign.name, "status": campaign.status})
    db.execute(delete(CampaignProduct).where(CampaignProduct.campaign_id == campaign.id))
    db.execute(delete(CampaignCategory).where(CampaignCategory.campaign_id == campaign.id))
    db.delete(campaign)
    db.commit()
    return {"id": campaign_id, "deleted": True}


@router.patch("/campaigns/{campaign_id}/status")
def set_campaign_status(
    campaign_id: int,
    payload: CampaignStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if payload.status == "active":
        now = datetime.now(timezone.utc)
        start = campaign.starts_at
        end = campaign.ends_at
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        if end <= now or end <= start:
            raise HTTPException(status_code=422, detail="Cannot activate an expired or invalid campaign.")
    previous = campaign.status
    campaign.status = payload.status
    _audit(db, actor, "campaign.status_changed", "campaign", str(campaign.id), {"from": previous, "to": campaign.status})
    db.commit()
    return {"id": campaign.id, "status": campaign.status}


@router.get("/delivery-fee")
def get_delivery_fee(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "delivery_fee_per_product"))
    try:
        amount = Decimal(str(setting.value if setting and setting.value is not None else "0")).quantize(Decimal("0.01"))
    except Exception:
        amount = Decimal("0.00")
    return {"amount": amount, "currency": "INR", "basis": "per_product_quantity"}


@router.put("/delivery-fee")
def update_delivery_fee(
    payload: DeliveryFeeIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "delivery_fee_per_product"))
    value = str(payload.amount.quantize(Decimal("0.01")))
    if setting is None:
        setting = SiteSetting(key="delivery_fee_per_product", value=value, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = value
        setting.updated_by = actor.id
    _audit(db, actor, "delivery_fee.updated", "site_setting", "delivery_fee_per_product", {"amount": value})
    db.commit()
    return {"amount": Decimal(value), "currency": "INR", "basis": "per_product_quantity"}


@router.put("/site-settings/{key}")
def update_site_setting(
    key: str,
    payload: SiteSettingIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    allowed = {
        "business_name", "logo_path", "favicon_path", "brand_primary",
        "brand_secondary", "contact_phone", "contact_email", "social_links", "ai_search_enabled",
    }
    if key not in allowed:
        raise HTTPException(status_code=404, detail="Setting key is not editable through this endpoint.")
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == key))
    if setting is None:
        setting = SiteSetting(key=key, value=payload.value, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = payload.value
        setting.updated_by = actor.id
    _audit(db, actor, "site_setting.updated", "site_setting", key)
    db.commit()
    return {"key": key, "value": payload.value}


@router.put("/homepage/sections/{section_key}")
def upsert_homepage_section(
    section_key: str,
    payload: HomepageSectionIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    if section_key != payload.section_key:
        raise HTTPException(status_code=422, detail="Path and payload section keys must match.")
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key))
    values = payload.model_dump()
    values.pop("section_key")
    if section is None:
        section = HomepageSection(section_key=section_key, **values, updated_by=actor.id)
        db.add(section)
    else:
        for key, value in values.items():
            setattr(section, key, value)
        section.updated_by = actor.id
    _audit(db, actor, "homepage_section.saved", "homepage_section", section_key)
    db.commit()
    return {"section_key": section.section_key, "is_published": section.is_published}


@router.get("/registered-users")
def list_registered_users(
    q: str | None = None,
    is_active: bool | None = None,
    registered_from: date | None = None,
    registered_to: date | None = None,
    has_orders: bool | None = None,
    has_wishlist: bool | None = None,
    limit: int = 25,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Paginated customer-account directory with purchase and wishlist summaries."""
    order_counts = select(Order.customer_id.label("customer_id"), func.count(Order.id).label("order_count")).where(
        Order.status != "cancelled"
    ).group_by(Order.customer_id).subquery()
    wishlist_counts = select(WishlistItem.customer_id.label("customer_id"), func.count(WishlistItem.id).label("wishlist_count")).group_by(
        WishlistItem.customer_id
    ).subquery()
    stmt = select(
        User, Customer, func.coalesce(order_counts.c.order_count, 0), func.coalesce(wishlist_counts.c.wishlist_count)
    ).join(Customer, Customer.user_id == User.id).outerjoin(order_counts, order_counts.c.customer_id == Customer.id).outerjoin(
        wishlist_counts, wishlist_counts.c.customer_id == Customer.id
    ).where(User.role == "customer")
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(User.full_name.ilike(pattern), User.email.ilike(pattern), Customer.phone.ilike(pattern)))
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    if registered_from:
        stmt = stmt.where(User.created_at >= datetime.combine(registered_from, time.min))
    if registered_to:
        stmt = stmt.where(User.created_at < datetime.combine(registered_to + timedelta(days=1), time.min))
    if has_orders is True:
        stmt = stmt.where(func.coalesce(order_counts.c.order_count, 0) > 0)
    elif has_orders is False:
        stmt = stmt.where(func.coalesce(order_counts.c.order_count, 0) == 0)
    if has_wishlist is True:
        stmt = stmt.where(func.coalesce(wishlist_counts.c.wishlist_count, 0) > 0)
    elif has_wishlist is False:
        stmt = stmt.where(func.coalesce(wishlist_counts.c.wishlist_count, 0) == 0)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(User.created_at.desc(), User.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 100))).all()
    items = []
    for user, customer, order_count, wishlist_count in rows:
        addresses = db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == customer.id).order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc()).limit(1)).all()
        address = addresses[0] if addresses else None
        items.append({
            "user_id": user.id, "customer_id": customer.id, "full_name": user.full_name,
            "email": user.email, "phone": customer.phone, "is_active": user.is_active,
            "registered_at": user.created_at, "order_count": int(order_count or 0),
            "wishlist_count": int(wishlist_count or 0),
            "address": ({
                "full_name": address.full_name, "phone": address.phone,
                "address_line1": address.address_line1, "address_line2": address.address_line2,
                "city": address.city, "state": address.state, "postal_code": address.postal_code,
                "country": address.country, "is_default": address.is_default,
            } if address else None),
        })
    return {"items": items, "total": int(total), "limit": min(max(limit, 1), 100), "offset": max(offset, 0)}


@router.get("/registered-users/export")
def export_registered_users(
    q: str | None = None,
    is_active: bool | None = None,
    registered_from: date | None = None,
    registered_to: date | None = None,
    has_orders: bool | None = None,
    has_wishlist: bool | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Export the complete filtered registered-customer directory as an Excel workbook."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Registered Users"
    sheet.append(["Name", "Email", "Contact", "Address Name", "Address Contact", "Address Line 1", "Address Line 2", "City", "State", "Postal Code", "Country", "Orders", "Wishlist Items", "Account Status", "Registered At"])
    offset = 0
    while True:
        page = list_registered_users(
            q=q, is_active=is_active, registered_from=registered_from, registered_to=registered_to,
            has_orders=has_orders, has_wishlist=has_wishlist, limit=100, offset=offset, db=db, actor=actor,
        )
        for user in page["items"]:
            address = user.get("address") or {}
            sheet.append([
                user.get("full_name"), user.get("email"), user.get("phone"),
                address.get("full_name"), address.get("phone"), address.get("address_line1"),
                address.get("address_line2"), address.get("city"), address.get("state"),
                address.get("postal_code"), address.get("country"), user.get("order_count", 0),
                user.get("wishlist_count", 0), "Active" if user.get("is_active") else "Inactive",
                user.get("registered_at").replace(tzinfo=None) if user.get("registered_at") else None,
            ])
        offset += len(page["items"])
        if not page["items"] or offset >= page["total"]:
            break
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        letter = column[0].column_letter
        max_length = max((len(str(cell.value or "")) for cell in column), default=10)
        sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 42)
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="vkt-registered-users.xlsx"'},
    )


@router.post("/crm/customers", status_code=201)
def create_crm_customer(
    payload: CustomerCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    try:
        customer = Customer(
            full_name=payload.full_name.strip(),
            email=str(payload.email).strip().lower() if payload.email else None,
            phone=payload.phone.strip() if payload.phone else None,
            source=payload.source,
            notes=payload.notes.strip(),
        )
        db.add(customer)
        db.flush()
        _audit(db, actor, "crm.customer_created", "customer", str(customer.id))
        db.commit()
        db.refresh(customer)
        return {"id": customer.id, "full_name": customer.full_name, "email": customer.email, "phone": customer.phone}
    except IntegrityError:
        db.rollback()
        logger.exception("CRM customer creation failed due to a database constraint")
        raise HTTPException(
            status_code=409,
            detail="This customer enquiry could not be saved because it conflicts with an existing record. Check the details and try again.",
        )
    except SQLAlchemyError:
        db.rollback()
        logger.exception("CRM customer creation failed due to a database error")
        raise HTTPException(
            status_code=500,
            detail="The server could not save this customer enquiry. Please retry; if the problem continues, contact support.",
        )




@router.get("/crm/reports")
def crm_reports(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    now = datetime.utcnow()
    month_start = now - timedelta(days=30)
    customer_total = db.scalar(select(func.count(Customer.id))) or 0
    new_customers = db.scalar(select(func.count(Customer.id)).where(Customer.created_at >= month_start)) or 0
    lead_rows = db.execute(select(CRMLead.stage, func.count(CRMLead.id)).group_by(CRMLead.stage)).all()
    followup_pending = db.scalar(select(func.count(CRMFollowUp.id)).where(CRMFollowUp.status == "pending")) or 0
    followup_overdue = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending", CRMFollowUp.due_at < now
    )) or 0
    followup_due_soon = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending", CRMFollowUp.due_at >= now,
        CRMFollowUp.due_at <= now + timedelta(days=1)
    )) or 0
    source_rows = db.execute(select(Customer.source, func.count(Customer.id)).group_by(Customer.source)).all()
    active_sessions = db.scalar(select(func.count(func.distinct(CustomerActivity.session_hash))).where(
        CustomerActivity.session_hash.is_not(None),
        CustomerActivity.occurred_at >= now - timedelta(minutes=3)
    )) or 0
    activity_rows = db.execute(select(CustomerActivity.activity_type, func.count(CustomerActivity.id))
        .where(CustomerActivity.occurred_at >= month_start)
        .group_by(CustomerActivity.activity_type)).all()
    top_views = db.execute(select(CustomerActivity.reference_id, func.count(CustomerActivity.id).label("views"))
        .where(CustomerActivity.reference_type == "product", CustomerActivity.occurred_at >= month_start)
        .group_by(CustomerActivity.reference_id).order_by(func.count(CustomerActivity.id).desc()).limit(5)).all()
    top_products = []
    for product_id, views in top_views:
        product = db.get(Product, product_id) if product_id else None
        if product:
            top_products.append({"product_id": product.id, "name": product.name, "views": views})
    due_rows = db.scalars(select(CRMFollowUp).where(
        CRMFollowUp.status == "pending",
        CRMFollowUp.due_at <= now + timedelta(hours=24)
    ).order_by(CRMFollowUp.due_at.asc()).limit(30)).all()
    due_reminders = []
    for item in due_rows:
        customer = db.get(Customer, item.customer_id) if item.customer_id else None
        lead = db.get(CRMLead, item.lead_id) if item.lead_id else None
        assignee = db.get(User, item.assigned_to) if item.assigned_to else None
        due_value = item.due_at.replace(tzinfo=None) if item.due_at.tzinfo else item.due_at
        due_reminders.append({
            "id": item.id, "due_at": item.due_at, "notes": item.notes,
            "customer_name": customer.full_name if customer else None,
            "lead_title": lead.title if lead else None,
            "assigned_to_name": assignee.full_name if assignee else None,
            "overdue": due_value < now,
        })
    return {
        "generated_at": now,
        "customers": {"total": customer_total, "new_last_30_days": new_customers},
        "leads_by_stage": {stage: count for stage, count in lead_rows},
        "follow_ups": {"pending": followup_pending, "overdue": followup_overdue, "due_next_24_hours": followup_due_soon},
        "due_reminders": due_reminders,
        "active_storefront_sessions": active_sessions,
        "activity_last_30_days": {kind: count for kind, count in activity_rows},
        "top_viewed_products": top_products,
        "customers_by_source": {source: count for source, count in source_rows},
    }


@router.get("/crm/customers")
def list_crm_customers(
    q: str | None = None,
    lifecycle_status: str | None = None,
    source: str | None = None,
    consent: bool | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(
        Customer,
        func.count(Order.id).label("order_count"),
        func.coalesce(func.sum(Order.grand_total), 0).label("lifetime_value"),
        func.max(Order.created_at).label("last_order_at"),
    ).outerjoin(Order, (Order.customer_id == Customer.id) & (Order.status != "cancelled")).outerjoin(User, Customer.user_id == User.id)
    stmt = stmt.where(or_(Customer.user_id.is_(None), User.role == "customer"))
    staff_email_match = (
        select(User.id)
        .where(
            func.lower(User.email) == func.lower(Customer.email),
            User.role.in_(["super_admin", "admin", "staff"]),
        )
        # User is also joined by the outer customer query; keep it local to this
        # EXISTS subquery and correlate only the Customer row being evaluated.
        .correlate(Customer)
        .exists()
    )
    stmt = stmt.where(~staff_email_match)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(Customer.full_name.ilike(pattern) | Customer.email.ilike(pattern) | Customer.phone.ilike(pattern))
    if lifecycle_status:
        stmt = stmt.where(Customer.lifecycle_status == lifecycle_status)
    if source:
        stmt = stmt.where(Customer.source == source)
    if consent is not None:
        stmt = stmt.where(Customer.communication_consent.is_(consent))
    if created_after:
        stmt = stmt.where(Customer.created_at >= created_after)
    if created_before:
        stmt = stmt.where(Customer.created_at < created_before + timedelta(days=1))
    stmt = stmt.group_by(Customer.id).order_by(Customer.created_at.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 200))
    rows = db.execute(stmt).all()
    return [{
        "id": c.id, "full_name": c.full_name, "email": c.email, "phone": c.phone,
        "source": c.source, "lifecycle_status": c.lifecycle_status,
        "communication_consent": c.communication_consent, "created_at": c.created_at,
        "order_count": int(order_count or 0), "lifetime_value": float(lifetime_value or 0),
        "last_order_at": last_order_at,
    } for c, order_count, lifetime_value, last_order_at in rows]


@router.post("/crm/leads", status_code=201)
def create_crm_lead(
    payload: LeadCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if payload.customer_id and db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    if payload.assigned_to and db.get(User, payload.assigned_to) is None:
        raise HTTPException(status_code=404, detail="Assigned staff account not found")
    lead = CRMLead(**payload.model_dump())
    db.add(lead)
    db.flush()
    _audit(db, actor, "crm.lead_created", "lead", str(lead.id))
    db.commit()
    return {"id": lead.id, "title": lead.title, "stage": lead.stage}


@router.post("/crm/follow-ups", status_code=201)
def create_crm_follow_up(
    payload: FollowUpCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not payload.customer_id and not payload.lead_id:
        raise HTTPException(status_code=422, detail="A customer or lead must be linked.")
    if payload.customer_id and db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    if payload.lead_id and db.get(CRMLead, payload.lead_id) is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if payload.assigned_to and db.get(User, payload.assigned_to) is None:
        raise HTTPException(status_code=404, detail="Assigned staff account not found")
    follow_up = CRMFollowUp(**payload.model_dump())
    db.add(follow_up)
    db.flush()
    _audit(db, actor, "crm.follow_up_created", "follow_up", str(follow_up.id))
    db.commit()
    return {"id": follow_up.id, "status": follow_up.status, "due_at": follow_up.due_at}



class LeadStageIn(BaseModel):
    stage: Literal["new", "contacted", "interested", "converted", "lost"]
    outcome_notes: str | None = None


class FollowUpStatusIn(BaseModel):
    status: Literal["pending", "completed", "cancelled"]


@router.get("/coupons")
def admin_list_coupons(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    rows = db.scalars(select(Coupon).order_by(Coupon.created_at.desc())).all()
    return [{
        "id": c.id, "code": c.code, "description": c.description,
        "discount_type": c.discount_type, "discount_value": c.discount_value,
        "minimum_order_amount": c.minimum_order_amount, "max_discount_amount": c.max_discount_amount,
        "starts_at": c.starts_at, "ends_at": c.ends_at, "usage_limit": c.usage_limit,
        "per_customer_limit": c.per_customer_limit, "used_count": c.used_count,
        "is_active": c.is_active, "created_at": c.created_at,
    } for c in rows]


@router.post("/coupons", status_code=201)
def admin_create_coupon(payload: CouponCreate, db: Session = Depends(get_db),
                         actor: User = Depends(require_roles("super_admin", "admin"))):
    start = payload.starts_at if payload.starts_at.tzinfo is None else payload.starts_at.astimezone(timezone.utc).replace(tzinfo=None)
    end = payload.ends_at if payload.ends_at.tzinfo is None else payload.ends_at.astimezone(timezone.utc).replace(tzinfo=None)
    if end <= start:
        raise HTTPException(status_code=422, detail="Coupon end date must be after its start date.")
    if payload.discount_type == "percentage" and payload.discount_value > 100:
        raise HTTPException(status_code=422, detail="Percentage discount cannot exceed 100.")
    code = payload.code.strip().upper()
    if db.scalar(select(Coupon.id).where(Coupon.code == code)):
        raise HTTPException(status_code=409, detail="This coupon code already exists.")
    coupon = Coupon(code=code, description=payload.description.strip(),
                    discount_type=payload.discount_type, discount_value=payload.discount_value,
                    minimum_order_amount=payload.minimum_order_amount,
                    max_discount_amount=payload.max_discount_amount, starts_at=start, ends_at=end,
                    usage_limit=payload.usage_limit, per_customer_limit=payload.per_customer_limit,
                    is_active=False, created_by=actor.id)
    db.add(coupon)
    db.commit()
    db.refresh(coupon)
    return {"id": coupon.id, "code": coupon.code, "is_active": coupon.is_active}


@router.patch("/coupons/{coupon_id}/status")
def admin_update_coupon_status(coupon_id: int, payload: CouponStatusIn,
                               db: Session = Depends(get_db),
                               actor: User = Depends(require_roles("super_admin", "admin"))):
    coupon = db.get(Coupon, coupon_id)
    if coupon is None:
        raise HTTPException(status_code=404, detail="Coupon not found.")
    coupon.is_active = payload.is_active
    db.commit()
    return {"id": coupon.id, "is_active": coupon.is_active}


@router.get("/campaigns")
def admin_list_campaigns(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    rows = db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return [{
        "id": c.id, "name": c.name, "description": c.description,
        "discount_type": c.discount_type, "discount_value": c.discount_value,
        "starts_at": c.starts_at, "ends_at": c.ends_at, "priority": c.priority,
        "status": c.status, "apply_to_all": c.apply_to_all,
        "campaign_type": c.campaign_type, "daily_start_time": c.daily_start_time,
        "daily_end_time": c.daily_end_time, "weekdays": c.weekdays,
        "max_discount_amount": c.max_discount_amount,
        "product_ids": db.scalars(select(CampaignProduct.product_id).where(CampaignProduct.campaign_id == c.id)).all(),
        "categories": db.scalars(select(CampaignCategory.category).where(CampaignCategory.campaign_id == c.id)).all(),
    } for c in rows]


@router.get("/homepage/sections")
def admin_list_homepage_sections(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(HomepageSection).order_by(HomepageSection.sort_order, HomepageSection.id)).all()
    return [{
        "section_key": s.section_key, "title": s.title, "section_type": s.section_type,
        "section_data": s.section_data, "image_path": s.image_path,
        "sort_order": s.sort_order, "is_visible": s.is_visible, "is_published": s.is_published,
    } for s in rows]


@router.get("/site-settings")
def admin_list_site_settings(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(SiteSetting).order_by(SiteSetting.key)).all()
    return {row.key: row.value for row in rows}


@router.get("/crm/leads")
def list_crm_leads(
    stage: str | None = None,
    assigned_to: int | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(CRMLead).order_by(CRMLead.created_at.desc()).limit(min(max(limit, 1), 100))
    if stage:
        stmt = stmt.where(CRMLead.stage == stage)
    if assigned_to:
        stmt = stmt.where(CRMLead.assigned_to == assigned_to)
    if created_after:
        stmt = stmt.where(CRMLead.created_at >= created_after)
    if created_before:
        stmt = stmt.where(CRMLead.created_at < created_before + timedelta(days=1))
    stmt = stmt.offset(max(offset, 0))
    return [{
        "id": lead.id, "customer_id": lead.customer_id, "title": lead.title,
        "enquiry_channel": lead.enquiry_channel, "stage": lead.stage,
        "assigned_to": lead.assigned_to, "expected_value": lead.expected_value,
        "outcome_notes": lead.outcome_notes, "created_at": lead.created_at,
    } for lead in db.scalars(stmt).all()]


@router.patch("/crm/leads/{lead_id}/stage")
def update_crm_lead_stage(
    lead_id: int,
    payload: LeadStageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    lead = db.get(CRMLead, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    previous = lead.stage
    lead.stage = payload.stage
    if payload.outcome_notes is not None:
        lead.outcome_notes = payload.outcome_notes
    _audit(db, actor, "crm.lead_stage_changed", "lead", str(lead.id), {"from": previous, "to": lead.stage})
    db.commit()
    return {"id": lead.id, "stage": lead.stage}


@router.get("/crm/follow-ups")
def list_crm_follow_ups(
    status: str | None = None,
    assigned_to: int | None = None,
    limit: int = 50,
    offset: int = 0,
    overdue_only: bool = False,
    due_before: datetime | None = None,
    due_after: datetime | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(CRMFollowUp).order_by(CRMFollowUp.due_at.asc()).limit(min(max(limit, 1), 100))
    if status:
        stmt = stmt.where(CRMFollowUp.status == status)
    if assigned_to:
        stmt = stmt.where(CRMFollowUp.assigned_to == assigned_to)
    if overdue_only:
        stmt = stmt.where(CRMFollowUp.status == "pending", CRMFollowUp.due_at < datetime.now(timezone.utc))
    if due_before:
        stmt = stmt.where(CRMFollowUp.due_at <= due_before)
    if due_after:
        stmt = stmt.where(CRMFollowUp.due_at >= due_after)
    stmt = stmt.offset(max(offset, 0))
    return [{
        "id": item.id, "lead_id": item.lead_id, "customer_id": item.customer_id,
        "assigned_to": item.assigned_to, "due_at": item.due_at, "status": item.status,
        "notes": item.notes, "completed_at": item.completed_at,
    } for item in db.scalars(stmt).all()]


class FollowUpUpdate(BaseModel):
    due_at: datetime | None = None
    assigned_to: int | None = None
    notes: str | None = Field(default=None, max_length=2000)

@router.patch("/crm/follow-ups/{follow_up_id}")
def edit_crm_follow_up(
    follow_up_id: int,
    payload: FollowUpUpdate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    item = db.get(CRMFollowUp, follow_up_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    if payload.assigned_to is not None:
        assignee = db.get(User, payload.assigned_to)
        if assignee is None or assignee.role not in ("admin", "staff", "super_admin"):
            raise HTTPException(status_code=404, detail="Assigned staff account not found")
        if actor.role == "staff" and assignee.id != actor.id:
            raise HTTPException(status_code=403, detail="Staff can assign follow-ups only to themselves.")
        item.assigned_to = assignee.id
    if payload.due_at is not None:
        item.due_at = payload.due_at
    if payload.notes is not None:
        item.notes = payload.notes.strip()
    _audit(db, actor, "crm.follow_up_updated", "follow_up", str(item.id))
    db.commit()
    return {"id": item.id, "due_at": item.due_at, "assigned_to": item.assigned_to, "notes": item.notes}

@router.patch("/crm/follow-ups/{follow_up_id}/status")
def update_crm_follow_up_status(
    follow_up_id: int,
    payload: FollowUpStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    item = db.get(CRMFollowUp, follow_up_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    item.status = payload.status
    item.completed_at = datetime.now(timezone.utc) if payload.status == "completed" else None
    _audit(db, actor, "crm.follow_up_status_changed", "follow_up", str(item.id), {"status": item.status})
    db.commit()
    return {"id": item.id, "status": item.status}


class UserCreateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=180)
    email: EmailStr
    password: str = Field(min_length=8, max_length=12)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not any(c.isupper() for c in value) or not any(c.islower() for c in value) or not any(c.isdigit() for c in value) or not any(not c.isalnum() for c in value):
            raise ValueError("Password must contain uppercase, lowercase, a number and a special character.")
        return value

    role: Literal["admin", "staff"]


class UserActiveIn(BaseModel):
    is_active: bool


@router.get("/users")
def list_users(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    rows = db.scalars(select(User).order_by(User.created_at.desc())).all()
    return [{
        "id": row.id, "full_name": row.full_name, "email": row.email,
        "role": row.role, "is_active": row.is_active, "created_at": row.created_at,
    } for row in rows]


@router.post("/users", status_code=201)
def create_staff_user(
    payload: UserCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    email = str(payload.email).lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    from ..security import hash_password
    user = User(
        full_name=payload.full_name.strip(), email=email,
        password_hash=hash_password(payload.password), role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.flush()
    _audit(db, actor, "user.created", "user", str(user.id), {"role": user.role})
    db.commit()

    # Deliver the initial login details only after the account has been committed.
    email_status = "sent"
    email_error = None
    credential_message = (
        f"Hello {user.full_name},\\n\\n"
        "Your VKT Silks & Sarees staff account has been created.\\n\\n"
        f"Login ID: {user.email}\\n"
        f"Temporary password: {payload.password}\\n"
        "Login page: https://vktsilksandsarees.in/login\\n\\n"
        "Please sign in and change your password immediately. Do not share these credentials.\\n\\n"
        "Regards,\\nVKT Silks & Sarees"
    )
    try:
        send_email(
            db, recipient=user.email,
            subject="Your VKT Silks & Sarees account login details",
            text_body=credential_message,
            category="account_credentials", created_by=actor.id,
        )
    except Exception:
        email_status = "failed"
        email_error = "Account was created, but the login email could not be delivered. Verify SMTP settings and resend the credentials securely."

    return {
        "id": user.id, "full_name": user.full_name, "email": user.email,
        "role": user.role, "email_status": email_status, "email_error": email_error,
    }


@router.patch("/users/{user_id}/active")
def set_user_active(
    user_id: int,
    payload: UserActiveIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == actor.id and not payload.is_active:
        raise HTTPException(status_code=422, detail="You cannot deactivate your own Super Admin account.")
    if user.role == "super_admin" and not payload.is_active:
        other_active = db.scalar(select(User.id).where(
            User.role == "super_admin", User.is_active.is_(True), User.id != user.id
        ).limit(1))
        if other_active is None:
            raise HTTPException(status_code=422, detail="At least one active Super Admin must remain.")
    user.is_active = payload.is_active
    _audit(db, actor, "user.active_changed", "user", str(user.id), {"is_active": user.is_active})
    db.commit()
    return {"id": user.id, "is_active": user.is_active}

import io
import uuid
from pathlib import Path
from fastapi import File, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from ..config import settings






class CMSDesignSaveIn(BaseModel):
    title: str = Field(min_length=1, max_length=220)
    html: str = Field(default="", max_length=30000)
    css: str = Field(default="", max_length=30000)
    javascript: str = Field(default="", max_length=20000)
    sort_order: int = Field(default=10, ge=0, le=10000)
    is_visible: bool = True
    publish: bool = False


@router.get("/cms/designs")
def cms_list_designs(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    active = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_active_design_key"))
    active_key = active.value if active else None
    rows = db.scalars(select(HomepageSection).where(
        HomepageSection.section_type == "custom_html"
    ).order_by(HomepageSection.updated_at.desc(), HomepageSection.id.desc())).all()
    return [{
        "section_key": row.section_key, "title": row.title,
        "section_data": row.section_data, "sort_order": row.sort_order,
        "is_visible": row.is_visible, "is_published": row.is_published,
        "is_active": row.section_key == active_key, "updated_at": row.updated_at,
    } for row in rows]


@router.post("/cms/designs", status_code=201)
def cms_save_design(payload: CMSDesignSaveIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    if not (payload.html.strip() or payload.css.strip() or payload.javascript.strip()):
        raise HTTPException(status_code=422, detail="Add HTML, CSS or JavaScript before saving a design.")
    key = "cms_design_" + uuid.uuid4().hex[:16]
    section = HomepageSection(
        section_key=key, title=payload.title.strip(), section_type="custom_html",
        section_data={"html": payload.html, "css": payload.css, "javascript": payload.javascript,
                      "editor_version": 2, "created_as_version": True},
        sort_order=payload.sort_order, is_visible=payload.is_visible,
        is_published=payload.publish, updated_by=actor.id,
    )
    db.add(section)
    _audit(db, actor, "cms.design_version_saved", "cms_design", key,
           {"title": section.title, "published": section.is_published})
    db.commit()
    return {"section_key": key, "title": section.title, "is_published": section.is_published, "is_active": False}


@router.put("/cms/designs/{section_key}")
def cms_update_design(section_key: str, payload: CMSDesignSaveIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    if not (payload.html.strip() or payload.css.strip() or payload.javascript.strip()):
        raise HTTPException(status_code=422, detail="Add HTML, CSS or JavaScript before saving a design.")
    section.title = payload.title.strip()
    section.section_data = {"html": payload.html, "css": payload.css, "javascript": payload.javascript, "editor_version": 2, "updated_existing_design": True}
    section.sort_order = payload.sort_order
    section.is_visible = payload.is_visible
    section.is_published = False
    section.updated_by = actor.id
    active = _cms_setting(db, "cms_active_design_key")
    if active and active.value == section_key:
        active.value = ""
        active.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try: saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError): saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_updated", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "title": section.title, "is_published": False, "is_active": False}


@router.delete("/cms/designs/{section_key}")
def cms_delete_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    for setting_key in ("cms_active_design_key", "cms_permanent_design_key"):
        setting = _cms_setting(db, setting_key)
        if setting and setting.value == section_key:
            setting.value = ""
            setting.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try: saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError): saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_deleted", "cms_design", section_key, {"title": section.title})
    db.delete(section)
    db.commit()
    return {"section_key": section_key, "deleted": True}


@router.post("/cms/designs/{section_key}/activate")
def cms_activate_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(
        HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"
    ))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design version not found.")
    if not section.is_published or not section.is_visible:
        raise HTTPException(status_code=409, detail="Publish and make this design visible before activating it.")
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_active_design_key"))
    if setting is None:
        setting = SiteSetting(key="cms_active_design_key", value=section_key, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = section_key
        setting.updated_by = actor.id
    _audit(db, actor, "cms.design_activated", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "is_active": True}


@router.post("/cms/designs/{section_key}/unpublish")
def cms_unpublish_design(section_key: str, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    section = db.scalar(select(HomepageSection).where(HomepageSection.section_key == section_key, HomepageSection.section_type == "custom_html"))
    if section is None:
        raise HTTPException(status_code=404, detail="CMS design not found.")
    section.is_published = False
    section.is_visible = False
    section.updated_by = actor.id
    for setting_key in ("cms_active_design_key", "cms_permanent_design_key"):
        setting = _cms_setting(db, setting_key)
        if setting and setting.value == section_key:
            setting.value = ""
            setting.updated_by = actor.id
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal and seasonal.value:
        try:
            saved_schedule = json.loads(seasonal.value)
        except (TypeError, ValueError):
            saved_schedule = None
        if saved_schedule and saved_schedule.get("section_key") == section_key:
            seasonal.value = ""
            seasonal.updated_by = actor.id
    _audit(db, actor, "cms.design_unpublished", "cms_design", section_key, {"title": section.title})
    db.commit()
    return {"section_key": section_key, "is_published": False, "is_active": False}


@router.post("/cms/upload-image", status_code=201)
async def cms_upload_image(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Upload a user-provided CMS image, validate its real image format and normalize it to WebP."""
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    await file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            has_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"cms-upload-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=88, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "cms.image_uploaded", "media", filename,
           {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {"path": f"/media/{filename}", "filename": filename, "content_type": "image/webp",
            "width": image.width, "height": image.height, "size_bytes": destination.stat().st_size}


class CMSDesignChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CMSAIDesignIn(BaseModel):
    prompt: str = Field(min_length=8, max_length=4000)
    html: str = Field(default="", max_length=30000)
    css: str = Field(default="", max_length=30000)
    javascript: str = Field(default="", max_length=20000)
    history: list[CMSDesignChatMessage] = Field(default_factory=list, max_length=12)
    images: list[str] = Field(default_factory=list, max_length=8)


class CMSImageGenerateIn(BaseModel):
    prompt: str = Field(min_length=8, max_length=3000)
    size: Literal["1536x1024", "1024x1536", "1024x1024"] = "1536x1024"


def _cms_response_text(payload: dict) -> str:
    return "\n".join(
        part.get("text", "")
        for item in payload.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    ).strip()


@router.post("/cms/ai-design")
async def cms_ai_design(
    payload: CMSAIDesignIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="AI design is not configured. Add OPENAI_API_KEY to the server environment.")
    instructions = (
        "You are the VKT Silks & Sarees senior web designer and frontend engineer. "
        "Create polished, production-minded responsive storefront code. Use the VKT heritage palette: "
        "deep maroon, warm beige, ivory and restrained antique gold. Avoid black-heavy or white-dominant designs. "
        "Support mobile, tablet and desktop. Use semantic accessible HTML, scoped CSS, and vanilla JavaScript only. "
        "Do not add checkout/payment forms, collect credentials, access parent-window storage, or call admin APIs. "
        "Return complete HTML, CSS and JavaScript in the required JSON schema. Preserve existing useful code unless "
        "the request clearly asks to replace it. Do not use external image URLs; use supplied media paths or placeholders."
    )
    conversation = [
        {"role": item.role, "content": [{"type": "input_text", "text": item.content[:4000]}]}
        for item in payload.history[-12:]
    ]
    user_content = [{
        "type": "input_text",
        "text": (
            "Design request:\\n" + payload.prompt.strip()
            + "\\n\\nCURRENT HTML:\\n" + payload.html
            + "\\n\\nCURRENT CSS:\\n" + payload.css
            + "\\n\\nCURRENT JAVASCRIPT:\\n" + payload.javascript
            + "\\n\\nThe user attached reference image(s). Inspect their visual content and use them as design references. "
              "When an attached image is intended as a page asset, use its exact supplied media path in the HTML/CSS; "
              "do not invent external image URLs."
        ),
    }]
    media_root = Path(settings.public_media_root).resolve()
    for media_path in payload.images:
        filename = Path(media_path).name
        if media_path != f"/media/{filename}" or not filename.startswith("cms-upload-") or not filename.endswith(".webp"):
            raise HTTPException(status_code=422, detail="One or more attached design images are invalid.")
        image_path = (media_root / filename).resolve()
        if image_path.parent != media_root or not image_path.is_file():
            raise HTTPException(status_code=404, detail="An attached design image could not be found. Please upload it again.")
        encoded_image = base64.b64encode(image_path.read_bytes()).decode("ascii")
        user_content.append({"type": "input_image", "image_url": f"data:image/webp;base64,{encoded_image}"})
    conversation.append({"role": "user", "content": user_content})
    body = {
        "model": settings.chatbot_model or "gpt-6.3-astra",
        "reasoning": {"effort": settings.chatbot_reasoning_effort or "high"},
        "instructions": instructions,
        "input": conversation,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "vkt_cms_design",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "html": {"type": "string"},
                        "css": {"type": "string"},
                        "javascript": {"type": "string"},
                        "summary": {"type": "string"},
                    },
                    "required": ["html", "css", "javascript", "summary"],
                    "additionalProperties": False,
                },
            }
        },
        "max_output_tokens": 10000,
        "store": False,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10)) as client:
            response = await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                json=body,
            )
            response.raise_for_status()
        result = response.json()
        design = json.loads(_cms_response_text(result))
        if not all(isinstance(design.get(key), str) for key in ("html", "css", "javascript", "summary")):
            raise ValueError("Incomplete design response")
        if len(design["html"]) > 30000 or len(design["css"]) > 30000 or len(design["javascript"]) > 20000:
            raise ValueError("Generated design exceeded the allowed size")
        _audit(db, actor, "cms.ai_design_generated", "cms", None, {"model": settings.chatbot_model})
        db.commit()
        return {"model": settings.chatbot_model, **design}
    except httpx.HTTPStatusError as exc:
        if provider_credits_low(exc):
            raise HTTPException(status_code=402, detail=credits_message("GPT")) from exc
        raise HTTPException(status_code=502, detail="The AI design service returned an error. Please retry.") from exc
    except (httpx.TimeoutException, httpx.RequestError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="The AI design service is temporarily unavailable or returned an invalid design.") from exc


@router.post("/cms/generate-image", status_code=201)
async def cms_generate_image(
    payload: CMSImageGenerateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.openai_api_key:
        raise HTTPException(status_code=503, detail="Image generation is not configured. Add OPENAI_API_KEY to the server environment.")
    prompt = (
        "Create a premium, photorealistic ecommerce website visual for VKT Silks & Sarees, "
        "an established South Indian silk saree retailer. Elegant textile styling, refined composition, "
        "deep maroon and warm beige brand atmosphere with subtle antique-gold accents. "
        "No logos, no watermarks, no fake text, no typography unless specifically requested. "
        + payload.prompt.strip()
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=10)) as client:
            response = await client.post(
                "https://api.openai.com/v1/images/generations",
                headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                json={
                    "model": settings.openai_image_model,
                    "prompt": prompt,
                    "size": payload.size,
                    "quality": "high",
                    "output_format": "webp",
                },
            )
            response.raise_for_status()
        encoded = response.json().get("data", [{}])[0].get("b64_json")
        if not encoded:
            raise ValueError("Image service returned no image data")
        raw = base64.b64decode(encoded, validate=True)
        if not raw or len(raw) > 25 * 1024 * 1024:
            raise ValueError("Generated image size is invalid")
        with Image.open(io.BytesIO(raw)) as source:
            image = source.convert("RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"cms-ai-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=88, method=6)
        _audit(db, actor, "cms.ai_image_generated", "media", filename, {"model": settings.openai_image_model, "size_bytes": destination.stat().st_size})
        db.commit()
        return {"path": f"/media/{filename}", "filename": filename, "content_type": "image/webp", "width": image.width, "height": image.height}
    except httpx.HTTPStatusError as exc:
        if provider_credits_low(exc):
            raise HTTPException(status_code=402, detail=credits_message("GPT")) from exc
        raise HTTPException(status_code=502, detail="The image generation service returned an error. Please retry.") from exc
    except (httpx.TimeoutException, httpx.RequestError, ValueError, OSError) as exc:
        raise HTTPException(status_code=502, detail="Image generation is temporarily unavailable or returned an invalid image.") from exc

@router.post("/media/brand", status_code=201)
async def upload_brand_media(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin")),
):
    """Validate and normalize a public brand image; private customer photos use a separate store."""
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = file.file.read(max_bytes + 1)
    file.file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            has_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"brand-{uuid.uuid4().hex}.webp"
            root = Path(settings.public_media_root).resolve()
            root.mkdir(parents=True, exist_ok=True)
            destination = root / filename
            image.save(destination, "WEBP", quality=86, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "brand_media.uploaded", "media", filename, {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {
        "path": f"/media/{filename}",
        "filename": filename,
        "content_type": "image/webp",
        "width": image.width,
        "height": image.height,
        "size_bytes": destination.stat().st_size,
    }


class CustomerActivityIn(BaseModel):
    activity_type: Literal["note", "call", "visit", "enquiry", "email", "whatsapp", "try_on"] = "note"
    details: dict = Field(default_factory=dict)


@router.get("/crm/customers/{customer_id}")
def get_crm_customer_360(
    customer_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    addresses = db.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == customer_id).order_by(CustomerAddress.is_default.desc(), CustomerAddress.id.desc())).all()
    wishlist = db.execute(select(WishlistItem, Product).join(Product, Product.id == WishlistItem.product_id).where(WishlistItem.customer_id == customer_id).order_by(WishlistItem.created_at.desc()).limit(100)).all()
    leads = db.scalars(select(CRMLead).where(CRMLead.customer_id == customer_id).order_by(CRMLead.created_at.desc())).all()
    follow_ups = db.scalars(select(CRMFollowUp).where(CRMFollowUp.customer_id == customer_id).order_by(CRMFollowUp.due_at.desc()).limit(50)).all()
    orders = db.scalars(select(Order).where(Order.customer_id == customer_id).order_by(Order.created_at.desc()).limit(50)).all()
    activities = db.scalars(select(CustomerActivity).where(
        CustomerActivity.customer_id == customer_id
    ).order_by(CustomerActivity.occurred_at.desc()).limit(100)).all()
    local_day_start = datetime.combine(
        datetime.now(ZoneInfo("Asia/Kolkata")).date(), time.min,
        tzinfo=ZoneInfo("Asia/Kolkata"),
    ).astimezone(timezone.utc).replace(tzinfo=None)
    tryon_used_today = int(db.scalar(select(func.count(TryOnJob.id)).where(
        TryOnJob.customer_id == customer_id,
        TryOnJob.created_at >= local_day_start,
        TryOnJob.status.notin_(["failed", "deleted"]),
    )) or 0)
    return {
        "addresses": [{
            "id": address.id, "full_name": address.full_name, "phone": address.phone,
            "address_line1": address.address_line1, "address_line2": address.address_line2,
            "city": address.city, "state": address.state, "postal_code": address.postal_code,
            "country": address.country, "is_default": address.is_default,
        } for address in addresses],
        "wishlist": [{
            "id": item.id, "product_id": product.id, "product_name": product.name,
            "product_slug": product.slug, "price": float(product.price or 0),
            "created_at": item.created_at,
        } for item, product in wishlist],
        "customer": {
            "id": customer.id, "full_name": customer.full_name, "email": customer.email,
            "phone": customer.phone, "source": customer.source,
            "lifecycle_status": customer.lifecycle_status,
            "communication_consent": customer.communication_consent,
            "notes": customer.notes, "created_at": customer.created_at,
        },
        "leads": [{
            "id": lead.id, "title": lead.title, "stage": lead.stage,
            "channel": lead.enquiry_channel, "assigned_to": lead.assigned_to,
            "created_at": lead.created_at,
        } for lead in leads],
        "follow_ups": [{
            "id": item.id, "due_at": item.due_at, "status": item.status,
            "assigned_to": item.assigned_to, "notes": item.notes,
        } for item in follow_ups],
        "summary": {
            "total_orders": sum(1 for order in orders if order.status != "cancelled"),
            "lifetime_value": float(sum((order.grand_total or Decimal("0")) for order in orders if order.status != "cancelled")),
            "last_order_at": orders[0].created_at if orders else None,
            "repeat_customer": sum(1 for order in orders if order.status != "cancelled") > 1,
        },
        "orders": [{
            "id": order.id, "order_number": order.order_number, "status": order.status,
            "payment_status": order.payment_status, "grand_total": order.grand_total,
            "created_at": order.created_at,
        } for order in orders],
        "activities": [{
            "id": item.id, "activity_type": item.activity_type,
            "details": item.details, "occurred_at": item.occurred_at,
        } for item in activities],
    }


@router.post("/crm/customers/{customer_id}/activities", status_code=201)
def add_customer_activity(
    customer_id: int,
    payload: CustomerActivityIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if db.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    activity = CustomerActivity(
        customer_id=customer_id, activity_type=payload.activity_type,
        details=payload.details,
    )
    db.add(activity)
    db.flush()
    _audit(db, actor, "crm.customer_activity_added", "customer", str(customer_id), {"activity_type": payload.activity_type})
    db.commit()
    return {"id": activity.id, "customer_id": customer_id, "activity_type": activity.activity_type}


from ..models import ProductImage, ProductVariant
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError


class InventoryAdjustmentIn(BaseModel):
    product_id: int = Field(gt=0)
    variant_id: int | None = Field(default=None, gt=0)
    adjustment_type: Literal["add", "remove", "set"]
    quantity: int = Field(ge=0, le=1000000)
    reason: str = Field(min_length=3, max_length=500)


@router.get("/inventory/summary")
def inventory_summary(
    low_stock_threshold: int = 5,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    products = db.scalars(select(Product).options(selectinload(Product.variants)).order_by(Product.name)).all()
    rows = []
    for product in products:
        if product.variants:
            for variant in product.variants:
                rows.append({"product_id": product.id, "product_name": product.name, "sku": variant.sku or product.sku,
                    "variant_id": variant.id, "variant": f"{variant.variant_type}: {variant.variant_value}",
                    "stock_quantity": variant.stock_quantity, "is_low_stock": variant.stock_quantity <= max(0, low_stock_threshold)})
        else:
            rows.append({"product_id": product.id, "product_name": product.name, "sku": product.sku,
                "variant_id": None, "variant": "", "stock_quantity": product.stock_quantity,
                "is_low_stock": product.stock_quantity <= max(0, low_stock_threshold)})
    return {"items": rows, "total_skus": len(rows),
        "low_stock_count": sum(1 for row in rows if row["is_low_stock"]),
        "out_of_stock_count": sum(1 for row in rows if row["stock_quantity"] == 0),
        "low_stock_threshold": max(0, low_stock_threshold)}


@router.get("/inventory/movements")
def inventory_movements(
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    rows = db.execute(select(InventoryMovement, Product.name, Product.sku)
        .join(Product, Product.id == InventoryMovement.product_id)
        .order_by(InventoryMovement.created_at.desc())
        .limit(min(max(limit, 1), 200))).all()
    return [{"id": movement.id, "product_id": movement.product_id, "product_name": name,
        "sku": movement.sku, "variant_id": movement.variant_id, "movement_type": movement.movement_type,
        "quantity_delta": movement.quantity_delta, "stock_before": movement.stock_before,
        "stock_after": movement.stock_after, "reason": movement.reason,
        "actor_user_id": movement.actor_user_id, "created_at": movement.created_at}
        for movement, name, sku in rows]


@router.post("/inventory/adjustments", status_code=201)
def adjust_inventory(
    payload: InventoryAdjustmentIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.scalar(select(Product).where(Product.id == payload.product_id).with_for_update())
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    if payload.variant_id is not None:
        stock_item = db.scalar(select(ProductVariant).where(
            ProductVariant.id == payload.variant_id, ProductVariant.product_id == product.id
        ).with_for_update())
        if stock_item is None:
            raise HTTPException(status_code=404, detail="Variant not found for this product")
    else:
        stock_item = product
    before = int(stock_item.stock_quantity or 0)
    if payload.adjustment_type == "set":
        after = payload.quantity
    elif payload.adjustment_type == "add":
        if payload.quantity < 1:
            raise HTTPException(status_code=422, detail="Quantity must be greater than zero")
        after = before + payload.quantity
    else:
        if payload.quantity < 1:
            raise HTTPException(status_code=422, detail="Quantity must be greater than zero")
        after = before - payload.quantity
    if after < 0:
        raise HTTPException(status_code=409, detail="Insufficient stock for this adjustment")
    delta = after - before
    if delta == 0:
        raise HTTPException(status_code=422, detail="Adjustment does not change the stock quantity")
    stock_item.stock_quantity = after
    movement = InventoryMovement(product_id=product.id, variant_id=payload.variant_id,
        actor_user_id=actor.id, movement_type=payload.adjustment_type, quantity_delta=delta,
        stock_before=before, stock_after=after, reason=payload.reason.strip())
    db.add(movement)
    _audit(db, actor, "inventory.adjusted", "product", str(product.id), {
        "variant_id": payload.variant_id, "before": before, "after": after,
        "delta": delta, "reason": payload.reason.strip()})
    db.commit()
    db.refresh(movement)
    back_in_stock_result = {"matched": 0, "sent": 0}
    if before <= 0 < after:
        try:
            from .back_in_stock import dispatch_back_in_stock_notifications
            back_in_stock_result = dispatch_back_in_stock_notifications(db, product.id, payload.variant_id, actor.id)
        except Exception:
            pass
    return {"id": movement.id, "product_id": product.id, "variant_id": payload.variant_id,
        "stock_before": before, "stock_after": after, "quantity_delta": delta,
        "back_in_stock_notifications": back_in_stock_result}


class ProductImageIn(BaseModel):
    image_path: str = Field(min_length=8, max_length=500)
    alt_text: str = Field(default="", max_length=220)
    sort_order: int = 0
    is_primary: bool = False


class ProductVariantIn(BaseModel):
    variant_type: str = Field(min_length=2, max_length=40)
    variant_value: str = Field(min_length=1, max_length=100)
    sku: str | None = Field(default=None, max_length=80)
    stock_quantity: int = Field(default=0, ge=0)
    additional_price: Decimal = Field(default=Decimal("0.00"), ge=0)


class ProductManageIn(BaseModel):
    sku: str = Field(min_length=2, max_length=80)
    slug: str = Field(min_length=2, max_length=180)
    name: str = Field(min_length=2, max_length=220)
    category: str = Field(min_length=2, max_length=100)
    description: str = ""
    price: Decimal = Field(gt=0)
    sale_price: Decimal | None = Field(default=None, ge=0)
    retail_price: Decimal | None = Field(default=None, gt=0)
    wholesale_price: Decimal | None = Field(default=None, gt=0)
    retail_min_order_qty: int = Field(default=1, ge=1, le=100000)
    wholesale_min_order_qty: int = Field(default=1, ge=1, le=100000)
    bulk_min_quantity: int = Field(default=0, ge=0, le=100000)
    bulk_discount_type: Literal["percentage", "fixed"] | None = None
    bulk_discount_value: Decimal | None = Field(default=None, gt=0)
    delivery_fee: Decimal = Field(default=Decimal("0.00"), ge=0, le=100000, decimal_places=2)
    gst_percentage: Decimal = Field(ge=0, le=100, decimal_places=2)
    cost_price: Decimal | None = Field(default=None, ge=0)
    stock_quantity: int = Field(default=0, ge=0)
    is_active: bool = False
    is_new_arrival: bool = False
    images: list[ProductImageIn] = Field(default_factory=list)
    variants: list[ProductVariantIn] = Field(default_factory=list)


class ProductCategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)


class ProductStatusIn(BaseModel):
    is_active: bool


class ProductBulkStatusIn(BaseModel):
    product_ids: list[int] = Field(min_length=1, max_length=100)
    is_active: bool


def _validate_product_payload(payload: ProductManageIn):
    if payload.sale_price is not None and payload.sale_price > payload.price:
        raise HTTPException(status_code=422, detail="Sale price cannot exceed the regular price.")
    if payload.bulk_min_quantity == 0 and (payload.bulk_discount_type is not None or payload.bulk_discount_value is not None):
        raise HTTPException(status_code=422, detail="Set a bulk minimum quantity to enable a bulk discount.")
    if payload.bulk_min_quantity > 0 and (payload.bulk_discount_type is None or payload.bulk_discount_value is None):
        raise HTTPException(status_code=422, detail="Bulk minimum quantity requires a percentage or flat discount value.")
    if payload.bulk_discount_type == "percentage" and payload.bulk_discount_value is not None and payload.bulk_discount_value > 100:
        raise HTTPException(status_code=422, detail="Bulk percentage discount cannot exceed 100%.")
    if sum(1 for image in payload.images if image.is_primary) > 1:
        raise HTTPException(status_code=422, detail="Only one product image can be marked as primary.")
    if any(not image.image_path.startswith("/media/") for image in payload.images):
        raise HTTPException(status_code=422, detail="Product images must use a managed /media/ path.")
    variant_keys = [
        ("sku", item.sku) if item.sku else ("option", item.variant_type, item.variant_value)
        for item in payload.variants
    ]
    if len(variant_keys) != len(set(variant_keys)):
        raise HTTPException(status_code=422, detail="Product variants must be unique.")


def _replace_product_children(db: Session, product: Product, payload: ProductManageIn):
    # Replace child metadata through ORM instances; never assign raw Pydantic dicts
    # to SQLAlchemy relationship attributes.
    product.images.clear()
    product.colour_media.clear()
    product.colour_options.clear()
    db.flush()

    existing = list(product.variants)
    lookup = {}
    for variant in existing:
        key = ("sku", variant.sku) if variant.sku else ("option", variant.variant_type, variant.variant_value)
        lookup[key] = variant

    keep_ids = set()
    for item in payload.variants:
        values = item.model_dump()
        key = ("sku", item.sku) if item.sku else ("option", item.variant_type, item.variant_value)
        variant = lookup.get(key)
        if variant is None:
            variant = ProductVariant(**values)
            product.variants.append(variant)
        else:
            for field, value in values.items():
                setattr(variant, field, value)
            keep_ids.add(variant.id)
    for variant in existing:
        if variant.id not in keep_ids:
            product.variants.remove(variant)
    db.flush()
    for image in payload.images:
        product.images.append(ProductImage(**image.model_dump()))
    for media in payload.colour_media:
        product.colour_media.append(ProductColourMedia(**media.model_dump()))
    for option in payload.colour_options:
        product.colour_options.append(ProductColourOption(**option.model_dump()))


def _admin_product_payload(p: Product):
    return {
        "id": p.id, "sku": p.sku, "slug": p.slug, "name": p.name,
        "category": p.category, "description": p.description,
        "price": p.price, "sale_price": p.sale_price, "cost_price": p.cost_price, "delivery_fee": p.delivery_fee, "gst_percentage": p.gst_percentage,
        "retail_price": p.retail_price, "wholesale_price": p.wholesale_price,
        "retail_min_order_qty": p.retail_min_order_qty, "wholesale_min_order_qty": p.wholesale_min_order_qty,
        "bulk_min_quantity": p.bulk_min_quantity, "bulk_discount_type": p.bulk_discount_type,
        "bulk_discount_value": p.bulk_discount_value,
        "stock_quantity": p.stock_quantity, "is_active": p.is_active, "is_new_arrival": p.is_new_arrival,
        "stock_status": ("out_of_stock" if p.stock_quantity <= 0 else "limited_stock" if p.stock_quantity <= 5 else "available"),
        "images": [{"image_path": i.image_path, "alt_text": i.alt_text, "sort_order": i.sort_order, "is_primary": i.is_primary} for i in p.images],
        "variants": [{"id": v.id, "variant_type": v.variant_type, "variant_value": v.variant_value, "sku": v.sku, "stock_quantity": v.stock_quantity, "additional_price": v.additional_price} for v in p.variants],
        "colour_media": [{"colour": m.colour, "media_type": m.media_type, "media_path": m.media_path, "sort_order": m.sort_order, "is_primary": m.is_primary} for m in getattr(p, "colour_media", [])],
        "colour_options": [{"colour": o.colour, "stock_quantity": o.stock_quantity, "is_available": o.is_available, "additional_price": o.additional_price} for o in getattr(p, "colour_options", [])],
    }


@router.post("/products/demo-seed", status_code=201)
def seed_demo_products(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Create a small, idempotent set of unpublished demo products."""
    samples = [
        ("VKT-DEMO-001", "demo-kanchipuram-bridal-silk", "[DEMO] Kanchipuram Bridal Silk Saree", "Silk Sarees", "Illustrative demo listing only. Silk zari bridal-style saree; replace description, images, fabric details and price with verified VKT inventory before publishing.", Decimal("12999.00"), Decimal("9999.00"), Decimal("8999.00"), 2, 10, 10, "percentage", Decimal("5.00")),
        ("VKT-DEMO-002", "demo-soft-silk-wedding", "[DEMO] Soft Silk Wedding Saree", "Silk Sarees", "Illustrative demo listing only. Soft silk wedding saree; verify fabric, measurements, images and pricing before publishing.", Decimal("5999.00"), Decimal("5499.00"), Decimal("4999.00"), 2, 6, 6, "fixed", Decimal("200.00")),
        ("VKT-DEMO-003", "demo-banarasi-silk", "[DEMO] Banarasi Silk Saree", "Silk Sarees", "Illustrative demo listing only. Banarasi-style silk saree; verify origin, weave, zari, images and pricing before publishing.", Decimal("8499.00"), Decimal("7999.00"), Decimal("7299.00"), 2, 8, 8, "percentage", Decimal("5.00")),
        ("VKT-DEMO-004", "demo-cotton-handloom", "[DEMO] Cotton Handloom Saree", "Cotton Sarees", "Illustrative demo listing only. Cotton handloom saree; verify yarn, weave, dimensions, images and pricing before publishing.", Decimal("1899.00"), Decimal("1699.00"), Decimal("1499.00"), 3, 12, 12, "fixed", Decimal("50.00")),
        ("VKT-DEMO-005", "demo-designer-kurti", "[DEMO] Designer Readymade Kurti", "Readymade", "Illustrative demo listing only. Designer kurti; add verified fabric, size chart, colour options, images and pricing before publishing.", Decimal("1499.00"), Decimal("1299.00"), Decimal("1199.00"), 2, 10, 10, "percentage", Decimal("5.00")),
        ("VKT-DEMO-006", "demo-silk-dhoti-set", "[DEMO] Traditional Silk Dhoti Set", "Traditional Wear", "Illustrative demo listing only. Traditional silk dhoti set; verify included pieces, dimensions, images and pricing before publishing.", Decimal("2499.00"), Decimal("2299.00"), Decimal("2099.00"), 2, 10, 10, "fixed", Decimal("75.00")),
    ]
    created, existing = [], []
    for sku, slug, name, category, description, price, retail, wholesale, retail_min, wholesale_min, bulk_min, discount_type, discount_value in samples:
        product = db.scalar(select(Product).where(Product.sku == sku))
        if product:
            existing.append(product.id)
            continue
        product = Product(
            sku=sku, slug=slug, name=name, category=category, description=description,
            price=price, retail_price=retail, wholesale_price=wholesale,
            retail_min_order_qty=retail_min, wholesale_min_order_qty=wholesale_min,
            bulk_min_quantity=bulk_min, bulk_discount_type=discount_type,
            bulk_discount_value=discount_value, stock_quantity=0,
            is_active=False, is_new_arrival=False,
        )
        db.add(product)
        db.flush()
        created.append(product.id)
        _audit(db, actor, "product.demo_created", "product", str(product.id), {"sku": sku, "published": False})
    db.commit()
    return {"created": len(created), "existing": len(existing), "product_ids": created + existing,
            "message": "Demo drafts created. They are unpublished, have zero stock and cannot appear in the public storefront until reviewed and deliberately published."}


@router.post("/product-categories", status_code=201)
def create_product_category(
    payload: ProductCategoryCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    name = " ".join(payload.name.strip().split())
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Category name must contain at least 2 characters.")
    existing = db.scalar(select(ProductCategory).where(func.lower(ProductCategory.name) == name.lower()))
    if existing:
        return {"id": existing.id, "name": existing.name, "created": False}
    category = ProductCategory(name=name)
    db.add(category)
    db.flush()
    _audit(db, actor, "product_category.created", "product_category", str(category.id), {"name": name})
    db.commit()
    return {"id": category.id, "name": category.name, "created": True}


@router.get("/products/catalogue")
def admin_product_catalogue(
    q: str | None = None,
    category: str | None = None,
    is_active: bool | None = None,
    stock_status: str | None = None,
    low_stock_threshold: int = 5,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    sort: str = "newest",
    skip: int = 0,
    limit: int = 30,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if stock_status not in {None, "out_of_stock", "low_stock", "available"}:
        raise HTTPException(status_code=422, detail="Invalid stock status filter.")
    if (min_price is not None and min_price < 0) or (max_price is not None and max_price < 0):
        raise HTTPException(status_code=422, detail="Price filters cannot be negative.")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(status_code=422, detail="Minimum price cannot exceed maximum price.")
    threshold = min(max(low_stock_threshold, 0), 1000000)
    conditions = []
    if category:
        conditions.append(Product.category == category)
    if is_active is not None:
        conditions.append(Product.is_active.is_(is_active))
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        conditions.append(or_(Product.name.ilike(pattern), Product.sku.ilike(pattern), Product.description.ilike(pattern)))
    if stock_status == "out_of_stock":
        conditions.append(Product.stock_quantity <= 0)
    elif stock_status == "low_stock":
        conditions.extend([Product.stock_quantity > 0, Product.stock_quantity <= threshold])
    elif stock_status == "available":
        conditions.append(Product.stock_quantity > threshold)
    if min_price is not None:
        conditions.append(func.coalesce(Product.sale_price, Product.price) >= min_price)
    if max_price is not None:
        conditions.append(func.coalesce(Product.sale_price, Product.price) <= max_price)
    orderings = {
        "newest": Product.created_at.desc(),
        "name_asc": Product.name.asc(),
        "name_desc": Product.name.desc(),
        "price_asc": func.coalesce(Product.sale_price, Product.price).asc(),
        "price_desc": func.coalesce(Product.sale_price, Product.price).desc(),
        "stock_asc": Product.stock_quantity.asc(),
        "stock_desc": Product.stock_quantity.desc(),
    }
    if sort not in orderings:
        raise HTTPException(status_code=422, detail="Invalid product sort order.")
    total = db.scalar(select(func.count(Product.id)).where(*conditions)) or 0
    stmt = select(Product).options(
        selectinload(Product.images), selectinload(Product.variants)
    ).where(*conditions).order_by(orderings[sort], Product.id.desc())
    products = db.scalars(stmt.offset(max(skip, 0)).limit(min(max(limit, 1), 100))).all()
    category_names = set(db.scalars(select(Product.category).distinct()).all())
    category_names.update(db.scalars(select(ProductCategory.name)).all())
    categories = sorted(name for name in category_names if name)
    published_total = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    draft_total = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(False))) or 0
    return {
        "items": [_admin_product_payload(p) for p in products],
        "total": int(total), "skip": max(skip, 0), "limit": min(max(limit, 1), 100),
        "published_total": int(published_total), "draft_total": int(draft_total),
        "categories": categories,
    }


@router.get("/products")
def admin_list_products(
    q: str | None = None,
    category: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Product).options(
        selectinload(Product.images), selectinload(Product.variants)
    ).order_by(Product.created_at.desc()).limit(min(max(limit, 1), 200))
    if category:
        stmt = stmt.where(Product.category == category)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(Product.name.ilike(pattern) | Product.sku.ilike(pattern))
    products = db.scalars(stmt).all()
    return [_admin_product_payload(p) for p in products]


@router.post("/products", status_code=201)
def create_product(
    payload: ProductManageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    _validate_product_payload(payload)
    values = payload.model_dump(exclude={"images", "variants", "colour_media", "colour_options"})
    product = Product(**values)
    db.add(product)
    try:
        db.flush()
        _replace_product_children(db, product, payload)
        _audit(db, actor, "product.created", "product", str(product.id), {"sku": product.sku})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product SKU/slug/variant SKU conflict, or a variant is still referenced by a cart or order.")
    return {"id": product.id, "sku": product.sku, "slug": product.slug, "is_active": product.is_active}


@router.put("/products/{product_id}")
def update_product(
    product_id: int,
    payload: ProductManageIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    _validate_product_payload(payload)
    product = db.scalar(select(Product).options(
        selectinload(Product.images), selectinload(Product.variants), selectinload(Product.colour_media), selectinload(Product.colour_options)
    ).where(Product.id == product_id))
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    previous_product_stock = int(product.stock_quantity or 0)
    previous_variant_stock = {
        (variant.sku or "", variant.variant_type, variant.variant_value): (variant.id, int(variant.stock_quantity or 0))
        for variant in product.variants
    }
    for key, value in payload.model_dump(exclude={"images", "variants", "colour_media", "colour_options"}).items():
        setattr(product, key, value)
    try:
        _replace_product_children(db, product, payload)
        _audit(db, actor, "product.updated", "product", str(product.id), {"sku": product.sku})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product SKU/slug/variant SKU conflict, or a variant is still referenced by a cart or order.")
    if previous_product_stock <= 0 < int(product.stock_quantity or 0):
        try:
            from .back_in_stock import dispatch_back_in_stock_notifications
            dispatch_back_in_stock_notifications(db, product.id, None, actor.id)
        except Exception:
            pass
    for variant in product.variants:
        key = (variant.sku or "", variant.variant_type, variant.variant_value)
        previous = previous_variant_stock.get(key)
        if previous and previous[1] <= 0 < int(variant.stock_quantity or 0):
            try:
                from .back_in_stock import dispatch_back_in_stock_notifications
                dispatch_back_in_stock_notifications(db, product.id, variant.id, actor.id)
            except Exception:
                pass
    return {"id": product.id, "sku": product.sku, "slug": product.slug, "is_active": product.is_active}


@router.patch("/products/{product_id}/status")
def set_product_status(
    product_id: int,
    payload: ProductStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    product.is_active = payload.is_active
    _audit(db, actor, "product.status_changed", "product", str(product.id), {"is_active": product.is_active})
    db.commit()
    return {"id": product.id, "is_active": product.is_active}


@router.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found")
    order_usage = db.scalar(select(func.count()).select_from(OrderItem).where(OrderItem.product_id == product_id)) or 0
    tryon_usage = db.scalar(select(func.count()).select_from(TryOnJob).where(TryOnJob.product_id == product_id)) or 0
    if order_usage or tryon_usage:
        raise HTTPException(status_code=409, detail="This product is linked to order or try-on history and cannot be permanently deleted. Unpublish it instead.")
    db.delete(product)
    _audit(db, actor, "product.deleted", "product", str(product_id), {"sku": product.sku, "name": product.name})
    db.commit()
    return {"id": product_id, "deleted": True}

@router.patch("/products/bulk-status")
def bulk_set_product_status(
    payload: ProductBulkStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    product_ids = list(dict.fromkeys(payload.product_ids))
    products = db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    if len(products) != len(product_ids):
        raise HTTPException(status_code=404, detail="One or more selected products were not found.")
    for product in products:
        previous = product.is_active
        product.is_active = payload.is_active
        if previous != product.is_active:
            _audit(db, actor, "product.status_changed", "product", str(product.id), {
                "from": previous, "to": product.is_active, "bulk": True,
            })
    db.commit()
    return {"updated": len(products), "is_active": payload.is_active}


@router.post("/media/products", status_code=201)
def upload_product_media(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw = file.file.read(max_bytes + 1)
    file.file.close()
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(status_code=415, detail="Only JPEG, PNG, and WebP images are supported.")
            if probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=413, detail="Image dimensions are too large.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            filename = f"product-{uuid.uuid4().hex}.webp"
            folder = Path(settings.public_media_root).resolve() / "products"
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder / filename
            image.save(destination, "WEBP", quality=86, method=6)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")
    _audit(db, actor, "product_media.uploaded", "media", filename, {"format": "WEBP", "size_bytes": destination.stat().st_size})
    db.commit()
    return {
        "path": f"/media/products/{filename}", "filename": filename,
        "content_type": "image/webp", "width": image.width,
        "height": image.height, "size_bytes": destination.stat().st_size,
    }


from ..models_platform import Order, OrderItem, Payment, PaymentRefund


class OrderStatusIn(BaseModel):
    status: Literal[
        "confirmed", "processing", "packed", "ready_for_pickup", "shipped",
        "in_transit", "delivered", "collected", "returned", "cancelled",
    ]


class OrderPaymentStatusIn(BaseModel):
    payment_status: Literal["paid", "unpaid"]


class OrderNotesIn(BaseModel):
    customer_notes: str = Field(default="", max_length=2000)


@router.get("/orders")
def admin_list_orders(
    status: str | None = None,
    payment_status: str | None = None,
    payment_method: str | None = None,
    q: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Order, Customer).outerjoin(Customer, Customer.id == Order.customer_id)
    if status:
        stmt = stmt.where(Order.status == status)
    if payment_status:
        stmt = stmt.where(Order.payment_status == payment_status)
    if payment_method:
        stmt = stmt.where(Order.payment_method == payment_method)
    if date_from:
        stmt = stmt.where(Order.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(Order.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(Order.order_number.ilike(term), Customer.full_name.ilike(term), Customer.phone.ilike(term), Customer.email.ilike(term)))
    rows = db.execute(stmt.order_by(Order.created_at.desc()).limit(min(max(limit, 1), 300))).all()
    return [{
        "id": order.id, "order_number": order.order_number,
        "customer_id": order.customer_id, "customer_name": customer.full_name if customer else "Customer",
        "customer_phone": customer.phone if customer else "",
        "status": order.status, "payment_method": order.payment_method,
        "payment_status": order.payment_status, "grand_total": order.grand_total,
        "created_at": order.created_at,
    } for order, customer in rows]


@router.get("/orders/{order_id}")
def admin_get_order(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    payments = db.scalars(select(Payment).where(Payment.order_id == order.id).order_by(Payment.id.desc())).all()
    refunds = db.scalars(select(PaymentRefund).join(Payment, Payment.id == PaymentRefund.payment_id)
        .where(Payment.order_id == order.id).order_by(PaymentRefund.created_at.desc())).all()
    return {
        "id": order.id, "order_number": order.order_number, "customer_id": order.customer_id,
        "status": order.status, "payment_method": order.payment_method,
        "payment_status": order.payment_status, "shipping_address": order.shipping_address_snapshot,
        "subtotal": order.subtotal, "discount_total": order.discount_total,
        "shipping_fee": order.shipping_fee, "grand_total": order.grand_total,
        "customer_notes": order.customer_notes, "created_at": order.created_at,
        "activity_log": [{
            "id": event.id, "action": event.action, "details": event.details or {},
            "actor": db.get(User, event.actor_user_id).full_name if event.actor_user_id and db.get(User, event.actor_user_id) else "System",
            "role": db.get(User, event.actor_user_id).role if event.actor_user_id and db.get(User, event.actor_user_id) else "system",
            "created_at": event.created_at,
        } for event in db.scalars(select(AuditEvent).where(
            AuditEvent.entity_type == "order", AuditEvent.entity_id == str(order.id)
        ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(100)).all()],
        "shipment": _shipment_payload(db.scalar(select(Shipment).where(Shipment.order_id == order.id)),
            db.scalars(select(ShipmentEvent).join(Shipment, Shipment.id == ShipmentEvent.shipment_id)
                .where(Shipment.order_id == order.id)
                .order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all())
            if db.scalar(select(Shipment).where(Shipment.order_id == order.id)) else None,
        "payment_attempts": [{
            "id": payment.id, "gateway": payment.gateway,
            "gateway_order_id": payment.gateway_order_id,
            "gateway_payment_id": payment.gateway_payment_id,
            "amount": payment.amount, "currency": payment.currency,
            "status": payment.status, "signature_verified": payment.signature_verified,
            "created_at": payment.created_at,
        } for payment in payments],
        "refunds": [{
            "id": refund.id, "gateway_refund_id": refund.gateway_refund_id,
            "amount": refund.amount, "currency": refund.currency,
            "status": refund.status, "reason": refund.reason,
            "created_at": refund.created_at, "processed_at": refund.processed_at,
        } for refund in refunds],
        "items": [{
            "product_name": item.product_name_snapshot, "sku": item.sku_snapshot,
            "variant": item.variant_snapshot, "quantity": item.quantity,
            "unit_price": item.unit_price, "discount_amount": item.discount_amount,
            "line_total": item.line_total,
        } for item in items],
    }


@router.patch("/orders/{order_id}/status")
def admin_update_order_status(
    order_id: int,
    payload: OrderStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.status
    # Order status is an operational field controlled by authorized staff.
    # Permit any valid status value regardless of the previous status or payment state.
    # Only restock when first moving into cancelled to avoid duplicate stock credits.
    if payload.status == "cancelled" and previous != "cancelled":
        items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        for item in items:
            if item.variant_id:
                variant = db.scalar(select(ProductVariant).where(ProductVariant.id == item.variant_id).with_for_update())
                if variant is not None:
                    variant.stock_quantity += item.quantity
            elif item.product_id:
                product = db.scalar(select(Product).where(Product.id == item.product_id).with_for_update())
                if product is not None:
                    product.stock_quantity += item.quantity
    order.status = payload.status
    _audit(db, actor, "order.status_changed", "order", str(order.id), {"from": previous, "to": order.status})
    db.commit()
    try:
        send_order_status_email(db, order.id, previous_status=previous, new_status=order.status, created_by=actor.id)
    except Exception:
        # Email delivery is best-effort and must never undo an order status update.
        pass
    return {"id": order.id, "order_number": order.order_number, "status": order.status}


@router.patch("/orders/{order_id}/notes")
def admin_update_order_notes(
    order_id: int,
    payload: OrderNotesIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.customer_notes or ""
    updated = payload.customer_notes.strip()
    if previous == updated:
        return {"id": order.id, "customer_notes": order.customer_notes or ""}
    order.customer_notes = updated
    _audit(db, actor, "order.notes_updated", "order", str(order.id), {
        "from": previous, "to": updated,
    })
    db.commit()
    return {"id": order.id, "customer_notes": order.customer_notes or ""}


@router.post("/orders/{order_id}/payment-link")
def admin_create_order_payment_link(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if not settings.razorpay_enabled or not settings.razorpay_key_id or not settings.razorpay_key_secret:
        raise HTTPException(status_code=503, detail="Razorpay payment links are not configured.")
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")
    if order.payment_status == "paid":
        raise HTTPException(status_code=409, detail="This order is already marked paid.")
    customer = db.get(Customer, order.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    amount = int((Decimal(order.grand_total) * 100).quantize(Decimal("1")))
    payload = {
        "amount": amount, "currency": "INR", "accept_partial": False,
        "description": "VKT Silks order " + order.order_number,
        "reference_id": order.order_number[:40],
        "customer": {"name": customer.full_name, **({"email": customer.email} if customer.email else {}), **({"contact": customer.phone} if customer.phone else {})},
        "notify": {"sms": False, "email": False},
        "reminder_enable": True,
        "notes": {"vkt_order_id": str(order.id), "order_number": order.order_number},
    }
    try:
        response = httpx.post(
            "https://api.razorpay.com/v1/payment_links", json=payload,
            auth=(settings.razorpay_key_id, settings.razorpay_key_secret), timeout=20,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Razorpay could not create the payment link. Please retry.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Payment gateway is temporarily unavailable.") from exc
    short_url = data.get("short_url")
    if not short_url:
        raise HTTPException(status_code=502, detail="Razorpay did not return a shareable payment URL.")
    _audit(db, actor, "order.payment_link_created", "order", str(order.id), {
        "payment_link_id": data.get("id"), "amount": order.grand_total,
        "currency": "INR", "url": short_url,
    })
    db.commit()
    return {"order_id": order.id, "order_number": order.order_number, "payment_link_id": data.get("id"), "short_url": short_url, "amount": str(order.grand_total), "customer_phone": customer.phone, "customer_email": customer.email}


@router.patch("/orders/{order_id}/payment-status")
def admin_update_order_payment_status(
    order_id: int,
    payload: OrderPaymentStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    previous = order.payment_status
    if previous == payload.payment_status:
        return {"id": order.id, "payment_status": order.payment_status}
    order.payment_status = payload.payment_status
    payments = db.scalars(select(Payment).where(Payment.order_id == order.id)).all()
    for payment in payments:
        payment.status = payload.payment_status
        if payment.gateway == "razorpay":
            payment.gateway_response = {**(payment.gateway_response or {}), "manually_reconciled": True, "reconciled_by": actor.id, "reconciled_at": datetime.utcnow().isoformat()}
    _audit(db, actor, "order.payment_status_changed", "order", str(order.id), {
        "from": previous, "to": payload.payment_status,
    })
    db.commit()
    if payload.payment_status == "paid":
        try:
            send_order_email(db, order.id, invoice=True, created_by=actor.id)
        except Exception:
            pass
    return {"id": order.id, "payment_status": order.payment_status}





class ShipmentCreateIn(BaseModel):
    courier_name: str = Field(default="", max_length=120)
    awb_number: str = Field(default="", max_length=120)
    tracking_url: str = Field(default="", max_length=1000)
    notes: str = Field(default="", max_length=2000)


class ShipmentStatusIn(BaseModel):
    status: Literal["packed", "dispatched", "in_transit", "out_for_delivery", "delivered", "failed_delivery", "returned"]
    description: str = Field(default="", max_length=500)
    location: str = Field(default="", max_length=180)
    event_time: datetime | None = None


def _shipment_payload(shipment: Shipment, events: list[ShipmentEvent] | None = None):
    return {
        "id": shipment.id, "order_id": shipment.order_id,
        "courier_name": shipment.courier_name, "awb_number": shipment.awb_number,
        "tracking_url": shipment.tracking_url, "status": shipment.status,
        "notes": shipment.notes, "shipped_at": shipment.shipped_at,
        "delivered_at": shipment.delivered_at, "created_at": shipment.created_at,
        "updated_at": shipment.updated_at,
        "events": [{
            "id": event.id, "status": event.status, "description": event.description,
            "location": event.location, "event_time": event.event_time,
        } for event in (events or [])],
    }


@router.get("/shipping")
def admin_list_shipments(
    status: str | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(Order).order_by(Order.created_at.desc()).limit(min(max(limit, 1), 300))
    if status:
        stmt = stmt.join(Shipment, Shipment.order_id == Order.id).where(Shipment.status == status)
    orders = db.scalars(stmt).all()
    order_ids = [order.id for order in orders]
    shipments = db.scalars(select(Shipment).where(Shipment.order_id.in_(order_ids))).all() if order_ids else []
    by_order = {item.order_id: item for item in shipments}
    rows = []
    for order in orders:
        customer = db.get(Customer, order.customer_id)
        shipment = by_order.get(order.id)
        rows.append({
            "order_id": order.id, "order_number": order.order_number,
            "order_status": order.status, "payment_status": order.payment_status,
            "customer_name": customer.full_name if customer else "",
            "customer_phone": customer.phone if customer else "",
            "shipping_address": order.shipping_address_snapshot or {},
            "created_at": order.created_at,
            "shipment": _shipment_payload(shipment) if shipment else None,
        })
    return rows


@router.put("/orders/{order_id}/shipment")
def upsert_order_shipment(
    order_id: int,
    payload: ShipmentCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == "cancelled":
        raise HTTPException(status_code=409, detail="A cancelled order cannot be shipped.")
    tracking_url = payload.tracking_url.strip()
    if tracking_url and not tracking_url.lower().startswith(("https://", "http://")):
        raise HTTPException(status_code=422, detail="Tracking URL must start with http:// or https://.")
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order.id).with_for_update())
    created = shipment is None
    if created:
        shipment = Shipment(order_id=order.id, status="packed", created_by=actor.id)
        db.add(shipment)
        db.flush()
    if shipment.status in {"delivered", "returned"}:
        raise HTTPException(status_code=409, detail="Courier details cannot be changed after delivery or return.")
    shipment.courier_name = payload.courier_name.strip()
    shipment.awb_number = payload.awb_number.strip()
    shipment.tracking_url = tracking_url
    shipment.notes = payload.notes.strip()
    if created:
        db.add(ShipmentEvent(
            shipment_id=shipment.id, status="packed",
            description="Shipment record created and order packed.", created_by=actor.id,
        ))
    _audit(db, actor, "shipment.created" if created else "shipment.details_updated",
           "shipment", str(shipment.id), {"order_id": order.id, "courier_name": shipment.courier_name})
    db.commit()
    db.refresh(shipment)
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.patch("/orders/{order_id}/shipment/status")
def update_order_shipment_status(
    order_id: int,
    payload: ShipmentStatusIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order_id).with_for_update())
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found. Save courier details first.")
    transitions = {
        "packed": {"dispatched"},
        "dispatched": {"in_transit", "failed_delivery", "returned"},
        "in_transit": {"out_for_delivery", "failed_delivery", "returned"},
        "out_for_delivery": {"delivered", "failed_delivery", "in_transit", "returned"},
        "failed_delivery": {"in_transit", "out_for_delivery", "returned"},
        "delivered": {"returned"},
        "returned": set(),
    }
    previous = shipment.status
    if payload.status not in transitions.get(previous, set()):
        raise HTTPException(status_code=409, detail=f"Invalid shipment status transition: {previous} -> {payload.status}.")
    event_time = payload.event_time or datetime.utcnow()
    shipment.status = payload.status
    if payload.status == "dispatched" and shipment.shipped_at is None:
        shipment.shipped_at = event_time
    if payload.status == "delivered":
        shipment.delivered_at = event_time
    event = ShipmentEvent(
        shipment_id=shipment.id, status=payload.status,
        description=payload.description.strip() or payload.status.replace("_", " ").title(),
        location=payload.location.strip(), event_time=event_time, created_by=actor.id,
    )
    db.add(event)
    order = db.get(Order, order_id)
    previous_order_status = order.status
    if payload.status in {"dispatched", "in_transit", "out_for_delivery"} and order.status == "processing":
        order.status = "shipped"
    elif payload.status == "delivered":
        order.status = "delivered"
    _audit(db, actor, "shipment.status_changed", "shipment", str(shipment.id), {
        "from": previous, "to": payload.status, "order_id": order_id,
        "location": payload.location.strip(),
    })
    db.add(CustomerActivity(
        customer_id=order.customer_id, activity_type="shipment_status_updated",
        reference_type="order", reference_id=order.id,
        details={"order_number": order.order_number, "shipment_status": payload.status,
                 "description": payload.description.strip() or payload.status.replace("_", " ").title(),
                 "location": payload.location.strip()},
    ))
    db.commit()
    # Every shipment milestone gets its own deduplicated transactional email/SMS.
    try:
        send_order_status_email(
            db, order.id, previous_status=f"shipment_{previous}",
            new_status=f"shipment_{payload.status}", created_by=actor.id,
        )
    except Exception:
        # Shipment progression must not be rolled back by a notification provider.
        pass
    db.refresh(shipment)
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.get("/orders/{order_id}/shipment")
def admin_get_order_shipment(
    order_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    shipment = db.scalar(select(Shipment).where(Shipment.order_id == order_id))
    if shipment is None:
        return None
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id
    ).order_by(ShipmentEvent.event_time.desc(), ShipmentEvent.id.desc())).all()
    return _shipment_payload(shipment, events)


@router.get("/shipping/reports")
def shipping_delivery_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    stmt = select(Shipment, Order).join(Order, Order.id == Shipment.order_id)
    if start_date:
        stmt = stmt.where(Shipment.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        stmt = stmt.where(Shipment.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    rows = db.execute(stmt.order_by(Shipment.created_at.desc())).all()
    statuses = {}
    couriers = {}
    delivered_durations = []
    for shipment, order in rows:
        statuses[shipment.status] = statuses.get(shipment.status, 0) + 1
        courier = shipment.courier_name.strip() or "Unassigned"
        couriers[courier] = couriers.get(courier, 0) + 1
        if shipment.shipped_at and shipment.delivered_at and shipment.delivered_at >= shipment.shipped_at:
            delivered_durations.append((shipment.delivered_at - shipment.shipped_at).total_seconds() / 3600)
    total = len(rows)
    delivered = statuses.get("delivered", 0)
    pending = sum(statuses.get(key, 0) for key in ("packed", "dispatched", "in_transit", "out_for_delivery"))
    exceptions = statuses.get("failed_delivery", 0) + statuses.get("returned", 0)
    return {
        "period": {"start_date": start_date, "end_date": end_date},
        "summary": {
            "total_shipments": total, "delivered": delivered, "pending": pending,
            "delivery_exceptions": exceptions,
            "delivery_rate_pct": round(delivered / total * 100, 2) if total else 0,
            "average_delivery_hours": round(sum(delivered_durations) / len(delivered_durations), 2) if delivered_durations else None,
        },
        "by_status": [{"status": key, "shipments": value} for key, value in sorted(statuses.items())],
        "by_courier": [{"courier": key, "shipments": value} for key, value in sorted(couriers.items(), key=lambda item: (-item[1], item[0]))],
        "recent_shipments": [{
            "order_id": order.id, "order_number": order.order_number,
            "courier_name": shipment.courier_name, "awb_number": shipment.awb_number,
            "status": shipment.status, "shipped_at": shipment.shipped_at,
            "delivered_at": shipment.delivered_at, "created_at": shipment.created_at,
        } for shipment, order in rows[:100]],
    }


@router.get("/notifications/sms")
def admin_list_sms_notifications(
    status: str | None = None,
    order_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    stmt = select(OutboundSMS).order_by(OutboundSMS.created_at.desc()).limit(min(max(limit, 1), 200))
    if status:
        stmt = stmt.where(OutboundSMS.status == status)
    if order_id:
        stmt = stmt.where(OutboundSMS.order_id == order_id)
    return [{
        "id": row.id, "order_id": row.order_id, "recipient": row.recipient,
        "template_id": row.template_id, "status": row.status,
        "provider_request_id": row.provider_request_id,
        "error_message": row.error_message, "created_at": row.created_at,
        "updated_at": row.updated_at,
    } for row in db.scalars(stmt).all()]


class CustomerConsentIn(BaseModel):
    communication_consent: bool


class GlobalCustomerTryOnLimitIn(BaseModel):
    daily_limit: int | None = Field(default=None, ge=0, le=1000)


@router.get("/tryon-settings/daily-limit")
def get_global_customer_tryon_limit(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "customer_daily_tryon_limit"))
    return {"daily_limit": setting.value if setting else None, "unlimited": setting is None or setting.value is None}


@router.put("/tryon-settings/daily-limit")
def update_global_customer_tryon_limit(
    payload: GlobalCustomerTryOnLimitIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "customer_daily_tryon_limit"))
    if setting is None:
        setting = SiteSetting(key="customer_daily_tryon_limit", value=payload.daily_limit, updated_by=actor.id)
        db.add(setting)
    else:
        setting.value = payload.daily_limit
        setting.updated_by = actor.id
    _audit(db, actor, "tryon.global_daily_limit_updated", "site_setting", "customer_daily_tryon_limit", {
        "daily_limit": payload.daily_limit,
    })
    db.commit()
    return {"daily_limit": payload.daily_limit, "unlimited": payload.daily_limit is None}


@router.patch("/crm/customers/{customer_id}/consent")
def update_customer_consent(
    customer_id: int,
    payload: CustomerConsentIn,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    customer.communication_consent = payload.communication_consent
    customer.consent_updated_at = datetime.now(timezone.utc)
    _audit(db, actor, "crm.customer_consent_updated", "customer", str(customer.id), {
        "communication_consent": customer.communication_consent,
    })
    db.commit()
    return {"customer_id": customer.id, "communication_consent": customer.communication_consent}


@router.get("/dashboard/summary")
def admin_dashboard_summary(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    period_end = end_date or datetime.utcnow().date()
    period_start = start_date or (period_end - timedelta(days=29))
    start_at = datetime.combine(period_start, datetime.min.time())
    end_at = datetime.combine(period_end + timedelta(days=1), datetime.min.time())
    period_days = (period_end - period_start).days + 1
    previous_start = start_at - timedelta(days=period_days)
    previous_end = start_at
    total_products = db.scalar(select(func.count(Product.id))) or 0
    active_products = db.scalar(select(func.count(Product.id)).where(Product.is_active.is_(True))) or 0
    total_customers = db.scalar(select(func.count(Customer.id))) or 0
    total_orders = db.scalar(select(func.count(Order.id))) or 0
    pending_orders = db.scalar(select(func.count(Order.id)).where(
        Order.status.in_(["placed", "confirmed", "processing"])
    )) or 0
    revenue = db.scalar(select(func.coalesce(func.sum(Order.grand_total), 0)).where(
        Order.status != "cancelled"
    )) or Decimal("0.00")
    open_leads = db.scalar(select(func.count(CRMLead.id)).where(
        CRMLead.stage.in_(["new", "contacted", "interested"])
    )) or 0
    pending_follow_ups = db.scalar(select(func.count(CRMFollowUp.id)).where(
        CRMFollowUp.status == "pending"
    )) or 0
    active_campaigns = db.scalar(select(func.count(Campaign.id)).where(
        Campaign.status == "active",
        Campaign.starts_at <= datetime.now(timezone.utc),
        Campaign.ends_at > datetime.now(timezone.utc),
    )) or 0
    recent_orders = db.scalars(select(Order).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    ).order_by(Order.created_at)).all()
    previous_orders = db.scalars(select(Order).where(
        Order.created_at >= previous_start, Order.created_at < previous_end, Order.status != "cancelled"
    )).all()
    new_customers = db.scalar(select(func.count(Customer.id)).where(
        Customer.created_at >= start_at, Customer.created_at < end_at
    )) or 0
    previous_revenue = sum((order.grand_total or Decimal("0")) for order in previous_orders)
    current_revenue = sum((order.grand_total or Decimal("0")) for order in recent_orders)
    previous_order_count = len(previous_orders)
    revenue_change_pct = (
        ((current_revenue - previous_revenue) / previous_revenue) * 100
        if previous_revenue else (Decimal("100") if current_revenue else Decimal("0"))
    )
    order_change_pct = (
        (Decimal(len(recent_orders) - previous_order_count) / previous_order_count) * 100
        if previous_order_count else (Decimal("100") if recent_orders else Decimal("0"))
    )
    daily_map = {}
    for order in recent_orders:
        key = order.created_at.date().isoformat()
        point = daily_map.setdefault(key, {"date": key, "orders": 0, "revenue": Decimal("0")})
        point["orders"] += 1
        point["revenue"] += order.grand_total or Decimal("0")
    stock_rows = db.scalars(select(Product)).all()
    stock = {"in_stock": sum(1 for p in stock_rows if p.stock_quantity > 5),
             "limited": sum(1 for p in stock_rows if 0 < p.stock_quantity <= 5),
             "out_of_stock": sum(1 for p in stock_rows if p.stock_quantity <= 0),
             "new_arrivals": sum(1 for p in stock_rows if p.is_new_arrival)}
    discounts = db.scalar(select(func.coalesce(func.sum(Order.discount_total), 0)).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    )) or Decimal("0")
    engagement = db.scalar(select(func.count(CustomerActivity.id)).where(
        CustomerActivity.occurred_at >= start_at, CustomerActivity.occurred_at < end_at
    )) or 0
    order_status_rows = db.execute(select(Order.status, func.count(Order.id)).where(
        Order.created_at >= start_at, Order.created_at < end_at
    ).group_by(Order.status).order_by(func.count(Order.id).desc())).all()
    payment_status_rows = db.execute(select(Order.payment_status, func.count(Order.id)).where(
        Order.created_at >= start_at, Order.created_at < end_at, Order.status != "cancelled"
    ).group_by(Order.payment_status).order_by(func.count(Order.id).desc())).all()
    category_rows = db.execute(select(Product.category, func.count(Product.id), func.coalesce(func.sum(Product.stock_quantity), 0)).group_by(Product.category).order_by(func.count(Product.id).desc()).limit(10)).all()
    recent_ids = [o.id for o in recent_orders]
    top_product_rows = []
    if recent_ids:
        top_product_rows = db.execute(select(OrderItem.product_name_snapshot, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total)).where(OrderItem.order_id.in_(recent_ids)).group_by(OrderItem.product_name_snapshot).order_by(func.sum(OrderItem.line_total).desc()).limit(8)).all()
    return {
        "products": {"total": total_products, "active": active_products},
        "customers": {"total": total_customers},
        "orders": {"total": total_orders, "pending": pending_orders},
        "revenue": revenue,
        "period": {"start_date": period_start, "end_date": period_end, "days": period_days},
        "period_summary": {
            "orders": len(recent_orders), "revenue": current_revenue,
            "paid_revenue": sum((o.grand_total or Decimal("0")) for o in recent_orders if o.payment_status == "paid"),
            "average_order_value": current_revenue / len(recent_orders) if recent_orders else Decimal("0"),
            "new_customers": int(new_customers), "discounts": discounts,
            "revenue_change_pct": revenue_change_pct, "orders_change_pct": order_change_pct,
            "previous_orders": previous_order_count, "previous_revenue": previous_revenue,
        },
        "crm": {"open_leads": open_leads, "pending_follow_ups": pending_follow_ups},
        "active_campaigns": active_campaigns,
        "trends": {"daily_sales": sorted(daily_map.values(), key=lambda x: x["date"]),
                   "discounts_given": discounts, "customer_engagements": engagement,
                   "order_status": [{"status": status or "unknown", "orders": int(count)} for status, count in order_status_rows],
                   "payment_status": [{"status": status or "unknown", "orders": int(count)} for status, count in payment_status_rows],
                   "stock": stock,
                   "category_inventory": [{"category": c or "Uncategorised", "products": int(n), "units_available": int(q or 0)} for c,n,q in category_rows],
                   "top_products": [{"product": name, "units": int(units or 0), "revenue": amount or Decimal("0")} for name,units,amount in top_product_rows],
                   "gross_profit": None, "profit_note": "Profitability is calculated from recorded cost snapshots in the profitability report."},
    }



class ExpenseIn(BaseModel):
    expense_date: date
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    amount: Decimal = Field(gt=0)
    reference: str = Field(default="", max_length=120)


@router.post("/finance/expenses", status_code=201)
def create_operating_expense(payload: ExpenseIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    item = OperatingExpense(expense_date=datetime.combine(payload.expense_date, datetime.min.time()), category=payload.category.strip(), description=payload.description.strip(), amount=payload.amount, reference=payload.reference.strip(), created_by=actor.id)
    db.add(item)
    _audit(db, actor, "finance.expense_created", "operating_expense", None, {"category": item.category, "amount": str(item.amount)})
    db.commit()
    db.refresh(item)
    return {"id": item.id, "expense_date": item.expense_date.date(), "category": item.category, "description": item.description, "amount": item.amount, "reference": item.reference}


@router.get("/finance/expenses")
def list_operating_expenses(start_date: date | None = None, end_date: date | None = None, limit: int = 100, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    stmt = select(OperatingExpense).order_by(OperatingExpense.expense_date.desc(), OperatingExpense.id.desc()).limit(min(max(limit, 1), 500))
    if start_date: stmt = stmt.where(OperatingExpense.expense_date >= datetime.combine(start_date, datetime.min.time()))
    if end_date: stmt = stmt.where(OperatingExpense.expense_date < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    rows = db.scalars(stmt).all()
    return [{"id": x.id, "expense_date": x.expense_date.date(), "category": x.category, "description": x.description, "amount": x.amount, "reference": x.reference} for x in rows]


@router.get("/reports/profitability")
def profitability_report(start_date: date | None = None, end_date: date | None = None, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    if start_date and end_date and end_date < start_date: raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    conditions = [Order.status != "cancelled"]
    if start_date: conditions.append(Order.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date: conditions.append(Order.created_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    orders = db.scalars(select(Order).where(*conditions)).all()
    ids = [o.id for o in orders]
    if ids:
        revenue, cogs = db.execute(select(func.coalesce(func.sum(OrderItem.line_total), 0), func.coalesce(func.sum(OrderItem.unit_cost_snapshot * OrderItem.quantity), 0)).where(OrderItem.order_id.in_(ids))).one()
        unknown_costs = db.scalar(select(func.count(OrderItem.id)).where(OrderItem.order_id.in_(ids), OrderItem.unit_cost_snapshot.is_(None))) or 0
    else:
        revenue, cogs, unknown_costs = Decimal("0"), Decimal("0"), 0
    expense_filters = []
    if start_date: expense_filters.append(OperatingExpense.expense_date >= datetime.combine(start_date, datetime.min.time()))
    if end_date: expense_filters.append(OperatingExpense.expense_date < datetime.combine(end_date + timedelta(days=1), datetime.min.time()))
    expenses = db.scalar(select(func.coalesce(func.sum(OperatingExpense.amount), 0)).where(*expense_filters)) or Decimal("0")
    complete = int(unknown_costs) == 0
    gross = revenue - cogs if complete else None
    return {"period": {"start_date": start_date, "end_date": end_date}, "revenue": revenue, "cost_of_goods_sold": cogs if complete else None, "gross_profit": gross, "operating_expenses": expenses, "net_operating_profit": gross - expenses if gross is not None else None, "orders_included": len(orders), "order_lines_missing_cost": int(unknown_costs), "cost_data_complete": complete, "note": "Historical order lines without a cost snapshot are excluded from profit until costs are backfilled."}


@router.get("/reports/sales")
def sales_analytics_report(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="End date must be on or after start date.")
    start_at = datetime.combine(start_date, datetime.min.time()) if start_date else None
    end_at = datetime.combine(end_date + timedelta(days=1), datetime.min.time()) if end_date else None
    conditions = [Order.status != "cancelled"]
    if start_at:
        conditions.append(Order.created_at >= start_at)
    if end_at:
        conditions.append(Order.created_at < end_at)
    orders = db.scalars(select(Order).where(*conditions)).all()
    order_ids = [o.id for o in orders]
    revenue = sum((o.grand_total or Decimal("0")) for o in orders)
    paid_revenue = sum((o.grand_total or Decimal("0")) for o in orders if o.payment_status == "paid")
    daily = {}
    for order in orders:
        key = order.created_at.date().isoformat()
        item = daily.setdefault(key, {"date": key, "orders": 0, "revenue": Decimal("0")})
        item["orders"] += 1
        item["revenue"] += order.grand_total or Decimal("0")
    product_rows = []
    category_rows = []
    if order_ids:
        product_rows = db.execute(
            select(OrderItem.product_name_snapshot, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total))
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(OrderItem.product_name_snapshot)
            .order_by(func.sum(OrderItem.line_total).desc()).limit(20)
        ).all()
        category_rows = db.execute(
            select(Product.category, func.sum(OrderItem.quantity), func.sum(OrderItem.line_total))
            .join(OrderItem, OrderItem.product_id == Product.id)
            .where(OrderItem.order_id.in_(order_ids))
            .group_by(Product.category).order_by(func.sum(OrderItem.line_total).desc())
        ).all()
    payment_methods = {}
    for order in orders:
        key = (order.payment_method or "unknown").lower()
        item = payment_methods.setdefault(key, {"method": key, "orders": 0, "revenue": Decimal("0")})
        item["orders"] += 1
        item["revenue"] += order.grand_total or Decimal("0")

    # Revenue and units by the price tier actually selected at checkout.
    pricing_mix = {"retail": {"orders": set(), "units": 0, "revenue": Decimal("0")},
                   "wholesale": {"orders": set(), "units": 0, "revenue": Decimal("0")}}
    bulk_discount_total = Decimal("0.00")
    bulk_lines = []
    if order_ids:
        line_rows = db.execute(
            select(OrderItem, Order.created_at).join(Order, Order.id == OrderItem.order_id)
            .where(OrderItem.order_id.in_(order_ids))
        ).all()
        for line, ordered_at in line_rows:
            mode = line.pricing_mode if line.pricing_mode in pricing_mix else "retail"
            bucket = pricing_mix[mode]
            bucket["orders"].add(line.order_id)
            bucket["units"] += int(line.quantity or 0)
            bucket["revenue"] += line.line_total or Decimal("0.00")
            saved = (line.bulk_discount_amount or Decimal("0.00")) * int(line.quantity or 0)
            if saved > 0:
                bulk_discount_total += saved
                bulk_lines.append((line, ordered_at, saved))
    pricing_mix_payload = [{
        "pricing_mode": mode, "orders": len(values["orders"]),
        "units": values["units"], "revenue": values["revenue"],
    } for mode, values in pricing_mix.items()]

    # Repeat-purchase metrics count customers with 2+ non-cancelled orders in the selected window.
    repeat_customers = 0
    repeat_order_count = 0
    if order_ids:
        customer_order_counts = db.execute(
            select(Order.customer_id, func.count(Order.id))
            .where(Order.id.in_(order_ids), Order.customer_id.is_not(None))
            .group_by(Order.customer_id)
        ).all()
        repeat_customers = sum(1 for _, count in customer_order_counts if int(count) >= 2)
        repeat_order_count = sum(int(count) for _, count in customer_order_counts if int(count) >= 2)

    bulk_product_map = {}
    for line, ordered_at, saved in bulk_lines:
        key = line.product_name_snapshot
        entry = bulk_product_map.setdefault(key, {"product": key, "units": 0, "orders": set(), "discount_saved": Decimal("0.00"), "revenue": Decimal("0.00")})
        entry["units"] += int(line.quantity or 0)
        entry["orders"].add(line.order_id)
        entry["discount_saved"] += saved
        entry["revenue"] += line.line_total or Decimal("0.00")
    bulk_products = [{
        "product": item["product"], "units": item["units"], "orders": len(item["orders"]),
        "discount_saved": item["discount_saved"], "revenue": item["revenue"],
    } for item in sorted(bulk_product_map.values(), key=lambda x: x["discount_saved"], reverse=True)[:10]]

    def grouped_sales(group_key):
        grouped = {}
        for order in orders:
            key = group_key(order.created_at)
            point = grouped.setdefault(key, {"period": key, "orders": 0, "revenue": Decimal("0.00")})
            point["orders"] += 1
            point["revenue"] += order.grand_total or Decimal("0.00")
        return sorted(grouped.values(), key=lambda item: item["period"])

    weekly_sales = grouped_sales(lambda value: f"{value.isocalendar().year}-W{value.isocalendar().week:02d}")
    monthly_sales = grouped_sales(lambda value: value.strftime("%Y-%m"))
    yearly_sales = grouped_sales(lambda value: value.strftime("%Y"))

    return {
        "period": {"start_date": start_date, "end_date": end_date},
        "summary": {"orders": len(orders), "revenue": revenue, "paid_revenue": paid_revenue,
            "average_order_value": revenue / len(orders) if orders else Decimal("0"),
            "pending_payment_orders": sum(1 for o in orders if o.payment_status != "paid")},
        "daily_sales": sorted(daily.values(), key=lambda x: x["date"]),
        "top_products": [{"product": name, "units": int(units or 0), "revenue": amount or Decimal("0")} for name, units, amount in product_rows],
        "category_sales": [{"category": category or "Uncategorised", "units": int(units or 0), "revenue": amount or Decimal("0")} for category, units, amount in category_rows],
        "payment_methods": list(payment_methods.values()),
        "sales_by_pricing_mode": pricing_mix_payload,
        "bulk_offers": {"discount_saved": bulk_discount_total, "products": bulk_products},
        "customer_retention": {"repeat_customers": repeat_customers, "orders_from_repeat_customers": repeat_order_count,
            "repeat_customer_rate_pct": (Decimal(repeat_customers) / Decimal(len(customer_order_counts)) * 100) if order_ids and customer_order_counts else Decimal("0.00")},
        "period_comparison": {"weekly": weekly_sales, "monthly": monthly_sales, "yearly": yearly_sales},
    }


@router.get("/reports/campaigns")
def campaign_performance_report(
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    aggregates = db.execute(
        select(
            OrderItem.campaign_id,
            func.count(OrderItem.id),
            func.coalesce(func.sum(OrderItem.quantity), 0),
            func.coalesce(func.sum(OrderItem.line_total), 0),
            func.coalesce(func.sum((OrderItem.discount_amount - OrderItem.bulk_discount_amount) * OrderItem.quantity), 0),
        )
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status != "cancelled", OrderItem.campaign_id.is_not(None))
        .group_by(OrderItem.campaign_id)
    ).all()
    stats = {
        campaign_id: {
            "order_lines": int(lines), "units_sold": int(units),
            "revenue": revenue, "discount_given": discount,
        }
        for campaign_id, lines, units, revenue, discount in aggregates
    }
    campaigns = db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return [{
        "campaign_id": campaign.id, "name": campaign.name, "status": campaign.status,
        "priority": campaign.priority, **stats.get(campaign.id, {
            "order_lines": 0, "units_sold": 0,
            "revenue": Decimal("0.00"), "discount_given": Decimal("0.00"),
        }),
    } for campaign in campaigns]



@router.get("/virtual-tryon/queue")
def admin_virtual_tryon_queue(
    actor: User = Depends(require_roles("super_admin", "admin")),
):
    """Expose aggregate queue health only; never expose customer job payloads."""
    connection = None
    try:
        connection = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        queue = Queue("tryon", connection=connection)
        return {
            "queue": "tryon",
            "queued": queue.count,
            "started": StartedJobRegistry(queue=queue).count,
            "scheduled_retries": ScheduledJobRegistry(queue=queue).count,
            "failed": FailedJobRegistry(queue=queue).count,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Virtual Try-On queue monitoring is temporarily unavailable.") from exc
    finally:
        if connection is not None:
            connection.close()


@router.get("/chat-interactions")
def list_chat_interactions(
    limit: int = 50,
    offset: int = 0,
    conversation_id: str | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles("super_admin", "admin", "staff")),
):
    """Read-only access to PII-redacted public GPT chat transcripts."""
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    stmt = select(ChatInteraction)
    if conversation_id:
        stmt = stmt.where(ChatInteraction.conversation_id == conversation_id[:64])
    total = db.scalar(select(func.count(ChatInteraction.id)).where(
        ChatInteraction.conversation_id == conversation_id
    )) if conversation_id else db.scalar(select(func.count(ChatInteraction.id)))
    rows = db.scalars(stmt.order_by(ChatInteraction.created_at.desc()).offset(offset).limit(limit)).all()
    return {
        "total": int(total or 0),
        "items": [{
            "id": item.id,
            "conversation_id": item.conversation_id,
            "user_message": item.user_message,
            "assistant_response": item.assistant_response,
            "model_name": item.model_name,
            "tool_names": item.tool_names or [],
            "created_at": item.created_at.isoformat() if item.created_at else None,
        } for item in rows],
    }



class CMSSeasonalScheduleIn(BaseModel):
    permanent_section_key: str = Field(min_length=1, max_length=100)
    seasonal_section_key: str | None = Field(default=None, max_length=100)
    schedule_type: Literal["date_range", "weekly"] = "date_range"
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    daily_start_time: str | None = None
    daily_end_time: str | None = None
    timezone: str = Field(default="Asia/Kolkata", max_length=64)


def _cms_setting(db: Session, key: str):
    return db.scalar(select(SiteSetting).where(SiteSetting.key == key))


@router.get("/cms/publishing")
def cms_get_publishing(db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    permanent = _cms_setting(db, "cms_permanent_design_key")
    seasonal = _cms_setting(db, "cms_seasonal_schedule")
    return {"permanent_section_key": permanent.value if permanent else None,
            "seasonal_schedule": json.loads(seasonal.value) if seasonal and seasonal.value else None}


@router.put("/cms/publishing")
def cms_set_publishing(payload: CMSSeasonalScheduleIn, db: Session = Depends(get_db), actor: User = Depends(require_roles("super_admin", "admin"))):
    design = db.scalar(select(HomepageSection).where(
        HomepageSection.section_key == payload.permanent_section_key,
        HomepageSection.section_type == "custom_html",
        HomepageSection.is_visible.is_(True)))
    if design is None:
        raise HTTPException(status_code=422, detail="Select a saved design before publishing.")
    schedule = None
    if payload.seasonal_section_key:
        if payload.seasonal_section_key != payload.permanent_section_key:
            raise HTTPException(status_code=422, detail="Schedule must reference the published popup.")
        if payload.schedule_type == "date_range":
            if not payload.starts_at or not payload.ends_at or payload.ends_at <= payload.starts_at:
                raise HTTPException(status_code=422, detail="Choose a valid start and end date/time.")
            start = payload.starts_at.replace(tzinfo=timezone.utc) if payload.starts_at.tzinfo is None else payload.starts_at
            end = payload.ends_at.replace(tzinfo=timezone.utc) if payload.ends_at.tzinfo is None else payload.ends_at
            schedule = {"section_key": payload.seasonal_section_key, "schedule_type": "date_range",
                        "starts_at": start.astimezone(timezone.utc).isoformat(),
                        "ends_at": end.astimezone(timezone.utc).isoformat(), "timezone": payload.timezone}
        else:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            if not payload.weekdays or any(day < 0 or day > 6 for day in payload.weekdays):
                raise HTTPException(status_code=422, detail="Select one or more valid weekdays.")
            try:
                ZoneInfo(payload.timezone)
            except ZoneInfoNotFoundError:
                raise HTTPException(status_code=422, detail="Invalid timezone.")
            for value in (payload.daily_start_time, payload.daily_end_time):
                try:
                    datetime.strptime(value or "", "%H:%M")
                except ValueError:
                    raise HTTPException(status_code=422, detail="Enter valid daily start and end times.")
            if payload.daily_start_time >= payload.daily_end_time:
                raise HTTPException(status_code=422, detail="Daily end time must be later than the start time.")
            schedule = {"section_key": payload.seasonal_section_key, "schedule_type": "weekly",
                        "weekdays": sorted(set(payload.weekdays)), "daily_start_time": payload.daily_start_time,
                        "daily_end_time": payload.daily_end_time, "timezone": payload.timezone}
    permanent = _cms_setting(db, "cms_permanent_design_key")
    if permanent is None:
        permanent = SiteSetting(key="cms_permanent_design_key", value=payload.permanent_section_key, updated_by=actor.id)
        db.add(permanent)
    else:
        permanent.value = payload.permanent_section_key
        permanent.updated_by = actor.id
    seasonal_setting = _cms_setting(db, "cms_seasonal_schedule")
    if seasonal_setting is None:
        seasonal_setting = SiteSetting(key="cms_seasonal_schedule", value=json.dumps(schedule) if schedule else "", updated_by=actor.id)
        db.add(seasonal_setting)
    else:
        seasonal_setting.value = json.dumps(schedule) if schedule else ""
        seasonal_setting.updated_by = actor.id
    design.is_published = True
    design.is_visible = True
    design.updated_by = actor.id
    active = _cms_setting(db, "cms_active_design_key")
    if active is None:
        active = SiteSetting(key="cms_active_design_key", value=payload.permanent_section_key, updated_by=actor.id)
        db.add(active)
    else:
        active.value = payload.permanent_section_key
        active.updated_by = actor.id
    _audit(db, actor, "cms.popup_schedule_updated", "cms", "landing_popup", {"schedule": schedule})
    _audit(db, actor, "cms.design_published", "cms_design", payload.permanent_section_key, {"schedule": schedule})
    db.commit()
    return {"permanent_section_key": payload.permanent_section_key, "seasonal_schedule": schedule, "is_published": True}


@router.get("/tryon-credential-status")
def tryon_credential_status(actor: User = Depends(require_roles("super_admin", "admin", "staff"))):
    """Return non-secret provider diagnostics for authenticated testing staff only."""
    from fastapi.responses import JSONResponse

    def credential_state(value: str) -> dict:
        configured = bool((value or "").strip())
        return {"configured": configured, "masked": ("••••••••" + value.strip()[-4:]) if configured else "Not configured"}

    return JSONResponse(content={
        "testing_only": True,
        "active_provider": settings.tryon_provider,
        "tryon_model": settings.tryon_model,
        "tryon_api_key_id": None,
        "tryon_api_key": credential_state(settings.tryon_api_key),
        "fallback_provider": settings.tryon_fallback_provider,
        "fallback_enabled": settings.tryon_fallback_enabled,
        "fallback_model": settings.openai_image_model,
        "fallback_api_key_id": None,
        "fallback_api_key": credential_state(settings.openai_api_key),
        "note": "API key IDs are not configured separately. Full API secrets are never returned."
    }, headers={"Cache-Control":"no-store, no-cache, must-revalidate","Pragma":"no-cache"})
