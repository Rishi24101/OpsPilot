# Catalog memory and latency troubleshooting

Service: product. Environment: production. Category: memory exhaustion and latency spike.

## Symptoms

Memory use climbs after a cache refresh, garbage collection pauses increase, and HTTP requests time out. Search dependency failures can amplify latency spikes.

## Verified remediation

Compare memory profiles and cache size with the previous deployment. Reduce cache admission, restore the search dependency, and roll back a confirmed memory regression. Confirm p95 latency and heap utilization stabilize before increasing traffic.
