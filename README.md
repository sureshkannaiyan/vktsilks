# VKT Silks & Sarees

Customer ecommerce and store-management platform for VKT Silks & Sarees, Woraiyur, Tiruchirappalli, Tamil Nadu. The current deployment target is one dedicated VKT store; branding and homepage content are configurable by Super Admin so the codebase can later be reused for separate client deployments.

## Current implementation

### Customer storefront
- `frontend/storefront/index.html` is the first API-connected customer storefront.
- Responsive VKT heritage styling (navy, wine, antique gold and cream).
- Reads public brand settings and published homepage sections from the CMS API.
- Product catalogue with category selection, search, sorting, pagination and campaign prices.
- Customer registration/login, wishlist, cart, saved delivery addresses and COD checkout.
- Virtual Try-On product action with explicit photo consent, private result delivery and provider failover.

### Backend
- FastAPI application, SQLAlchemy models and Alembic migrations.
- PostgreSQL support with SQLite development/test fallback.
- JWT authentication and backend-enforced roles: Super Admin, Admin, Staff and Customer.
- Product catalogue, categories, variants, inventory, product/brand media upload and WebP normalization.
- Public CMS endpoints and Super Admin-only site settings/homepage section editing.
- Scheduled, short-term and hour-based campaigns; server-side price calculation without mutating catalogue prices.
- Customer CRM profile/timeline, leads and follow-ups.
- Customer address book, wishlist, cart, COD checkout, order history and admin order operations.
- Dashboard KPIs, campaign reporting and audit events for sensitive administrative actions.

### Administration
- `frontend/admin/index.html` provides the initial administration console for dashboard, products, stock/variants, orders, campaigns, CRM, staff, branding and homepage sections.

## Important current limitations

- The original supplied `vktsilks.html` (13.86 MB) and extracted image/CSS/JS package are available as the project source reference but are **not yet committed into this repository**. The new storefront is an API-connected first implementation and is not yet a pixel-faithful import of that original homepage. Preserve and integrate the original design/assets in the next storefront pass.
- Razorpay checkout and payment signature/webhook lifecycle are implemented separately; production activation still requires the inventory-expiry worker and webhook end-to-end verification. COD remains available.
- Virtual Try-On now uses Pruna P-Image-Try-On as primary and GPT-Image-2.6 Sunburst as a configurable fallback. Processing currently runs synchronously in the API request; move to the RQ worker before high-volume production. Customer originals are removed from local storage after processing, while generated results remain private behind authenticated delivery.
- The GPT-6.3 Astra storefront chatbot is available when CHATBOT_ENABLED=true. It uses an allowlisted read-only data-tool layer for products, campaigns, the authenticated customer's orders, and admin-only aggregate sales. It does not expose raw SQL or database writes. Redis-backed request limiting and moderation are enabled.
- The new AI flows require live-provider smoke tests using configured Pruna/OpenAI credentials, plus browser/device testing for upload, fallback, chat and accessibility.
- No production deployment or production security review is claimed.

## Local development

1. Create a Python 3.12 virtual environment.
2. Install backend dependencies:
   `pip install -r backend/requirements-dev.txt`
3. Configure `backend/.env` with a database URL and a strong JWT secret. Do not commit credentials.
4. Run migrations from the backend directory:
   `alembic upgrade head`
5. Start the API from the backend directory:
   `uvicorn app.main:app --reload`
6. Serve `frontend/storefront/` as the customer website and `frontend/admin/` as the administration console. Configure the web server so `/api/v1` and `/media` are reverse-proxied to FastAPI.

## CI

GitHub Actions workflow: `.github/workflows/backend-ci.yml`

It checks Python compilation, admin-console JavaScript syntax, unit tests and Alembic migration on SQLite. The storefront JavaScript syntax check is included in the workflow. A green CI run verifies these automated checks only; it does not replace browser-based checkout tests, PostgreSQL integration tests, deployment checks or security review.

## Agreed development principles

1. Preserve the supplied VKT brand, homepage content hierarchy and media when the original assets are imported.
2. Keep API keys and payment/provider credentials server-side.
3. Enforce authorization, campaign pricing, inventory and payment verification on the backend.
4. Keep body measurements optional and only transmit them with explicit customer consent if a selected provider supports them.
5. Verify provider capabilities and exact API model identifiers before enabling Virtual Try-On.
6. Add migrations and tests alongside backend changes.
