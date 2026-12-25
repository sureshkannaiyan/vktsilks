"""Require a GST percentage on every product.

Revision ID: 0026_mandatory_product_gst
Revises: 0025_product_gst
"""
from alembic import op
import sqlalchemy as sa

revision = "0026_mandatory_product_gst"
down_revision = "0025_product_gst"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("products")}
    if "gst_percentage" not in columns:
        op.add_column(
            "products",
            sa.Column("gst_percentage", sa.Numeric(5, 2), nullable=False, server_default="0"),
        )
        return

    op.execute("UPDATE products SET gst_percentage = 0 WHERE gst_percentage IS NULL")
    with op.batch_alter_table("products") as batch:
        batch.alter_column(
            "gst_percentage",
            existing_type=sa.Numeric(5, 2),
            nullable=False,
            server_default="0",
        )


def downgrade():
    with op.batch_alter_table("products") as batch:
        batch.alter_column(
            "gst_percentage",
            existing_type=sa.Numeric(5, 2),
            nullable=True,
            server_default=None,
        )
