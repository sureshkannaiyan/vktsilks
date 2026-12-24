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
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # Some test/bootstrap paths create ORM metadata before Alembic runs.
    # Keep this migration safe in that case while still creating the table
    # on normal production upgrades.
    if not inspector.has_table("product_categories"):
        op.create_table(
            "product_categories",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(length=100), nullable=False, unique=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes("product_categories")}
    if "ix_product_categories_name" not in indexes:
        op.create_index("ix_product_categories_name", "product_categories", ["name"], unique=True)
    # Backfill legacy product categories without relying on dialect-specific
    # INSERT ... ON CONFLICT syntax.
    existing = set(bind.execute(sa.text("SELECT name FROM product_categories")).scalars())
    legacy = bind.execute(sa.text("""
        SELECT DISTINCT category FROM products
        WHERE category IS NOT NULL AND TRIM(category) <> ''
    """)).scalars()
    for raw_name in legacy:
        name = " ".join(raw_name.strip().split())
        if name and name.casefold() not in {value.casefold() for value in existing}:
            bind.execute(
                sa.text("INSERT INTO product_categories (name, created_at) VALUES (:name, CURRENT_TIMESTAMP)"),
                {"name": name},
            )
            existing.add(name)


def downgrade():
    op.drop_index("ix_product_categories_name", table_name="product_categories")
    op.drop_table("product_categories")
