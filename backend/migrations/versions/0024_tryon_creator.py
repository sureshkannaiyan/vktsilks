"""Track the administrator who initiated a Virtual Try-On job.

Revision ID: 0024_tryon_creator
Revises: 0023_product_categories
"""
from alembic import op
import sqlalchemy as sa

revision = "0024_tryon_creator"
down_revision = "0023_product_categories"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in sa.inspect(bind).get_columns("tryon_jobs")}
    if "created_by_user_id" not in columns:
        op.add_column("tryon_jobs", sa.Column("created_by_user_id", sa.Integer(), nullable=True))
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("tryon_jobs")}
    if "ix_tryon_jobs_created_by_user_id" not in indexes:
        op.create_index("ix_tryon_jobs_created_by_user_id", "tryon_jobs", ["created_by_user_id"], unique=False)


def downgrade():
    op.drop_index("ix_tryon_jobs_created_by_user_id", table_name="tryon_jobs")
    op.drop_column("tryon_jobs", "created_by_user_id")
