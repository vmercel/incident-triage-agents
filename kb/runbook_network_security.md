# Network and security runbook

## ERR_TLS_EXPIRED
Symptoms: clients fail the TLS handshake, browsers show certificate expired.
Resolution: renew the certificate, reload the ingress, verify the full chain. Add an expiry alert 21 days ahead.
Verify: openssl s_client shows a valid chain and the new expiry date.

## ERR_RATE_LIMITED
Symptoms: HTTP 429 from a partner or internal API.
Resolution: back off with exponential retries, check the client quota, and raise the limit only if the traffic is legitimate. In dev or sandbox environments this is usually expected and low impact.
