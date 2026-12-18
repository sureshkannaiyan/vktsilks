"""Create short-lived email OTP challenges.

Revision ID: 0005_email_otps
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_email_otps"
down_revision = "0004_customer_segments"
branch_labels = None
depends_on = None

def upgrade():
    if sa.inspect(op.get_bind()).has_table("email_otps"):
        return
    op.create_table(
        "email_otps",
        sa.Column("id",sa.Integer(),primary_key=True),
        sa.Column("email",sa.String(254),nullable=False),
        sa.Column("purpose",sa.String(24),nullable=False),
        sa.Column("otp_digest",sa.String(64),nullable=False),
        sa.Column("attempts",sa.Integer(),nullable=False,server_default="0"),
        sa.Column("expires_at",sa.DateTime(),nullable=False),
        sa.Column("consumed_at",sa.DateTime(),nullable=True),
        sa.Column("created_at",sa.DateTime(),nullable=False),
        sa.Column("request_fingerprint",sa.String(64),nullable=True),
    )
    op.create_index("ix_email_otps_email","email_otps",["email"])
    op.create_index("ix_email_otps_purpose","email_otps",["purpose"])
    op.create_index("ix_email_otps_expires_at","email_otps",["expires_at"])
    op.create_index("ix_email_otps_created_at","email_otps",["created_at"])

def downgrade():
    op.drop_index("ix_email_otps_created_at",table_name="email_otps")
    op.drop_index("ix_email_otps_expires_at",table_name="email_otps")
    op.drop_index("ix_email_otps_purpose",table_name="email_otps")
    op.drop_index("ix_email_otps_email",table_name="email_otps")
    op.drop_table("email_otps")
