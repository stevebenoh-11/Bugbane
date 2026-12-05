# Built with the AdoptionLab.AI methodology

[AdoptionLab.AI](https://adoptionlabai.learnworlds.com) is a human-centred AI adoption and
change-management training programme: GenAI belt levels, the PDSA (Plan-Do-Study-Act) improvement
cycle, people-first design and governed pilots. It is a methodology, not software: it has no API or
SDK, and Sentinel does not call it or ship any of its code. This page shows how its practices map
onto what Sentinel already does, and how a team would roll Sentinel out the AdoptionLab.AI way
(decision [D-085](DECISIONS.md)).

## 1. Every incident is one PDSA cycle

Each incident runs the cycle once, and again when the first fix does not hold. The dashboard
labels every timeline step with its PDSA stage (Plan / Do / Study / Act) on the incident page.

| PDSA | Sentinel stage | What happens | Code |
|---|---|---|---|
| **Plan** | Detect → correlate → investigate → **diagnose (RCA)** → **choose an action** | Anomalies are grouped into one incident; the Investigator gathers evidence; the Diagnoser ranks root-cause hypotheses with a confidence score (LLM, or the deterministic fallback); the planner picks catalog actions for the top hypothesis, preferring what worked before for the same fingerprint; the Policy Engine decides auto-run, approval or deny | [investigation/diagnoser.py](../sentinel_brain/investigation/diagnoser.py), [investigation/fallback.py](../sentinel_brain/investigation/fallback.py), [investigation/grounding.py](../sentinel_brain/investigation/grounding.py), [agents/remediation.py](../sentinel_brain/agents/remediation.py) (`plan`), [policy/engine.py](../sentinel_brain/policy/engine.py) |
| **Do** | **Execute** | The least-privilege Executor runs only catalog actions, each carried by an HMAC-signed, short-lived ticket, and records it in its ledger (idempotent: a re-sent ticket does not run twice) | [sentinel_executor/main.py](../sentinel_executor/main.py), [sentinel_executor/actions/](../sentinel_executor/actions/), [sentinel_executor/tickets.py](../sentinel_executor/tickets.py), [sentinel_executor/ledger.py](../sentinel_executor/ledger.py) |
| **Study** | **Verify** | The Verifier compares live metrics with the plan's success criteria (latency, error rate, health, no new critical anomalies) for the verification window | [verification/verifier.py](../sentinel_brain/verification/verifier.py), [verification/criteria.py](../sentinel_brain/verification/criteria.py) |
| **Act** | **Learn / adjust**: resolve and record, or undo, try the next plan, escalate | A verified fix resolves the incident and is stored in the knowledge base (fingerprint → action → outcome), so the next Plan starts from it; a failed one is undone when reversible, the next plan is tried, or a human is paged; operators rate the RCA (👍/👎), which also feeds the KB | [kb/repo.py](../sentinel_brain/kb/repo.py) (`record_outcome`, `record_feedback`), [kb/fingerprint.py](../sentinel_brain/kb/fingerprint.py), [agents/remediation.py](../sentinel_brain/agents/remediation.py) (`_next_plan`, `undo`) |

The cycle is visible end to end: the incident page shows the timeline (with the PDSA tags), the
agent trace, the evidence, the plan with its success criteria, the live verification chart, and the
knowledge-base match.

## 2. People first: operators stay in control

AdoptionLab.AI puts people before automation. Sentinel's [golden rules](BUILD_PLAN.md#1-golden-rules)
encode the same idea:

- **The AI recommends; it never acts.** The LLM can only name `action_id`s from a fixed catalog
  with schema-validated parameters (golden rule 2). The [Policy Engine](../sentinel_brain/policy/engine.py)
  decides from [config/policy.yaml](../config/policy.yaml), and the separate Executor acts.
- **Risky actions wait for a human.** Tier T2 actions (rollback, isolate, flush cache, scale in,
  deploy) always need an approval with a written reason; T3 actions (delete volume, drop database,
  shell, change auth, …) are forbidden outright. Approvals expire, are audited, and can be given
  from the dashboard ([api/approvals.py](../sentinel_brain/api/approvals.py)).
- **Low confidence or suspicious input means a human decides.** A T1 action runs on its own only
  when the RCA confidence is at least `confidence_gate` (0.7) and the incident has no quarantined
  telemetry; otherwise it becomes an approval request with the reason stated.
- **Every claim cites evidence.** Each RCA claim references evidence IDs and is checked by the
  [grounding verifier](../sentinel_brain/investigation/grounding.py) (golden rule 3); the operator
  sees which claims are verified, and why others were rejected.
- **A kill switch and an undo.** `PUT /api/settings/autonomy` (the Autonomy control in the top bar)
  turns automation down instantly; reversible actions have an **Undo** button.
- **Nothing is hidden.** Every detection, hypothesis, decision, approval, action and verification
  is in the hash-chained audit log ([audit/log.py](../sentinel_brain/audit/log.py), golden rule 6).
- **Honest degradation.** Without the LLM, Sentinel says so (DEGRADED MODE banner) and keeps working
  on deterministic rules (golden rule 5).

## 3. Governed pilot: rollout in stages

Roll Sentinel out the way AdoptionLab.AI runs a governed pilot: start with the AI only advising,
widen its authority one step at a time, and move on only when the evidence says so. Each stage is a
setting that already exists; nothing new has to be built.

| Stage | Setting | What Sentinel may do | Move on when (suggested) |
|---|---|---|---|
| **1. Suggest only** | `AUTONOMY_MODE=off` (or the Autonomy control set to **OFF**) | Detects, investigates, diagnoses and proposes plans; the policy denies every planned action except T0 notifications to on-call ("recommendation only"); an operator can still run an action by hand | Operators rate most RCAs 👍 over a few weeks of real incidents; no claim found ungrounded on review; `make eval` RCA accuracy is acceptable to the team |
| **2. Approve to run** | `AUTONOMY_MODE=suggest` | Every non-T0 action waits for a human approval with a reason; approved actions are executed, verified and undone when they fail | Approved actions verify successfully; approvers rarely reject Sentinel's proposals; undo has been exercised at least once |
| **3. Auto-run low-risk actions** | `AUTONOMY_MODE=auto` with [config/policy.yaml](../config/policy.yaml) as shipped | T1 actions (restart, scale out, raise memory limit, un-isolate) run automatically at confidence ≥ 0.7 without quarantined evidence; T2 still needs approval; T3 never runs | Ongoing: review the audit log and KB outcomes regularly; tighten `confidence_gate`, cooldowns or tiers per service if needed |

Governance at every stage: per-service rate limits and cooldowns, a cap on attempts per incident,
approvals with expiry, the audit chain, and the autonomy kill switch. Going back a stage is one
click.

## 4. Team AI readiness

AdoptionLab.AI certifies people through GenAI belt levels. Team members' certificates are listed
here once earned; none are claimed until they are added.

| Team member | Role | GenAI belt level | Certificate |
|---|---|---|---|
| _(name)_ | _(role)_ | _(belt)_ | _(link to certificate)_ |
