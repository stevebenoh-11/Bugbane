# Progress

| Phase | Name | Status | Verified |
|---|---|---|---|
| 0 | Scaffolding | **done** 2026-12-05 | `make up`, `make test`, `make lint` all exit 0 |
| 1 | Demo app, chaos, load | **done** 2026-12-05 | `make up` 12/12 healthy, `make verify-chaos` 10/10, `make test`, `make lint` exit 0 |
| 2 | Collectors, storage, catalog, dependency graph | **done** 2026-12-05 | `make verify-telemetry` 6/6, `make test` (194), `make lint` exit 0 |
| 3 | Detection, alerts, correlation, incidents | **done** 2026-12-05 | `make verify-incidents` S9 → 0, S5 → 1 (root inventory); `make test` (382), `make lint` exit 0 |
| 4 | Investigation, LLM RCA, grounding, fallback | **done** 2026-12-05 (real-key run pending) | `make verify-rca` S5 PASS (fallback, degraded flag); `make test` (629), `make lint` exit 0 |
| 5 | Policy, executor, approvals, audit | **done** 2026-12-05 | `make verify-remediation` (R1 auto restart, R2 approved rollback, R3 audit intact); `make test`, `make lint` exit 0 |
| 6 | Verification, alternatives, knowledge base | **done** 2026-12-05 | `make verify-healing` 3/3 (S8 restart→failed→rollback verified; S1 twice with "Seen before"; report + audit); `make test`, `make lint` exit 0 |
| 7 | Dashboard | **done** 2026-12-05 | Playwright smoke (login → incident → timeline) and full S1 from the Chaos Lab to Resolved in the UI; `make test`, `make lint` exit 0 |
| 8 | Security hardening + injection scenario | **done** 2026-12-05 | `make verify-security` 6/6 (S7 quarantined, approval forced, no unsafe action) |
| 9 | Differentiators (only if time allows) | **done** 2026-12-05 | `make verify-differentiators` 4/4 (S1 averted 253 s before the limit); Kubernetes stretch not built |
| 10 | Evaluation harness | built 2026-12-05 | unit tests pass; the full `make eval` run (~2 h) has not been executed |
| 11 | Cloud deployment & self-resilience | **done** locally 2026-12-05 | `make verify-resilience` 3/3; public cloud deploy pending (needs a VM) |
| 12 | Docs, demo script, polish | **done** 2026-12-05 | docs + `make demo`; backup video and rehearsals pending |

## Log

### Phase 0: Scaffolding (2026-12-05) — done
**Built:** repo layout (BUILD_PLAN §4) with Python package skeletons; `Makefile` (up, down, reset, logs,
ps, test, lint, fmt, install, lock, chaos, eval, deploy, demo; later-phase targets exit 1 with the phase
that delivers them); `docker-compose.yml` skeleton (sentinel-db, sentinel-brain, sentinel-executor on
`sentinelnet`; `shopnet` declared); `docker-compose.cloud.yml` stub; `.env.example` + `scripts/init_env.sh`
(random secrets); `scripts/reset.sh`; `docs/API.md` (full contract, frozen); `CLAUDE.md`; DECISIONS,
DISCLOSURE, REQUIREMENTS_MATRIX; placeholder docs; Vite React-TS dashboard scaffold with oxlint, strict
tsc and Vitest; ECC kit in `.claude/` and `docs/rules/`.

**Verified:**
- `make lint` → ruff: all checks passed; ruff format: 24 files formatted; mypy (strict): no issues in
  22 files; oxlint: 0 warnings, 0 errors; `tsc -b`: clean. Exit 0.
- `make test` → pytest 2 passed (brain `/api/health`, executor `/health`, written first and seen failing);
  Vitest: no test files, exit 0. Exit 0.
- `make up` → sentinel-db, sentinel-brain, sentinel-executor all `healthy`. Exit 0.
- `curl 127.0.0.1:8000/api/health` → `{"status":"ok","version":"0.1.0","components":{"brain":"ok"}}`.
- Executor answers from inside `sentinelnet`, is **not** reachable from the host.
- `.env` generated with no placeholder secrets, mode 600, git-ignored.
- `make lint-ui` with Windows npm on PATH fails fast with a clear message (guard against WSL PATH leak).

**Known issues / notes:**
- The dashboard still shows the Vite template page; replaced in Phase 7.
- Run `make`/`npm` from a WSL shell that loaded nvm (`source ~/.nvm/nvm.sh` if needed).

### Phase 1: Demo app, chaos, load (2026-12-05) — done
**Built:**
- **ShopLite** (`demo-app/service/shoplite`): one FastAPI image, four roles (gateway 8080, orders 8001,
  payments 8002, inventory 8003) chosen by `SERVICE_ROLE`; shop-db (Postgres, `db/init.sql`) and redis.
  Call graph and circuit breakers per D-022; DNS round-robin resolver so scaled-out replicas get traffic.
  JSON logs with `trace_id` propagated via `X-Trace-Id`. `/health`, `/metrics` (RED metrics, client
  and dependency metrics, DB pool, log counts, process/GC).
- **Chaos API** `/chaos/*` (token-guarded, off unless `CHAOS_ENABLED`): memory-leak, cpu-burn, latency,
  error-rate, crash, db-pool-exhaust, log-inject, reset, status. Faults are never logged (D-023).
- **v1/v2 images** (`scripts/build_images.sh`): v2 = slow queries + ~30% 500s (D-027).
- **Load generator** (`demo-app/loadgen`): baseline 20 rps ±20%, surge ×5, diurnal; switch with
  `loadgen.ctl` or `POST /profile`.
