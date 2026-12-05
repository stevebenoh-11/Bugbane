# Runbook: unknown / unclassified

Use when no category fits the evidence.

1. List what is abnormal (service, signal, magnitude, start time) and what is normal.
2. Check recent changes (deploys, restarts) and container events around the start time.
3. Check error logs for new templates.
4. If the evidence does not point to one service and cause, report INCONCLUSIVE with the missing
   information; never take an automatic action on a guess. Escalate to the service owner.
