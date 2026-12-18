from __future__ import annotations

import base64
import io
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..config import settings
from ..db import get_db
from ..models import Product, TryOnJob
from ..models_platform import Customer, User
from ..security import get_current_user

router = APIRouter(prefix="/virtual-tryon", tags=["virtual-tryon"])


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


async def _run_pruna(person: bytes, garment: bytes, garment_name: str) -> bytes:
    if not settings.tryon_api_key:
        raise RuntimeError("Pruna API key is not configured.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.tryon_timeout_seconds, connect=10)) as client:
        person_url = await _pruna_upload(client, person, "customer-photo.jpg")
        garment_url = await _pruna_upload(client, garment, garment_name or "garment.jpg")
        response = await client.post(f"{settings.tryon_api_base_url.rstrip('/')}/predictions",
            headers={"apikey": settings.tryon_api_key, "Model": settings.tryon_model,
                     "Try-Sync": "true", "Content-Type": "application/json"},
            json={"input": {"person_image": person_url, "garment_images": [garment_url],
                            "preserve_input_size": True, "output_format": "jpg", "output_quality": 95}})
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


async def _run_openai_fallback(person: bytes, garment: bytes, product_name: str) -> bytes:
    if not settings.openai_api_key:
        raise RuntimeError("OpenAI fallback API key is not configured.")
    prompt = ("Create a photorealistic virtual garment try-on edit. First image is the person; second is the exact garment reference. "
        "Dress the person in that garment while preserving identity, face, body proportions, pose, hands, background and lighting. "
        "Preserve original textile pattern, colour, border, zari, embroidery, weave and details; do not invent logos or redesign it. "
        f"Product: {product_name[:180]}. Return only the edited photograph.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(settings.tryon_timeout_seconds, connect=10)) as client:
        response = await client.post("https://api.openai.com/v1/images/edits",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            data={"model": settings.openai_image_model, "prompt": prompt, "quality": "high", "size": "auto"},
            files=[("image[]", ("person.jpg", person, "image/jpeg")),
                   ("image[]", ("garment.jpg", garment, "image/jpeg"))])
        response.raise_for_status()
        encoded = response.json().get("data", [{}])[0].get("b64_json")
        if not encoded:
            raise RuntimeError("OpenAI image response did not contain image data.")
        return base64.b64decode(encoded, validate=True)


@router.get("/providers")
def provider_status():
    primary_ready = settings.tryon_provider.lower() == "pruna" and bool(settings.tryon_api_key)
    fallback_ready = settings.tryon_fallback_enabled and bool(settings.openai_api_key)
    return {"configured": primary_ready or fallback_ready, "primary": "pruna", "primary_ready": primary_ready,
            "fallback": "openai_image", "fallback_enabled": settings.tryon_fallback_enabled,
            "fallback_ready": fallback_ready,
            "message": "Virtual Try-On is ready." if primary_ready else "Pruna primary provider is not configured."}


@router.post("/jobs", status_code=202)
async def create_tryon_job(product_id: int = Form(...), consent: bool = Form(False),
    person_image: UploadFile = File(...), db: Session = Depends(get_db),
    user: User = Depends(get_current_user)):
    if not consent:
        raise HTTPException(status_code=400, detail="Explicit consent is required to process your photograph.")
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(status_code=403, detail="A customer account is required for Virtual Try-On.")
    product = db.scalar(select(Product).options(selectinload(Product.images)).where(
        Product.id == product_id, Product.is_active.is_(True)))
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")
    garment, garment_name = _product_image(product)
    raw = await person_image.read(settings.max_upload_mb * 1024 * 1024 + 1)
    await person_image.close()
    person = _normalise_image(raw, settings.max_upload_mb * 1024 * 1024)

    job_key = uuid.uuid4().hex
    relative_input = f"tryon/{job_key}/person.jpg"
    input_path = _private_path(relative_input)
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(person)
    job = TryOnJob(customer_id=customer.id, product_id=product.id, status="processing",
        input_image_path=relative_input, consent_recorded_at=datetime.utcnow())
    db.add(job)
    db.commit()
    db.refresh(job)

    failures, provider_used = [], None
    try:
        if settings.tryon_provider.lower() != "pruna":
            raise RuntimeError("Unsupported primary Virtual Try-On provider.")
        try:
            result = await _run_pruna(person, garment, garment_name)
            provider_used = "pruna"
        except Exception as primary_error:
            failures.append(f"primary:{type(primary_error).__name__}")
            if not settings.tryon_fallback_enabled:
                raise
            result = await _run_openai_fallback(person, garment, product.name)
            provider_used = "openai_image_fallback"
        result = _normalise_image(result, max(settings.max_upload_mb * 4, 20) * 1024 * 1024)
        relative_result = f"tryon/{job_key}/result.jpg"
        result_path = _private_path(relative_result)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_bytes(result)
        job.result_image_path, job.provider, job.status, job.error_message = relative_result, provider_used, "completed", None
        db.commit()
        return {"job_id": job.id, "status": job.status, "provider": provider_used,
                "result_url": f"{settings.api_prefix}/virtual-tryon/jobs/{job.id}/result"}
    except Exception as exc:
        job.status = "failed"
        job.error_message = "; ".join(failures + [f"fallback:{type(exc).__name__}"])[:500]
        db.commit()
        raise HTTPException(status_code=502, detail="Virtual Try-On could not be completed. Please retry shortly.") from exc
    finally:
        input_path.unlink(missing_ok=True)


@router.get("/jobs/{job_id}")
def get_tryon_job(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    job = db.scalar(select(TryOnJob).where(TryOnJob.id == job_id, TryOnJob.customer_id == customer.id)) if customer else None
    if job is None:
        raise HTTPException(status_code=404, detail="Try-On job not found.")
    return {"job_id": job.id, "status": job.status, "provider": job.provider}


@router.get("/jobs/{job_id}/result")
def get_tryon_result(job_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    job = db.scalar(select(TryOnJob).where(TryOnJob.id == job_id, TryOnJob.customer_id == customer.id,
        TryOnJob.status == "completed")) if customer else None
    if job is None or not job.result_image_path:
        raise HTTPException(status_code=404, detail="Try-On result not found.")
    path = _private_path(job.result_image_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Try-On result is no longer available.")
    return FileResponse(path, media_type="image/jpeg", filename=f"vkt-tryon-{job.id}.jpg")
