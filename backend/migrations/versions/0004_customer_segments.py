"""Add saved customer segmentation rules.

Revision ID: 0004_customer_segments
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_customer_segments"
down_revision = "0003_customer_activity_sessions"
branch_labels = None
depends_on = None

def upgrade():
    if sa.inspect(op.get_bind()).has_table("customer_segments"):
        return
    op.create_table(
        "customer_segments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_customer_segments_name","customer_segments",["name"],unique=True)

def downgrade():
    op.drop_index("ix_customer_segments_name",table_name="customer_segments")
    op.drop_table("customer_segments")
