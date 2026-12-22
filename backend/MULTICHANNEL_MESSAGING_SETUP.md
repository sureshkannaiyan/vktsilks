# MSG91 multi-channel messaging setup

VKT admin users can select Email, SMS, WhatsApp, or any combination for each message. Email uses the existing SMTP/IMAP archive. SMS uses MSG91 DLT Flow. WhatsApp uses the MSG91 WhatsApp template bulk API.

## Environment
```dotenv
MSG91_ENABLED=false
MSG91_AUTHKEY=
MSG91_SMS_TEMPLATE_ID=
MSG91_SMS_CAMPAIGN_TEMPLATE_ID=
MSG91_SMS_URL=https://control.msg91.com/api/v5/flow
MSG91_TIMEOUT_SECONDS=15
MSG91_WHATSAPP_ENABLED=false
MSG91_WHATSAPP_INTEGRATED_NUMBER=
MSG91_WHATSAPP_URL=https://control.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk
```

## SMS
Configure an approved DLT Flow template whose body has a single variable mapped to `VAR1`; the composed message is sent as that variable. Set `MSG91_SMS_CAMPAIGN_TEMPLATE_ID` to its Flow ID. The existing `MSG91_SMS_TEMPLATE_ID` remains dedicated to order notifications.

## WhatsApp
Configure the integrated WhatsApp Business number in international digits and enable `MSG91_WHATSAPP_ENABLED` only after the MSG91 sender is active. In the admin composer enter the approved template name and language code, and provide body variables in template order. The adapter sends MSG91's documented template bulk payload; template approvals are not needed to merge or deploy the code, but provider delivery will be rejected until sender/template approvals are complete.

## Consent and logs
Database customers must have the existing communication-consent flag. External email/mobile recipients require explicit confirmation in the composer. Every channel result is reported separately and recorded in `outbound_messages`. An MSG91 accepted response means the provider accepted the request, not handset delivery confirmation.
