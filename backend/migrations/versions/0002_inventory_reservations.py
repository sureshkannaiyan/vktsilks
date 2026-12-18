"""Create expiring inventory reservations for online checkout.

Revision ID: 0002_inventory_reservations
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_inventory_reservations"
down_revision = "0001_initial_platform"
branch_labels = None
depends_on = None


def upgrade():
    # The initial migration uses Base.metadata.create_all; on a fresh database
    # that may already create this newly-added model. Existing installations
    # that have already applied 0001 still need the table created here.
    if sa.inspect(op.get_bind()).has_table("inventory_reservations"):
        return
    op.create_table(
        "inventory_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("variant_id", sa.Integer(), sa.ForeignKey("product_variants.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="reserved"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("released_at", sa.DateTime(), nullable=True),
        sa.Column("committed_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_inventory_reservations_order_id", "inventory_reservations", ["order_id"])
    op.create_index("ix_inventory_reservations_product_id", "inventory_reservations", ["product_id"])
    op.create_index("ix_inventory_reservations_variant_id", "inventory_reservations", ["variant_id"])
    op.create_index("ix_inventory_reservations_status", "inventory_reservations", ["status"])
    op.create_index("ix_inventory_reservations_expires_at", "inventory_reservations", ["expires_at"])


def downgrade():
    op.drop_table("inventory_reservations")
