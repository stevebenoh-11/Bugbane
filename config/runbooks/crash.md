# Runbook: crash (container down)

Signals: container `die` / non-zero exit code, health `unhealthy` or not running, the service's
request rate drops to zero, callers return errors or fall back.

Confirm:
1. Which container died first, and with which exit code? Was it an OOM kill (then see resource
   exhaustion)?
2. Did it restart on its own? Is it crash-looping (restarts rising)?
3. Did a deploy or config change precede the crash?

Typical remediation: restart the service; if it crash-loops after a deploy, roll back. Verify it
stays healthy and callers' error rates return to baseline.
