# VKT Silks outbound email configuration

The application sends all automated email through the dedicated mailbox
`contact@vktsilksandsarees.in`. OTPs, order confirmations and payment invoices
are archived in the `outbound_emails` database table. Each message is also
copied into the mailbox's IMAP Sent folder. SMTP delivery and Sent-folder
archiving are tracked separately in the Email Centre dashboard.

## GoDaddy Professional Email powered by Titan

GoDaddy's current documented settings for Professional Email powered by Titan:

- SMTP: `smtpout.secureserver.net`, port `465`, SSL/TLS
- IMAP: `imap.secureserver.net`, port `993`, SSL/TLS
- Username on both: full mailbox address
- Password on both: mailbox password (not the GoDaddy account password)

References:
- https://www.godaddy.com/en-in/help/set-up-third-party-plugins-or-websites-using-smtp-settings-42788
- https://www.godaddy.com/en-in/help/use-imap-settings-to-add-my-professional-email-powered-by-titan-to-a-client-32204

## Shared production .env

Add these values to the existing shared `.env` file. Do not commit this file.

```dotenv
SMTP_HOST=smtpout.secureserver.net
SMTP_PORT=465
SMTP_USERNAME=contact@vktsilksandsarees.in
SMTP_PASSWORD=YOUR_MAILBOX_PASSWORD
SMTP_FROM_EMAIL=contact@vktsilksandsarees.in
SMTP_FROM_NAME=VKT Silks & Sarees
SMTP_USE_TLS=false
IMAP_HOST=imap.secureserver.net
IMAP_PORT=993
IMAP_SENT_FOLDER=Sent
EMAIL_ARCHIVE_KEY=GENERATE_A_FERNET_KEY
```

Generate the archive encryption key on a trusted machine with the backend
virtual environment active:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Paste the generated key into `EMAIL_ARCHIVE_KEY`. Keep it in the password
manager and secure backups. Do not rotate or lose it without first re-encrypting
the archived email records; without it, archived message bodies cannot be read.

## Dashboard and delivery behaviour

- The Email Centre is available to Super Admin, Admin and Staff roles.
- Message bodies are encrypted before being stored in PostgreSQL.
- OTPs are not written to application logs or stored in plaintext.
- A message is marked `sent` only after SMTP delivery and IMAP Sent-folder
  archival both succeed.
- If SMTP succeeds but IMAP APPEND fails, it is marked
  `sent_archive_pending`; an Admin or Super Admin can retry only the Sent-folder
  sync from the dashboard without sending the customer a duplicate.
- Failed SMTP attempts remain visible in the dashboard.
- The app sends order confirmations for COD checkout and payment invoices after
  Razorpay capture or when COD payment is marked paid.
- Customer checkout/payment is not rolled back if the mail provider is down.

After setting the .env values, restart the VKT API service and test the
mailbox from the production host. Verify a registration OTP arrives, a test
order email appears in both the dashboard and the actual Sent folder, and the
dashboard reports both SMTP and IMAP status as successful.

If the Sent folder is named differently in the GoDaddy webmail account, update
`IMAP_SENT_FOLDER` to its exact folder name.
