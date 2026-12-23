from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from .config import settings

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

# Isolated connection pool for the public GPT catalogue. Production must use
# a dedicated PostgreSQL role with column-level SELECT grants only.
chatbot_engine = create_engine(settings.chatbot_database_url, pool_pre_ping=True) if settings.chatbot_database_url else None
ChatbotSessionLocal = sessionmaker(bind=chatbot_engine, autoflush=False, autocommit=False) if chatbot_engine else None

def get_chatbot_db():
    if ChatbotSessionLocal is None:
        raise RuntimeError("CHATBOT_DATABASE_URL is not configured.")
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
