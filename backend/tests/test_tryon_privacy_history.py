from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import Product, ProductImage, ProductVariant, TryOnJob
from app.models_platform import Customer, User
from app.security import create_access_token


def _jpeg_bytes():
    output = BytesIO()
    Image.new("RGB", (24, 24), (180, 40, 90)).save(output, format="JPEG")
    return output.getvalue()


@pytest.fixture
def tryon_context(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)
    media_root = tmp_path / "private"
    public_root = tmp_path / "public"
    monkeypatch.setattr(settings, "media_root", str(media_root))
    monkeypatch.setattr(settings, "public_media_root", str(public_root))

    with TestingSession() as db:
        users = {}
        for role, email in [
            ("super_admin", "super@example.test"),
            ("admin", "admin@example.test"),
            ("staff", "staff@example.test"),
            ("customer", "customer-one@example.test"),
            ("customer", "customer-two@example.test"),
        ]:
            user = User(
                full_name=role.replace("_", " ").title(),
                email=email,
                password_hash="not-used",
                role=role,
                is_active=True,
            )
            db.add(user)
            db.flush()
            users[email] = user.id

        customers = []
        for index, email in enumerate(["customer-one@example.test", "customer-two@example.test"], start=1):
            customer = Customer(
                user_id=users[email],
                full_name=f"Customer {index}",
                email=email,
                phone=f"+91987654321{index}",
                source="website",
            )
            db.add(customer)
            db.flush()
            customers.append(customer)

        product = Product(
            sku="TRYON-PRIVACY-001",
            slug="tryon-privacy-test",
            name="Privacy Test Saree",
            category="Silk Sarees",
            description="Test garment",
            price=100,
            stock_quantity=10,
            is_active=True,
        )
        db.add(product)
        db.flush()

        jobs = []
        for index, customer in enumerate(customers, start=1):
            input_relative = f"tryon/{index}/person.jpg"
            result_relative = f"tryon/{index}/result.jpg" if index == 1 else None
            input_path = media_root / input_relative
            input_path.parent.mkdir(parents=True, exist_ok=True)
            input_path.write_bytes(_jpeg_bytes())
            if result_relative:
                result_path = media_root / result_relative
                result_path.parent.mkdir(parents=True, exist_ok=True)
                result_path.write_bytes(_jpeg_bytes())
            job = TryOnJob(
                customer_id=customer.id,
                product_id=product.id,
                status="completed" if index == 1 else "queued",
                input_image_path=input_relative,
                result_image_path=result_relative,
                consent_recorded_at=datetime.utcnow(),
            )
            db.add(job)
            db.flush()
            jobs.append(job.id)
        db.commit()
        user_ids = dict(users)
        customer_ids = [customer.id for customer in customers]
        product_id = product.id

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)

    def headers(email):
        with TestingSession() as db:
            user_id = user_ids[email]
            user = db.get(User, user_id)
            token = create_access_token(user)
        return {"Authorization": f"Bearer {token}"}

    yield {
        "client": client,
        "headers": headers,
        "Session": TestingSession,
        "jobs": jobs,
        "customers": customer_ids,
        "product_id": product_id,
        "media_root": media_root,
        "public_root": public_root,
    }

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_customer_history_is_scoped_to_own_jobs_and_contains_private_image_urls(tryon_context):
    ctx = tryon_context
    response = ctx["client"].get(
        "/api/v1/virtual-tryon/history",
        headers=ctx["headers"]("customer-one@example.test"),
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["total"] == 1
    assert payload["items"][0]["job_id"] == ctx["jobs"][0]
    assert payload["items"][0]["input_available"] is True
    assert payload["items"][0]["result_available"] is True
    assert "customer_email" not in payload["items"][0]

    other = ctx["client"].get(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][0]}/input",
        headers=ctx["headers"]("customer-two@example.test"),
    )
    assert other.status_code == 404


def test_super_admin_can_view_all_history_and_both_private_images(tryon_context):
    ctx = tryon_context
    headers = ctx["headers"]("super@example.test")
    history = ctx["client"].get("/api/v1/virtual-tryon/history?limit=50", headers=headers)
    assert history.status_code == 200
    assert history.json()["total"] == 2
    assert history.json()["items"][0]["customer_email"]

    job_id = ctx["jobs"][0]
    uploaded = ctx["client"].get(f"/api/v1/virtual-tryon/jobs/{job_id}/input", headers=headers)
    generated = ctx["client"].get(f"/api/v1/virtual-tryon/jobs/{job_id}/result", headers=headers)
    assert uploaded.status_code == 200
    assert generated.status_code == 200
    assert uploaded.headers["cache-control"].startswith("private, no-store")
    assert generated.headers["cache-control"].startswith("private, no-store")


