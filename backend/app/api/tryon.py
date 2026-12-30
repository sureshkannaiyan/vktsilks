from __future__ import annotations

import base64
import hashlib
import hmac
import io
import time
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from redis import Redis
from rq import Queue, Retry

from ..config import settings
from ..db import get_db
from ..models import Product, ProductVariant, TryOnJob
from ..models_platform import Customer, SiteSetting, CustomerActivity, User
from ..security import get_current_user
from ..services.ai_credits import AICreditsLow

router = APIRouter(prefix="/virtual-tryon", tags=["virtual-tryon"])


def _india_day_start_utc_naive() -> datetime:
    local_now = datetime.now(ZoneInfo("Asia/Kolkata"))
    local_start = datetime.combine(local_now.date(), time.min, tzinfo=ZoneInfo("Asia/Kolkata"))
    return local_start.astimezone(timezone.utc).replace(tzinfo=None)


def _normalise_image(raw: bytes, max_bytes: int) -> bytes:
    if not raw or len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Image must be smaller than {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in {"JPEG", "PNG", "WEBP"} or probe.width * probe.height > 30_000_000:
                raise HTTPException(status_code=415, detail="Upload a clear JPEG, PNG or WebP image.")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, "JPEG", quality=92, optimize=True)
            return output.getvalue()
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="The uploaded file is not a valid supported image.")


def _private_path(relative: str) -> Path:
    root = Path(settings.media_root).resolve()
    candidate = (root / relative).resolve()
    if root not in candidate.parents:
        raise ValueError("Invalid private media path")
    return candidate


def _product_image(product: Product) -> tuple[bytes, str]:
    image = next((item for item in product.images if item.is_primary), None) or (product.images[0] if product.images else None)
    if image is None:
        raise HTTPException(status_code=409, detail="This product does not have an approved product image for virtual try-on.")
    if image.image_path.startswith("/media/"):
        disk_path = Path(settings.public_media_root).resolve() / image.image_path.removeprefix("/media/")
    elif image.image_path.startswith(("http://", "https://")):
        raise HTTPException(status_code=409, detail="This product image must be stored on the VKT media server before try-on.")
    else:
        disk_path = Path(settings.public_media_root).resolve() / image.image_path.lstrip("/")
    disk_path = disk_path.resolve()
    public_root = Path(settings.public_media_root).resolve()
    if public_root not in disk_path.parents or not disk_path.is_file():
        raise HTTPException(status_code=409, detail="The product image is not available on the VKT media server.")
    return disk_path.read_bytes(), disk_path.name


async def _pruna_upload(client: httpx.AsyncClient, raw: bytes, filename: str) -> str:
    response = await client.post(f"{settings.tryon_api_base_url.rstrip('/')}/files",
        headers={"apikey": settings.tryon_api_key},
        files={"content": (filename, raw, "image/jpeg")})
    response.raise_for_status()
    data = response.json()
    url = data.get("url") or data.get("file_url")
    if not url and data.get("id"):
        url = f"{settings.tryon_api_base_url.rstrip('/')}/files/{data['id']}"
    parsed = urlparse(url or "")
    if parsed.scheme != "https" or parsed.hostname != "api.pruna.ai":
        raise RuntimeError("Pruna returned an unexpected upload URL.")
    return url


