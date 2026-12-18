# Restore the original VKT storefront homepage

The canonical design source is the original `vktsilks.html` handoff. Keep that file unchanged as the source input; the adapter copies it into `frontend/storefront/index.html` and preserves its inline images, weaving-story sections, hero carousel, and original layout.

## Run the adapter

From the repository root, place the original `vktsilks.html` file in the repository root (or pass its path explicitly), then run:

```bash
python3 scripts/adapt_original_homepage.py --source vktsilks.html
```

The script creates a timestamped backup of the currently checked-in homepage before replacing it. It attaches `/storefront-integration.js`, keeps the original `.signin-tool`, `.cart-tool`, `.cat`, search, and product-grid hooks, and prevents the account modal from closing when a customer clicks inside the registration form.

## Features connected by the existing integration module

- Live product catalogue, campaign pricing, product images, category filtering and search
- Customer sign-in and email OTP registration/verification
- Wishlist, cart, saved delivery addresses and COD checkout
- Customer-consented Virtual Try-On job submission and result display

The deploy workflow validates the homepage hooks and the OTP/cart/try-on integration module before packaging a release. Do not remove the existing integration script or its OTP handlers.
