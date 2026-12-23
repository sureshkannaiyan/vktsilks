"""Support customer-supplied garment reference images for Virtual Try-On.

Revision ID: 0021_tryon_garment_reference
Revises: 0020_chat_interactions
"""
from alembic import op
import sqlalchemy as sa

revision = "0021_tryon_garment_reference"
down_revision = "0020_chat_interactions"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("tryon_jobs")}
    if "garment_image_path" not in columns:
        op.add_column("tryon_jobs", sa.Column("garment_image_path", sa.String(length=500), nullable=True))
    if "garment_name" not in columns:
        op.add_column("tryon_jobs", sa.Column("garment_name", sa.String(length=180), nullable=True))
    product_id = next((column for column in sa.inspect(bind).get_columns("tryon_jobs") if column["name"] == "product_id"), None)
    if product_id and product_id.get("nullable") is False:
        with op.batch_alter_table("tryon_jobs") as batch:
            batch.alter_column("product_id", existing_type=sa.Integer(), nullable=True)


def downgrade():
    with op.batch_alter_table("tryon_jobs") as batch:
        batch.alter_column("product_id", existing_type=sa.Integer(), nullable=False)
        batch.drop_column("garment_name")
        batch.drop_column("garment_image_path")
