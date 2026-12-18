from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import TryOnJob
from app.api.tryon import _private_path


def main() -> None:
    retention_days = max(1, min(int(settings.tryon_result_retention_days), 90))
    cutoff = datetime.utcnow() - timedelta(days=retention_days)
    db = SessionLocal()
    removed = 0
    try:
        jobs = db.scalars(select(TryOnJob).where(TryOnJob.created_at < cutoff)).all()
        for job in jobs:
            for relative in (job.input_image_path, job.result_image_path):
                if not relative:
                    continue
                try:
                    _private_path(relative).unlink(missing_ok=True)
                    removed += 1
                except (OSError, ValueError):
                    # Keep cleanup best-effort; do not abort the rest of the batch.
                    pass
            if job.status in {"queued", "processing", "completed"}:
                job.status = "expired"
                job.error_message = None
            job.result_image_path = None
        db.commit()
        print(f"VKT try-on retention cleanup completed; records={len(jobs)} files_removed={removed} retention_days={retention_days}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
