"""Allow pseudonymous visitor activity and link it to customer CRM profiles.

Revision ID: 0003_customer_activity_sessions
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_customer_activity_sessions"
down_revision = "0002_inventory_reservations"
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"]: column for column in inspector.get_columns("customer_activities")}
    if "session_hash" not in columns:
        op.add_column("customer_activities", sa.Column("session_hash", sa.String(length=64), nullable=True))
    if "customer_id" in columns and not columns["customer_id"].get("nullable", True):
        with op.batch_alter_table("customer_activities") as batch:
            batch.alter_column("customer_id", existing_type=sa.Integer(), nullable=True)
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("customer_activities")}
    if "ix_customer_activities_session_hash" not in indexes:
        op.create_index("ix_customer_activities_session_hash", "customer_activities", ["session_hash"])

def downgrade():
    op.drop_index("ix_customer_activities_session_hash", table_name="customer_activities")
    op.drop_column("customer_activities", "session_hash")
    # Keep customer_id nullable: anonymous events may already exist.
