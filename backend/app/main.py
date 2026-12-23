from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from .config import settings
from .api import back_in_stock, catalog, tryon, campaigns, storefront, auth, admin, commerce, payments, chatbot, activity, segments, auth_otp, emails, reviews
from . import models, models_platform  # noqa: F401

app = FastAPI(title=settings.app_name, version="0.2.0")
Path(settings.public_media_root).mkdir(parents=True, exist_ok=True)
Path(settings.media_root).mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.public_media_root), name="public-media")
if settings.app_env == "production":
    if len(settings.jwt_secret) < 32 or "replace-with" in settings.jwt_secret or settings.jwt_secret == "local-development-only-change-me-32-bytes":
        raise RuntimeError("Set a strong, non-placeholder JWT_SECRET before starting in production.")
    if not settings.cors_origins.strip():
        raise RuntimeError("Set exact CORS_ORIGINS before starting in production.")
    if not settings.chatbot_database_url.startswith("postgresql"):
        raise RuntimeError("Set CHATBOT_DATABASE_URL to the dedicated PostgreSQL read-only chatbot role before starting in production.")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-VKT-Session"],
)
app.include_router(catalog.router, prefix=settings.api_prefix)
app.include_router(tryon.router, prefix=settings.api_prefix)
app.include_router(campaigns.router, prefix=settings.api_prefix)
app.include_router(storefront.router, prefix=settings.api_prefix)
app.include_router(auth.router, prefix=settings.api_prefix)
app.include_router(auth_otp.router, prefix=settings.api_prefix)
app.include_router(emails.router, prefix=settings.api_prefix)
app.include_router(admin.router, prefix=settings.api_prefix)
app.include_router(commerce.router)
app.include_router(payments.router)
app.include_router(chatbot.router, prefix=settings.api_prefix)
app.include_router(activity.router, prefix=settings.api_prefix)
app.include_router(segments.router, prefix=settings.api_prefix)
app.include_router(reviews.router)
app.include_router(back_in_stock.router)


@app.get("/healthz", tags=["system"])
def healthz():
    return {"status": "ok", "service": settings.app_name}
