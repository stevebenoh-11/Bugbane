# Runbook: resource exhaustion (memory / CPU)

Signals: memory (`mem_mb`, `mem_pct`) climbing steadily toward the container limit, a predicted
exhaustion ETA, CPU pinned near the limit, OOM kills or restarts.

Confirm:
1. Is the growth monotonic (a leak) or does it follow traffic? Compare the memory slope with `rps`.
2. Is there an OOM event or `oom_killed` on the container? Restarts count rising?
3. Did anything change recently (deploy, config)? A leak right after a deploy points to the release.
4. Are callers slowing down only because this service is slow (they are victims, not causes)?

Typical remediation (lowest risk first): restart the service (clears leaked memory, buys time);
scale out if load-driven; roll back if the leak started with a deploy. Restart is a stopgap: open a
follow-up for the leak.
