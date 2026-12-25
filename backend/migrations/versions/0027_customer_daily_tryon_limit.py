"""Add per-customer daily Virtual Try-On limits.

Revision ID: 0027_customer_daily_tryon_limit
Revises: 0026_mandatory_product_gst
"""
from alembic import op
import sqlalchemy as sa

revision = "0027_customer_daily_tryon_limit"
down_revision = "0026_mandatory_product_gst"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("customers")}
    if "daily_tryon_limit" not in columns:
        op.add_column(
            "customers",
            sa.Column("daily_tryon_limit", sa.Integer(), nullable=True),
        )


def downgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("customers")}
    if "daily_tryon_limit" in columns:
        op.drop_column("customers", "daily_tryon_limit")
