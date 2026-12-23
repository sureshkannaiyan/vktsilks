"""Store redacted VKT chatbot interactions for staff review.

Revision ID: 0020_chat_interactions
Revises: 0019_order_bulk_discount
"""
from alembic import op
import sqlalchemy as sa

revision = "0020_chat_interactions"
down_revision = "0019_order_bulk_discount"
branch_labels = None
depends_on = None


def upgrade():
    if "chat_interactions" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "chat_interactions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("conversation_id", sa.String(length=64), nullable=False),
        sa.Column("user_message", sa.Text(), nullable=False),
        sa.Column("assistant_response", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("tool_names", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_chat_interactions_conversation_id", "chat_interactions", ["conversation_id"])
    op.create_index("ix_chat_interactions_created_at", "chat_interactions", ["created_at"])


def downgrade():
    if "chat_interactions" not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.drop_index("ix_chat_interactions_created_at", table_name="chat_interactions")
    op.drop_index("ix_chat_interactions_conversation_id", table_name="chat_interactions")
    op.drop_table("chat_interactions")
