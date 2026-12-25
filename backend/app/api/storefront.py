from datetime import datetime, timezone
import json
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..db import get_db
from ..models_platform import SiteSetting, HomepageSection

router = APIRouter(prefix="/storefront", tags=["storefront"])


@router.get("/settings")
def public_site_settings(db: Session = Depends(get_db)):
    """Return only explicitly public brand settings; secrets must never be stored here."""
    rows = db.scalars(select(SiteSetting).where(SiteSetting.key.in_([
        "business_name", "logo_path", "favicon_path", "brand_primary",
        "brand_secondary", "contact_phone", "contact_email", "social_links",
    ]))).all()
    return {row.key: row.value for row in rows}


@router.get("/homepage")
def public_homepage(db: Session = Depends(get_db)):
    active_key = None
    active_expires_at = None
    schedule_setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_seasonal_schedule"))
    if schedule_setting and schedule_setting.value:
        try:
            schedule = json.loads(schedule_setting.value)
            from zoneinfo import ZoneInfo
            local_now = datetime.now(ZoneInfo(schedule.get("timezone") or "Asia/Kolkata"))
            if schedule.get("schedule_type") == "weekly":
                start_time = datetime.strptime(schedule["daily_start_time"], "%H:%M").time()
                end_time = datetime.strptime(schedule["daily_end_time"], "%H:%M").time()
                if ((local_now.weekday() + 1) % 7) in schedule.get("weekdays", []) and start_time < end_time and start_time <= local_now.time().replace(tzinfo=None) < end_time:
                    active_key = schedule["section_key"]
                    active_expires_at = datetime.combine(local_now.date(), end_time, tzinfo=local_now.tzinfo).astimezone(timezone.utc).isoformat()
            else:
                starts = datetime.fromisoformat(schedule["starts_at"])
                ends = datetime.fromisoformat(schedule["ends_at"])
                if starts.tzinfo is None:
                    starts = starts.replace(tzinfo=timezone.utc)
                if ends.tzinfo is None:
                    ends = ends.replace(tzinfo=timezone.utc)
                if starts <= datetime.now(timezone.utc) < ends:
                    active_key = schedule["section_key"]
                    active_expires_at = ends.astimezone(timezone.utc).isoformat()
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            active_key = None
    stmt = select(HomepageSection).where(
        HomepageSection.is_visible.is_(True), HomepageSection.is_published.is_(True)
    )
    stmt = stmt.where((HomepageSection.section_type != "custom_html") | (HomepageSection.section_key == active_key))
    sections = db.scalars(stmt.order_by(HomepageSection.sort_order.asc(), HomepageSection.id.asc())).all()
    return [{
        "section_key": section.section_key,
        "title": section.title,
        "section_type": section.section_type,
        "section_data": section.section_data,
        "image_path": section.image_path,
        "sort_order": section.sort_order,
        "popup_expires_at": active_expires_at if section.section_type == "custom_html" else None,
    } for section in sections]