@pytest.mark.parametrize("email", ["admin@example.test", "staff@example.test"])
def test_admin_and_staff_can_view_metadata_but_not_tryon_images(tryon_context, email):
    ctx = tryon_context
    headers = ctx["headers"](email)
    history = ctx["client"].get("/api/v1/virtual-tryon/history", headers=headers)
    uploaded = ctx["client"].get(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][0]}/input", headers=headers
    )
    generated = ctx["client"].get(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][0]}/result", headers=headers
    )
    assert history.status_code == 200, history.text
    item = next(row for row in history.json()["items"] if row["customer_email"] == "customer-one@example.test")
    assert item["customer_name"] == "Customer 1"
    assert item["customer_email"] == "customer-one@example.test"
    assert item["customer_phone"] == "+919876543211"
    assert item["created_at"]
    assert "input_url" not in item
    assert "result_url" not in item
    assert "input_available" not in item
    assert "result_available" not in item
    assert uploaded.status_code == 403
    assert generated.status_code == 403


def test_worker_keeps_customer_photo_for_history_until_retention_cleanup(tryon_context, monkeypatch):
    from app import jobs

    ctx = tryon_context
    public_image = ctx["public_root"] / "garment.jpg"
    public_image.parent.mkdir(parents=True, exist_ok=True)
    public_image.write_bytes(_jpeg_bytes())
    with ctx["Session"]() as db:
        product = db.get(Product, ctx["product_id"])
        db.add(ProductImage(
            product_id=product.id,
            image_path="/media/garment.jpg",
            alt_text="Garment",
            is_primary=True,
        ))
        job = db.get(TryOnJob, ctx["jobs"][0])
        job.status = "queued"
        db.commit()
        job_id = job.id
        input_path = ctx["media_root"] / job.input_image_path

    monkeypatch.setattr(jobs, "SessionLocal", ctx["Session"])
    monkeypatch.setattr(jobs, "_run_tryon_with_fallback", lambda *args: (_jpeg_bytes(), "primary"))
    result = jobs.process_tryon_job(job_id)
    assert result["status"] == "completed"
    assert input_path.is_file()
    with ctx["Session"]() as db:
        completed = db.get(TryOnJob, job_id)
        assert completed.status == "completed"
        assert completed.result_image_path
        assert (ctx["media_root"] / completed.result_image_path).is_file()


def test_worker_marks_transient_provider_failure_as_retrying(tryon_context, monkeypatch):
    from app import jobs

    ctx = tryon_context
    public_image = ctx["public_root"] / "garment.jpg"
    public_image.parent.mkdir(parents=True, exist_ok=True)
    public_image.write_bytes(_jpeg_bytes())
    with ctx["Session"]() as db:
        product = db.get(Product, ctx["product_id"])
        db.add(ProductImage(
            product_id=product.id,
            image_path="/media/garment.jpg",
            alt_text="Garment",
            is_primary=True,
        ))
        job = db.get(TryOnJob, ctx["jobs"][1])
        job.status = "queued"
        db.commit()
        job_id = job.id

    monkeypatch.setattr(jobs, "SessionLocal", ctx["Session"])
    def fail_provider(*args):
        raise RuntimeError("temporary provider timeout")
    monkeypatch.setattr(jobs, "_run_tryon_with_fallback", fail_provider)

    with pytest.raises(RuntimeError):
        jobs.process_tryon_job(job_id)
    with ctx["Session"]() as db:
        assert db.get(TryOnJob, job_id).status == "retrying"

def test_customer_can_delete_own_completed_tryon_images_and_history(tryon_context):
    ctx = tryon_context
    job_id = ctx["jobs"][0]
    headers = ctx["headers"]("customer-one@example.test")
    input_path = ctx["media_root"] / f"tryon/1/person.jpg"
    result_path = ctx["media_root"] / f"tryon/1/result.jpg"
    assert input_path.is_file() and result_path.is_file()

    deleted = ctx["client"].delete(f"/api/v1/virtual-tryon/jobs/{job_id}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    assert not input_path.exists()
    assert not result_path.exists()

    history = ctx["client"].get("/api/v1/virtual-tryon/history", headers=headers)
    assert history.status_code == 200
    assert history.json()["total"] == 0


def test_customer_cannot_delete_another_customers_or_active_tryon(tryon_context):
    ctx = tryon_context
    other_customer = ctx["client"].delete(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][0]}",
        headers=ctx["headers"]("customer-two@example.test"),
    )
    active = ctx["client"].delete(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][1]}",
        headers=ctx["headers"]("customer-two@example.test"),
    )
    assert other_customer.status_code == 404
    assert active.status_code == 409


