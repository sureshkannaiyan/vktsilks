"""Add outbound MSG91 SMS delivery log.

Revision ID: 0011_outbound_sms
Revises: 0010_product_cost_profitability
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_outbound_sms"
down_revision = "0010_product_cost_profitability"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "outbound_sms" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "outbound_sms",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("dedupe_key", sa.String(180), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("recipient", sa.String(24), nullable=False),
            sa.Column("template_id", sa.String(120), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
            sa.Column("provider_request_id", sa.String(120), nullable=False, server_default=""),
            sa.Column("error_message", sa.String(500), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("dedupe_key", name="uq_outbound_sms_dedupe_key"),
        )
        op.create_index("ix_outbound_sms_order_id", "outbound_sms", ["order_id"])
        op.create_index("ix_outbound_sms_status", "outbound_sms", ["status"])
        op.create_index("ix_outbound_sms_recipient", "outbound_sms", ["recipient"])


def downgrade():
    bind = op.get_bind()
    if "outbound_sms" in sa.inspect(bind).get_table_names():
        op.drop_table("outbound_sms")
