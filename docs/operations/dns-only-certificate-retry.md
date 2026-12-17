# Origin certificate retry

The site owner confirmed that Cloudflare DNS records were switched to DNS-only on 2026-12-17. This deployment retries Caddy automatic TLS certificate issuance and verifies origin/public HTTPS health.
