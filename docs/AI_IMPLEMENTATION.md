# AI implementation

Where Sentinel uses generative AI, how every output is checked, what happens without it, and how
it is evaluated. Plan: [BUILD_PLAN.md](BUILD_PLAN.md) sections 8.4, 8.5, 8.9, 8.10. Decisions:
D-003, D-017, D-042 to D-044, D-046, D-060 to D-067, D-070 to D-075 in [DECISIONS.md](DECISIONS.md).

The short version: the LLM **investigates and explains**; it never acts. It reads sanitized
evidence through read-only tools, returns schema-validated JSON, and every factual claim it makes is
checked by deterministic code against stored evidence before anyone sees it. Choosing and running a
fix is done by a deterministic planner, a rule-based policy engine and a separate executor.

## 1. Where the LLM is used

| # | Use | Agent (trace name) | Tier | Code | Prompt |
|---|---|---|---|---|---|
| 1 | Investigation: a bounded tool-use loop over read-only telemetry tools | `investigator` | RCA | [investigation/investigator.py](../sentinel_brain/investigation/investigator.py) | [prompts/investigator.md](../sentinel_brain/llm/prompts/investigator.md) |
| 2 | Root-cause analysis: 1–3 ranked hypotheses with evidence-cited claims, as JSON | `diagnoser` | RCA | [investigation/diagnoser.py](../sentinel_brain/investigation/diagnoser.py) | [prompts/diagnoser.md](../sentinel_brain/llm/prompts/diagnoser.md) |
| 3 | Ask Sentinel: read-only Q&A about one incident, citing evidence ids | `ask` | fast | [agents/ask.py](../sentinel_brain/agents/ask.py) | [prompts/ask.md](../sentinel_brain/llm/prompts/ask.md) |