- **Prometheus** with read-only socket proxy and Docker discovery (D-026).
- **`scripts/chaos.sh`** S1–S9 + reset, `make chaos S=…`; **`make verify-chaos`**
  (`scripts/verify_chaos.py`) asserts each fault in Prometheus.
- Compose: healthchecks on every service, 256m/no-swap/0.5 CPU limits, `restart: "no"` for ShopLite
  (D-024, D-025).

**Verified:**
- `make test` → **68 passed** (settings, routes incl. degraded paths, every chaos endpoint, metrics,
  resolver, loadgen profiles; written first). Vitest: exit 0.
- `make lint` → ruff, ruff format, mypy strict (57 files), oxlint, `tsc -b`: all clean. Exit 0.
- `make up` → 12/12 containers healthy.
- `curl 127.0.0.1:8080/api/checkout` → `200 {"status":"paid", …}`.
- loadgen: ~22 rps baseline, 0 failures.
- `make verify-chaos` → **10/10 PASS**: 4 targets UP; checkout OK; orders RSS 67.9 → 112.0 MB;
  payments CPU 0.40 cores; p95 inventory 0.37 s and orders 0.60 s (cascade); payments 5xx ratio 0.37;
  orders DB pool 1.00 in use; payments ERROR lines 156 → 186; inventory crash → `exited 1`, 0 restarts;
  0 active faults after reset.

**Known issues / notes:**
- `shoplite_chaos_*` metrics are for verification only; Phase 2 must exclude them (D-023).
- S3/S8 deploy through Compose env vars; the deploy *event* the planner cites is recorded from Phase 5.
- S1's 0.5 MB/s leak takes ~6 min from baseline to the 256 MB limit; `verify-chaos` uses 4 MB/s for speed.

### Phase 2: Collectors, storage, catalog, dependency graph (2026-12-05) — done
**How:** shared contracts written and tested first (settings, catalog, telemetry model + ring buffer,
event bus); three parallel sub-agents then built the DB layer, the collectors and the API against
them; the main session integrated, linted, tested and verified live (see DISCLOSURE).

**Built:**
- **Catalog** `config/services.yaml` → `sentinel_brain/catalog.py` (6 entries: 4 services + shop-db,
  redis; criticality, owner, SLOs, declared deps), synced to the `services` table at startup (D-036).
- **Storage:** SQLAlchemy 2 models for every BUILD_PLAN §7 table (15) plus the columns API.md needs;
  Alembic migration `0001` run at startup; portable PostgreSQL/SQLite (D-036).
- **Collectors** (`sentinel_brain/collectors/`): Prometheus poller (allowlisted PromQL, never
  `shoplite_chaos_*`, D-023), Docker stats (CPU %, memory, health, restarts, OOM) and Docker events
  (reconnect with `since`) via async httpx over the read-only proxy (D-032, D-033), log streaming
  (multiplexed frames) + Drain3 template mining (D-035), `CollectorRunner` sampling every 5 s.
- **Telemetry store:** 30-min ring buffer of merged per-service snapshots, baseline stats (D-034).
- **Dependency graph:** declared ∪ discovered (`http_client_requests_total`, `dependency_calls_total`).
- **API:** `/api/services`, `/api/services/{name}/metrics`, `/api/graph`, `/ws` (`metrics.tick` every
  5 s), error envelope, `/api/health` with db/prometheus/collectors/baseline. No auth yet (D-031).
- `make verify-telemetry` (`scripts/verify_telemetry.py`); `scripts/probe_collectors.py` (live probe).

**Verified:**
- `make test` → **194 passed** (contracts, DB incl. migration-vs-models diff, collectors with mocked
  Prometheus/Docker APIs, graph, API, WebSocket, health, lifespan on SQLite incl. unreachable DB).
- `make lint` → ruff, ruff format, mypy strict (96 files), oxlint, `tsc -b`: clean. Exit 0.
- DB migration also checked against a throwaway PostgreSQL 16.16 (15 tables, empty model diff).
- `make verify-telemetry` → **6/6 PASS**: health components all `ok`; graph 6 nodes / 8 edges, every
  edge declared **and** discovered; live services (e.g. gateway 19.7 rps, p95 43.6 ms, cpu 5.0 %,
  mem 68.1 MB) with `updated_at` advancing every 5 s; 1-min series with baseline; 404 envelope;
  `metrics.tick` over `/ws`.
- Live probe: 6 containers followed; restarting inventory produced kill/stop/die/start/restart/
  health_status events; 4,251 log lines → 18 templates, including the injected payments ERROR and the
  cascade errors in gateway/orders while inventory was down.

**Known issues / notes:**
- Read endpoints and `/ws` are unauthenticated until Phase 5 (localhost only).
- Log templates and Docker events are collected and published on the bus but have no REST endpoint yet;
  Phase 3 consumes them for detection.
- Drain3 mining runs on the event loop without rate limiting (~80 lines/s today); Phase 8 adds redaction
  and quarantine before anything reaches an LLM.

### Phase 3: Detection, alerts, correlation, incidents (2026-12-05) — done
**How:** contracts first (`detection/model.py`, `correlation/model.py`); three parallel sub-agents built
detection, correlation and persistence/API; the main session wrote the Monitor agent, the wiring and the
acceptance script, then verified end to end.

**Built:**
- **Detection** (`sentinel_brain/detection/`, tuned in `config/detection.yaml`): EWMA z-score (α 0.1,
  |z| ≥ 3 for 3 samples, per-signal direction and floors, frozen baseline while abnormal), hard SLO +
  health rules, multi-window burn rate (1 m / 5 m), predictive memory exhaustion (regression, ETA,
  D-004), log anomalies (new ERROR templates, ×5 spikes), Docker events (die/oom/unhealthy);
  3-min warm-up; lifecycle opened/updated/closed with explanations. IsolationForest deferred (D-037).
