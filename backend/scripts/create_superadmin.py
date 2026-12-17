"""One-time bootstrap utility for the first VKT Super Admin.

Run from backend after setting DATABASE_URL, SUPERADMIN_NAME, SUPERADMIN_EMAIL,
and SUPERADMIN_PASSWORD. Prefer Alembic migrations before production use.
"""
import os
from sqlalchemy import select
from app.db import Base, engine, SessionLocal
from app import models, models_platform  # noqa: F401
from app.models_platform import User
from app.security import hash_password

name = os.environ["SUPERADMIN_NAME"].strip()
email = os.environ["SUPERADMIN_EMAIL"].strip().lower()
password = os.environ["SUPERADMIN_PASSWORD"]
if len(password) < 12:
    raise SystemExit("SUPERADMIN_PASSWORD must contain at least 12 characters")

Base.metadata.create_all(bind=engine)
with SessionLocal() as db:
    existing = db.scalar(select(User).where(User.role == "super_admin"))
    if existing:
        raise SystemExit("A Super Admin already exists; refusing to create another via bootstrap.")
    if db.scalar(select(User).where(User.email == email)):
        raise SystemExit("This email already belongs to an account.")
    user = User(full_name=name, email=email, password_hash=hash_password(password),
                role="super_admin", is_active=True)
    db.add(user)
    db.commit()
    print(f"Created initial Super Admin account: {email}")
