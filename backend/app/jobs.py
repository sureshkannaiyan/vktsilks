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
    """Use Pruna AI first for customer try-on, with GPT fallback; kiosk remains GPT-only."""
    if kiosk_mode:
        # Kiosk camera capture contains both the customer and the garment reference.
        # Try Pruna first using the same frame in both roles, then fall back to GPT.
        kiosk_prompt = (
            "Both input images are the SAME single live-camera photograph. The person_image is the customer "
            "who must remain the only person in the result. The garment_images contains that same photograph; "
            "identify the actual clothing item or fabric the customer is holding, displaying, or wearing as "
            "the garment reference. Extract only that garment and dress the same customer naturally. "
            "Recognise sarees, salwar/chudidhar suits, kurtis, dresses, tops, shirts, trousers and other apparel; "
            "do not force every garment into a saree. Preserve exact colour, print, weave, border, zari, "
            "embroidery and construction. Preserve the customer's face, identity, skin tone, body shape, pose, "
            "hands and background. Do not copy a different person, add logos, text, watermarks or accessories."
        )
        try:
            return asyncio.run(
                _run_pruna(person, garment, garment_name, prompt=kiosk_prompt)
            ), "Pruna AI"
        except Exception as primary_error:
            primary_response = getattr(primary_error, "response", None)
            primary_status = getattr(primary_response, "status_code", None) or getattr(primary_error, "status_code", None)
            try:
                primary_status = int(primary_status) if primary_status is not None else None
            except (TypeError, ValueError):
                primary_status = None
            primary_detail = " ".join((
                str(primary_error),
                str(getattr(primary_response, "text", "") or ""),
                str(getattr(primary_response, "content", b"") or b""),
            )).lower()
            primary_low = primary_status == 402 or provider_credits_low(primary_error) or any(
                term in primary_detail for term in (
                    "insufficient_quota", "insufficient credit", "insufficient credits",
                    "wallet balance", "low balance", "payment required",
                    "billing limit", "quota exceeded", "out of credits",
                )
            )
            try:
                return asyncio.run(
                    _run_openai_fallback(person, garment, product_name, kiosk_mode=True)
                ), "GPT"
            except Exception as fallback_error:
                low_providers = ["Pruna AI"] if primary_low else []
                if provider_credits_low(fallback_error):
                    low_providers.append("GPT")
                if low_providers:
                    raise AICreditsLow(low_providers) from fallback_error
                raise

    # Customer catalogue try-on: selected product image + customer's photograph.
    try:
        return asyncio.run(_run_pruna(person, garment, garment_name)), "Pruna AI"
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
        primary_low = primary_status == 402 or provider_credits_low(primary_error) or any(
            term in primary_detail for term in (
                "insufficient_quota", "insufficient credit", "insufficient credits",
                "wallet balance", "low balance", "payment required",
                "billing limit", "quota exceeded", "out of credits",
            )
        )
        try:
            return asyncio.run(_run_openai_fallback(person, garment, product_name)), "GPT"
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

        kiosk_mode = job.garment_name == "KIOSK_SELF_CAPTURED_CLOTH"
        if kiosk_mode:
            # The kiosk uses one camera frame containing both the customer and held garment.
            # Do not create or require a second uploaded garment image.
            garment = person
            garment_filename = "kiosk-camera-capture.jpg"
            garment_label = "Kiosk camera cloth"
        elif job.product_id is not None:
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

        if kiosk_mode:
            result, provider_used = _run_tryon_with_fallback(
                person, garment, garment_filename, garment_label, kiosk_mode=True
            )
        else:
            # Preserve the original four-argument call contract for normal product try-on
            # and existing provider adapters/mocks that do not accept kiosk_mode.
            result, provider_used = _run_tryon_with_fallback(
                person, garment, garment_filename, garment_label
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
