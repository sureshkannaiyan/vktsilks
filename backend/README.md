# VKT Silks & Sarees API

Initial FastAPI foundation for the ecommerce catalogue and Virtual Try-On workflow.

## Local setup

1. Create a virtual environment and install `requirements.txt`.
2. Copy `.env.example` to `.env` and configure PostgreSQL.
3. Run from the `backend` directory:

```bash
uvicorn app.main:app --reload
```

## Current API

- `GET /healthz`
- `GET /api/v1/products`
- `GET /api/v1/products/{slug}`
- `GET /api/v1/virtual-tryon/providers`

The Try-On job creation endpoint intentionally returns 501 until a provider is selected and secure image upload, consent, queueing, retention and result delivery are implemented. No provider API is called by this scaffold.

## Production requirements still outstanding

Authentication and role-based authorization, Alembic migrations, product/admin CRUD, secure media processing, cart and checkout, Razorpay verification/webhooks, COD order flow, inventory reservation, customer privacy controls, Try-On provider integration and automated tests.
