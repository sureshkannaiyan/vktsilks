"""Persist the selected variant surcharge on order items.

Revision ID: 0029_order_item_variant_extra_price
Revises: 0028_global_tryon_limit
"""
from alembic import op
import sqlalchemy as sa

revision = "0029_order_item_variant_extra_price"
down_revision = "0028_global_tryon_limit"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("order_items")}
    if "variant_extra_price" not in columns:
        op.add_column(
            "order_items",
            sa.Column("variant_extra_price", sa.Numeric(12, 2), nullable=False, server_default="0"),
        )


def downgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("order_items")}
    if "variant_extra_price" in columns:
        op.drop_column("order_items", "variant_extra_price")
