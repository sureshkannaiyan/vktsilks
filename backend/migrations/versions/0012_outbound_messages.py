"""Add outbound multichannel message audit log.
Revision ID: 0012_outbound_messages
Revises: 0011_outbound_sms
"""
from alembic import op
import sqlalchemy as sa
revision="0012_outbound_messages"
down_revision="0011_outbound_sms"
branch_labels=None
depends_on=None
def upgrade():
    bind=op.get_bind()
    if "outbound_messages" not in sa.inspect(bind).get_table_names():
        op.create_table("outbound_messages",
            sa.Column("id",sa.Integer(),primary_key=True),
            sa.Column("channel",sa.String(20),nullable=False),
            sa.Column("recipient",sa.String(254),nullable=False),
            sa.Column("subject",sa.String(998),nullable=False,server_default=""),
            sa.Column("template_id",sa.String(120),nullable=False,server_default=""),
            sa.Column("status",sa.String(32),nullable=False,server_default="queued"),
            sa.Column("provider_request_id",sa.String(160),nullable=False,server_default=""),
            sa.Column("error_message",sa.String(500),nullable=False,server_default=""),
            sa.Column("created_by",sa.Integer(),nullable=True),
            sa.Column("created_at",sa.DateTime(),nullable=False))
        for col in ("channel","recipient","status","created_at"):
            op.create_index(f"ix_outbound_messages_{col}","outbound_messages",[col])
def downgrade():
    bind=op.get_bind()
    if "outbound_messages" in sa.inspect(bind).get_table_names():
        op.drop_table("outbound_messages")
