"""Reconcile CRM customer, lead, follow-up and audit schema.

Revision ID: 0030_crm_schema_reconcile
Revises: 0029_variant_extra_price
"""
from alembic import op
import sqlalchemy as sa

revision = "0030_crm_schema_reconcile"
down_revision = "0029_variant_extra_price"
branch_labels = None
depends_on = None


def _ensure_customer_columns(bind):
    inspector = sa.inspect(bind)
    if not inspector.has_table("customers"):
        from app.models_platform import Customer
        Customer.__table__.create(bind=bind, checkfirst=True)
        return

    existing = {column["name"] for column in inspector.get_columns("customers")}
    additions = [
        ("user_id", sa.Integer(), True, None),
        ("source", sa.String(30), False, "'website'"),
        ("lifecycle_status", sa.String(30), False, "'new'"),
        ("communication_consent", sa.Boolean(), False, "false"),
        ("consent_updated_at", sa.DateTime(), True, None),
        ("notes", sa.Text(), False, "''"),
        ("updated_at", sa.DateTime(), False, "CURRENT_TIMESTAMP"),
    ]
    for name, column_type, nullable, default in additions:
        if name not in existing:
            column = sa.Column(name, column_type, nullable=nullable)
            if default is not None:
                column.server_default = sa.text(default)
            op.add_column("customers", column)


def upgrade():
    bind = op.get_bind()
    from app.models_platform import AuditEvent, CRMFollowUp, CRMLead

    _ensure_customer_columns(bind)
    # create(checkfirst=True) is intentionally used here: earlier deployments
    # ran the initial create_all migration before the CRM models were introduced.
    CRMLead.__table__.create(bind=bind, checkfirst=True)
    CRMFollowUp.__table__.create(bind=bind, checkfirst=True)
    AuditEvent.__table__.create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    from app.models_platform import AuditEvent, CRMFollowUp, CRMLead

    AuditEvent.__table__.drop(bind=bind, checkfirst=True)
    CRMFollowUp.__table__.drop(bind=bind, checkfirst=True)
    CRMLead.__table__.drop(bind=bind, checkfirst=True)
    # Customer columns are retained on downgrade to avoid deleting customer data.
