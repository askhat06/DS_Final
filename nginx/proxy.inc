# Shared proxy settings for the API locations (included from default.conf).
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;

proxy_connect_timeout 2s;
proxy_read_timeout 30s;

# Fail over to the next replica on connection errors / 502 / 503.
# POST and other non-idempotent requests are NOT retried once sent
# (no "non_idempotent" flag); clients retry them with Idempotency-Key.
proxy_next_upstream error timeout http_502 http_503;
proxy_next_upstream_tries 2;

# which replica answered; handy for the failover demo
add_header X-Upstream $upstream_addr always;
