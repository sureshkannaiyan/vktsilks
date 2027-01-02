"""Add colour-specific product image and video media.

Revision ID: 0031_product_colour_media
Revises: 0030_crm_schema_reconcile
"""
from alembic import op
import sqlalchemy as sa

revision = "0031_product_colour_media"
down_revision = "0030_crm_schema_reconcile"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "product_colour_media",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
        sa.Column("colour", sa.String(length=100), nullable=False),
        sa.Column("media_type", sa.String(length=10), nullable=False, server_default="image"),
        sa.Column("media_path", sa.String(length=500), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_product_colour_media_product_id", "product_colour_media", ["product_id"])
    op.create_index("ix_product_colour_media_colour", "product_colour_media", ["colour"])


def downgrade():
    op.drop_index("ix_product_colour_media_colour", table_name="product_colour_media")
    op.drop_index("ix_product_colour_media_product_id", table_name="product_colour_media")
    op.drop_table("product_colour_media")
