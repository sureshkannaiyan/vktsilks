"""Persist the selected variant label for reliable checkout display.

Revision ID: 0034_cart_selected_variant_label
Revises: 0033_cart_selected_colour
"""
from alembic import op
import sqlalchemy as sa

revision = "0034_cart_selected_variant_label"
down_revision = "0033_cart_selected_colour"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("cart_items")}
    if "selected_variant_label" not in columns:
        with op.batch_alter_table("cart_items") as batch_op:
            batch_op.add_column(
                sa.Column("selected_variant_label", sa.String(length=180), nullable=False, server_default="")
            )


def downgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("cart_items")}
    if "selected_variant_label" in columns:
        with op.batch_alter_table("cart_items") as batch_op:
            batch_op.drop_column("selected_variant_label")