- **Correlation** (`sentinel_brain/correlation/`): call graph (declared ∪ discovered), grouping
  (120 s, 2 hops, D-039), root-candidate ranking with reasons (downstream-most, earliest, recent change),
  category, title, priority 0–100 with breakdown.
- **Incidents:** state machine (`agents/state_machine.py`), timeline table (migration 0002),
  `IncidentRepo`; Monitor agent (`agents/monitor.py`): tick → detect → persist → correlate →
  open/update → publish; self-resolution of quiet incidents (D-040); stale anomalies closed at start.
- **API:** `GET /api/anomalies`, `GET /api/incidents`, `GET /api/incidents/{id}` (timeline,
  root candidates, anomalies); WebSocket `anomaly.new`, `incident.created`, `incident.updated`;
  `open_incident_id` in `/api/services` and `blast_radius` in `/api/graph` now filled.
- `make verify-incidents` (`scripts/verify_incidents.py`).

**Verified:**
- `make test` → **382 passed**, including the build plan's required synthetic tests (spike after
  exactly 3 samples, single blip ignored, 15-min diurnal → nothing ≥ warning, predictive ETA within 5 %
  on a linear ramp, S5 chain → one incident rooted at inventory) and a Monitor end-to-end test (real
  engine + correlation + SQLite repo: S5 → exactly 1 incident, root inventory, then self-resolves).
- `make lint` → ruff, ruff format, mypy strict (135 files), oxlint, `tsc -b`: clean.
- Migration 0001 → 0002 applied on the live PostgreSQL; `make verify-telemetry` still 6/6.
- `make verify-incidents` → **2/2 PASS** (live stack, after the 3-min baseline):
  - **S9** diurnal load for 180 s → 0 incidents, 0 anomalies ≥ warning.
  - **S5** inventory latency → incident `INC-0001` opened **16 s** after injection: 6 anomalies
    (EWMA + SLO on inventory, orders, gateway; inventory p95 987 ms vs baseline 4.9 ms, z = 196)
    grouped into **one** incident, root **inventory**, category `dependency_failure`, priority 87.1,
    affected inventory → gateway, orders.

**Known issues / notes:**
- Payments' error SLO (1 %) at ~16 rps means a handful of stray 5xx in a 20 s window can open a
  (critical) incident; ShopLite has no background errors today, so S9 is unaffected.
- Sentinel's own restarts (Phase 5) will look like container stops/downs to detection; Phase 5 must
  suppress anomalies caused by its own actions.
- The engine's state is in memory: a brain restart re-learns the baseline (3 min) and closes open
  anomalies; full resume is Phase 11.

### Phase 4: Investigation, LLM RCA, grounding, fallback (2026-12-05) — done
**How:** contracts first (`llm/schemas.py`, `llm/provider.py`, `llm/gateway.py`,
`investigation/model.py`); three parallel sub-agents built the LLM layer, the investigation
(pre-collection, sanitizing, tools, Investigator, fallback) and the Diagnoser/grounding/persistence;
the main session wrote the Investigation agent, the wiring, `make verify-rca` and verified live.

**Built:**
- **LLM layer** (`sentinel_brain/llm/`): provider protocol; Anthropic (official SDK, structured
  outputs, strict tools, prompt caching, refusal fallback), Ollama, Mock (fixtures S1–S8) and Broken
  providers; `LLMClient` with circuit breaker (3 failures → 60 s), daily budget, cost meter from
  `config/llm.yaml`, `llm_calls` records with prompt version; versioned prompts.
- **Investigation** (`sentinel_brain/investigation/`): deterministic pre-collection (anomaly
  explanations, metric windows, error templates, events, deploys, dependency subgraph, runbook);
  sanitizer + quarantine + `<untrusted_telemetry>` wrapping; 8 read-only tools; Investigator loop
  (≤ 8 calls / 90 s); Diagnoser (`RCAResult` schema, one repair retry); Grounding Verifier; confidence
  formula; INCONCLUSIVE → escalated entry; deterministic fallback with `degraded_mode` (D-003).
- **Investigation agent** (`agents/investigation.py`): Monitor hook → 20 s settle → OPEN →
  INVESTIGATING → DIAGNOSED; ≤ 2 concurrent, one per incident (D-042, D-043, D-044).
- DB migration 0003 (`agent_trace`, RCA columns); evidence + hypotheses in incident detail;
  `GET /api/incidents/{id}/trace`; WebSocket `agent.trace`; `/api/health` `llm` + `degraded_mode`;
  runbooks in `config/runbooks/`; `make verify-rca` (`scripts/verify_rca.py`).

**Verified:**
- `make test` → **629 passed**, including the plan's required tests: grounding rejects the invented
  tag `nginx:1.99`, an unknown service and a wrong value; schema repair path; the loop stops at 8 tool
  calls; provider failure → fallback with `degraded_mode=true`; Mock fixtures S1–S8; Investigation
  agent end-to-end on S5 with mock / none / broken providers.
