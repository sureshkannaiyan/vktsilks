# MSG91 transactional SMS setup

VKT uses the MSG91 SMS Flow API: `POST https://control.msg91.com/api/v5/flow`.

## MSG91 dashboard prerequisites

1. Activate SMS on the MSG91 account and create/approve the required Indian DLT entity, sender ID, and content template.
2. Create a Flow using the approved DLT template. Configure its variables in this exact order:
   - `VAR1`: VKT order number
   - `VAR2`: event label (for example, Order shipped)
   - `VAR3`: order total in INR
3. Copy the Flow's template ID and account Authkey.
4. Configure the environment variables below on the production server. Never commit the Authkey.

```dotenv
MSG91_ENABLED=true
MSG91_AUTHKEY=
MSG91_SMS_TEMPLATE_ID=
MSG91_SMS_URL=https://control.msg91.com/api/v5/flow
MSG91_TIMEOUT_SECONDS=15
```

Restart the API service after updating the server environment. The integration sends transactional SMS for COD order confirmation, successful Razorpay payment, and supported order/payment status changes. It uses the customer's saved mobile number, falling back to the phone number in the order's shipping address. Indian 10-digit numbers are normalized to country code 91.

## Delivery tracking and safeguards

- Each order/event has a unique deduplication key.
- Requests and provider outcomes are stored in `outbound_sms`; the API's accepted response means MSG91 accepted the request, not that the handset received it.
- A failed provider request is recorded and does not interrupt checkout, payment capture, or an order status update.
- Only transactional order notifications are sent; no marketing campaign messages are sent by this integration.

## WhatsApp

WhatsApp is a separate MSG91 channel. It requires an approved WhatsApp Business sender and approved utility templates. It is not enabled by this SMS configuration and should be configured separately after VKT's WhatsApp sender and template names/languages are available.
