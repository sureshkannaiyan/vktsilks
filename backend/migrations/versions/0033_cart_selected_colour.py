"""Persist selected colour on cart lines for variant-aware checkout.

Revision ID: 0033_cart_selected_colour
Revises: 0032_product_colour_options
"""
from alembic import op
import sqlalchemy as sa

revision = "0033_cart_selected_colour"
down_revision = "0032_product_colour_options"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("cart_items") as batch_op:
        batch_op.add_column(sa.Column("selected_colour", sa.String(length=100), nullable=False, server_default=""))
        batch_op.drop_constraint("uq_cart_product_variant", type_="unique")
        batch_op.create_unique_constraint(
            "uq_cart_product_variant_colour",
            ["cart_id", "product_id", "variant_id", "selected_colour"],
        )


def downgrade():
    with op.batch_alter_table("cart_items") as batch_op:
        batch_op.drop_constraint("uq_cart_product_variant_colour", type_="unique")
        batch_op.create_unique_constraint(
            "uq_cart_product_variant", ["cart_id", "product_id", "variant_id"]
        )
        batch_op.drop_column("selected_colour")
