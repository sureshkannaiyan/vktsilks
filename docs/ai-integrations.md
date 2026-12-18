# VKT AI integrations

## Environment

Add the following to `/var/www/vktsilks/shared/.env` without replacing the existing database, JWT, SMTP or Razorpay entries:

```env
# Primary virtual try-on provider
TRYON_PROVIDER=pruna
TRYON_API_KEY=<Pruna API key>
TRYON_API_BASE_URL=https://api.pruna.ai/v1
TRYON_MODEL=p-image-try-on
TRYON_FALLBACK_PROVIDER=openai
TRYON_FALLBACK_ENABLED=true
TRYON_TIMEOUT_SECONDS=75

# Shared OpenAI key for chatbot and image fallback
OPENAI_API_KEY=<OpenAI API key>
OPENAI_IMAGE_MODEL=gpt-image-2.6-sunburst

# Store chatbot
CHATBOT_ENABLED=true
CHATBOT_MODEL=gpt-6.3-astra
CHATBOT_REASONING_EFFORT=medium
CHATBOT_MAX_OUTPUT_TOKENS=900
CHATBOT_RATE_LIMIT_PER_MINUTE=20
```

Do not put Pruna credentials in `OPENAI_API_KEY`, and do not replace the existing live Razorpay key ID/secret/webhook secret. Keep secrets in the VPS environment file only.

## Virtual Try-On flow

1. A signed-in customer selects an active product and uploads a JPEG, PNG or WebP photo.
2. The API requires explicit photo-processing consent and validates the image format, size and pixel count.
3. The original photo is normalized and stored privately while processing.
4. The backend uploads the person and product reference image to Pruna and invokes `p-image-try-on`.
5. If the primary call fails or times out, the backend attempts the configured GPT Image edit fallback.
6. The generated result is normalized, stored privately and delivered only to the authenticated owner of the job.
7. The local copy of the original customer photo is deleted after processing. Provider-side retention is governed by the provider's terms and controls.

Current implementation is synchronous. Before high-volume production, move provider calls to the existing RQ worker infrastructure and add automated deletion/retention for generated results and provider-side files. Verify Pruna and OpenAI model access, organization verification, limits and billing before enabling customer traffic.

## Chatbot data access

The chatbot uses the OpenAI Responses API with a short allowlist of backend functions:
- Search active products and current public prices/stock.
- Read one active product's details and variants.
- Read currently active campaigns.
- Read only the authenticated customer's own recent orders.
- Read a 30-day aggregate sales summary only for authenticated `admin` or `super_admin` users.

It does not accept SQL, execute model-generated queries, write to the database, modify orders, issue refunds, or access arbitrary customer records. Authorization is checked by the backend against the current user record, not by trusting a role or customer ID in the chat message.

The API applies input moderation, Redis-backed rate limiting, bounded conversation history, output limits, allowlisted function calls and metadata-only audit events. Chat message content is not written to the VKT database. The customer-facing API does not disclose provider/model identifiers.

## API endpoints

- `GET /api/v1/chatbot/status`
- `POST /api/v1/chatbot/chat` with JSON `{"message":"Do you have Kanchipuram silk sarees?","history":[]}`
- `GET /api/v1/virtual-tryon/providers`
- `POST /api/v1/virtual-tryon/jobs` as multipart form: `product_id`, `consent=true`, `person_image`
- `GET /api/v1/virtual-tryon/jobs/{job_id}`
- `GET /api/v1/virtual-tryon/jobs/{job_id}/result` (authenticated owner only)

## Verification checklist

- Confirm `CHATBOT_ENABLED=true` and `OPENAI_API_KEY` is present in the service environment.
- Confirm `TRYON_PROVIDER=pruna`, `TRYON_API_KEY` and fallback settings are present.
- Restart `vktsilks-api.service` after changing environment values.
- Check `/api/v1/chatbot/status` and `/api/v1/virtual-tryon/providers`; these endpoints return configuration booleans only.
- Test product lookup, campaign lookup, unauthenticated order denial and admin-only sales summary.
- Test Pruna success, forced Pruna failure with OpenAI fallback, both-provider failure, invalid upload, missing consent and cross-customer result denial.
- Do not enable Razorpay live checkout based on these AI integration tests; payment expiry worker and webhook lifecycle checks remain a separate release gate.
