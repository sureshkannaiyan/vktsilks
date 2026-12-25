"""Add product GST rates and immutable order tax snapshots.

Revision ID: 0025_product_gst
Revises: 0024_tryon_creator
"""
from alembic import op
import sqlalchemy as sa

revision = "0025_product_gst"
down_revision = "0024_tryon_creator"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    product_columns = {item["name"] for item in sa.inspect(bind).get_columns("products")}
    if "gst_percentage" not in product_columns:
        op.add_column("products", sa.Column("gst_percentage", sa.Numeric(5, 2), nullable=True))

    order_columns = {item["name"] for item in sa.inspect(bind).get_columns("orders")}
    if "tax_total" not in order_columns:
        op.add_column("orders", sa.Column("tax_total", sa.Numeric(12, 2), nullable=False, server_default="0"))

    item_columns = {item["name"] for item in sa.inspect(bind).get_columns("order_items")}
    if "gst_percentage" not in item_columns:
        op.add_column("order_items", sa.Column("gst_percentage", sa.Numeric(5, 2), nullable=True))
    if "gst_amount" not in item_columns:
        op.add_column("order_items", sa.Column("gst_amount", sa.Numeric(12, 2), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("order_items", "gst_amount")
    op.drop_column("order_items", "gst_percentage")
    op.drop_column("orders", "tax_total")
    op.drop_column("products", "gst_percentage")
