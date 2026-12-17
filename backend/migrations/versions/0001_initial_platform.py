"""Create initial VKT platform schema.

Revision ID: 0001_initial_platform
"""
from alembic import op
from app.db import Base
from app import models, models_platform  # noqa: F401

revision = "0001_initial_platform"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    Base.metadata.create_all(bind=op.get_bind())


def downgrade():
    Base.metadata.drop_all(bind=op.get_bind())
