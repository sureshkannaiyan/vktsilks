"""Add optional customer GSTIN to orders.

Revision ID: 0025_order_gst_number
Revises: 0024_tryon_creator
"""
from alembic import op
import sqlalchemy as sa

revision = "0025_order_gst_number"
down_revision = "0024_tryon_creator"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("orders")}
    if "gst_number" not in columns:
        op.add_column("orders", sa.Column("gst_number", sa.String(length=15), nullable=True))


def downgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("orders")}
    if "gst_number" in columns:
        op.drop_column("orders", "gst_number")
