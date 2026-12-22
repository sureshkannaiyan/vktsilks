"""Add checkout coupon codes and redemption tracking.

Revision ID: 0017_coupons
Revises: 0016_back_in_stock
"""
from alembic import op
import sqlalchemy as sa

revision = "0017_coupons"
down_revision = "0016_back_in_stock"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "coupons" not in tables:
        op.create_table(
            "coupons",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("code", sa.String(40), nullable=False),
            sa.Column("description", sa.String(300), nullable=False, server_default=""),
            sa.Column("discount_type", sa.String(20), nullable=False),
            sa.Column("discount_value", sa.Numeric(12, 2), nullable=False),
            sa.Column("minimum_order_amount", sa.Numeric(12, 2), nullable=False, server_default="0"),
            sa.Column("max_discount_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("starts_at", sa.DateTime(), nullable=False),
            sa.Column("ends_at", sa.DateTime(), nullable=False),
            sa.Column("usage_limit", sa.Integer(), nullable=True),
            sa.Column("per_customer_limit", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("code", name="uq_coupons_code"),
        )
        op.create_index("ix_coupons_code", "coupons", ["code"])
        op.create_index("ix_coupons_starts_at", "coupons", ["starts_at"])
        op.create_index("ix_coupons_ends_at", "coupons", ["ends_at"])
        op.create_index("ix_coupons_is_active", "coupons", ["is_active"])
    if "coupon_redemptions" not in tables:
        op.create_table(
            "coupon_redemptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("coupon_id", sa.Integer(), sa.ForeignKey("coupons.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="RESTRICT"), nullable=False),
            sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("order_id", name="uq_coupon_redemption_order"),
        )
        for column in ("coupon_id", "order_id", "customer_id", "created_at"):
            op.create_index("ix_coupon_redemptions_" + column, "coupon_redemptions", [column])
    order_columns = {column["name"] for column in sa.inspect(bind).get_columns("orders")}
    if "coupon_code" not in order_columns:
        op.add_column("orders", sa.Column("coupon_code", sa.String(40), nullable=True))
        op.create_index("ix_orders_coupon_code", "orders", ["coupon_code"])
    if "coupon_discount" not in order_columns:
        op.add_column("orders", sa.Column("coupon_discount", sa.Numeric(12, 2), nullable=False, server_default="0"))


def downgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "orders" in tables:
        columns = {column["name"] for column in sa.inspect(bind).get_columns("orders")}
        if "coupon_code" in columns:
            op.drop_index("ix_orders_coupon_code", table_name="orders")
            op.drop_column("orders", "coupon_code")
        if "coupon_discount" in columns:
            op.drop_column("orders", "coupon_discount")
    if "coupon_redemptions" in tables:
        op.drop_table("coupon_redemptions")
    if "coupons" in tables:
        op.drop_table("coupons")
