"""Create encrypted outbound email archive."""
from alembic import op
import sqlalchemy as sa

revision = "0006_outbound_emails"
down_revision = "0005_email_otps"
branch_labels = None
depends_on = None

def upgrade():
    if sa.inspect(op.get_bind()).has_table("outbound_emails"):
        return
    op.create_table(
        "outbound_emails",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dedupe_key", sa.String(180), nullable=True),
        sa.Column("message_id", sa.String(255), nullable=False),
        sa.Column("recipient", sa.String(254), nullable=False),
        sa.Column("subject", sa.String(998), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("smtp_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("imap_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("encrypted_message", sa.Text(), nullable=False),
        sa.Column("related_order_id", sa.Integer(), nullable=True),
        sa.Column("related_customer_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("imap_saved_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_outbound_emails_dedupe_key", "outbound_emails", ["dedupe_key"], unique=True)
    op.create_index("ix_outbound_emails_message_id", "outbound_emails", ["message_id"], unique=True)
    for col in ("recipient", "category", "status", "related_order_id", "related_customer_id", "created_at"):
        op.create_index(f"ix_outbound_emails_{col}", "outbound_emails", [col])

def downgrade():
    op.drop_table("outbound_emails")