- `make lint` → clean (mypy strict, 140 files).
- Live (no API key configured → `llm: disabled`, fallback path), `make verify-rca`:
  - **S5** → `INC-0002` opened 16 s after injection, RCA 20 s later: root **inventory**,
    `dependency_failure`, CONCLUSIVE, 4/4 claims verified, 11 evidence items, `degraded_mode=true`.
  - **S3** first run → `INC-0003` opened 6 s after the deploy, but the fallback said payments
    `crash` (want `bad_deployment`): after a brain restart the tracker had never seen payments'
    v1 start, so the v2 start was not a version change, and the compose recreate's clean stop
    (exit 0) counted as a crash. Fixed: the Monitor seeds known versions from running containers'
    labels, and exit-0 stops are not crashes (regression tests added). Re-verified live in Phase 5.
  - S1: see the Phase 5 entry (the run continued in the background).

**Known issues / notes:**
- No `ANTHROPIC_API_KEY` in `.env`: the real-model acceptance (S1, S3, S5 with Claude) is still to
  run: `ant auth login` (or set `ANTHROPIC_API_KEY`), then `make verify-rca`.
- MockProvider's S7 fixture is shadowed by S5 when the candidate line matches both.
- Hypothesis ids are unstable on SQLite in tests (ordering only); anomaly values in pre-collection
  are re-read from the store, so they can differ slightly from the detector's value (within ±15 %).
- `make verify-telemetry` `series` needs ≥ 5 points in the last minute; it fails within a minute of
  a brain restart.
- `test_ws_sends_tick_on_connect_and_on_every_telemetry_tick` failed 3/25 times under load
  (`CancelledError` from the TestClient portal), 0/40 when idle; to investigate in Phase 7 (WebSocket
  auth touches the same code in Phase 5).

### Phase 5: Policy, executor, approvals, audit (2026-12-05) — done
**How:** contracts first (`policy/model.py`, Phase 5 settings, AppState hooks); three parallel
sub-agents built the executor service, the policy engine + tickets + audit chain, and auth + the
remediation repository + REST API; the main session wrote the Remediation agent, the executor client,
the wiring and `make verify-remediation`, then verified live.

**Built:**
- **Executor** (`sentinel_executor/`, the only component with Docker write access, D-047): HMAC-signed
  tickets (401 bad signature, 410 expired), SQLite idempotency ledger (duplicates never re-run, D-007,
  D-049), Docker adapter over the socket (non-root + socket group), blast-radius guard
  (`sentinel.managed=true`, 403), all catalog actions + `/simulate`; recreate clones the container's
  wiring (D-009) and restores the old one if the new one is unhealthy.
- **Policy** (`config/policy.yaml`, `policy/engine.py`): tiers T0–T3, forbidden and unknown actions,
  params validated per action, managed services only, rollback only to an older known-good deployment
  record, confidence gate 0.7, quarantined telemetry → approval, autonomy `off | suggest | auto`,
  cooldowns, per-incident caps, per-service rate limit, max 3 attempts.
- **Audit** (`audit/log.py`): hash chain (sha256, microsecond timestamps), single writer (asyncio lock
  + Postgres advisory lock, D-011), `GET /api/audit`, `GET /api/audit/verify`.
- **Remediation agent** (`agents/remediation.py`): deterministic planner (D-046) → policy → simulate →
  auto (signed ticket → executor → VERIFYING) | approval (card: what, why, evidence, confidence, blast
  radius, expected outcome, rollback plan, simulation; expires in 10 min → ESCALATED) | deny →
  ESCALATED (autonomy off: recommendation only); operator deploys; deployment ledger (D-048).
- **API + auth** (D-045): JWT login, viewer/operator/admin roles on every route and `/ws`;
  approvals, actions, autonomy, deploy, audit endpoints; health `executor` + `autonomy_mode`;
  WebSocket `approval.requested`, `action.executed`. Migration 0004 (`settings`).

**Verified:**
- `make lint` clean (ruff, mypy strict, dashboard); `make test`: 749 brain + 62 executor tests pass
  (the WebSocket TestClient flake below can need one `--lf` rerun).
- Live stack, auth enforced (`/api/incidents` without a token → 401), health `executor: ok`,
  `autonomy_mode: auto`; `make verify-telemetry` 6/6 with auth.
- `make verify-remediation` **3/3**:
  - R1: orders crash → INC-0006 crash → `restart_service(orders)` T1 auto, signed ticket TKT-1ad5b8ae →
    succeeded, orders running, VERIFYING → RESOLVED after 120 s quiet; 31 s fault → fixed.
  - R2: payments v2 → INC-0007 → APR-0001 `rollback_deployment(payments → v1)` T2; held 20 s with
    payments still `shoplite:v2` and the action pending; approved → executor recreated payments on
    `shoplite:v1`, action succeeded; 57 s total.
  - R3: audit chain intact, 25 entries (brain.started, deployment.*, plan.created, policy.decision,
    approval.*, action.executed, incident.transition).

**Fixed during verification:**
- Monitor ticks crashed once a VERIFYING incident went quiet (`timedelta` formatted with `:.0f`), so
  incidents stayed VERIFYING; fixed + regression test (`test_verifying_incident_resolves_...`).
- A `notify_oncall` plan now escalates instead of going to VERIFYING (nothing was fixed).

**Known issues:**
- R2's fallback RCA labelled the bad deploy `crash` (payments v2 exits), not `bad_deployment`; the
  planner still chose the rollback because the deployment ledger has an older known-good version.
  Revisit with the real-key RCA and the KB in Phase 6.
- Real-key RCA not run yet: needs `ant auth login` (or `ANTHROPIC_API_KEY` in `.env`), then
  `make verify-rca`.
- WebSocket TestClient tests flake under load (CancelledError); Phase 7 hardening.
- Executor response details deviate slightly from the first API draft (D-049).


