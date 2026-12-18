from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app import models, models_platform  # noqa: F401
from app.models import Product
from app.models_platform import Campaign, CampaignProduct, CampaignCategory
from app.services.pricing import quote_product_prices


def make_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine


def test_campaign_price_is_applied_without_mutating_catalogue_price():
    engine = make_db()
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-001", slug="silk-saree-001", name="Silk Saree",
            category="Silk Sarees", description="", price=Decimal("1000.00"),
            stock_quantity=5, is_active=True,
        )
        db.add(product)
        db.flush()
        campaign = Campaign(
            name="Hour offer", discount_type="percentage",
            discount_value=Decimal("10"), starts_at=now-timedelta(minutes=5),
            ends_at=now+timedelta(minutes=30), priority=10, status="active",
            apply_to_all=True,
        )
        db.add(campaign)
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.base_price == Decimal("1000.00")
        assert quote.discount_amount == Decimal("100.00")
        assert quote.final_price == Decimal("900.00")
        assert product.price == Decimal("1000.00")
    engine.dispose()


def test_only_highest_priority_eligible_campaign_is_applied():
    engine = make_db()
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-002", slug="cotton-saree-002", name="Cotton Saree",
            category="Cotton Sarees", description="", price=Decimal("500.00"),
            stock_quantity=2, is_active=True,
        )
        db.add(product)
        db.flush()
        later_priority = Campaign(
            name="Ten percent", discount_type="percentage",
            discount_value=Decimal("10"), starts_at=now-timedelta(minutes=1),
            ends_at=now+timedelta(hours=1), priority=20, status="active",
            apply_to_all=True,
        )
        winning = Campaign(
            name="Fixed 50", discount_type="fixed",
            discount_value=Decimal("50"), starts_at=now-timedelta(minutes=1),
            ends_at=now+timedelta(hours=1), priority=5, status="active",
            apply_to_all=False,
        )
        db.add_all([later_priority, winning])
        db.flush()
        db.add(CampaignCategory(campaign_id=winning.id, category="Cotton Sarees"))
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.campaign_name == "Fixed 50"
        assert quote.final_price == Decimal("450.00")
    engine.dispose()


def test_campaign_never_discounts_below_zero_and_honours_maximum():
    engine = make_db()
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-003", slug="towel-003", name="Cotton Towel",
            category="Towels", description="", price=Decimal("100.00"),
            stock_quantity=10, is_active=True,
        )
        db.add(product)
        db.flush()
        campaign = Campaign(
            name="Capped offer", discount_type="fixed",
            discount_value=Decimal("80"), max_discount_amount=Decimal("25"),
            starts_at=now-timedelta(minutes=1), ends_at=now+timedelta(hours=1),
            priority=1, status="active", apply_to_all=True,
        )
        db.add(campaign)
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.discount_amount == Decimal("25.00")
        assert quote.final_price == Decimal("75.00")
    engine.dispose()



def test_hourly_campaign_applies_inside_daily_window_in_ist():
    engine = make_db()
    # 2026-12-18 is Friday. 04:30 UTC = 10:00 IST.
    now = datetime(2026, 12, 18, 4, 30, tzinfo=timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-H01", slug="hourly-silk-001", name="Hourly Silk Saree",
            category="Silk Sarees", description="", price=Decimal("2000.00"),
            stock_quantity=3, is_active=True,
        )
        db.add(product)
        db.flush()
        campaign = Campaign(
            name="Friday morning offer", discount_type="percentage",
            discount_value=Decimal("15"), starts_at=now-timedelta(hours=1),
            ends_at=now+timedelta(hours=1), priority=1, status="active",
            apply_to_all=True, campaign_type="hourly",
            daily_start_time="09:00", daily_end_time="11:00", weekdays=[4],
        )
        db.add(campaign)
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.campaign_id == campaign.id
        assert quote.final_price == Decimal("1700.00")
    engine.dispose()


def test_hourly_campaign_is_not_applied_outside_daily_window():
    engine = make_db()
    # 06:30 UTC = 12:00 IST, after the 11:00 IST end.
    now = datetime(2026, 12, 18, 6, 30, tzinfo=timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-H02", slug="hourly-cotton-001", name="Hourly Cotton Saree",
            category="Cotton Sarees", description="", price=Decimal("1000.00"),
            stock_quantity=3, is_active=True,
        )
        db.add(product)
        db.flush()
        db.add(Campaign(
            name="Friday morning offer", discount_type="percentage",
            discount_value=Decimal("15"), starts_at=now-timedelta(hours=1),
            ends_at=now+timedelta(hours=1), priority=1, status="active",
            apply_to_all=True, campaign_type="hourly",
            daily_start_time="09:00", daily_end_time="11:00", weekdays=[4],
        ))
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.campaign_id is None
        assert quote.final_price == Decimal("1000.00")
    engine.dispose()


def test_hourly_campaign_respects_selected_weekdays():
    engine = make_db()
    # 2026-12-18 is Friday (4); campaign is enabled only Monday (0).
    now = datetime(2026, 12, 18, 4, 30, tzinfo=timezone.utc)
    with Session(engine) as db:
        product = Product(
            sku="VKT-H03", slug="hourly-weekday-001", name="Weekday Saree",
            category="Silk Sarees", description="", price=Decimal("1500.00"),
            stock_quantity=3, is_active=True,
        )
        db.add(product)
        db.flush()
        db.add(Campaign(
            name="Monday offer", discount_type="fixed",
            discount_value=Decimal("100"), starts_at=now-timedelta(hours=1),
            ends_at=now+timedelta(hours=1), priority=1, status="active",
            apply_to_all=True, campaign_type="hourly",
            daily_start_time="09:00", daily_end_time="11:00", weekdays=[0],
        ))
        db.commit()
        quote = quote_product_prices(db, [product], now)[product.id]
        assert quote.campaign_id is None
        assert quote.final_price == Decimal("1500.00")
    engine.dispose()
