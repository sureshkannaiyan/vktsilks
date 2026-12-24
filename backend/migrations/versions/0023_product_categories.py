"""Create persistent product categories independent of products.

Revision ID: 0023_product_categories
Revises: 0022_product_delivery_fee
"""
from alembic import op
import sqlalchemy as sa

revision = "0023_product_categories"
down_revision = "0022_product_delivery_fee"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "product_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_product_categories_name", "product_categories", ["name"], unique=True)
    bind = op.get_bind()
    bind.execute(sa.text("""
        INSERT INTO product_categories (name, created_at)
        SELECT DISTINCT category, CURRENT_TIMESTAMP
        FROM products
        WHERE category IS NOT NULL AND TRIM(category) <> ''
        ON CONFLICT (name) DO NOTHING
    """))


def downgrade():
    op.drop_index("ix_product_categories_name", table_name="product_categories")
    op.drop_table("product_categories")
