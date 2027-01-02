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
    # 0001_initial_platform creates the current ORM metadata, so on a fresh
    # database this column may already exist before incremental revisions run.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("cart_items")}
    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("cart_items")
        if constraint.get("name")
    }

    with op.batch_alter_table("cart_items") as batch_op:
        if "selected_colour" not in columns:
            batch_op.add_column(
                sa.Column("selected_colour", sa.String(length=100), nullable=False, server_default="")
            )
        if "uq_cart_product_variant" in unique_constraints:
            batch_op.drop_constraint("uq_cart_product_variant", type_="unique")
        if "uq_cart_product_variant_colour" not in unique_constraints:
            batch_op.create_unique_constraint(
                "uq_cart_product_variant_colour",
                ["cart_id", "product_id", "variant_id", "selected_colour"],
            )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("cart_items")}
    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("cart_items")
        if constraint.get("name")
    }

    with op.batch_alter_table("cart_items") as batch_op:
        if "uq_cart_product_variant_colour" in unique_constraints:
            batch_op.drop_constraint("uq_cart_product_variant_colour", type_="unique")
        if "uq_cart_product_variant" not in unique_constraints:
            batch_op.create_unique_constraint(
                "uq_cart_product_variant", ["cart_id", "product_id", "variant_id"]
            )
        if "selected_colour" in columns:
            batch_op.drop_column("selected_colour")
