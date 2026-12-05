# Runbook: dependency failure (cascading latency / errors)

Signals: several services degrade together; the downstream-most service (the one others call)
degraded first; callers show timeouts or latency close to the dependency's latency.

Confirm:
1. Walk the dependency graph: which anomalous service has no anomalous dependency of its own?
2. Which anomaly started first? The root is usually earliest and downstream-most.
3. Are callers' own resources (CPU, memory) normal? Then they are victims.
4. Did the root change recently (deploy, restart)?

Typical remediation: fix the root service (restart if it is stuck or slow without a deploy; roll back
if a deploy preceded it); do not restart the callers. Verify that the callers recover once the root
does.
