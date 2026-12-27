# Sample commerce service architecture

The sample commerce flow uses user for customer records, product for catalog and inventory, order for order writes and orchestration, and payment for payment processing. Order depends on user, product, and payment. A payment dependency failure must not silently mark an order paid. Reservation and payment operations use idempotency keys. Each service emits correlation IDs so incident investigations can link errors and latency across dependencies.
