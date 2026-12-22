"""Add moderated verified-purchase product reviews.

Revision ID: 0015_product_reviews
Revises: 0014_payment_refunds
"""
from alembic import op
import sqlalchemy as sa

revision = "0015_product_reviews"
down_revision = "0014_payment_refunds"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "product_reviews" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "product_reviews",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
            sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("rating", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(140), nullable=False, server_default=""),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("admin_note", sa.String(500), nullable=False, server_default=""),
            sa.Column("moderated_by", sa.Integer(), nullable=True),
            sa.Column("moderated_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("customer_id", "product_id", name="uq_product_review_customer_product"),
        )
        op.create_index("ix_product_reviews_product_id", "product_reviews", ["product_id"])
        op.create_index("ix_product_reviews_customer_id", "product_reviews", ["customer_id"])
        op.create_index("ix_product_reviews_order_id", "product_reviews", ["order_id"])
        op.create_index("ix_product_reviews_status", "product_reviews", ["status"])
        op.create_index("ix_product_reviews_created_at", "product_reviews", ["created_at"])


def downgrade():
    bind = op.get_bind()
    if "product_reviews" in sa.inspect(bind).get_table_names():
        op.drop_table("product_reviews")
