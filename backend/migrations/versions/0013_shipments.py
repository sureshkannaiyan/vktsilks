"""Add shipment records and append-only tracking events.

Revision ID: 0013_shipments
Revises: 0012_outbound_messages
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_shipments"
down_revision = "0012_outbound_messages"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "shipments" not in tables:
        op.create_table(
            "shipments",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
            sa.Column("courier_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("awb_number", sa.String(120), nullable=False, server_default=""),
            sa.Column("tracking_url", sa.String(1000), nullable=False, server_default=""),
            sa.Column("status", sa.String(32), nullable=False, server_default="packed"),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("shipped_at", sa.DateTime(), nullable=True),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("order_id", name="uq_shipments_order_id"),
        )
        op.create_index("ix_shipments_order_id", "shipments", ["order_id"])
        op.create_index("ix_shipments_awb_number", "shipments", ["awb_number"])
        op.create_index("ix_shipments_status", "shipments", ["status"])
    tables = set(sa.inspect(bind).get_table_names())
    if "shipment_events" not in tables:
        op.create_table(
            "shipment_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("shipment_id", sa.Integer(), sa.ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("description", sa.String(500), nullable=False, server_default=""),
            sa.Column("location", sa.String(180), nullable=False, server_default=""),
            sa.Column("event_time", sa.DateTime(), nullable=False),
            sa.Column("created_by", sa.Integer(), nullable=True),
        )
        op.create_index("ix_shipment_events_shipment_id", "shipment_events", ["shipment_id"])
        op.create_index("ix_shipment_events_status", "shipment_events", ["status"])
        op.create_index("ix_shipment_events_event_time", "shipment_events", ["event_time"])


def downgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "shipment_events" in tables:
        op.drop_table("shipment_events")
    if "shipments" in tables:
        op.drop_table("shipments")
