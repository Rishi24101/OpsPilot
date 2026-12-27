# Inventory inconsistency troubleshooting guide

Service: product. Environment: production. Category: inventory inconsistency.

## Symptoms

Available stock differs from reservations after event delivery delay or consumer restart. Orders may be accepted for items that are no longer available.

## Verified remediation

Pause new reservations for affected stock keeping units, compare event offsets with the authoritative stock ledger, replay missing idempotent events, and reconcile reservations. Verify that duplicate events cannot decrement stock twice. Resume traffic after the ledger and reservations agree.
