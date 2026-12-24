"""Add configurable delivery fee to each product.

Revision ID: 0022_product_delivery_fee
Revises: 0021_tryon_garment_reference
"""
from alembic import op
import sqlalchemy as sa

revision = "0022_product_delivery_fee"
down_revision = "0021_tryon_garment_reference"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
    if "delivery_fee" not in columns:
        op.add_column("products", sa.Column("delivery_fee", sa.Numeric(12, 2), nullable=False, server_default="0"))


def downgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
    if "delivery_fee" in columns:
        op.drop_column("products", "delivery_fee")
