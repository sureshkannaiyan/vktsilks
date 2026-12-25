from __future__ import annotations

import asyncio
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .api.tryon import _normalise_image, _private_path, _run_openai_fallback, _run_pruna
from .config import settings
from .db import SessionLocal
from .models import Product, TryOnJob
from .services.ai_credits import AICreditsLow, provider_credits_low


def _run_tryon_with_fallback(person: bytes, garment: bytes, garment_name: str, product_name: str, kiosk_mode: bool = False) -> tuple[bytes, str]:
    """Use GPT exclusively for kiosk; catalogue try-on uses Pruna with GPT fallback."""
    if kiosk_mode:
        # Kiosk uses the single captured customer+cloth photo and must never call Pruna.
        try:
            return asyncio.run(_run_openai_fallback(person, garment, product_name, kiosk_mode=True)), "GPT"
        except Exception as error:
            if provider_credits_low(error):
                raise AICreditsLow(["GPT"]) from error
            raise
    try:
        # Pruna AI is the mandatory primary provider for both catalogue and kiosk
        # try-on. Do not let a stale environment override silently skip it.
        kiosk_prompt = (
            "This is a single-photo VKT showroom kiosk try-on. Both uploaded inputs are the SAME customer photograph. "
            "The photograph contains the customer and the real cloth they are holding, spreading over their torso, or draping against their body. "
            "Extract the visible cloth itself (not the person or background) and dress the SAME customer in that exact fabric as a naturally worn saree/garment. "
            "Use the cloth's real colour, print, weave, zari, embroidery and border. If held in hands, infer and realistically drape it on the customer; if spread on the body, convert that visible arrangement into a complete natural saree drape. "
            "Preserve the customer's identity, face, skin tone, body shape, pose, hands and background. Never copy/create another person. Do not invent a different textile. Never include the VKT logo, any store/company/brand logo, emblem, badge, signage, label, caption, text or watermark in the generated image, even if any branding is visible in the input photo. Keep the background natural and unbranded. Return only the photorealistic try-on image."
        ) if kiosk_mode else None
        return asyncio.run(_run_pruna(person, garment, garment_name, prompt=kiosk_prompt)), "primary"
    except Exception as primary_error:
        primary_response = getattr(primary_error, "response", None)
        primary_status = getattr(primary_response, "status_code", None)
        if primary_status is None:
            primary_status = getattr(primary_error, "status_code", None)
        try:
            primary_status = int(primary_status) if primary_status is not None else None
        except (TypeError, ValueError):
            primary_status = None
        primary_detail = " ".join((
            str(primary_error),
            str(getattr(primary_response, "text", "") or ""),
            str(getattr(primary_response, "content", b"") or b""),
        )).lower()
        # Keep the HTTP 402 check independent of provider-specific error parsing:
        # Pruna reports wallet exhaustion as Payment Required, even when its
        # response body does not use a standard quota/billing error code.
        primary_low = primary_status == 402 or provider_credits_low(primary_error) or any(
            term in primary_detail for term in (
                "insufficient_quota", "insufficient credit", "insufficient credits",
                "wallet balance", "low balance", "payment required",
                "billing limit", "quota exceeded", "out of credits",
            )
        )
        # GPT is the required fallback whenever Pruna fails, including provider
        # timeout, API/configuration errors, and insufficient Pruna wallet balance.
        try:
            return (asyncio.run(_run_openai_fallback(person, garment, product_name, kiosk_mode=True)) if kiosk_mode else asyncio.run(_run_openai_fallback(person, garment, product_name))), "fallback"
        except Exception as fallback_error:
            low_providers = ["Pruna AI"] if primary_low else []
            if provider_credits_low(fallback_error):
                low_providers.append("GPT")
            if low_providers:
                raise AICreditsLow(low_providers) from fallback_error
            raise


