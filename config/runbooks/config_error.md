# Runbook: configuration error

Signals: errors start right after a restart or redeploy with the same image version; new ERROR log
templates about configuration, missing settings or failed connections.

Confirm:
1. Did the service restart or get redeployed just before the errors?
2. Is the image version unchanged (so code is the same and config changed)?
3. Do the new error messages name a setting, host or credential?

Typical remediation: roll back to the previous configuration/deployment (needs approval); escalate
to the owner if the configuration source is outside Sentinel's control.
