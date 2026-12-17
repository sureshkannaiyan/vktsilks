# VKT Admin Console (initial)

This is a lightweight vanilla HTML admin console for the API foundation.

## Run locally

1. Start the backend from `backend/` after migrations and Super Admin bootstrap.
2. Configure `CORS_ORIGINS=http://localhost:5500` in backend `.env`.
3. Serve the repository's `frontend/` directory with a local static server, for example:

```bash
python -m http.server 5500
```

4. Open `http://localhost:5500/admin/` and sign in with the initial Super Admin or a created Admin/Staff account.
5. Set the API base URL to the running backend, for example `http://localhost:8000/api/v1`.

The console currently supports campaign create/list/activate/pause, CRM customer/lead/follow-up workflows, Super Admin site settings and homepage section draft/publish fields, and Admin/Staff account management for Super Admin.

## Current limitations

This is an operational starter screen, not the finished admin design. It supports product catalogue editing, stock and variant management, product image uploads, Super Admin brand-image uploads (JPEG/PNG/WebP normalized to WebP), dashboard KPIs, campaigns, CRM customer/lead/follow-up workflows, basic customer 360, and order processing. Razorpay online payment processing, shipping/tax settings, and advanced CRM segmentation are not implemented yet. The API supports wishlist, but the customer-facing storefront UI is still pending. COD checkout and order processing are included in the API foundation. Use HTTPS in deployed environments. Access tokens are held in page memory only and are cleared on sign-out/page reload.
