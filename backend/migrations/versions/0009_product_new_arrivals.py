"""Add product new-arrival merchandising flag.

Revision ID: 0009_product_new_arrivals
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_product_new_arrivals"
down_revision = "0008_inventory_movements"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "products" in sa.inspect(bind).get_table_names():
        columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
        if "is_new_arrival" not in columns:
            op.add_column("products", sa.Column("is_new_arrival", sa.Boolean(), nullable=False, server_default=sa.false()))
            op.create_index("ix_products_is_new_arrival", "products", ["is_new_arrival"])


def downgrade():
    bind = op.get_bind()
    if "products" in sa.inspect(bind).get_table_names():
        columns = {column["name"] for column in sa.inspect(bind).get_columns("products")}
        if "is_new_arrival" in columns:
            op.drop_index("ix_products_is_new_arrival", table_name="products")
            op.drop_column("products", "is_new_arrival")
