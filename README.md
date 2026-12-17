# VKT Silks & Sarees

Responsive ecommerce website for VKT Silks & Sarees, Woraiyur, Tiruchirappalli, Tamil Nadu.

## Current repository state

- `index.html`: initial responsive homepage scaffold using the VKT wine, antique-gold and heritage design direction.
- The supplied homepage reference was inspected. It is a 13.86 MB standalone HTML document with large embedded base64 image assets. It has not yet been imported verbatim; a direct initial upload exceeded the available GitHub connection's request handling.
- No backend, database, authentication, payment integration or AI provider integration is implemented yet.

## Agreed product scope

The implementation specification includes:
- Ecommerce catalogue, inventory, cart, checkout, Razorpay/COD and order management.
- Super Admin, Admin, Staff and Customer roles with backend-enforced permissions.
- Product media upload preview/approval and WebP processing.
- Seasonal, short-term and hour-based campaigns with server-calculated prices.
- CMS popup/announcement manager and seasonal theme manager.
- Camera-based Virtual Try-On with catalogue or customer-held garment selection, 3-second capture and provider routing.
- Optional customer body measurements; never required to run ordinary image-based try-on.
- AI shopping assistant, CRM/email, reviews, analytics, AI usage/cost controls, privacy and system monitoring.

## Development principles

1. Inspect and preserve the supplied homepage's brand, content hierarchy and visual direction as the production UI is built.
2. Keep secrets and provider credentials server-side.
3. Enforce authorization, pricing, inventory and payment verification on the backend.
4. Keep customer body measurements optional and only transmit them when the customer explicitly opts in and the selected provider supports them.
5. Validate provider capabilities and exact API model identifiers before integration.
6. Add migrations and tests alongside each backend feature.

## Next implementation stages

1. Bring the supplied homepage source and media into a maintainable asset structure.
2. Establish frontend and FastAPI application structure.
3. Add PostgreSQL schema/migrations, authentication and role permissions.
4. Implement catalogue, media pipeline, pricing and campaigns.
5. Implement cart, checkout, payments and order lifecycle.
6. Implement Virtual Try-On and remaining CMS/AI/CRM/analytics modules.
7. Add automated tests, deployment configuration, monitoring and backup procedures.
