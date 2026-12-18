"""Add recurring schedule metadata to campaigns.

Revision ID: 0007_hourly_campaigns
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_hourly_campaigns"
down_revision = "0006_outbound_emails"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {c["name"] for c in sa.inspect(bind).get_columns("campaigns")}
    if "campaign_type" not in columns:
        op.add_column("campaigns", sa.Column("campaign_type", sa.String(20), nullable=False, server_default="short_term"))
    if "daily_start_time" not in columns:
        op.add_column("campaigns", sa.Column("daily_start_time", sa.String(5), nullable=True))
    if "daily_end_time" not in columns:
        op.add_column("campaigns", sa.Column("daily_end_time", sa.String(5), nullable=True))
    if "weekdays" not in columns:
        op.add_column("campaigns", sa.Column("weekdays", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("campaigns", "weekdays")
    op.drop_column("campaigns", "daily_end_time")
    op.drop_column("campaigns", "daily_start_time")
    op.drop_column("campaigns", "campaign_type")
