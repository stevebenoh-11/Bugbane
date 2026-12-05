# Runbook: bad deployment

Signals: error rate and/or latency jump on one service shortly (minutes) after its image/version
changed; new ERROR log templates appear that did not exist before the deploy.

Confirm:
1. Is there a deploy/version change of this service in the last 30 min? Which version, from what?
2. Did the error/latency change start after the deploy time, not before?
3. Are the new errors in the deployed service itself (callers only see propagated failures)?
4. Is the previous version known-good (no incidents while it ran)?

Typical remediation: roll back to the last known-good version (needs approval); restart does not
help a bad release. Verify error rate and p95 return to baseline after rollback.