def test_admin_cannot_delete_customer_tryon_images(tryon_context):
    ctx = tryon_context
    response = ctx["client"].delete(
        f"/api/v1/virtual-tryon/jobs/{ctx['jobs'][0]}",
        headers=ctx["headers"]("admin@example.test"),
    )
    assert response.status_code == 403

def test_tryon_submission_validates_and_records_selected_available_variant(tryon_context, monkeypatch):
    from app.api import tryon as tryon_api
    from app.models_platform import CustomerActivity

    ctx = tryon_context
    garment_path = ctx["public_root"] / "garment.jpg"
    garment_path.parent.mkdir(parents=True, exist_ok=True)
    garment_path.write_bytes(_jpeg_bytes())
    with ctx["Session"]() as db:
        product = db.get(Product, ctx["product_id"])
        db.add(ProductImage(
            product_id=product.id,
            image_path="/media/garment.jpg",
            alt_text="Garment",
            is_primary=True,
        ))
        variant = ProductVariant(
            product_id=product.id,
            variant_type="size",
            variant_value="Free Size",
            stock_quantity=4,
        )
        unavailable = ProductVariant(
            product_id=product.id,
            variant_type="colour",
            variant_value="Out of Stock",
            stock_quantity=0,
        )
        db.add_all([variant, unavailable])
        db.commit()
        variant_id = variant.id
        unavailable_id = unavailable.id

    class FakeConnection:
        def close(self):
            return None

    class FakeQueue:
        def __init__(self, *args, **kwargs):
            pass
        def enqueue(self, *args, **kwargs):
            return None

    monkeypatch.setattr(tryon_api.Redis, "from_url", lambda *args, **kwargs: FakeConnection())
    monkeypatch.setattr(tryon_api, "Queue", FakeQueue)
    headers = ctx["headers"]("customer-one@example.test")
    form = {"product_id": str(ctx["product_id"]), "variant_id": str(variant_id), "consent": "true"}
    created = ctx["client"].post(
        "/api/v1/virtual-tryon/jobs",
        headers=headers,
        data=form,
        files={"person_image": ("customer.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    assert created.status_code == 202, created.text
    with ctx["Session"]() as db:
        activity = db.scalar(select(CustomerActivity).where(
            CustomerActivity.activity_type == "try_on_started"
        ).order_by(CustomerActivity.id.desc()))
        assert activity.details["variant_id"] == variant_id
        assert activity.details["variant"] == "size: Free Size"

    unavailable_form = {**form, "variant_id": str(unavailable_id)}
    rejected = ctx["client"].post(
        "/api/v1/virtual-tryon/jobs",
        headers=headers,
        data=unavailable_form,
        files={"person_image": ("customer.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    assert rejected.status_code == 422



def test_kiosk_tryon_uses_pruna_before_gpt_fallback(monkeypatch):
    from app import jobs

    calls = []

    async def pruna(person, garment, garment_name, prompt=None):
        calls.append(("pruna", person, garment, garment_name, prompt))
        return _jpeg_bytes()

    async def gpt(person, garment, product_name, kiosk_mode=False):
        calls.append(("gpt", person, garment, product_name, kiosk_mode))
        return _jpeg_bytes()

    monkeypatch.setattr(jobs, "_run_pruna", pruna)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt)

    result, provider = jobs._run_tryon_with_fallback(
        b"camera-frame", b"camera-frame", "kiosk-camera-capture.jpg", "Kiosk camera cloth", kiosk_mode=True
    )

    assert result
    assert provider == "Pruna AI"
    assert calls[0][0] == "pruna"
    assert calls[0][1] == calls[0][2] == b"camera-frame"
    assert "same live-camera photograph" in calls[0][4].lower()
    assert len(calls) == 1


def test_kiosk_tryon_falls_back_to_gpt_when_pruna_fails(monkeypatch):
    from app import jobs

    calls = []

    async def pruna(*args, **kwargs):
        calls.append("pruna")
        raise RuntimeError("Pruna temporarily unavailable")

    async def gpt(person, garment, product_name, kiosk_mode=False):
        calls.append(("gpt", kiosk_mode))
        return _jpeg_bytes()

    monkeypatch.setattr(jobs, "_run_pruna", pruna)
    monkeypatch.setattr(jobs, "_run_openai_fallback", gpt)

    result, provider = jobs._run_tryon_with_fallback(
        b"camera-frame", b"camera-frame", "kiosk-camera-capture.jpg", "Kiosk camera cloth", kiosk_mode=True
    )

    assert result
    assert provider == "GPT"
    assert calls == ["pruna", ("gpt", True)]
