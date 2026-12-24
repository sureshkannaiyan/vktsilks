from sqlalchemy import create_engine
from fastapi import HTTPException
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from .config import settings

if not settings.database_url:
    raise RuntimeError("DATABASE_URL must be configured with a PostgreSQL connection URL.")
if not settings.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
    raise RuntimeError("VKT requires PostgreSQL. SQLite database URLs are not supported.")

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

# Isolated connection pool for the public GPT catalogue. Production must use
# a dedicated PostgreSQL role with column-level SELECT grants only.
chatbot_engine = create_engine(settings.chatbot_database_url, pool_pre_ping=True) if settings.chatbot_database_url else None
ChatbotSessionLocal = sessionmaker(bind=chatbot_engine, autoflush=False, autocommit=False) if chatbot_engine else None

def get_chatbot_db():
    if ChatbotSessionLocal is None:
        raise HTTPException(status_code=503, detail="The VKT assistant is temporarily unavailable while its read-only database account is being configured.")
    db = ChatbotSessionLocal()
    try:
        yield db
    finally:
        db.close()

class Base(DeclarativeBase):
    pass

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
