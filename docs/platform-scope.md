# VKT Silks & Sarees Platform Scope

## Product direction

Build one unified, single-business platform for VKT Silks & Sarees. The first deployment is exclusively for VKT. Keep the presentation layer and business identity configurable so the codebase can be adapted for another client in a future deployment. Do not introduce tenant isolation, tenant switching, or multi-tenant billing in this phase.

## User roles

- **Super Admin:** Full platform control. Manage business identity, logo, favicon, brand colours, homepage sections, banners, images, navigation, footer, content blocks, users, roles, and platform configuration.
- **Admin:** Manage VKT catalogue, inventory, orders, customers, campaigns, CRM, and reports within assigned permissions.
- **Staff:** Perform explicitly permitted operational tasks such as product updates, order processing, enquiry handling, campaign operations, and customer follow-ups.
- **Customer:** Browse, register, manage profile and addresses, wishlist, cart, checkout, orders, and Virtual Try-On history.

Enforce permissions on the server for every protected operation; hiding a UI control is not authorization.

## Core modules

### 1. Storefront and content management
- Preserve and integrate the supplied VKT homepage design and image assets.
- Responsive layouts for mobile, tablet, desktop, kiosk, and large displays.
- Super Admin-managed logo, favicon, brand palette, hero banners, homepage images, text, section visibility/order, navigation, footer, and contact/social links.
- Store media in managed storage with validation, optimized image variants, and safe replacement workflows.
- Provide preview and publish/draft workflow for homepage changes.

### 2. Ecommerce
- Product catalogue, categories, product details, galleries, variants, sizes, colours, SKU, inventory, availability, search, filters, and sorting.
- Customer accounts, addresses, wishlist, cart, checkout, order confirmation, order history, and order status tracking.
- Razorpay and Cash on Delivery payment methods.
- Preserve immutable order-item price snapshots so later product or campaign changes cannot alter existing orders.

### 3. Campaign management
- Create, edit, schedule, activate, pause, and end campaigns.
- Date/time windows, including short-term and hour-based offers.
- Fixed-amount and percentage discounts.
- Target all products, selected categories, or selected products.
- Campaign priority and deterministic overlap rules.
- Display campaign badges, offer prices, and countdowns where appropriate.
- Recalculate and validate payable prices on the server at checkout; never trust client-submitted prices.
- Keep base product prices separate from campaign price calculations.
- Track campaign usage, orders, revenue, and performance.
- Admin and permitted staff access with audit history.

### 4. CRM
- Customer 360 profile with contact details, addresses, preferences, consent, source, and lifecycle status.
- Enquiries and leads from website, phone, and showroom/walk-in channels.
- Lead stages: new, contacted, interested, converted, and lost (configurable).
- Assign owners, add notes, schedule follow-ups, and track outcomes.
- Customer segments such as new, returning, VIP, inactive, and high-value, based on configurable criteria.
- Purchase history, wishlist activity, campaign response, and Virtual Try-On activity where consent and retention settings allow.
- Loyalty/rewards foundation; do not promise points or rewards until rules are configured.
- Staff activity and conversion reports.
- Communication preferences, consent records, opt-out handling, and access controls.

### 5. Virtual Try-On
- Product-linked Virtual Try-On entry point.
- Camera capture or validated photo upload, consent, job status, retry/error handling, and customer history.
- Provider adapter boundary so a selected provider can be integrated without coupling the rest of the platform to one vendor.
- Secure media handling, queueing, concurrency limits, usage limits, and cost monitoring.
- Do not call a provider or claim generation is available until credentials, API contract, and provider selection are configured and tested.

### 6. Reporting and audit
- Sales, orders, inventory, products, customer acquisition/retention, campaign performance, CRM pipeline, and Virtual Try-On usage.
- Audit sensitive admin/staff changes, campaign price rules, homepage publishing, and role changes.

## Architecture principles

- Single VKT business instance for the initial release.
- Configurable brand/business settings, not hardcoded VKT branding in reusable layouts.
- Shared customer, product, order, campaign, CRM, and Virtual Try-On identifiers and relationships.
- Server-side authorization and validation.
- Server-side price calculation and immutable order snapshots.
- Consent-aware CRM and Virtual Try-On event collection.
- Database migrations, automated tests, backups, structured logs, and operational health checks before production.
- Future client reuse should be achieved through a separate configured deployment initially; multi-tenancy is explicitly out of scope until separately approved.

## Delivery sequence

1. Inspect and integrate the supplied VKT homepage and assets; establish responsive storefront and configurable content/branding.
2. Complete catalogue, variants, inventory, and admin product workflows.
3. Implement campaign engine and price calculation.
4. Implement customer accounts, wishlist, cart, checkout, payment integration, and order workflows.
5. Implement CRM customer 360, enquiries, lead pipeline, assignments, and follow-ups.
6. Integrate a selected Virtual Try-On provider through the adapter boundary.
7. Complete dashboards, reports, audit, security, automated tests, deployment, and operational documentation.

## Acceptance principles

- A Super Admin can change VKT logo, brand settings, homepage content, banners, and images without code changes.
- VKT can operate ecommerce, campaigns, CRM, and Virtual Try-On from one application and shared data model.
- Campaign prices are consistent across product page, cart, and checkout, and are validated server-side.
- Staff access is permission-controlled and auditable.
- The initial installation serves VKT only; no multi-tenant functionality is implied.
- Features that depend on third-party credentials or provider contracts remain clearly marked as pending until verified end-to-end.