async def _run_pruna(person: bytes, garment: bytes, garment_name: str, prompt: str | None = None) -> bytes:
    if not settings.tryon_api_key:
        raise RuntimeError("Pruna API key is not configured.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.tryon_timeout_seconds, connect=10)) as client:
        person_url = await _pruna_upload(client, person, "customer-photo.jpg")
        garment_url = await _pruna_upload(client, garment, garment_name or "garment.jpg")
        response = await client.post(f"{settings.tryon_api_base_url.rstrip('/')}/predictions",
            headers={"apikey": settings.tryon_api_key, "Model": settings.tryon_model,
                     "Try-Sync": "true", "Content-Type": "application/json"},
            json={"input": {
                "person_image": person_url,
                "garment_images": [garment_url],
                "prompt": prompt or (
                    "The garment_images input contains the selected VKT garment/product reference. "
                    "The person_image input contains the customer captured by the live camera; that customer "
                    "is the ONLY person who may appear in the result. "
                    "The garment_images input may be a flat product-only photo or a lifestyle/catalogue photo "
                    "showing a model wearing the product. Identify and use ONLY the intended garment from "
                    "garment_images; ignore the reference model/person, face, skin, body, pose, jewellery, "
                    "accessories, background, text and watermark. Do not copy or blend the reference model. "
                    "Transfer the garment's actual colour, print, weave, zari, embroidery, borders, silhouette "
                    "and drape onto the person_image customer. Preserve that customer's identity, face, body "
                    "shape, pose and background. Do not redesign the garment or add unrelated items."
                ),
                "preserve_input_size": True,
                "output_format": "jpg",
                "output_quality": 95
            }})
        response.raise_for_status()
        data = response.json()
        if data.get("status") not in (None, "succeeded", "completed"):
            raise RuntimeError(f"Pruna prediction status: {data.get('status', 'unknown')}")
        output = data.get("generation_url") or data.get("output_url") or data.get("output")
        if isinstance(output, list):
            output = output[0] if output else None
        parsed = urlparse(output or "")
        if parsed.scheme != "https" or parsed.hostname != "api.pruna.ai":
            raise RuntimeError("Pruna returned an unexpected output URL.")
        result = await client.get(output, headers={"apikey": settings.tryon_api_key})
        result.raise_for_status()
        return result.content


async def _run_openai_fallback(person: bytes, garment: bytes, product_name: str, kiosk_mode: bool = False) -> bytes:
    if not settings.openai_api_key:
        raise RuntimeError("OpenAI fallback API key is not configured.")
    if kiosk_mode:
        prompt = (
            "Create a photorealistic, category-aware virtual clothing try-on from ONE live-camera photograph. "
            "This single photograph contains the actual customer AND the exact clothing item or fabric they want to try. The customer may hold the garment open in both hands in front of their body, spread it across their torso, or drape it over one shoulder so the fabric, borders and design are clearly visible. Treat that visible cloth as the garment reference and digitally dress the SAME customer in it; do not require or expect a second garment photograph. "
            "First identify the visible apparel type and then apply it appropriately to the SAME customer. Supported apparel includes sarees, chudidhar/salwar suits, kurtis, dresses, tops, T-shirts, shirts, trousers, jeans, men's clothing, women's clothing, and other everyday or traditional garments. "
            "Do not assume every item is a saree. Match the garment construction and natural way it is worn: create a realistic saree drape for sarees; a coordinated top and bottom with a natural dupatta where visible for chudidhar/salwar suits; and the correct fit, sleeves, neckline, collar, buttons, length and silhouette for shirts, T-shirts, tops, dresses and other garments. "
            "If the customer is holding or spreading a loose fabric, infer the most plausible garment only from the visible textile and context; if the fabric is draped over one shoulder, use its visible border, fall and pattern to reconstruct the garment naturally. Do not force a saree drape when the item is clearly another clothing type. "
            "Preserve the exact visible garment's colour, print, pattern, weave, texture, border, zari, embroidery, stitching and design details. Do not invent a different garment, pattern, colour or embellishment. "
            "The customer in the photograph is the ONLY wearer. Preserve their identity, face, skin tone, body shape, proportions, hair, pose, hands and background. Adapt the garment naturally to their body without changing their appearance or creating another person. "
            "Do not add text, logos, watermarks, extra people, jewellery or unrelated accessories. Never reproduce the VKT logo or any store/company/brand logo, emblem, badge, signage or label, even if branding appears in either input photo. Keep the background natural and unbranded. Return only the finished photorealistic try-on image."
        )
    else:
        prompt = ("Create a photorealistic virtual garment try-on edit. The FIRST image is the selected catalogue garment/product photograph. It may show only the garment, a mannequin, or a person/model wearing the garment. "
        "The SECOND image is the customer's webcam-captured photograph and that customer is the ONLY wearer in the final result. "
        "Identify and extract ONLY the exact target garment from the FIRST image. Ignore and do not copy any person, face, skin, body, pose, mannequin, accessories, background, text or watermark in that product photograph. "
        "Use the extracted garment as the clothing reference and dress the SECOND-image customer with it. Never transfer the product-photo model/person into the result. "
        "Preserve the second-image customer's identity, face, body proportions, pose, hands, camera framing, background and lighting. "
        "Do not include any VKT/store/company/brand logo, emblem, badge, signage, label, text or watermark in the result, even if visible in either input photo; keep the background natural and unbranded. "
        "Preserve the garment's original textile pattern, colour, border, zari, embroidery, weave, drape and details; do not invent logos, accessories or redesign it. "
        f"Product: {product_name[:180]}. Return only the edited photograph.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.tryon_timeout_seconds, connect=10)) as client:
        response = await client.post("https://api.openai.com/v1/images/edits",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            data={"model": "gpt-image-2.6-flare", "prompt": prompt, "quality": "high", "size": "auto"},
            files=([("image[]", ("person.jpg", person, "image/jpeg"))] if kiosk_mode else
                   [("image[]", ("garment.jpg", garment, "image/jpeg")),
                    ("image[]", ("person.jpg", person, "image/jpeg"))]))
        response.raise_for_status()
        encoded = response.json().get("data", [{}])[0].get("b64_json")
        if not encoded:
            raise RuntimeError("OpenAI image response did not contain image data.")
        return base64.b64decode(encoded, validate=True)


@router.get("/providers")
def provider_status():
    configured = bool(settings.tryon_api_key) or (
        settings.tryon_fallback_enabled and bool(settings.openai_api_key)
    )
    return {"configured": configured,
            "message": "Virtual Try-On is ready." if configured else "Virtual Try-On is not configured yet."}


@router.post("/jobs", status_code=202)
def create_tryon_job(
    product_id: int | None = Form(None),
    variant_id: int | None = Form(None),
    customer_name: str | None = Form(None),
    customer_email: str | None = Form(None),
    customer_phone: str | None = Form(None),
    consent: bool = Form(False),
    person_image: UploadFile = File(...),
    garment_image: UploadFile | None = File(None),
    kiosk_mode: bool = Form(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not consent:
        raise HTTPException(status_code=400, detail="Explicit consent is required to process your photograph.")
    if kiosk_mode:
        # Kiosk is a distinct one-photo workflow: the customer's photo also contains the cloth reference.
        product_id = None
        variant_id = None
        garment_image = None
    elif (product_id is None) == (garment_image is None):
        raise HTTPException(status_code=422, detail="Choose one catalogue product or upload a separate garment photograph.")
    if user.role == "customer":
        customer = db.scalar(select(Customer).where(Customer.user_id == user.id).with_for_update())
        if customer is None:
            raise HTTPException(status_code=403, detail="A customer account is required for Virtual Try-On.")
    elif user.role in {"super_admin", "admin", "staff"} and kiosk_mode:
        # Kiosk sessions intentionally do not collect customer identity details.
        customer = None
    elif user.role in {"super_admin", "admin"}:
        name = (customer_name or "").strip()
        email = (customer_email or "").strip().lower()
        phone = (customer_phone or "").strip()
        if not name or not email or not phone:
            raise HTTPException(status_code=422, detail="Enter the customer's name, email address and contact number.")
        customer = db.scalar(select(Customer).where(func.lower(Customer.email) == email).with_for_update())
        if customer is None:
            customer = Customer(full_name=name, email=email, phone=phone, source="showroom")
            db.add(customer)
            db.flush()
        else:
            customer.full_name = name
            customer.phone = phone
            customer.source = "showroom"
    elif user.role == "staff" and not kiosk_mode:
        raise HTTPException(status_code=403, detail="Staff can use Virtual Try-On only in kiosk mode.")
    else:
        raise HTTPException(status_code=403, detail="Virtual Try-On is available to customers and authorized administration accounts.")

    if customer is not None and not kiosk_mode:
        global_limit_setting = db.scalar(select(SiteSetting).where(
            SiteSetting.key == "customer_daily_tryon_limit"
        ))
        global_daily_limit = global_limit_setting.value if global_limit_setting else None
        if global_daily_limit is not None:
            global_daily_limit = int(global_daily_limit)
            day_start = _india_day_start_utc_naive()
            used_today = int(db.scalar(select(func.count(TryOnJob.id)).where(
                TryOnJob.customer_id == customer.id,
                TryOnJob.created_at >= day_start,
                TryOnJob.status.notin_(["failed", "deleted"]),
            )) or 0)
            if global_daily_limit == 0 or used_today >= global_daily_limit:
                remaining = max(0, global_daily_limit - used_today)
                raise HTTPException(
                    status_code=429,
                    detail=f"Daily Virtual Try-On limit reached ({used_today}/{global_daily_limit}). Please try again tomorrow.",
                    headers={"X-TryOn-Limit": str(global_daily_limit), "X-TryOn-Used": str(used_today), "X-TryOn-Remaining": str(remaining)},
                )

    product = None
    selected_variant = None
    garment_bytes = None
    garment_name = None
    if product_id is not None:
        product = db.scalar(select(Product).options(selectinload(Product.images)).where(
            Product.id == product_id, Product.is_active.is_(True)))
        if product is None:
            raise HTTPException(status_code=404, detail="Product not found.")
        if variant_id is not None:
            selected_variant = db.scalar(select(ProductVariant).where(
                ProductVariant.id == variant_id, ProductVariant.product_id == product.id,
                ProductVariant.stock_quantity > 0))
            if selected_variant is None:
                raise HTTPException(status_code=422, detail="Select an available size or colour for this product.")
        _product_image(product)
    elif variant_id is not None:
        raise HTTPException(status_code=422, detail="A size or colour can only be selected for a catalogue product.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    raw_person = person_image.file.read(max_bytes + 1)
    person_image.file.close()
    person = _normalise_image(raw_person, max_bytes)
    if kiosk_mode:
        # Kiosk submits exactly one captured frame; the worker reuses it as both visual context roles.
        garment_name = "KIOSK_SELF_CAPTURED_CLOTH"
    elif garment_image is not None:
        raw_garment = garment_image.file.read(max_bytes + 1)
        garment_image.file.close()
        garment_bytes = _normalise_image(raw_garment, max_bytes)
        garment_name = "Customer supplied garment"

    job_key = uuid.uuid4().hex
    relative_input = f"tryon/{job_key}/person.jpg"
    input_path = _private_path(relative_input)
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(person)
    relative_garment = None
    if garment_bytes is not None:
        relative_garment = f"tryon/{job_key}/garment.jpg"
        _private_path(relative_garment).write_bytes(garment_bytes)

    job = TryOnJob(
        customer_id=customer.id if customer is not None else None, created_by_user_id=user.id,
        product_id=product.id if product else None,
        garment_image_path=relative_garment, garment_name=garment_name,
        status="queued", input_image_path=relative_input,
        consent_recorded_at=datetime.utcnow(),
    )
    db.add(job)
    db.flush()
    activity_details = {
        "product_id": product.id if product else None,
        "product_name": product.name if product else ("Kiosk camera cloth" if kiosk_mode else "Customer supplied garment"),
        "garment_source": "catalogue" if product else ("kiosk_camera" if kiosk_mode else "customer_upload"),
    }
    if selected_variant is not None:
        activity_details.update({
            "variant_id": selected_variant.id,
            "variant": f"{selected_variant.variant_type}: {selected_variant.variant_value}",
        })
    if customer is not None:
        db.add(CustomerActivity(customer_id=customer.id, activity_type="try_on_started",
            reference_type="tryon_job", reference_id=job.id, details=activity_details))
    db.commit()
    db.refresh(job)

    try:
        connection = Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
        queue = Queue("tryon", connection=connection, default_timeout=max(300, settings.tryon_timeout_seconds * 3))
        from ..jobs import cleanup_failed_tryon_job
        queue.enqueue(
            "app.jobs.process_tryon_job", job.id,
            job_timeout=max(300, settings.tryon_timeout_seconds * 3),
            result_ttl=86400, failure_ttl=604800,
            retry=Retry(max=2, interval=[30, 120]),
            on_failure=cleanup_failed_tryon_job, job_id=f"vkt-tryon-{job.id}",
        )
        connection.close()
    except Exception as exc:
        db.refresh(job)
        job.status = "failed"
        job.error_message = f"queue_unavailable:{type(exc).__name__}"[:500]
        db.commit()
        input_path.unlink(missing_ok=True)
        if relative_garment:
            _private_path(relative_garment).unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail="Virtual Try-On is temporarily busy. Please retry shortly.") from exc

    return {
        "job_id": job.id, "status": "queued",
        "status_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}",
        "result_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/result",
        "message": "Your photo is queued. You can continue browsing while it is being processed.",
    }

def _authorise_tryon_job(db: Session, job: TryOnJob, user: User, *, allow_kiosk_creator: bool = False) -> None:
    if user.role == "super_admin":
        return
    # The kiosk operator may retrieve the generated kiosk result for the active session.
    # This does not grant access to the original customer photograph or other users' jobs.
    if (allow_kiosk_creator and job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH"
            and job.created_by_user_id == user.id and user.role in {"admin", "staff", "super_admin"}):
        return
    # Only Super Admin may inspect uploaded or generated images for other users.
    if user.role != "customer":
        raise HTTPException(status_code=403, detail="You are not permitted to view Virtual Try-On images.")
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None or job.customer_id != customer.id:
        raise HTTPException(status_code=404, detail="Try-On job not found.")


@router.get("/history")
def get_tryon_history(
    limit: int = 20,
    offset: int = 0,
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    limit = min(max(limit, 1), 100)
    offset = max(offset, 0)
    if user.role in {"super_admin", "admin", "staff"}:
        # All administration roles can inspect customer and generation metadata.
        # Only Super Admin receives private image URLs and availability metadata.
        conditions = [TryOnJob.status != "deleted"]
    elif user.role == "customer":
        customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
        if customer is None:
            raise HTTPException(status_code=403, detail="A customer account is required.")
        conditions = [TryOnJob.customer_id == customer.id, TryOnJob.status != "deleted"]
    else:
        raise HTTPException(status_code=403, detail="Virtual Try-On history is restricted to administration roles and customers.")

    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="Start date must be on or before end date.")
    if date_from:
        conditions.append(TryOnJob.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        conditions.append(TryOnJob.created_at < datetime.combine(date_to + timedelta(days=1), time.min))
    total = db.scalar(select(func.count(TryOnJob.id)).where(*conditions)) or 0
    jobs = db.scalars(
        select(TryOnJob).where(*conditions)
        .order_by(TryOnJob.created_at.desc(), TryOnJob.id.desc())
        .offset(offset).limit(limit)
    ).all()
    items = []
    for job in jobs:
        product = db.get(Product, job.product_id) if job.product_id is not None else None
        item = {
            "job_id": job.id,
            "product_id": job.product_id,
            "product_name": product.name if product else ("Kiosk camera cloth" if job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH" else (job.garment_name or "Customer supplied garment")),
            "garment_source": "catalogue" if job.product_id is not None else ("kiosk_camera" if job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH" else "customer_upload"),
            "status": job.status,
            "provider": job.provider,
            "created_at": job.created_at,
        }
        if user.role in {"super_admin", "admin", "staff"}:
            customer = db.get(Customer, job.customer_id) if job.customer_id else None
            item["customer_name"] = customer.full_name if customer else "Unknown customer"
            item["customer_email"] = customer.email if customer else None
            item["customer_phone"] = customer.phone if customer else None
        if user.role == "customer":
            # Customers retain access to their own uploaded and generated images.
            item.update({
                "input_available": bool(job.input_image_path and _private_path(job.input_image_path).is_file()),
                "result_available": bool(job.result_image_path and _private_path(job.result_image_path).is_file()),
                "input_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/input",
                "result_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/result",
            })
        if user.role == "super_admin":
            item.update({
                "input_available": bool(job.input_image_path and _private_path(job.input_image_path).is_file()),
                "result_available": bool(job.result_image_path and _private_path(job.result_image_path).is_file()),
                "input_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/input",
                "result_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/result",
            })
        items.append(item)
    return {"items": items, "total": int(total), "limit": limit, "offset": offset}


@router.get("/jobs/{job_id}")
def get_tryon_job(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    job = db.get(TryOnJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    # Admin/staff who created a kiosk job may poll its status; this exposes metadata only.
    if not (user.role in {"admin", "staff"} and job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH"
            and job.created_by_user_id == user.id):
        _authorise_tryon_job(db, job, user)
    message = None
    if job.status == "failed" and (job.error_message or "").startswith("ai_credits_low:"):
        providers = [name for name in job.error_message.split(":", 1)[1].split(",") if name]
        message = AICreditsLow(providers).args[0]
    elif job.status == "retrying":
        message = "A provider is temporarily unavailable. VKT is retrying your try-on automatically."
    elif job.status == "failed":
        message = "Virtual Try-On could not complete. Please try again."
    provider = job.provider if job.status == "completed" else None
    model = "gpt-image-2.6-flare" if provider == "GPT" else None
    result_url = (f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/result"
                  if job.status == "completed" and job.result_image_path else None)
    return {"job_id": job.id, "status": job.status, "message": message,
            "provider": provider, "model": model, "result_url": result_url,
            "result_available": bool(result_url)}


@router.get("/jobs/{job_id}/input")
def get_tryon_input(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    job = db.get(TryOnJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    _authorise_tryon_job(db, job, user)
    if job.status == "deleted" or not job.input_image_path:
        raise HTTPException(status_code=404, detail="Uploaded customer photograph is no longer available.")
    path = _private_path(job.input_image_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Uploaded customer photograph is no longer available.")
    return FileResponse(
        path, media_type="image/jpeg", filename=f"vkt-tryon-input-{job.id}.jpg",
        headers={"Cache-Control": "private, no-store, max-age=0", "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/jobs/{job_id}")
def delete_tryon_history_item(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    job = db.get(TryOnJob, job_id)
    if job is None or job.status == "deleted":
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    _authorise_tryon_job(db, job, user)
    if job.status in {"queued", "processing", "retrying"}:
        raise HTTPException(status_code=409, detail="This Try-On is still processing. Delete it after processing finishes.")
    for relative in (job.input_image_path, job.garment_image_path, job.result_image_path):
        if not relative:
            continue
        try:
            _private_path(relative).unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(status_code=500, detail="Unable to securely delete the Try-On image files.") from exc
    job.status = "deleted"
    job.input_image_path = ""
    job.garment_image_path = None
    job.result_image_path = None
    job.error_message = None
    db.commit()
    return {"job_id": job.id, "deleted": True}


@router.get("/jobs/{job_id}/result")
def get_tryon_result(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    job = db.get(TryOnJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    _authorise_tryon_job(db, job, user, allow_kiosk_creator=True)
    if job.status != "completed" or not job.result_image_path:
        raise HTTPException(status_code=404, detail="Try-On result not found.")
    path = _private_path(job.result_image_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Try-On result is no longer available.")
    return FileResponse(
        path, media_type="image/jpeg", filename=f"vkt-tryon-{job.id}.jpg",
        headers={"Cache-Control": "private, no-store, max-age=0", "X-Content-Type-Options": "nosniff"},
    )

@router.post("/jobs/{job_id}/share-link")
def create_tryon_share_link(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Create a short-lived signed link so a phone can download a result without logging in."""
    job = db.get(TryOnJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    _authorise_tryon_job(db, job, user, allow_kiosk_creator=True)
    if job.status != "completed" or not job.result_image_path or not _private_path(job.result_image_path).is_file():
        raise HTTPException(status_code=404, detail="Try-On result not found.")
    expires = int(time.time()) + 24 * 60 * 60
    payload = f"{job.id}:{expires}".encode()
    signature = hmac.new(settings.jwt_secret.encode(), payload, hashlib.sha256).hexdigest()
    return {"url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/shared-result?expires={expires}&signature={signature}",
            "expires_at": expires}


@router.get("/jobs/{job_id}/shared-result")
def get_shared_tryon_result(job_id: int, expires: int, signature: str, db: Session = Depends(get_db)):
    """Public read-only result URL protected by a 24-hour HMAC signature."""
    if expires < int(time.time()) or expires > int(time.time()) + 24 * 60 * 60 + 60:
        raise HTTPException(status_code=403, detail="This download link has expired. Generate a new QR code.")
    payload = f"{job_id}:{expires}".encode()
    expected = hmac.new(settings.jwt_secret.encode(), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=403, detail="Invalid download link.")
    job = db.get(TryOnJob, job_id)
    if job is None or job.status != "completed" or not job.result_image_path:
        raise HTTPException(status_code=404, detail="Try-On result not found.")
    path = _private_path(job.result_image_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Try-On result is no longer available.")
    return FileResponse(path, media_type="image/jpeg", filename=f"vkt-tryon-{job.id}.jpg",
        headers={"Cache-Control": "private, max-age=60", "X-Content-Type-Options": "nosniff"})
