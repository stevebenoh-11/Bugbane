# Runbook: traffic surge

Signals: request rate (`rps`) several times its baseline at the entry point (gateway), CPU rising
across services, latency rising with load; no deploy and no single failing dependency.

Confirm:
1. Did `rps` rise before latency and CPU? (load first, symptoms second)
2. Is the increase at the edge (gateway) and proportional downstream?
3. Are errors caused by saturation (timeouts, pool limits) rather than new bugs?

Typical remediation: scale out the saturated services; keep it until traffic returns to baseline;
then scale back in. Restarting or rolling back does not help.
