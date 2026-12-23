"""Persist per-unit bulk discount snapshots for accurate offer analytics.

Revision ID: 0019_order_bulk_discount
Revises: 0018_retail_wholesale_pricing
"""
from alembic import op
import sqlalchemy as sa

revision = "0019_order_bulk_discount"
down_revision = "0018_retail_wholesale_pricing"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("order_items")}
    if "bulk_discount_amount" not in columns:
        op.add_column("order_items", sa.Column(
            "bulk_discount_amount", sa.Numeric(12, 2), nullable=False, server_default="0"
        ))


def downgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("order_items")}
    if "bulk_discount_amount" in columns:
        op.drop_column("order_items", "bulk_discount_amount")
