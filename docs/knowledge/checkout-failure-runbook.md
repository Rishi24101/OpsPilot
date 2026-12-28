# Checkout and payment failure runbook

Service: order and payment. Environment: staging or production. Category: payment failure.

## Symptoms

Checkout returns HTTP 500 while payment authorization times out. Payment failures can also arise when the upstream gateway is unavailable. Check the correlated request ID and payment state before retrying.

## Verified remediation

Confirm gateway status, isolate the affected deployment, and pause automatic retries if authorization state is unknown. Use an idempotency key when retrying a confirmed failed authorization. Reconcile pending payments with the gateway before closing the incident. Roll back the checkout deployment only when the error began with that deployment.
