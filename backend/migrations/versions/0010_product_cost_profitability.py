"""Add product cost tracking, order cost snapshots and operating expenses.

Revision ID: 0010_product_cost_profitability
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_product_cost_profitability"
down_revision = "0009_product_new_arrivals"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "products" in sa.inspect(bind).get_table_names():
        columns = {c["name"] for c in sa.inspect(bind).get_columns("products")}
        if "cost_price" not in columns:
            op.add_column("products", sa.Column("cost_price", sa.Numeric(12, 2), nullable=True))
    if "order_items" in sa.inspect(bind).get_table_names():
        columns = {c["name"] for c in sa.inspect(bind).get_columns("order_items")}
        if "unit_cost_snapshot" not in columns:
            op.add_column("order_items", sa.Column("unit_cost_snapshot", sa.Numeric(12, 2), nullable=True))
    if "operating_expenses" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "operating_expenses",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("expense_date", sa.DateTime(), nullable=False),
            sa.Column("category", sa.String(80), nullable=False),
            sa.Column("description", sa.String(500), nullable=False, server_default=""),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("reference", sa.String(120), nullable=False, server_default=""),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_operating_expenses_expense_date", "operating_expenses", ["expense_date"])
        op.create_index("ix_operating_expenses_category", "operating_expenses", ["category"])


def downgrade():
    op.drop_index("ix_operating_expenses_category", table_name="operating_expenses")
    op.drop_index("ix_operating_expenses_expense_date", table_name="operating_expenses")
    op.drop_table("operating_expenses")
    op.drop_column("order_items", "unit_cost_snapshot")
    op.drop_column("products", "cost_price")