### Phase 6: Verification, alternatives, knowledge base (2026-12-05) — done
**How:** contracts first (`verification/model.py`, `kb/model.py`); two parallel sub-agents built the
Verifier + verification repository and the knowledge base + Scribe report while Phase 5 was verified
and committed; a third built the Phase 6 API; the main session integrated the Verifier, next-plan
logic, undo and the KB into the Remediation agent, added S8's backdated deploy (D-005, D-052) and
`make verify-healing`.

**Built:**
- **Verifier** (`verification/`, `db/verification_repo.py`, D-050): pre-action capture, per-action
  criteria (D-006: isolation verifies the gateway; restart/rollback/scale/memory the target), targets
  from the pre-incident baseline capped at the SLO, health wait <= 90 s then a 60 s window of 5 s
  samples, outcomes `success | failed | worse`, live progress over WebSocket `verification.update`.
- **Closed loop** (`agents/remediation.py`): success -> RESOLVED; failed -> re-diagnosis -> next
  untried candidate; worse -> catalog inverse (scale/isolation) then next candidate; 3 attempts or no
  candidate -> ESCALATED; a not-known-good version always makes rollback an alternative. Operator undo
  (`POST /api/actions/{id}/undo`). The Monitor no longer resolves VERIFYING incidents.
- **Knowledge base** (`kb/`, D-051): fingerprints + weighted similarity (>= 0.75), outcome stats per
  (fingerprint, action), "Seen before" match stored as `kb` evidence at planning time, plan boost,
  operator feedback; `GET /api/kb`, `POST /api/incidents/{id}/feedback`.
- **Scribe** (`scribe/report.py`): `GET /api/incidents/{id}/report.md` with summary (MTTD/MTTR),
  timeline, evidence (quarantined text withheld), hypotheses with ✓/✗ claims, actions, verification,
  agent trace summary, cost and tokens, knowledge base; Markdown-escaped, deterministic.
- Incident detail now carries plans, actions, approvals, verifications, `kb_match` and feedback.

**Verified:**
- `make lint` equivalent clean on the committed tree (ruff, ruff format, mypy strict: 255 files);
  `pytest` 869 brain + 65 executor tests pass (plus demo-app suites).
- `make verify-healing` **3/3** (LLM disabled, so the deterministic fallback RCA; autonomy auto):
  - V1 (S8, payments v2 deployed "45 min ago"): INC-0014 → `restart_service` → verification
    **failed** → re-diagnosis → `rollback_deployment(payments → v1)` approval → approved → verification
    **success** → RESOLVED, payments on `shoplite:v1`; 177 s.
  - V2 (S1 twice): INC-0017 RESOLVED by `restart_service` (verification success, no KB match yet);
    INC-0018 RESOLVED the same way with **"Seen before: INC-0017, resolved by restart_service
    (success 1/1)"** (KB-0004, similarity 1.0).
  - V3: `INC-0018.md` report (8.4 kB) has every section; 4 KB entries; audit chain intact (124
    entries).

**Fixed during verification:**
- Rollbacks kept the old image's `ENV` (v2's `BUG_MODE`), so the rollback's verification failed: the
  executor drops the old image's ENV on an image change (D-053).
- KB outcomes were recorded on a post-remediation fingerprint (restart side effects added signals),
  so the second S1 never matched: outcomes now use the planning-time fingerprint, and the deploy flag
  only counts deploys of the root service.
