from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from app.db import Base, get_db
from app.main import app
from app.api import auth_otp

def test_registration_login_and_password_reset_flow(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    sent_codes = []
    monkeypatch.setattr(auth_otp, "_send_otp", lambda db, email, code, purpose: sent_codes.append((email, code, purpose)))
    client = TestClient(app)
    email = "vkt-otp-flow@example.com"
    original_password = "Vkt" + "1234@"
    new_password = "Silk" + "6789@"

    try:
        requested = client.post("/api/v1/auth/register/request-otp", json={
            "full_name": "VKT Test Customer",
            "email": email,
            "password": original_password,
            "phone": None,
        })
        assert requested.status_code == 200
        assert sent_codes[-1][2] == "register"
        registration_code = sent_codes[-1][1]

        created = client.post("/api/v1/auth/register/verify", json={
            "full_name": "VKT Test Customer",
            "email": email,
            "password": original_password,
            "phone": None,
            "otp": registration_code,
        })
        assert created.status_code == 200
        token = created.json()["access_token"]
        assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token}).status_code == 200

        logged_in = client.post("/api/v1/auth/login", json={"email": email, "password": original_password})
        assert logged_in.status_code == 200

        client.post("/api/v1/auth/password/forgot", json={"email": email})
        assert sent_codes[-1][2] == "reset"
        reset_code = sent_codes[-1][1]
        reset = client.post("/api/v1/auth/password/reset", json={
            "email": email,
            "otp": reset_code,
            "new_password": new_password,
        })
        assert reset.status_code == 200
        assert client.post("/api/v1/auth/login", json={"email": email, "password": original_password}).status_code == 401
        assert client.post("/api/v1/auth/login", json={"email": email, "password": new_password}).status_code == 200
        assert client.post("/api/v1/auth/register", json={
            "full_name": "Bypass",
            "email": "bypass@example.com",
            "password": original_password,
        }).status_code == 410
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(engine)
        engine.dispose()
