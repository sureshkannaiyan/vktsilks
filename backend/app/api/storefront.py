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
    permanent_setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_permanent_design_key"))
    legacy_active = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_active_design_key"))
    permanent_key = permanent_setting.value if permanent_setting and permanent_setting.value else (legacy_active.value if legacy_active else None)
    active_key = permanent_key
    schedule_setting = db.scalar(select(SiteSetting).where(SiteSetting.key == "cms_seasonal_schedule"))
    if schedule_setting and schedule_setting.value:
        try:
            schedule = json.loads(schedule_setting.value)
            starts = datetime.fromisoformat(schedule["starts_at"])
            ends = datetime.fromisoformat(schedule["ends_at"])
            now = datetime.now(timezone.utc)
            if starts.tzinfo is None:
                starts = starts.replace(tzinfo=timezone.utc)
            if ends.tzinfo is None:
                ends = ends.replace(tzinfo=timezone.utc)
            if starts <= now < ends:
                active_key = schedule["section_key"]
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            active_key = permanent_key
    stmt = select(HomepageSection).where(
        HomepageSection.is_visible.is_(True), HomepageSection.is_published.is_(True)
    )
    if active_key:
        stmt = stmt.where((HomepageSection.section_type != "custom_html") | (HomepageSection.section_key == active_key))
    sections = db.scalars(stmt.order_by(HomepageSection.sort_order.asc(), HomepageSection.id.asc())).all()
    return [{
        "section_key": section.section_key,
        "title": section.title,
        "section_type": section.section_type,
        "section_data": section.section_data,
        "image_path": section.image_path,
        "sort_order": section.sort_order,
    } for section in sections]
