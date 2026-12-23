"""Add retail, wholesale and bulk discount pricing to products and order lines.

Revision ID: 0018_retail_wholesale_pricing
Revises: 0017_coupons
"""
from alembic import op
import sqlalchemy as sa

revision = "0018_retail_wholesale_pricing"
down_revision = "0017_coupons"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
    additions = [
        ("retail_price", sa.Numeric(12, 2), True, None),
        ("wholesale_price", sa.Numeric(12, 2), True, None),
        ("retail_min_order_qty", sa.Integer(), False, "1"),
        ("wholesale_min_order_qty", sa.Integer(), False, "1"),
        ("bulk_min_quantity", sa.Integer(), False, "0"),
        ("bulk_discount_type", sa.String(20), True, None),
        ("bulk_discount_value", sa.Numeric(12, 2), True, None),
    ]
    for name, kind, nullable, default in additions:
        if name not in columns:
            op.add_column("products", sa.Column(name, kind, nullable=nullable, server_default=default))
    cart_columns = {column["name"] for column in sa.inspect(bind).get_columns("cart_items")}
    if "pricing_mode" not in cart_columns:
        op.add_column("cart_items", sa.Column("pricing_mode", sa.String(20), nullable=False, server_default="retail"))
    order_columns = {column["name"] for column in sa.inspect(bind).get_columns("order_items")}
    if "pricing_mode" not in order_columns:
        op.add_column("order_items", sa.Column("pricing_mode", sa.String(20), nullable=False, server_default="retail"))


def downgrade():
    bind = op.get_bind()
    for table in ("order_items", "cart_items", "products"):
        columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
        names = (["pricing_mode"] if table != "products" else [
            "bulk_discount_value", "bulk_discount_type", "bulk_min_quantity",
            "wholesale_min_order_qty", "retail_min_order_qty", "wholesale_price", "retail_price",
        ])
        for name in names:
            if name in columns:
                op.drop_column(table, name)
