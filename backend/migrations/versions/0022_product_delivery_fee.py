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
        # Preserve the previously configured site-wide per-item fee as the
        # initial value for existing products; staff can then customise each one.
        setting = bind.execute(sa.text("SELECT value FROM site_settings WHERE key = :key"), {"key": "delivery_fee_per_product"}).scalar()
        try:
            initial_fee = max(sa.Numeric().python_type(setting or "0"), 0)
        except Exception:
            from decimal import Decimal, InvalidOperation
            try:
                initial_fee = max(Decimal(str(setting or "0")), Decimal("0"))
            except (InvalidOperation, TypeError, ValueError):
                initial_fee = Decimal("0.00")
        bind.execute(sa.text("UPDATE products SET delivery_fee = :fee"), {"fee": initial_fee})


def downgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
    if "delivery_fee" in columns:
        op.drop_column("products", "delivery_fee")
