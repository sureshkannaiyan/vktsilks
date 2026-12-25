from decimal import Decimal

import pytest
from app.api.commerce import _gst_amount
from app.api.admin import ProductManageIn


def test_gst_amount_is_calculated_on_discounted_line_price():
    assert _gst_amount(Decimal("1500.00"), Decimal("5")) == Decimal("75.00")


def test_blank_or_zero_gst_adds_no_checkout_tax():
    assert _gst_amount(Decimal("1500.00"), None) == Decimal("0.00")
    assert _gst_amount(Decimal("1500.00"), Decimal("0")) == Decimal("0.00")


def test_gst_rounds_each_product_line_to_paise():
    assert _gst_amount(Decimal("999.99"), Decimal("5")) == Decimal("50.00")


def test_product_gst_rate_is_required_and_limited_to_100_percent():
    with pytest.raises(Exception):
        ProductManageIn(
            sku="VKT-GST-001", slug="vkt-gst-001", name="GST Test Product",
            category="Cotton Sarees", price=Decimal("1000.00"),
        )

    payload = ProductManageIn(
        sku="VKT-GST-002", slug="vkt-gst-002", name="GST Test Product",
        category="Cotton Sarees", price=Decimal("1000.00"),
        gst_percentage=Decimal("5.00"),
    )
    assert payload.gst_percentage == Decimal("5.00")

    zero_rate = ProductManageIn(
        sku="VKT-GST-003", slug="vkt-gst-003", name="Zero GST Product",
        category="Cotton Sarees", price=Decimal("1000.00"),
        gst_percentage=Decimal("0.00"),
    )
    assert zero_rate.gst_percentage == Decimal("0.00")

    with pytest.raises(Exception):
        ProductManageIn(
            sku="VKT-GST-004", slug="vkt-gst-004", name="Invalid GST Product",
            category="Cotton Sarees", price=Decimal("1000.00"),
            gst_percentage=Decimal("101.00"),
        )