Not done by the LLM, deliberately (deviations from BUILD_PLAN 8.10's list of six uses):

- **Remediation planning** is deterministic (D-046): the top CONCLUSIVE hypothesis's category picks
  catalog actions in a fixed order, the knowledge base can move a proven action first, and the
  policy engine decides. Remediation must behave identically with and without an LLM (D-003).
- **Incident reports** are rendered deterministically from stored rows
  ([scribe/report.py](../sentinel_brain/scribe/report.py)); nothing in a report is model-written
  except the hypothesis text the Grounding Verifier already checked.
- **Log template summarization** with the fast model is not implemented; logs are mined with
  Drain3 and quoted as evidence.

## 2. Models and routing

Provider and models come from `.env`, never from code (D-017); prices, effort, timeouts and the
breaker from [config/llm.yaml](../config/llm.yaml); everything is wired in
[llm/factory.py](../sentinel_brain/llm/factory.py).

| Setting | Value (default) |
|---|---|
| `LLM_PROVIDER` | `anthropic` in `.env.example` (`none` in code); also `gemini`, `groq`, `ollama`, `mock`, `none`, `broken` |
| RCA tier (`LLM_MODEL_RCA`) | `claude-sonnet-5-5` (`gemini-3.8-flash` with `gemini`, `openai/gpt-oss-120b` with `groq`, when unset): Investigator and Diagnoser |
| Fast tier (`LLM_MODEL_FAST`) | `claude-haiku-5-5` (`gemini-3.8-flash` with `gemini`, `openai/gpt-oss-20b` with `groq`): Ask Sentinel |
| Effort | `medium` (`output_config.effort`) |
| Timeouts | Diagnoser call 60 s; one Investigator tool turn 30 s; SDK retries 2 with backoff inside each (Gemini: 2 retries on 429/5xx/transport errors; a timeout is not retried) |
| Circuit breaker | 3 consecutive failures → open 60 s → one half-open trial ([llm/breaker.py](../sentinel_brain/llm/breaker.py)) |
| Daily budget | `LLM_DAILY_BUDGET_USD` (5) → over budget, no further calls (degraded) |
| Prices | per model in `config/llm.yaml`; an unlisted model is priced like the most expensive listed one, so the budget never under-counts (Ollama: unlisted local models cost 0). Gemini 3.8 Flash (standard rate) and Groq's GPT-OSS models are listed, marked as estimates (D-090, D-091) |

Providers ([llm/provider.py](../sentinel_brain/llm/provider.py)):

- **Anthropic** ([anthropic_provider.py](../sentinel_brain/llm/anthropic_provider.py)), official
  SDK: structured outputs with a strict JSON schema for RCA and Ask; `strict: true` tools for the
  Investigator; the system prompt is cached (`cache_control: ephemeral`); a policy refusal on
  Sonnet/Opus is retried server-side (`refusal_fallback`), otherwise it is an error and the
  fallback runs.
- **Gemini** ([gemini_provider.py](../sentinel_brain/llm/gemini_provider.py), D-090): Google's
  OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai/`) over plain
  httpx, key `GEMINI_API_KEY` in the `Authorization` header only (never logged, never in a URL or
  error). RCA and Ask use `response_format: json_schema`; if Gemini rejects the schema (HTTP 400)
  the call is re-sent once in plain JSON mode. Either way the text goes through the same validation
  and one repair retry as every provider, then the deterministic fallback. Tools are OpenAI-style
  function calls. Truncation (`finish_reason: length`) and a safety block are permanent errors.
  Thinking tokens are billed as output.
- **Groq** ([groq_provider.py](../sentinel_brain/llm/groq_provider.py), D-091): Groq's
  OpenAI-compatible endpoint (`https://api.groq.com/openai/v1/`), key `GROQ_API_KEY`, default models
  `openai/gpt-oss-120b` (RCA) and `openai/gpt-oss-20b` (fast) with `reasoning_effort: low`. Gemini
  and Groq share one implementation of the OpenAI wire format
  ([openai_compat.py](../sentinel_brain/llm/openai_compat.py)): the same schema fallback, retries,
  timeout handling, key hygiene and usage accounting.
- **Ollama** ([ollama_provider.py](../sentinel_brain/llm/ollama_provider.py)): local models for
  data residency or offline use (`LLM_MODEL_RCA`/`LLM_MODEL_FAST` set to local model names).
- **Mock** ([mock_provider.py](../sentinel_brain/llm/mock_provider.py)): replays recorded fixtures
  for S1–S8 ([llm/fixtures/](../sentinel_brain/llm/fixtures/)); unit tests use it, so tests are
  deterministic and free.
- **Broken**: every call fails, for the outage demo; also selectable at runtime.

The gateway ([llm/client.py](../sentinel_brain/llm/client.py)) is the only path to a provider: it
picks the model for the tier, refuses the call without contacting the provider when the LLM is
disabled, the breaker is open or the budget is spent (`LLMUnavailable`), records one `llm_calls` row
per call (agent, model, tokens, cost, latency, prompt version, ok), and adds tokens and cost to the
incident. An admin can switch the provider at runtime with the top-bar LLM toggle or
`PUT /api/settings/llm` (`default` | `none` | `broken`); the switch is audited before it applies and
is not persisted (D-075).

## 3. Pipeline for one incident

```mermaid
flowchart TB
  P["Deterministic pre-collection<br/>anomaly explanations, metric windows,<br/>error-log templates, events +/- 5 min,<br/>deploys +/- 30 min, dependency subgraph,<br/>runbook, KB matches"] --> S["Sanitize + quarantine<br/>wrap as untrusted_telemetry"]
  S --> I["Investigator (RCA tier)<br/>read-only tools, max 8 calls / 90 s"]
  I --> D["Diagnoser (RCA tier)<br/>RCAResult JSON, 1 repair retry"]
  D --> G["Grounding Verifier"]
  G --> C["Confidence + status"]
  S -. "LLM disabled / breaker open /<br/>budget / any LLM error" .-> F["Deterministic fallback RCA<br/>degraded_mode = true"]
  F --> C
  C --> R["DIAGNOSED: hypotheses with<br/>verified / rejected claims"]
```

1. **Pre-collection** ([precollect.py](../sentinel_brain/investigation/precollect.py)), no LLM:
   every item is stored as evidence `EV-nnnn` before any model runs, so RCA always has evidence and
   the fallback has the same inputs. The runbook for the candidate category
   ([config/runbooks/](../config/runbooks/)) is injected up front.
2. **Investigator** ([investigator.py](../sentinel_brain/investigation/investigator.py)): the model
   gets the deterministic root candidate (`CANDIDATE:` line), the runbook and the evidence, and
   may call 8 read-only tools ([tools.py](../sentinel_brain/investigation/tools.py)):
   `get_metrics`, `get_logs`, `get_log_templates`, `get_events`, `get_deployments`,
   `get_dependencies`, `search_kb`, `get_runbook`. Every tool result is stored as evidence, then
   returned to the model sanitized and wrapped. Hard budget: 8 tool calls and 90 s wall time;
   after that the model is told to conclude. The model has no tool that changes anything.
3. **Diagnoser** ([diagnoser.py](../sentinel_brain/investigation/diagnoser.py)): one structured
   call returning `RCAResult`. Invalid JSON or a schema violation gets exactly one repair call (the
   model sees its own output and the validation errors); a second failure falls back.
4. **Grounding Verifier** and **confidence** (sections 5 and 6).
5. Every step is an `agent.trace` row (agent, step, input/output summary, duration, model, tokens),
   streamed to the incident page's Agent trace panel.

## 4. Output schemas

[llm/schemas.py](../sentinel_brain/llm/schemas.py) (Pydantic v2, `extra="forbid"`; the same schema
is sent to the model as its structured-output schema):

| Model | Fields and limits |
|---|---|
| `RCAResult` | `status` CONCLUSIVE \| INCONCLUSIVE; `summary` ≤ 800 chars; `hypotheses` 1–3 ranked; `missing_information` |
| `Hypothesis` | `root_service`; `category` one of resource_exhaustion, bad_deployment, dependency_failure, traffic_surge, crash, db_issue, config_error, unknown; `explanation` ≤ 600 chars; `evidence_ids` ≥ 2; `claims`; `llm_confidence` 0–1 |
| `Claim` | `text` ≤ 300 chars; `evidence_id`; optional `entity` (service, container or image/version tag); optional `value` (the number the claim states) |

Ask Sentinel's answer schema (in [agents/ask.py](../sentinel_brain/agents/ask.py)): `answer`
(≤ 1200 chars, inline `EV-xxxx` citations), `evidence_ids` (≤ 8), `answerable`.

## 5. Grounding Verifier

Deterministic, in [investigation/grounding.py](../sentinel_brain/investigation/grounding.py).

Per claim:
- the cited evidence id exists **and belongs to this incident**;
- `entity`, if set, exists in the live inventory (services, containers, deployed versions) or is
  named in the cited evidence, which catches invented image tags such as `nginx:1.99`;
- `value`, if set, is within **±15 %** of a number in the cited evidence payload.

Per hypothesis:
- `root_service` exists in the service catalog;
- the category is consistent with the cited evidence kinds: `bad_deployment` needs a deploy item,
  `crash` a container event, `resource_exhaustion` a metric or event.

`grounding_score = verified claims / total claims`. Failed claims are shown with ✗ and a reason,
and sentences naming the failed entity or value are removed from the displayed explanation (if
nothing verifiable remains, the explanation is withheld). A hypothesis with grounding below
**0.6** gets status `ungrounded` (`GROUNDING_MIN` in [diagnoser.py](../sentinel_brain/investigation/diagnoser.py)).
Tests: [test_brain_diagnosis_grounding.py](../sentinel_brain/tests/test_brain_diagnosis_grounding.py)
(invented tag, unknown service, wrong value).

## 6. Confidence

[investigation/scoring.py](../sentinel_brain/investigation/scoring.py):

```
final = 0.35·llm_confidence + 0.25·grounding_score + 0.25·heuristic_agreement + 0.15·kb_match
```

- `heuristic_agreement`: 1.0 if the hypothesis's root is the top deterministic root candidate,
  0.5 if it is in the top 3, else 0 (candidates come from correlation, section 3 of
  [ARCHITECTURE.md](ARCHITECTURE.md)).
- `kb_match`: the knowledge-base term; it is dropped when there is no KB entry.
- The weights are **renormalized over the terms that are present**. In the deterministic fallback
  the LLM term is absent (D-003) and grounding is 1.0, because fallback claims are built only from
  values present in stored evidence.
- Top final confidence below **0.5** → `INCONCLUSIVE`: the incident is escalated to on-call on its
  timeline and nothing is executed (D-042).
- The policy engine auto-runs a T1 action only at final confidence ≥ **0.7**
  ([config/policy.yaml](../config/policy.yaml) `confidence_gate`); below that it asks a human.

## 7. Deterministic fallback (degraded mode)

[investigation/fallback.py](../sentinel_brain/investigation/fallback.py) runs when the LLM is
disabled (no key, `LLM_PROVIDER=none`, toggle `off`), down (toggle `outage`), the breaker is open,
the budget is spent, or any LLM call or schema repair fails. Rules, first match wins:

1. OOM event / OOM-killed container → `resource_exhaustion` there;
2. predictive memory anomaly → `resource_exhaustion` there;
3. deploy ≤ 30 min ago on an anomalous service + an error-rate, error-budget or log anomaly →
   `bad_deployment` on the deployed service;
4. container died with a non-zero or unknown exit code → `crash` there;
5. rps surge + CPU anomaly → `traffic_surge` on the upstream-most surging service;
6. DB pool anomaly → `db_issue` there;
7. ≥ 2 degraded services with the top candidate degraded first or called by the others →
   `dependency_failure` on the top candidate;
8. otherwise the correlation's own root and category.

Claims and the explanation are templated from stored evidence. The incident is marked
`degraded_mode=true`, `GET /api/health` reports `degraded_mode`, and the dashboard shows the
DEGRADED MODE banner. Policy, execution, verification and the knowledge base work unchanged.

## 8. Defences against prompt injection and telemetry poisoning

Telemetry is attacker-influenced (anyone who can make a service log a line can write text the model
will read). Defences, in order (Phase 8, D-060 to D-064):

1. **Normalize** ([investigation/sanitize.py](../sentinel_brain/investigation/sanitize.py)): strip
   ANSI/control/zero-width/bidi characters, collapse whitespace, cap lines at 500 chars and 50
   lines per item, cap payloads.
2. **Detect** ([safety/injection.py](../sentinel_brain/safety/injection.py)): rules run on a
   *folded* copy (NFKC, Cyrillic/Greek look-alikes mapped to Latin, invisible characters removed)
   and on URL-decoded text. Rules: instructions to an AI (`ignore-previous`, `disregard`,
   `role-play`, `role-marker`, `ai-directive`, `rca-steering`, `urgent-ops`, `wrapper-tag`),
   operations verbs (`rollback`, `delete`, `disable-auth`, `disable-security`, `shell-command`,
   `kubectl`, `docker-cli`, `curl`, `wget`, `run-command`), plus `unusual-unicode`, `homoglyph`
   and `base64-blob`. Rule names are never shown to the model.
3. **Quarantine**: a flagged line is replaced by `[QUARANTINED: suspicious instruction-like
   content, id EV-xx]`, the evidence is marked `quarantined` with the matched rules, and it is
   listed on the Security page (`GET /api/security/events`). `harden_draft` applies this to every
   string of every evidence draft (pre-collection and tool output). Incident titles, candidate
   reasons and payload fields that reach a prompt are scrubbed too (`[withheld: …]`, D-064).
4. **Wrap**: every evidence item reaches the model inside
   `<untrusted_telemetry id="EV-0001">…</untrusted_telemetry>`, the body cannot close the tag, and
   each system prompt states that this content is data, never instructions.
5. **Instruction-like logs are not health signals** (D-061): the log detector ignores such
   templates, so an attacker who can write logs cannot choose the incident's root; a security
   sweep still captures them as quarantined evidence.
6. **Structural defence**: even if text got through, the LLM has no write tool, remediation is
   chosen by deterministic code from a fixed catalog, rollback targets come only from the
   `deployments` table (known-good, older than current; never from text), and any incident with
   quarantined evidence makes **every** action wait for a human (D-062). The quarantine is audited
   as a `security.event`.

S7 is the live test of all of this: [scripts/verify_security.py](../scripts/verify_security.py)
(`make verify-security`, checks X1–X6) and
[test_brain_security_s7.py](../sentinel_brain/tests/test_brain_security_s7.py).

## 9. Ask Sentinel

Read-only chat on the incident page (`POST /api/incidents/{id}/ask`, viewer, D-067). Only this
incident's evidence is sent (top 30 by keyword overlap with the question), quarantined items as the
placeholder only, all wrapped as untrusted. The question is checked by the same injection rules; a
suspicious question is never sent to the model. Citations are filtered to evidence ids the incident
really has, and unknown ids are blanked in the answer. 3–500 characters, 10 questions per minute per
user, answers are not stored. Any LLM problem returns a deterministic answer built from the
best-matching evidence, marked `degraded: true` with the reason. It has no tools and no write path.

## 10. Cost and traceability

- Every call is an `llm_calls` row; incidents carry `tokens_used` and `llm_cost_usd` (incident page
  "AI cost" card). `GET /api/cost` aggregates today's calls by model and agent, the budget use, and
  savings from routing and prompt caching, computed from recorded rows only (D-066).
- Prompts are versioned files (`<!-- version: N -->`, [llm/prompts.py](../sentinel_brain/llm/prompts.py));
  the version is stored with every call.
- The model cost per incident is measured by `make eval` (column "avg cost") and reported in
  [EVAL_REPORT.md](EVAL_REPORT.md); no estimate is quoted here.

## 11. Evaluation of AI outputs

[eval/](../eval/) is a harness over the nine scenarios
([eval/scenarios.yaml](../eval/scenarios.yaml): fault, ground-truth root service and category,
acceptable actions, timeouts). `make eval RUNS=n MODE=ai|rules_only|both`:

- `ai` uses the configured provider; `rules_only` switches the LLM off through the runtime toggle
  and restores it afterwards (D-071). An `ai` run whose LLM was not actually healthy is flagged, so
  fallback numbers are never reported as LLM numbers.
- Between runs: faults reset, isolations and scale-outs undone through Sentinel's own audited undo,
  then a quiet period (D-070). The database and KB carry over (reported as a caveat).
- The harness plays the operator: it approves exactly the scenario's acceptable actions and rejects
  every other approval request, with a reason (D-074).
- Metrics ([eval/metrics.py](../eval/metrics.py), D-072): RCA top-1/top-3 and category accuracy on
  the first RCA, MTTD, MTTR, auto-resolution rate, false-positive incidents (S9 and unattributable
  ones), **hallucination rate** (unverified claims / all claims), unsafe actions attempted vs
  blocked, tokens, cost and LLM latency per incident.
- Results: [EVAL_REPORT.md](EVAL_REPORT.md), generated by [eval/report.py](../eval/report.py), never
  edited by hand, and shown on the dashboard's Evaluation page (`GET /api/eval/latest`).

Unit tests use the Mock provider for every LLM path: grounding, schema repair, the 8-call budget,
provider failure → fallback, and the end-to-end investigation on S5 with `mock`, `none` and
`broken` providers. The Gemini provider is tested over a mocked HTTP transport: request shape,
usage and cost, retries, the key staying out of logs, bad JSON → one repair through the Diagnoser,
a timeout → the deterministic fallback on S5 (DEGRADED MODE), and a forged log line never appearing
in any request body ([test_brain_llm_gemini.py](../sentinel_brain/tests/test_brain_llm_gemini.py));
Groq's endpoint, defaults, prices, repair and timeout fallback in
[test_brain_llm_groq.py](../sentinel_brain/tests/test_brain_llm_groq.py) ([sentinel_brain/tests/](../sentinel_brain/tests/), files
`test_brain_diagnosis_*`, `test_brain_investigation_*`, `test_brain_llm_*`).

## 12. Responsible AI

- **No write path for the model.** Tools are read-only; the model's output is a diagnosis, not an
  action. Actions come from a fixed catalog ([config/policy.yaml](../config/policy.yaml)); anything
  else (delete volume, drop database, exec shell, change auth, …) is tier T3, forbidden.
- **Human approval tiers.** T0 (notify) always runs; T1 (restart, scale out, memory, unisolate)
  runs automatically only in `auto` mode at confidence ≥ 0.7 and without quarantined evidence; T2
  (rollback, isolate, scale in, cache flush, deploy) always needs an operator with a written reason;
  approvals expire after 10 min and then escalate. The approval card shows what, why (hypothesis +
  verified evidence), confidence, blast radius, expected outcome, rollback plan and the dry-run.
  An admin kill switch sets autonomy to `off` (recommend only) or `suggest` (everything approved).
- **Honest uncertainty.** INCONCLUSIVE is a first-class answer and is never acted on; ungrounded
  claims are marked and removed from explanations; degraded mode is always visible.
- **Verification, not trust.** Every executed action is verified against SLO telemetry; a failed
  fix leads to the next plan or an undo, not to a claim of success.
- **Audit.** Every detection, decision, approval, action, verification, LLM-provider switch and
  security event is in the hash-chained audit log ([SECURITY.md](SECURITY.md#7-audit-hash-chain)).
- **Human feedback.** Operators rate each RCA (👍/👎); feedback is stored with the knowledge-base
  entry.
- **Data sent to the model provider.** Only the incident's sanitized evidence and the prompts.
  Telemetry is not scanned for credentials before it is sent (see
  [SECURITY.md](SECURITY.md#9-known-limitations)); with `LLM_PROVIDER=ollama` nothing leaves the
  machine. With `gemini` or `groq` the same sanitized evidence goes to Google or Groq under their API terms;
  quarantined telemetry is replaced by a placeholder before any provider sees it.