def process_tryon_job(job_id: int) -> dict[str, object]:
    """Run one persisted Virtual Try-On job in an RQ worker process."""
    db: Session = SessionLocal()
    input_path: Path | None = None
    try:
        job = db.scalar(select(TryOnJob).where(TryOnJob.id == job_id))
        if job is None:
            return {"status": "missing", "job_id": job_id}
        if job.status == "completed" and job.result_image_path:
            return {"status": "completed", "job_id": job_id}
        if job.status == "expired":
            return {"status": "expired", "job_id": job_id}
        job.status = "processing"
        job.error_message = None
        db.commit()

        input_path = _private_path(job.input_image_path)
        if not input_path.is_file():
            raise FileNotFoundError("The private customer image is no longer available.")
        person = input_path.read_bytes()

        if job.product_id is not None:
            product = db.scalar(
                select(Product)
                .options(selectinload(Product.images))
                .where(Product.id == job.product_id, Product.is_active.is_(True))
            )
            if product is None:
                raise RuntimeError("The selected product is no longer available.")
            image = next((item for item in product.images if item.is_primary), None) or (
                product.images[0] if product.images else None
            )
            if image is None:
                raise RuntimeError("The selected product has no approved image.")
            if image.image_path.startswith("/media/"):
                product_path = Path(settings.public_media_root).resolve() / image.image_path.removeprefix("/media/")
            elif image.image_path.startswith(("http://", "https://")):
                raise RuntimeError("The selected product image is not stored on the VKT media server.")
            else:
                product_path = Path(settings.public_media_root).resolve() / image.image_path.lstrip("/")
            product_path = product_path.resolve()
            public_root = Path(settings.public_media_root).resolve()
            if public_root not in product_path.parents or not product_path.is_file():
                raise RuntimeError("The selected product image is unavailable.")
            garment = product_path.read_bytes()
            garment_filename = product_path.name
            garment_label = product.name
        elif job.garment_image_path:
            garment_path = _private_path(job.garment_image_path)
            if not garment_path.is_file():
                raise FileNotFoundError("The private garment reference image is no longer available.")
            garment = garment_path.read_bytes()
            garment_filename = garment_path.name
            garment_label = job.garment_name or "Customer supplied garment"
        else:
            raise RuntimeError("The Try-On job has no garment reference.")

        kiosk_mode = job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH"
        result, provider_used = (
            _run_tryon_with_fallback(person, garment, garment_filename, garment_label, kiosk_mode=True)
            if kiosk_mode else _run_tryon_with_fallback(person, garment, garment_filename, garment_label)
        )

        result = _normalise_image(
            result, max(settings.max_upload_mb * 4, 20) * 1024 * 1024
        )
        relative_result = f"tryon/{job.id}/result.jpg"
        result_path = _private_path(relative_result)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_bytes(result)

        job.result_image_path = relative_result
        job.provider = provider_used
        job.status = "completed"
        job.error_message = None
        db.commit()
        return {"status": "completed", "job_id": job.id}
    except Exception as exc:
        db.rollback()
        job = db.scalar(select(TryOnJob).where(TryOnJob.id == job_id))
        if job is not None:
            job.status = "retrying"
            if isinstance(exc, AICreditsLow):
                job.error_message = "ai_credits_low:" + ",".join(exc.providers)
            else:
                job.error_message = f"tryon_worker:{type(exc).__name__}"[:500]
            db.commit()
        raise
    finally:
        # Keep both private input and generated result available for the customer's
        # and Super Admin's history until the configured retention cleanup expires them.
        db.close()


def cleanup_failed_tryon_job(job, connection, exc_type, exc_value, traceback) -> None:
    """Remove customer-photo bytes after RQ has exhausted all configured retries."""
    job_id = int(job.args[0]) if job.args else None
    if job_id is None:
        return
    db: Session = SessionLocal()
    try:
        record = db.scalar(select(TryOnJob).where(TryOnJob.id == job_id))
        if record is not None:
            _private_path(record.input_image_path).unlink(missing_ok=True)
            if record.garment_image_path:
                _private_path(record.garment_image_path).unlink(missing_ok=True)
            if record.status != "completed":
                record.status = "failed"
                if isinstance(exc_value, AICreditsLow):
                    record.error_message = "ai_credits_low:" + ",".join(exc_value.providers)
                elif not (record.error_message or "").startswith("ai_credits_low:"):
                    record.error_message = f"tryon_terminal_failure:{exc_type.__name__ if exc_type else 'Error'}"[:500]
                db.commit()
    finally:
        db.close()
