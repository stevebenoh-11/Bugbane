# Runbook: database issue (pool exhaustion / slow queries)

Signals: `db_pool_in_use` at or near its maximum, latency of DB-backed endpoints rising, timeouts
acquiring connections, errors mentioning the pool or the database.

Confirm:
1. Is the pool saturated in one service only (connection leak) or everywhere (database slow)?
2. Did the database itself degrade (shop-db health, its latency) or only the clients?
3. Did a deploy change queries (slow-query release) recently?

Typical remediation: restart the service holding the pool (releases leaked connections); roll back a
release that introduced slow queries; never touch the database directly from automation.
