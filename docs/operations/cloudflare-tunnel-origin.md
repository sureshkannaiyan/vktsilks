# Cloudflare Tunnel origin

The deployment configures a loopback-only Caddy HTTP origin at 127.0.0.1:8080. Configure Cloudflare Tunnel public hostnames for the apex and www hostnames to http://127.0.0.1:8080. TLS terminates at Cloudflare.