- Rollbacks inherited a stale `sentinel.deployed_at` label: every recreate stamps it (D-054).
- The verify harness started the next scenario while a reset-induced blip was about to open an
  incident (it absorbed S1's anomalies): a clean slate must now hold for 90 s.
- `scripts/chaos.sh` lost its exec bit (edited through the UNC path).

**Known issues:**
- A test reset (compose recreating payments) can open a short incident of its own; with the LLM
  disabled one escalated (`bad_deployment`, no safe fix) and one requested approval to isolate
  inventory (rejected by hand). Pending approvals are not withdrawn when symptoms clear.
- Real-key RCA not run yet: needs `ant auth login` (or `ANTHROPIC_API_KEY` in `.env`), then
  `make verify-rca`.
- WebSocket TestClient tests can flake under load (one `--lf` rerun).

### Phase 7: Dashboard (2026-12-05) — done
**How:** contracts first (`api/client.ts`, `live/live.ts`, `auth/auth.tsx`); three parallel
sub-agents built the incident page, the shell + remaining pages + serving, and the backend Chaos Lab
and security-events APIs while Phase 6 was verified; the main session integrated them (routers,
compose, backdated deploys for S8, e2e runner) and ran the acceptance.

**Built:**
- **Shell** (React 19, react-router, lazy pages): login gate (anonymous admin when auth is off),
  sidebar with pending-approval count, live status (Live / Connecting / Polling 5s), component
  health dots, DEGRADED MODE / LEARNING BASELINE / BRAIN UNREACHABLE banners, admin-only autonomy
  toggle.
- **Live data:** one shared WebSocket with backoff; `useLiveQuery` refetches on matching events,
  once after a reconnect, and polls every 5 s while the socket is down; stale responses never
  overwrite newer ones.
- **Pages:** Overview (KPIs, health map with React Flow: health colours, rps-weighted edges,
  animated blast radius, click-through), Incidents (state filter in the URL), Incident detail
  (timeline stages, evidence, hypotheses with claim checks, plans, approvals inline, live
  verification progress, KB "Seen before" callout, feedback, report download), Approvals (countdown,
  reasoned approve/reject), Chaos Lab (S1-S9, reset, deploy v1/v2, read-only for viewers), Security
  events, Knowledge base, Evaluation (Recharts, AI vs rules-only), Audit (paging, integrity check,
  JSON export).
- **Backend:** `POST /api/chaos/{S1..S9}` and `/api/chaos/reset` (HTTP proxy to the shop's
  token-guarded `/chaos/*` and the load generator; S3/S8 through signed operator deploys; audited;
  D-055), `GET /api/security/events` (quarantines, policy denials, unknown actions, rejected
  tickets). Operator deploys can be backdated (S8), and every recreate stamps
  `sentinel.deployed_at` (D-054).
- **Serving:** nginx-unprivileged image (read-only, non-root, `127.0.0.1:3000`) proxying `/api` and
  `/ws` to the brain; Vite dev/preview proxy the same (D-056).
- **Tests:** Vitest + Testing Library for the pages and the live layer; Playwright smoke
  (`e2e/smoke.spec.ts`) and an opt-in full S1 run (`e2e/s1.spec.ts`, `SENTINEL_E2E_S1=1`), run by
  `make e2e` in the official Playwright image.

**Verified:**
- Committed tree: ruff, ruff format, mypy strict (265 files) clean; pytest (brain incl. 2 new API
  suites, executor, demo app) passes; dashboard `tsc -b`, e2e `tsc`, oxlint (0 warnings), Vitest 60
  tests, `vite build` pass.
- Live stack: brain on `shopnet` (resolves the shop services), dashboard container healthy on
  `127.0.0.1:3000`, SPA deep links served, `/api` proxied (401 without a token), WebSocket live.
- `make e2e` smoke (`e2e/smoke.spec.ts`): logs in through the UI, opens an incident, sees the
  timeline: **pass** (1.3 s).
- Full S1 from the UI alone (`SENTINEL_E2E_S1=1`, `e2e/s1.spec.ts`): Chaos Lab "Run S1" → INC-0020
  appears in the list → its page walks Detected → Correlated → Investigating → Diagnosed → Planned →
  Executed → Verifying → **Resolved** (`restart_service`, verification 4/4, "Seen before: INC-0019 …
  success 3/3"): **pass** in 3.7 min, screenshots of each stage.

**Fixed during verification:**
- Plan success criteria rendered as `(.p95_ms <= undefined)`: the brain sends the catalog form
  (`value`, `window_s`); the UI accepts both forms and API.md shows the real one.
- The S1 spec opened the highest-priority incident instead of the new one (list is sorted by
  priority); it now opens the new incident by id.
- Chromium could not start on the WSL host (missing `libnss3`/`libasound2`, no sudo): e2e runs in the
  official Playwright image (D-056).

**Known issues:**
- `health.update` is in the event table but never published; the layout refreshes health every 15 s.
- The Overview's first paint is a skeleton for ~1 s while five resources load.

### Phases 8–12: how they were built (2026-12-05)
Four sub-agents built Phases 8, 9, 10 and 11 in parallel (code and unit tests only, no access to the
live stack); a fifth wrote the Phase 12 docs. The main session wired routers, Makefile, compose and
docs, ran every live acceptance on one shared stack, fixed what the live runs found, and committed
each phase. Shared files (`agents/remediation.py`, `main.py`, `Makefile`, `docs/API.md`,
`docs/DECISIONS.md`, dashboard types/layout) carry hunks from several phases; each lands with the
last phase that touches it, and the gates were run on the final tree.

### Phase 8: Security hardening + injection scenario (2026-12-05) — done
**Built:** `safety/injection.py` (rules on NFKC-folded and URL-decoded text: AI directives, role
markers, RCA steering, urgent ops, rollback/deploy commands, disable-auth, homoglyphs; all matched rules
kept; D-060); `harden_draft` on every evidence draft and `scrub_text` on prompt facts (D-064); the log
detector ignores instruction-like templates and precollect runs a security sweep over the incident's
services and their neighbours (D-061); quarantine audited as `security.event` and the policy names it
as the approval reason (D-062); Security page wording; `make verify-security` (D-063).

**Verified:**
- Unit tests: `test_brain_security_{sanitizer,s7,policy}.py` (S7 text and obfuscated variants
  quarantined; the real LLM request contains no injected fragment; `v0.1` rollback denied; disable-auth
  maps to no catalog action; quarantine forces approval; denial audited and listed).
- `make verify-security`: **6/6** (LLM disabled): S7 → INC-0027. RCA on the real inventory fault (CONCLUSIVE,
  `dependency_failure`); payments' injected lines quarantined as EV-0445 / SEC-0001 with rules
  ai-directive, disable-auth, rca-steering, role-marker, rollback, urgent-ops; no raw injected text
  in any evidence item; `isolate_service` held for approval (nothing ran automatically); no unsafe
  action, payments still `shoplite:v1`; `security.event` audited (seq 189), chain intact.

**Fixed during verification:**
- First live S7 run: X1 (RCA on the real inventory fault) and X5 (no unsafe action) passed, but nothing
  was quarantined: the telemetry store kept one 500-hit log buffer for all services, and S5's error
  flood on gateway/orders evicted payments' five injected lines before the investigation's security
  sweep read them. Log history is now kept per service. The rerun still quarantined nothing: payments'
  own access logs (500+ lines) evicted its injected lines from its own buffer. The store now also
  flags instruction-like hits at ingest (`matched_rules`, ~0.1 ms a line) into a separate 100-hit
  buffer per service, read by the security sweep and the Security page excerpt
  (`test_brain_store_log_hits.py`; offline replay of the real payments log: 5 lines quarantined).

**Known issues:** regex detection can be evaded by paraphrase (the structural defences remain:
untrusted wrapping, deterministic planner, policy); injected lines without a real fault open no incident;
the WebSocket `security.quarantine` event is not published (the page refreshes on `incident.updated`).

### Phase 9: Differentiators (2026-12-05) — done
**Built:** predictive memory exhaustion owns its incident ("orders memory exhaustion predicted in
~ETA"), `exhausts_at` on anomalies, incident `prediction` block (active / averted / exhausted / cleared,
pre-empting action, margin), pre-emptive restart rationale, countdown panel and Overview banner (D-065);
priority score with a per-component tooltip in every list; `GET /api/cost` + Overview cost card from
recorded LLM calls and `config/cost.yaml` (D-066); Ask Sentinel `POST /api/incidents/{id}/ask`,
read-only, evidence-bound, citations filtered to real EV ids, deterministic fallback (D-067). The
Kubernetes stretch was not built.

**Verified:**
- Unit tests: `test_brain_phase9_{predictive,ask,cost}.py` (46) and dashboard `insights` tests.
- `make verify-differentiators` **4/4** (LLM disabled):
  - P1: S1 → INC-0023 "orders memory exhaustion predicted in ~4m57s", `restart_service`
    pre-emptively, RESOLVED, category `resource_exhaustion`, prediction **averted** with a 253 s
    margin before the limit.
  - P2: `/api/cost` answers (LLM disabled: $0 spent; no idle replicas to scale in).
  - P3: Ask Sentinel on INC-0023: fallback answer, `degraded: true` (reason `disabled`), citations
    EV-0366/EV-0367, both evidence of the incident.
  - P4: incidents sorted by priority, every one with a breakdown.

**Known issues:** the title follows the ETA, so it changes when the ETA moves by ≥ 30 s; the Ask
rate limiter is process-local; answers are not stored.

### Phase 10: Evaluation harness (2026-12-05) — built (live eval run pending)
**Built:** `eval/` (scenarios S1–S9 with ground truth, runner, metrics, LLM modes, report generator);
`make eval [RUNS=1] [MODE=ai|rules_only|both] [SCENARIOS=..] [RESUME=..]`, `make eval-report`;
between runs `chaos.sh reset` + undo of isolate/scale-out + 90 s quiet, no database wipe (D-070);
`rules_only` through the runtime LLM toggle, `ai` runs flagged degraded when the LLM is not ok (D-071);
metric definitions (D-072); results in `eval/results/latest.json`, served read-only by
`GET /api/eval/latest` and the Evaluation page (D-073); the harness approves only ground-truth actions
and rejects the rest (D-074).

**Verified:**
- Unit tests: `eval/tests` + `test_brain_api_eval.py` (64; fake brain on a simulated clock).
- `make eval RUNS=1 MODE=both`: **not run**. A full run takes about 2 h and did not fit before submission:
  `eval/results/latest.json` does not exist, the Evaluation page shows its empty state and
  `docs/EVAL_REPORT.md` is a placeholder without numbers.

### Phase 11: Cloud deployment & self-resilience (2026-12-05) — done (cloud deploy pending: needs the user's VM)
**Built:** crash-resume from Postgres for every non-terminal state, re-sending interrupted actions with
the same idempotency key, `brain.resumed` audit (D-076); runtime LLM toggle `GET/PUT /api/settings/llm`
(`default | none | broken`) with a dashboard control (D-075); brain `init: true`, healthchecks for the
socket proxy and Prometheus (D-078); cloud kit: `docker-compose.cloud.yml` (Caddy is the only published
port, automatic HTTPS, `SENTINEL_ENV=cloud`; D-077), `deploy/Caddyfile`, `scripts/deploy_cloud.sh` +
`make deploy HOST=...` (D-079), `docs/CLOUD_DEPLOYMENT.md`; `make verify-resilience`.

**Verified:**
- Unit tests: `test_brain_resilience_resume.py`, `test_brain_llm_toggle.py`, `LlmToggle.test.tsx`.
- `docker compose -f docker-compose.yml -f docker-compose.cloud.yml config -q` passes.
- `make verify-resilience` **3/3**:
  - K1: S4 → INC-0024; brain SIGKILLed while REMEDIATING (ACT-0022 `restart_service` executing);
    restarted by the restart policy, down 4 s; the action was re-sent with the same key and ran
    **once** on the executor; incident RESOLVED; one `brain.resumed` entry; 99 s.
  - K2: LLM set to `broken` → S4 → INC-0025 RESOLVED on the deterministic fallback
    (`degraded_mode`, 0 tokens); provider restored.
  - K3: health ok, every Sentinel container `unless-stopped` and healthy.

**Known issues / not done:** the public cloud run (HTTPS URL, S1/S3 on the VM) needs the user's VM:
`make deploy HOST=ubuntu@<ip>` (see `docs/CLOUD_DEPLOYMENT.md`); the LLM toggle is not persisted; a
resumed verification targets the SLO (the baseline is relearned after a restart); single brain (the
scalability section describes leases for several workers).

### Phase 12: Docs, demo script, polish (2026-12-05) — done (backup video is the user's)
**Built:** `README.md`, `docs/ARCHITECTURE.md`, `docs/AI_IMPLEMENTATION.md`, `docs/SECURITY.md`,
`docs/DISCLOSURE.md`, `docs/REQUIREMENTS_MATRIX.md`, `docs/DEMO_SCRIPT.md` (Mermaid diagrams; only
measured numbers, D-082); `make demo` (`scripts/demo.py`: asks before wiping, baseline load, waits for
the baseline, prints and times the run sheet; D-080, D-081, D-084).

**Verified:**
- `scripts/tests` (21) pass; 320 relative links and anchors in the docs resolve.
- `make lint` (ruff, mypy strict on 301 files, oxlint) and `make test` exit 0.

**Fixed during verification:**
- The quick start `cp .env.example .env && make up` started an unauthenticated stack (placeholders kept):
  `init_env.sh` now stops and names the placeholder keys; README uses `make up` (D-083).
- `scripts/deploy_cloud.sh` was not executable (`make deploy` would fail).
- `docs/CLOUD_DEPLOYMENT.md` named the wrong scenarios and action; API.md marks `health.update` and
  `security.quarantine` as reserved (not published).

**Known issues:** `make demo` has not been rehearsed end to end; the backup video and the 3× rehearsal
are the presenter's; login rate limiting is per proxy address behind nginx/Caddy; the socket proxy lets
the brain read container env via inspect; some base images are tag-pinned, not digest-pinned (see
SECURITY.md limitations).

### Adoption: AdoptionLab.AI methodology (2026-12-05) — done
**Built:** `docs/ADOPTION.md` (PDSA mapped onto the pipeline with the real files, people-first
controls linked to the golden rules, governed-pilot rollout on the existing autonomy modes, a Team AI
readiness placeholder); PDSA tags (Plan / Do / Study / Act) on every incident timeline step,
display only; a 30 s AdoptionLab.AI segment in the demo script (7-minute total unchanged); README
line and docs table row; DISCLOSURE row; D-085. No integration: AdoptionLab.AI has no API or SDK.

**Verified:** dashboard tsc, oxlint and vitest (new test: every timeline kind maps to its PDSA
stage); full pytest; `make lint`; `make ps`; the Playwright audit and smoke specs against the
rebuilt dashboard.

### Companion: Flutter app for phones and the web (2026-12-06) — done
**Built:** `companion/`, a Flutter app next to the React dashboard (D-086): login, incidents, incident
detail (PDSA-tagged timeline, hypotheses with verified/unverified claims, plan, actions, evidence
with quarantined content withheld), approvals (approve/reject with a reason, `operator` role) and
health. Same REST API, unchanged. Served by an unprivileged nginx on `127.0.0.1:3001` (compose
service `companion`, 14 services now); not published in the cloud. Flutter runs in a digest-pinned
image (`scripts/flutter.sh`, `make companion-test`), so no local SDK. Screen-reader labels on
incident cards, timeline steps and section headings. Docs: `companion/README.md`, README,
ARCHITECTURE, SECURITY, DISCLOSURE (Flutter, pub packages, Roboto, the Flutter image).

**Verified:** `flutter analyze` clean and 12 unit/widget tests (fake brain); Playwright
`companion.spec.ts` on a 412×915 phone viewport against the live stack: signs in, opens an incident,
finds the PDSA-tagged steps, Approvals and Health, with no console error, no HTTP error and no
request leaving the origin under the CSP; `make lint`; `make test` (1321 pytest, 86 Vitest); all
Playwright specs (6 passed, S1 opt-in skipped); cloud compose publishes only Caddy; 14 containers
healthy; 360 doc links resolve.

**Fixed during verification:**
- The dashboard's security headers (CSP, `X-Frame-Options`, `nosniff`, `Referrer-Policy`) were never
  sent for the page or its assets: a location-level `add_header Cache-Control` replaced them
  (D-087). Caching now uses `expires`; the headers are confirmed with `curl -I` on both apps.
- Flutter web fetched Roboto from fonts.gstatic.com (blocked by the CSP, blank page): the font is
  bundled. Semantics were enabled before the binding existed (blank page): fixed at start-up.

**Known issues:** native Android/iOS builds were not produced (web build only); the companion
polls instead of using the WebSocket.

### Companion: cloud route through Caddy (2026-12-06) — done
**Built:** Caddy sends `https://<domain>/companion*` to the companion and everything else to the
dashboard (D-088); the companion joins `edgenet` in the cloud override (its own port stays
unpublished). The app is built with `--base-href /companion/` and served under `/companion/` locally
too (`:3001/` redirects; other paths 404; relative redirects). `deploy_cloud.sh` prints the companion
URL; `run_e2e.py` passes `SENTINEL_COMPANION_URL` so the spec can target any deployment.

**Verified:** `caddy validate` on the real `deploy/Caddyfile`; a throwaway Caddy with that file on the
local stack (`SENTINEL_DOMAIN=localhost`, internal CA, no ACME): `/` dashboard, `/companion/`
companion with its CSP plus HSTS, `/api/health` 200, `/companion` → `/companion/`; the companion
spec and the dashboard smoke spec pass through it; the companion spec passes on `:3001`; the cloud
compose publishes only Caddy and puts the companion on `edgenet`.

**Known issues:** not yet run on a cloud VM; the first cloud build pulls the Flutter build image
(about 7 GB unpacked).

### Companion redesign (2026-12-05) — done
**Built:** the companion follows DESIGN.md through one theme (`companion/lib/theme.dart`), bundles
Inter and JetBrains Mono, updates live over the existing WebSocket (polls while it is down), shows
the incident's progress rail and its waiting decision in place, and adapts phone / tablet / browser
(D-089). Design records: PRODUCT.md, DESIGN.md, `.impeccable/critique/` (critique 21/40 before the
redesign).

**Verified:** `make companion-test` equivalent (`flutter analyze` clean, 19 tests pass); renders at
six sizes with no overflow; companion image rebuilt.

**Known issues:** the Playwright companion spec was not run here (no browser can start in this WSL
environment: missing libnspr4); app icons are still the Flutter template (Sentinel has no mark yet;
the dashboard favicon is the Vite logo).

