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
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # The legacy initial migration uses Base.metadata.create_all(). Since the
    # new ORM model is now part of that metadata, a fresh CI database may
    # already contain this table before Alembic reaches this revision.
    if not inspector.has_table("product_colour_media"):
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

    inspector = sa.inspect(bind)
    if not inspector.has_index("product_colour_media", "ix_product_colour_media_product_id"):
        op.create_index(
            "ix_product_colour_media_product_id",
            "product_colour_media",
            ["product_id"],
        )
    if not inspector.has_index("product_colour_media", "ix_product_colour_media_colour"):
        op.create_index(
            "ix_product_colour_media_colour",
            "product_colour_media",
            ["colour"],
        )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_index("product_colour_media", "ix_product_colour_media_colour"):
        op.drop_index("ix_product_colour_media_colour", table_name="product_colour_media")
    if inspector.has_index("product_colour_media", "ix_product_colour_media_product_id"):
        op.drop_index("ix_product_colour_media_product_id", table_name="product_colour_media")
    if inspector.has_table("product_colour_media"):
        op.drop_table("product_colour_media")
