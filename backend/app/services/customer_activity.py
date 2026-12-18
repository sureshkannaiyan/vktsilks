"""Privacy-conscious linking of pseudonymous storefront activity to customer profiles."""
from __future__ import annotations
import hashlib
import re
from sqlalchemy.orm import Session
from ..models_platform import Customer, CustomerActivity

_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{20,100}$")

def hash_session_id(session_id: str | None) -> str | None:
    if not session_id or not _SESSION_ID.fullmatch(session_id):
        return None
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

def link_visitor_activity(db: Session, customer: Customer, session_id: str | None) -> str | None:
    """Attach events from this browser session to a customer without retaining its raw ID."""
    digest = hash_session_id(session_id)
    if digest:
        db.query(CustomerActivity).filter(
            CustomerActivity.session_hash == digest,
            CustomerActivity.customer_id.is_(None),
        ).update({CustomerActivity.customer_id: customer.id}, synchronize_session=False)
    return digest
