"""Add colour-level inventory for products such as sarees.

Revision ID: 0032_product_colour_options
Revises: 0031_product_colour_media
"""
from alembic import op
import sqlalchemy as sa

revision = "0032_product_colour_options"
down_revision = "0031_product_colour_media"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("product_colour_options"):
        op.create_table(
            "product_colour_options",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
            sa.Column("colour", sa.String(100), nullable=False),
            sa.Column("stock_quantity", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("additional_price", sa.Numeric(12, 2), nullable=False, server_default="0.00"),
        )
    inspector = sa.inspect(bind)
    for name, column in (("ix_product_colour_options_product_id", "product_id"), ("ix_product_colour_options_colour", "colour")):
        if not inspector.has_index("product_colour_options", name):
            op.create_index(name, "product_colour_options", [column])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("product_colour_options"):
        for name in ("ix_product_colour_options_colour", "ix_product_colour_options_product_id"):
            if inspector.has_index("product_colour_options", name):
                op.drop_index(name, table_name="product_colour_options")
        op.drop_table("product_colour_options")
