"""Add auditable Razorpay payment refunds.

Revision ID: 0014_payment_refunds
Revises: 0013_shipments
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_payment_refunds"
down_revision = "0013_shipments"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "payment_refunds" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "payment_refunds",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id", ondelete="CASCADE"), nullable=False),
            sa.Column("gateway_refund_id", sa.String(120), nullable=True),
            sa.Column("idempotency_key", sa.String(64), nullable=False),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False, server_default="INR"),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("reason", sa.String(500), nullable=False, server_default=""),
            sa.Column("gateway_response", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("requested_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("processed_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("gateway_refund_id", name="uq_payment_refunds_gateway_refund_id"),
            sa.UniqueConstraint("idempotency_key", name="uq_payment_refunds_idempotency_key"),
        )
        op.create_index("ix_payment_refunds_payment_id", "payment_refunds", ["payment_id"])
        op.create_index("ix_payment_refunds_gateway_refund_id", "payment_refunds", ["gateway_refund_id"])
        op.create_index("ix_payment_refunds_status", "payment_refunds", ["status"])


def downgrade():
    bind = op.get_bind()
    if "payment_refunds" in sa.inspect(bind).get_table_names():
        op.drop_table("payment_refunds")
