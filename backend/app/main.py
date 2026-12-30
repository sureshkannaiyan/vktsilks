from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
import json
import re
from datetime import datetime
from fastapi.staticfiles import StaticFiles
from .config import settings
from .api import back_in_stock, catalog, tryon, campaigns, storefront, auth, admin, commerce, payments, chatbot, activity, segments, auth_otp, emails, reviews
from . import models, models_platform  # noqa: F401

app = FastAPI(title=settings.app_name, version="0.2.0")


# Database timestamps are stored as naive UTC for backwards compatibility.
# Make that UTC meaning explicit in every JSON API response so browsers can
# correctly render activity times in the viewer's local timezone (IST in India).
_NAIVE_ISO_DATETIME = re.compile(
    r"^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?$"
)


def _mark_naive_utc_datetimes(value):
    if isinstance(value, dict):
        return {key: _mark_naive_utc_datetimes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mark_naive_utc_datetimes(item) for item in value]
    if isinstance(value, str) and _NAIVE_ISO_DATETIME.match(value):
        return value + "Z"
    return value


@app.middleware("http")
async def make_api_datetime_timezone_explicit(request, call_next):
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if "application/json" not in content_type or request.url.path == "/healthz":
        return response
    body = b""
    async for chunk in response.body_iterator:
        body += chunk
    try:
        payload = json.loads(body)
        body = json.dumps(
            _mark_naive_utc_datetimes(payload),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        pass
    from starlette.responses import Response
    headers = dict(response.headers)
    headers.pop("content-length", None)
    return Response(
        content=body,
        status_code=response.status_code,
        headers=headers,
        media_type=response.media_type,
        background=response.background,
    )
Path(settings.public_media_root).mkdir(parents=True, exist_ok=True)
Path(settings.media_root).mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.public_media_root), name="public-media")
if settings.app_env == "production":
    if len(settings.jwt_secret) < 32 or "replace-with" in settings.jwt_secret or settings.jwt_secret == "local-development-only-change-me-32-bytes":
        raise RuntimeError("Set a strong, non-placeholder JWT_SECRET before starting in production.")
    if not settings.cors_origins.strip():
        raise RuntimeError("Set exact CORS_ORIGINS before starting in production.")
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
