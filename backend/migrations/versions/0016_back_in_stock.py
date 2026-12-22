"""Add customer back-in-stock subscriptions.

Revision ID: 0016_back_in_stock
Revises: 0015_product_reviews
"""
from alembic import op
import sqlalchemy as sa

revision = "0016_back_in_stock"
down_revision = "0015_product_reviews"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "back_in_stock_subscriptions" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "back_in_stock_subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
            sa.Column("variant_id", sa.Integer(), sa.ForeignKey("product_variants.id", ondelete="CASCADE"), nullable=True),
            sa.Column("email", sa.String(254), nullable=False),
            sa.Column("customer_name", sa.String(180), nullable=False, server_default=""),
            sa.Column("phone", sa.String(30), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="subscribed"),
            sa.Column("notification_attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("notified_at", sa.DateTime(), nullable=True),
            sa.Column("last_error", sa.String(500), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        for column in ("product_id", "variant_id", "email", "status", "created_at"):
            op.create_index("ix_back_in_stock_subscriptions_" + column, "back_in_stock_subscriptions", [column])
        op.create_index(
            "uq_back_in_stock_product_variant_email", "back_in_stock_subscriptions",
            ["product_id", sa.text("COALESCE(variant_id, 0)"), sa.text("lower(email)")], unique=True,
        )


def downgrade():
    bind = op.get_bind()
    if "back_in_stock_subscriptions" in sa.inspect(bind).get_table_names():
        op.drop_table("back_in_stock_subscriptions")
