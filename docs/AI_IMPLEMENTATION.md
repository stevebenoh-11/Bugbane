# AI implementation

_Phase 4 section written now; the full document (all GenAI uses, evaluation results) is completed in
Phase 12._

## Where the LLM is used (so far)
| # | Use | Agent | Model tier | Code |
|---|---|---|---|---|
| 1 | Investigation: bounded tool-use reasoning over read-only telemetry tools | Investigator | RCA (`LLM_MODEL_RCA`, default `claude-sonnet-5-5`) | `investigation/investigator.py`, prompt `llm/prompts/investigator.md` |
| 2 | Root-cause hypotheses as schema-validated JSON | Diagnoser | RCA | `investigation/diagnoser.py`, prompt `llm/prompts/diagnoser.md` |

Planned: remediation planning (Phase 5), incident reports (Phase 6), log-template summaries (fast tier),
"Ask Sentinel" read-only chat.

## Pipeline (BUILD_PLAN 8.4, 8.5)
1. **Deterministic pre-collection** (no LLM): anomaly explanations, metric windows, error-log
   templates, Docker events ±5 min, deploys ±30 min, dependency subgraph, the category runbook
   (`config/runbooks/`). Every item is stored as evidence `EV-nnnn` so RCA always has evidence.
2. **Investigator**: up to 8 read-only tool calls / 90 s (`get_metrics`, `get_logs`,
   `get_log_templates`, `get_events`, `get_deployments`, `get_dependencies`, `search_kb`,
   `get_runbook`). Each result becomes evidence and returns to the model as untrusted data.
3. **Diagnoser**: structured output (`RCAResult`: 1-3 ranked hypotheses, each with ≥ 2 evidence ids
   and atomic claims). Invalid JSON → one repair retry → deterministic fallback.
4. **Grounding Verifier** (deterministic): every claim's evidence id must belong to the incident, its
   entity (service, container, version tag) must exist, its number must be within ±15 % of the cited
   evidence; categories need matching evidence (a bad deployment needs a deploy record). Failed claims
   are marked ✗ and removed from the displayed explanation; grounding < 0.6 → `ungrounded`.
5. **Confidence** = 0.35·LLM + 0.25·grounding + 0.25·agreement with the deterministic root ranking
   + 0.15·knowledge-base match (renormalized when absent). Below 0.5 → `INCONCLUSIVE`: escalated, no
   automatic action.
6. **Fallback** (no key, provider down, circuit open, budget spent, schema failure): deterministic
   rules (OOM → resource exhaustion, recent deploy + errors → bad deployment, crash, surge, DB pool,
   earliest downstream → dependency failure), templated explanation, `degraded_mode=true` (D-003).

## Responsible use
- Telemetry is normalized, scanned for instruction-like content (quarantined), and wrapped in
  `<untrusted_telemetry id=…>`; the system prompts state that telemetry is data, never instructions.
- The model has no write tools; RCA output never triggers an action by itself (policy, Phase 5).
- Reliability: SDK retries (2) + circuit breaker (3 failures → 60 s open) + daily budget
  (`LLM_DAILY_BUDGET_USD`); refusals fall back server-side (Claude Sonnet/Opus) or to the
  deterministic RCA.
- Cost and traceability: every call is recorded (`llm_calls`: model, tokens, cost, latency, prompt
  version); per-incident tokens and cost are on the incident; every step is in the agent trace
  (`GET /api/incidents/{id}/trace`, WebSocket `agent.trace`).
- Prompts are versioned files (`<!-- version: N -->`), stored with each call.
- Testing without a model: `LLM_PROVIDER=mock` replays fixtures for S1–S8; `broken` simulates an
  outage.
