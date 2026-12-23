# VKT Silks & Sarees platform API

FastAPI backend foundation for the VKT-only ecommerce, campaign, CRM and configurable storefront platform. The architecture is prepared for future separate client deployments; multi-tenancy is not part of the current implementation.

## Local setup

1. Create a Python virtual environment.
2. Install dependencies: `pip install -r requirements.txt`.
3. Copy `.env.example` to `.env`; configure PostgreSQL, Redis, a strong `JWT_SECRET`, and exact `CORS_ORIGINS`.
4. From the `backend` directory, run migrations and start the API:

```bash
alembic upgrade head
uvicorn app.main:app --reload
```

## First Super Admin

After applying migrations, set `SUPERADMIN_NAME`, `SUPERADMIN_EMAIL`, and `SUPERADMIN_PASSWORD` in the environment, then run once from `backend`:

```bash
python scripts/create_superadmin.py
```

The bootstrap utility refuses to create another Super Admin if one already exists. Use a unique strong password and remove the bootstrap credentials from the environment after use.

## API foundation

- `GET /healthz`
- `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `GET /api/v1/auth/me`
- Customer address book, wishlist, cart, COD checkout and order history under `/api/v1/account/addresses`, `/api/v1/wishlist`, `/api/v1/cart`, `/api/v1/checkout/cod`, and `/api/v1/orders`
- Protected order processing and COD payment-status APIs under `/api/v1/admin/orders`
- Admin dashboard KPIs and campaign performance under `/api/v1/admin/dashboard/summary` and `/api/v1/admin/reports/campaigns`
- `GET /api/v1/products`, `GET /api/v1/products/categories`, `GET /api/v1/products/{slug}` (includes campaign-adjusted display price, variants, search, filters and sorting)
- `GET /api/v1/campaigns/active`, `GET /api/v1/campaigns/products/{id}/price`
- `GET /api/v1/storefront/settings`, `GET /api/v1/storefront/homepage`
- Protected product catalogue, variant, inventory, publish/unpublish and product-media operations under `/api/v1/admin/products` and `/api/v1/admin/media/products`
- Protected campaign create/list/status operations under `/api/v1/admin/campaigns`
- Protected Super Admin branding and homepage settings under `/api/v1/admin/site-settings` and `/api/v1/admin/homepage/sections`
- Protected Super Admin brand image upload: `POST /api/v1/admin/media/brand` (JPEG, PNG and WebP input; normalized to WebP)
- Protected Super Admin user management under `/api/v1/admin/users`
- Admin-only aggregate Virtual Try-On queue monitoring at `GET /api/v1/admin/virtual-tryon/queue` (queued, started, scheduled retries and failed counts)
- Protected CRM customer, lead and follow-up operations under `/api/v1/admin/crm/`
- `GET /api/v1/virtual-tryon/providers`, authenticated `POST /api/v1/virtual-tryon/jobs` (returns HTTP 202 immediately), job status and private result delivery. Provider work runs in the dedicated Redis/RQ `tryon` queue; Pruna is primary and the configured image service is automatic fallback. Photo consent is mandatory.

Campaigns are created as drafts. Activation is a separate protected action. Only one eligible campaign is applied to a product: lowest numeric priority wins, then lowest campaign ID. The catalogue's base price is not mutated. Checkout must recalculate and validate the same campaign price server-side before an order is created.

## Current limitations

This is an incremental backend foundation, not a production-ready ecommerce platform. The supplied original VKT homepage and image assets are not yet imported. The admin console is an initial operational screen, not the finished admin experience. Live provider credentials, provider smoke tests, generated-result retention automation, queue monitoring and full end-to-end tests remain to be completed before production-scale usage. Virtual Try-On is asynchronous: the API persists a queued job and a dedicated RQ worker performs provider calls outside the request lifecycle. Keep the worker service running alongside the API. Local private result media is retained for seven days by default (configurable with `TRYON_RESULT_RETENTION_DAYS`) and then cleaned by a daily systemd timer. Pruna states that uploaded files, generated outputs and prediction logs are automatically deleted within one hour after prediction; copies held by its inference provider are deleted within seven days. GPT-6.3 Astra chatbot uses allowlisted read-only SQLAlchemy queries and does not provide arbitrary SQL or write access. Chatbot is controlled by CHATBOT_ENABLED and requires OPENAI_API_KEY.


## GPT chatbot database isolation and transcript history

The public VKT assistant uses a separate PostgreSQL login through `CHATBOT_DATABASE_URL`. It must never reuse the application database credentials. Provision the role once, using a unique random password:

1. Review `backend/sql/chatbot_readonly_role.sql`. Replace the password placeholder with a strong random secret.
2. Run the script as the database owner against the VKT database (the script grants CONNECT on the current database). It grants column-level SELECT only on public product, variant and active-campaign source tables. It grants no customer, user, order, payment, wallet, CRM, staff, try-on, cost-price, or mutation permissions.
3. Set `CHATBOT_DATABASE_URL` in the protected server `.env` to the dedicated `vkt_chatbot_ro` login. URL-encode special characters in the password. Do not commit this URL or password.
4. Restart the API. The storefront remains available if this setting is missing, but the GPT chat status remains unavailable until the separate account is configured.
5. Verify the role cannot SELECT from `customers`, `orders`, `payments`, or `tryon_jobs`, and cannot UPDATE `products`. The chatbot also marks its catalogue transaction read-only and selects only approved product/campaign columns.

Chat turns are stored in `chat_interactions` for later review. Email addresses, Indian mobile numbers, long numeric identifiers, PAN-like IDs and common UPI IDs are redacted before model forwarding and transcript storage. No account ID, customer ID, IP address, auth token or device identifier is stored. Staff, Admin and Super Admin can view the paginated, read-only history in the dashboard's **AI Chat History** section. Access is enforced by the backend role check; hiding a navigation item is not used as a security boundary.

The storefront chat displays a small AI-generated-content warning asking customers to verify prices, offers and availability and not to share personal or payment information. Transcript history contains user messages and model responses, so dashboard access should remain limited to authorized VKT staff and admins.
