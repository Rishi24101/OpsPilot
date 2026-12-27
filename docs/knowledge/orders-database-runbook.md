# Order database connection failure runbook

Service: order. Environment: production. Category: database connection failure.

## Symptoms

Order writes fail with connection pool exhaustion, increased queue wait, and HTTP 500 responses. Latency rises before errors during a dependency outage.

## Investigation

Inspect active PostgreSQL connections, pool wait time, recent deployment changes, and slow transactions. Determine whether the database is unreachable or the application has leaked connections.

## Verified remediation

Reduce admission rate, terminate only confirmed abandoned transactions, and restore the failed dependency. If the pool leak started with a deployment, roll back that deployment and confirm queue depth returns to baseline. Do not increase pool limits until database capacity is verified.
