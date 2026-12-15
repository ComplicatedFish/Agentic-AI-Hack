# INC-2041: Checkout API timeouts (sample data)

Date: 2026-12-02
Severity: SEV-2
Service: checkout-api

Between 14:05 and 14:50 UTC, 18% of checkout requests timed out. Root cause: the payment
client retried failed calls to the Stripe gateway 5 times with no backoff, which exhausted
the connection pool during a gateway slowdown. Fix: limit retries to 3 with exponential
backoff (200 ms base) and add a circuit breaker. Owner: Priya N. Follow-up ticket: SUP-877.
