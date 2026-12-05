# Decisions

Format: **problem → choice → reason**. "Applies in" says which phase implements it.
Entries D-003 … D-014 are gaps found when analysing the build plan before Phase 0.

## D-001 Development environment: WSL2 (Phase 0)
- **Problem:** the Windows host had no Docker, WSL or `make`; the project folder path contains spaces
  (breaks Makefiles and shell scripts); Docker bind mounts from `D:` are slow; the cloud target is Linux.
- **Choice:** build and run everything inside WSL2 Ubuntu 24.04 at `~/sentinel`, with Docker Desktop's
  WSL integration providing the engine. Node via nvm inside Ubuntu.
- **Reason:** same OS family as the cloud VM, native bash/make, fast file I/O, no path-quoting bugs.

## D-002 Solo scope (all phases)
- **Problem:** the phase estimates add up to ~43.5 h (~40.5 h for must-haves) against a 36–48 h event, solo.
- **Choice:** cut in this order when needed: Gemini/OpenAI providers (keep Anthropic, Mock, none, Ollama
  only if free time) → PDF report (Markdown only) → Kubernetes adapter → Ask Sentinel chat → cost
  optimization card → Playwright e2e test → three roles (one admin user; roles stay in the JWT) →
  IsolationForest. Predictive OOM is never cut.
- **Reason:** keeps every PDF requirement and every demo moment; drops only redundant breadth.

## D-003 Confidence when the LLM is unavailable (Phase 4)
- **Problem:** final confidence = 0.35·llm + 0.25·grounding + 0.25·heuristic + 0.15·kb. With no LLM the
  score cannot reach the 0.7 auto-action gate, so degraded mode could never auto-resolve S1/S4,
  contradicting Phase 11's acceptance.
- **Choice:** in fallback, drop the LLM term and renormalize the remaining weights; deterministic
  evidence-derived claims count as grounding = 1.0. Still flagged `degraded_mode=true`.
- **Reason:** the fallback's claims are built from evidence, so they are grounded by construction.

## D-004 S1 timing: leak rate and predictor window (Phases 1 and 3)
- **Problem:** at 1 MB/s into a 256 MB limit, a predictor that needs 2 min of data fires with ~1 min left;
  the demo wants "Predicted exhaustion in ~3m40s".
- **Choice:** S1 leaks **0.5 MB/s**; the predictor starts after **60 s** of samples (regression over up to
  the last 2 min) and fires when ETA < 5 min.
- **Reason:** the alert then appears with ~4–5 min left, leaving room for restart and verification.

## D-005 S3 vs S8 (Phases 6 and 10)
- **Problem:** both inject the same fault (payments v2) but expect different first actions
  (S3: rollback; S8: restart first, which fails, then rollback).
- **Choice:** S8 backdates the v2 deploy record by > 10 min, so the "recent deploy" heuristic does not
  fire; restart is tried, verification fails, re-diagnosis cites the deploy evidence, rollback follows.
- **Reason:** a realistic distinction (an old deploy is a weaker suspect) without special-casing the planner.

## D-006 Per-action success criteria (Phase 6)
- **Problem:** after `isolate_service` on inventory (S5), inventory is still slow, so service-level
  verification always fails.
- **Choice:** success criteria are defined per action. Isolation verifies the **upstream user-facing**
  service (gateway SLO + degraded-but-up responses); restart/rollback/scale verify the target service.
- **Reason:** isolation's goal is to protect users, not to heal the isolated service.

## D-007 Executor-side idempotency (Phase 5)
- **Problem:** if the brain dies after sending a ticket but before recording the result, on restart it
  resends the ticket; only the brain's ledger deduplicates, so the action could run twice.
- **Choice:** the executor keeps its own record of processed idempotency keys (SQLite on a small volume).
  A repeated key returns the stored result with `status: "duplicate"` and does nothing.
- **Reason:** the kill-brain demo must show zero double execution.

## D-008 Monitoring scaled-out replicas (Phases 1–2)
- **Problem:** a static Prometheus scrape list cannot see replicas created by `scale_out`.
- **Choice:** Prometheus uses `docker_sd_configs` against the read-only docker-socket-proxy, filtered on
  label `sentinel.managed=true`, relabelled by `sentinel.service`.
- **Reason:** new replicas are scraped automatically; no write access needed.

## D-009 Recreating containers keeps their wiring (Phase 5)
- **Problem:** rollback, scale-out and memory-limit changes recreate containers outside Compose; a naive
  recreate loses networks, aliases, labels, env and limits, so the gateway cannot reach it.
- **Choice:** the Docker adapter clones the source container's config (networks + aliases, labels, env,
  mem limit, healthcheck) and changes only the field the action targets.
- **Reason:** correctness of every write action depends on it.

## D-010 Login arrives in Phase 5, not Phase 7 (Phase 5)
- **Problem:** approvals need an authenticated operator, but login was planned for Phase 7.
- **Choice:** minimal JWT login + role dependency in Phase 5; the dashboard login page in Phase 7.
- **Reason:** approvals and autonomy changes must be attributable from the first day they exist.

## D-011 Audit log single writer (Phase 5)
- **Problem:** concurrent appends to a hash chain fork it.
- **Choice:** all audit appends go through one async writer (asyncio lock + Postgres advisory lock).
- **Reason:** `/api/audit/verify` must stay intact after a full eval run.

## D-012 Demo timing (Phase 12)
- **Problem:** the 7-min script gives S1 80 s, but leak + prediction + 60 s verification takes minutes.
- **Choice:** start S1 before the opening hook, and set the verification window to 30 s for the demo
  (configurable; eval keeps 60 s).
- **Reason:** the story stays intact without faking anything.

## D-013 IsolationForest is corroborating only (Phase 3)
- **Problem:** a 3-min baseline at 5 s sampling is ~36 points; IsolationForest alone would be noisy and
  threaten S9 (zero false positives).
- **Choice:** IsolationForest raises severity/score of anomalies found by other detectors but never opens
  an incident on its own. It is the last item on the D-002 cut list.
- **Reason:** S9 reliability beats one more detector.

## D-014 Drain3 risk (Phase 2)
- **Problem:** Drain3 is the least-maintained dependency in the stack.
- **Choice:** pin it; if it fails on Python 3.12, replace it with a small in-house template miner
  (mask numbers/ids/hex, group by token signature) behind the same interface.
- **Reason:** log anomaly detection must not block the phase.

## D-015 Dashboard toolchain follows the current Vite template (Phase 0)
- **Problem:** the plan names React 18 and ESLint; `create-vite` 9.4 now scaffolds React 19.3, Vite 8,
  TypeScript 7 and **oxlint**.
- **Choice:** keep the template's versions; lint with `oxlint --deny-warnings` and type-check with
  `tsc -b` (strict). React Flow, Recharts, Tailwind and shadcn/ui support React 19.
- **Reason:** fighting the template costs time and buys nothing; oxlint covers the same rule families.

## D-016 Python formatting and lockfiles (Phase 0)
- **Problem:** the kit's rules mention black + isort; the plan says ruff + mypy and `requirements.lock`.
- **Choice:** `ruff format` + ruff's isort rules (no black/isort). Each Python component has
  `requirements.in` compiled by `uv pip compile` into a fully pinned `requirements.lock`;
  `requirements-dev.lock` is constrained by the component locks so host and containers match.
- **Reason:** one tool for lint+format; reproducible builds.

## D-017 Default LLM models (Phase 4)
- **Choice:** `LLM_MODEL_RCA=claude-sonnet-5-5`, `LLM_MODEL_FAST=claude-haiku-5-5` in `.env.example`.
  Opus 5.5 can be set for RCA if budget allows.
- **Reason:** stage latency and cost; model IDs live in `.env`, never in code.

## D-018 No separate ADR files (all phases)
- **Choice:** decisions are recorded only here, not as `docs/adr/NNNN-*.md`.
- **Reason:** solo speed; one file is easier for judges to read.

## D-019 Ports (Phase 0)
- **Choice:** locally the brain is published on `127.0.0.1:8000` only; the executor and both databases
  are never published. In the cloud only Caddy (80/443) is exposed (Phase 11).
- **Reason:** least privilege (G6).

## D-020 `.env` is generated (Phase 0)
- **Choice:** `make up` creates `.env` from `.env.example` when missing, replacing every `change-me`
  with a random 48-hex secret (`scripts/init_env.sh`). It never overwrites an existing `.env`.
- **Reason:** no default passwords, zero setup friction.

## D-021 Commit message format (all phases)
- **Choice:** `phase N: <summary>` (build plan) instead of the kit's `<type>: <description>`.
- **Reason:** the build plan overrides the kit.

## D-022 ShopLite call graph and circuit breakers (Phase 1)
- **Problem:** S5 (inventory latency) must cascade into orders and the gateway, and `isolate_service`
  needs somewhere to open a circuit.
- **Choice:** gateway → orders, inventory; orders → payments, inventory. Every caller keeps one breaker
  per downstream, exposed at `/admin/circuit` (guarded by `SHOP_ADMIN_TOKEN`). An open breaker
  degrades instead of failing: the gateway returns an empty `degraded` product list or an
  `accepted_offline` checkout.
- **Reason:** gives a real cascade to diagnose and a real isolation lever for the executor.

## D-023 Faults are invisible in logs and must stay invisible to detection (Phase 1)
- **Problem:** if the app logged "chaos: memory leak started", detection and RCA would be trivially
  cheating.
- **Choice:** chaos endpoints never log that a fault was injected; only the symptoms show (the crash
  logs a generic "fatal: unrecoverable worker state"). The `shoplite_chaos_*` metrics exist for
  `make verify-chaos` only, and **Sentinel must never read them** (enforced in Phase 2's metric allowlist).
- **Reason:** the evaluation has to measure diagnosis, not reading the answer key.

## D-024 ShopLite containers use `restart: "no"` (Phase 1)
- **Problem:** Docker's restart policy would heal S4 (crash) before Sentinel sees it.
- **Choice:** ShopLite services do not restart on their own; healing is Sentinel's job. Sentinel's own
  services keep `unless-stopped`.
- **Reason:** S4 must be detected and fixed by Sentinel, visibly.

## D-025 Resource limits (Phase 1)
- **Choice:** each ShopLite service gets `mem_limit: 256m`, `memswap_limit: 256m` (no swap) and
  `cpus: 0.5`; redis 64m with `maxmemory 48mb`.
- **Reason:** S1 must OOM at a predictable point (D-004), and S2 / CPU burn must saturate quickly.

## D-026 Prometheus discovery lands in Phase 1 (Phase 1)
- **Choice:** the docker-socket-proxy (read-only, `POST=0`) and Prometheus's `docker_sd_configs` from
  D-008 are wired now, not in Phase 2. Only containers labelled `sentinel.managed=true` on `shopnet`
  are scraped. Networks get explicit names (`sentinelnet`, `shopnet`).
- **Reason:** Phase 1's acceptance (every fault moves a metric) needs Prometheus; fixed network names make
  the discovery filter independent of the Compose project name.

## D-027 S3/S8 deploys via Compose until Phase 5 (Phase 1)
- **Choice:** `chaos.sh S3` sets `PAYMENTS_VERSION=v2` and runs `docker compose up -d --no-deps`.
  `shoplite:v2` is built with `BUG_MODE=slow_query_and_500s` (slow queries plus ~30% 500s with a
  `KeyError: 'currency'` log line). Phase 5 records the deploy event the planner uses.
- **Reason:** a real image change, which rollback can undo, without needing the executor yet.

## D-028 `GET /api/checkout` alias (Phase 1)
- **Choice:** checkout accepts GET as well as POST (same handler, default basket).
- **Reason:** `curl http://127.0.0.1:8080/api/checkout` is the Phase 1 acceptance command and an easy
  demo probe. The loadgen uses POST.

## D-029 CPU burn is GIL-bound (Phase 1)
- **Choice:** cpu-burn runs busy-loop threads; with the GIL it uses at most ~1 core, and `cpus: 0.5`
  caps it at 0.5. Verified at 0.40 cores in Prometheus.
- **Reason:** enough to drive latency and CPU saturation; no multiprocessing complexity needed.

## D-030 Faults are applied as a router dependency (Phase 1)
- **Problem:** FastAPI 0.165 mounts included routers so that middleware cannot see the matched route
  before dispatch.
- **Choice:** latency, error-rate and the v2 bug are injected by a dependency on the role router, so
  `/health`, `/metrics`, `/chaos` and `/admin` are never affected. Metrics read the route template from
  `scope["route"]` after dispatch (bounded label cardinality).
- **Reason:** healthchecks must stay honest (a "latency" fault should not fail the Docker healthcheck),
  and route labels must be templates, not raw paths.

## D-031 Read endpoints are unauthenticated until Phase 5 (Phase 2)
- **Problem:** API.md says `/api/services`, `/api/graph` and `/ws` need the `viewer` role, but login
  arrives in Phase 5 (D-010).
- **Choice:** Phase 2 serves them without auth; the brain is published on `127.0.0.1` only (D-019).
  Phase 5 adds the JWT dependency to every router and `?token=` validation to `/ws`.
- **Reason:** no throwaway auth code; nothing is exposed beyond localhost in the meantime.

## D-032 Docker API through async httpx, not the docker SDK (Phase 2)
- **Problem:** the `docker` SDK is synchronous; collectors stream events and logs for ~8 containers
  concurrently on the brain's event loop.
- **Choice:** talk to the read-only socket proxy with `httpx.AsyncClient` (GET only, asserted in tests):
  list/inspect, one-shot stats, streamed `/events`, streamed multiplexed `/logs`.
- **Reason:** no thread pool, no blocking calls, and the GET-only property is easy to prove.

## D-033 Observe every `sentinel.service` container, act only on `sentinel.managed` (Phase 2)
- **Choice:** collectors watch every container labelled `sentinel.service` (the four app services plus
  `shop-db` and `redis`), so database/cache health appears on the graph. Prometheus scrapes and the
  executor touches only `sentinel.managed=true` containers.
- **Reason:** visibility without widening the blast radius.

## D-034 Telemetry model (Phase 2)
- **Choice:** every 5 s the collectors take one Prometheus poll (rps, p95, error rate, DB pool, call
  edges) and one Docker poll (CPU, memory, health, restarts) and merge them into one `ServiceSnapshot`
  per service in an in-memory ring buffer (30 min). Replicas roll up as mean CPU, worst memory, worst
  health, summed restarts. CPU % is percent of one core. Polls older than 3 samples count as missing.
  A failing collector degrades only its own signals. Rate window 20 s.
- **Reason:** detection (Phase 3) needs aligned 5 s samples; the dashboard needs the same numbers.

## D-035 Drain3 kept; D-014's fallback not needed (Phase 2)
- **Choice:** drain3 0.9.11 works on Python 3.12. It pins old `cachetools` 4.2.1 and `jsonpickle` 1.5.1,
  used only by drain3. Configured in code (no `drain3.ini`), one miner per service, with masking for
  numbers, durations, IPs, UUIDs and hex ids.
- **Reason:** proven template mining; the in-house fallback stays an option if it causes trouble.

## D-036 Catalog and schema details (Phase 2)
- **Choice:** `services.yaml` entries gain `kind` (service|database|cache) and `user_facing`; the
  `services` table mirrors them and is upserted at startup (never deleted). All tables use integer
  primary keys; the API formats prefixed ids (`INC-0001`). Portable column types, so the same Alembic
  migration runs on PostgreSQL (prod) and SQLite (tests). Migrations run at brain startup.
- **Reason:** one source of truth for the graph and prioritization; fast DB tests without Docker.

## D-037 IsolationForest not built in Phase 3 (Phase 3)
- **Choice:** the detector name stays reserved; the model is not implemented (D-013 made it
  corroborating-only and last on the D-002 cut list). It needs scikit-learn and adds false-positive risk
  for S9 while adding no incident the other detectors miss. Revisit in Phase 9 if time allows.
- **Reason:** solo time goes to the detectors that drive the demo (SLO, EWMA, predictive, events, logs).

## D-038 Only `warning`+ anomalies open incidents; false-positive guards (Phase 3)
- **Choice:** every detector hit is stored as an anomaly, but only `warning`/`critical` ones may open an
  incident; `info` ones can join an incident that already exists. EWMA uses per-signal direction
  (only the harmful direction counts), absolute-delta and std floors, a 3-sample persistence filter, a
  3-min warm-up, and freezes its baseline while a signal is abnormal (an ongoing incident is never
  learned as normal). rps is only a `warning` as a surge (≥ 2.5× baseline).
- **Reason:** S9 (diurnal traffic) must produce zero incidents while S5's latency cascade must be caught
  within 15 s.

## D-039 Correlation details (Phase 3)
- **Choice:** an anomaly joins an active incident when it starts within 120 s of the incident's last
  activity (a still-open anomaly counts as active "now") and is within 2 hops of one of its services.
  Blast radius = transitive callers of the root / (app services − 1) — the *potential* user impact.
- **Reason:** a cascade that keeps adding symptoms for minutes must stay one incident (S5 → exactly 1).

## D-040 Incidents that heal themselves (Phase 3)
- **Choice:** an `OPEN` incident whose anomalies have all been closed for 120 s moves to `RESOLVED`
  with the timeline note "symptoms cleared without action" (the state machine allows
  OPEN/INVESTIGATING → RESOLVED). From Phase 4 incidents leave OPEN quickly, so this mainly covers
  short blips and transient faults.
- **Reason:** without it, every chaos reset leaves an incident open forever and pollutes the next run.

## D-041 Timeline storage and restarts (Phase 3)
- **Choice:** incident timelines live in a new `incident_events` table (migration 0002); root candidates
  are stored on the incident as JSON. At startup the Monitor closes anomalies left open by a previous
  brain process (its in-memory detector state is gone); full mid-incident resume is Phase 11.
- **Reason:** API.md's detail view needs an ordered timeline; stale open anomalies would block
  self-resolution and duplicate on the next detection.

## D-042 Self-resolution after diagnosis; INCONCLUSIVE stays DIAGNOSED (Phase 4)
- **Choice:** the state machine also allows `DIAGNOSED → RESOLVED`, and the Monitor self-resolves
  `OPEN`, `INVESTIGATING` and `DIAGNOSED` incidents whose anomalies have been closed for 120 s
  (nothing has been executed in those states). An `INCONCLUSIVE` RCA moves the incident to
  `DIAGNOSED` with an `escalated` timeline entry ("escalated to on-call, no automatic action") instead
  of the terminal `ESCALATED` state; Phase 5's policy never auto-acts on an INCONCLUSIVE RCA.
- **Reason:** from Phase 4 every incident is diagnosed within a minute, so without this a chaos reset
  would leave it open forever; a terminal ESCALATED state would make later anomalies open duplicate
  incidents instead of joining the one a human is already looking at.

## D-043 Investigation starts 20 s after the incident opens (Phase 4)
- **Choice:** the Investigation agent waits 20 s (4 ticks) after `incident.created` before
  pre-collecting evidence; at most 2 investigations run at once; one investigation per incident.
- **Reason:** cascade anomalies (S5: inventory → orders → gateway) join over a few ticks; diagnosing
  the first anomaly alone would miss the dependency chain. 20 s keeps MTTD + RCA well under 2 min.

## D-044 LLM provider defaults and missing credentials (Phase 4)
- **Choice:** `LLM_PROVIDER` defaults to `none` in code (`.env.example` sets `anthropic`). With
  `anthropic` but no `ANTHROPIC_API_KEY`, the gateway starts disabled (warning logged, no secret) and
  every RCA uses the deterministic fallback with `degraded_mode=true`. `broken` simulates a provider
  outage (circuit breaker demo). The Anthropic SDK's own retries (2, with backoff) are the spec's
  retries; the circuit breaker sits on top.
- **Reason:** the system must work end to end without a key (judges, CI) and never crash on one.

## D-045 Login is enforced only when secrets are configured (Phase 5)
- **Choice:** the brain enforces JWT login (`/api/auth/login`, roles in the token, `?token=` on
  `/ws`) when `JWT_SECRET` and `ADMIN_PASSWORD` are set and not the `.env.example` placeholder
  `change-me`. Without them (unit tests, bare dev runs) every request acts as the admin user and a
  warning is logged at startup; `SENTINEL_ENV=cloud` refuses to start without them. `make up`
  generates both (D-020), so the Compose stack always requires login. One seeded admin user (D-002).
- **Reason:** keeps 600+ existing API tests and quick local runs simple while the real stack and the
  cloud deployment can never run unauthenticated by accident.

## D-046 Deterministic planner; interim verification (Phase 5)
- **Choice:** Phase 5's Planner maps the top CONCLUSIVE hypothesis's category to catalog actions in a
  fixed order (resource_exhaustion → restart, then +50% memory; bad_deployment → rollback to the newest
  older known-good version; dependency_failure → isolate, then restart; traffic_surge → scale out;
  crash/db_issue → restart; otherwise notify on-call) and takes the first one the policy does not
  deny. Until the Phase 6 Verifier exists, an incident in `VERIFYING` resolves when the Monitor sees
  its anomalies quiet for 120 s (the same rule as D-040), with the message "verified: symptoms quiet".
- **Reason:** remediation must work identically with and without an LLM (D-003); an LLM-ranked plan
  can be layered on in Phase 9 because the policy, not the planner, decides what may run.

## D-047 Executor Docker access and recreate semantics (Phase 5)
- **Choice:** the executor mounts `/var/run/docker.sock` and runs as a non-root user with only the
  socket's group (`group_add: DOCKER_SOCKET_GID`, 1001 on Docker Desktop); the brain keeps the
  read-only proxy (D-032). Rollback/deploy recreate the container from a clone of its configuration
  (D-009) under the same name (old one renamed, removed only once the new one is healthy, restored
  otherwise); memory limits change live (`/containers/{id}/update`); isolation opens the callers'
  circuit breakers over ShopLite's admin API (the executor joins `shopnet` for that and for redis).
- **Reason:** the executor is the only component with write access (G6), and a failed rollback must
  never leave a service without a container.

## D-048 Deployment ledger (Phase 5)
- **Choice:** at startup the running version of every managed service is recorded as an `active`,
  `known_good` deployment. A version change seen on running containers that Sentinel did not make
  (e.g. `chaos.sh S3`, which still deploys through Compose, D-027) is recorded as a new `active`
  deployment with `known_good=false`; operator deploys (`POST /api/deploy`) likewise. A successful
  rollback records its target as `active` and `known_good`. Rollback targets come only from this table
  (newest known-good version deployed before the current one), never from telemetry.
- **Reason:** the policy needs a trustworthy known-good list (8.6), whichever way a deploy happened.

## D-049 Executor response details (Phase 5)
- **Choice:** duplicates return `original_status` with the first run's result (the brain treats a
  duplicate of a failed or interrupted run as failed); refusals (4xx) happen before any change and are
  not written to the idempotency ledger; `result` is action-specific (restart `{containers}`, scale
  `{container, replicas_before, replicas_after}`, memory `{containers, memory_before_bytes,
  memory_after_bytes, cap_bytes}`, rollback/deploy `{service, image, version, previous_versions,
  containers}`, isolation `{service, state, callers_changed, callers_skipped}`, cache
  `{target, keys_flushed}`). A recreate across replicas is all-or-nothing; scale-out replicas drop host
  port bindings. The executor refuses to start without `EXECUTOR_SHARED_SECRET`.
- **Reason:** the brain must know what a replayed ticket did (kill-brain demo, D-007), and a refused
  ticket must be safely retryable.

## D-050 Verification closes the loop; re-diagnosis is deterministic (Phase 6)
- **Problem:** BUILD_PLAN 8.7 needs per-action success criteria, auto-undo on `worse` and a next plan
  on failure; the Phase 5 interim (D-046) let the Monitor resolve VERIFYING incidents after 120 s quiet.
- **Choice:** the Remediation agent captures pre-action telemetry, runs the `StoreVerifier` after every
  executed action (health wait <= 90 s, then a 60 s window of 5 s samples; criteria per D-006, targets
  from the pre-incident baseline, capped at the SLO) and decides: `success` -> RESOLVED; `failed` ->
  INVESTIGATING -> deterministic re-diagnosis -> DIAGNOSED -> next untried candidate; `worse` -> the
  catalog inverse when one exists (scale_out <-> scale_in, isolate <-> unisolate; restarts, rollbacks,
  memory raises and cache flushes have none) then the next candidate; 3 attempts or no candidate left
  -> ESCALATED. The Monitor no longer resolves VERIFYING. `notify_oncall` is not verified (escalates).
  Whenever the root service runs a version that is not known-good, a rollback is always among the
  candidates, and re-diagnosis puts it first after a failed attempt (D-005: an older deploy is a weaker
  suspect, not an innocent one). The re-diagnosis is a traced `diagnoser` step, not a new LLM call.
- **Reason:** every outcome is decided from the same telemetry the dashboard shows; no LLM call sits
  between a failed fix and the next one, and a missing collector sample yields `failed`, never `worse`
  (no undo on a monitoring gap).

## D-051 Knowledge base storage and matching (Phase 6)
- **Choice:** fingerprint = root service, category, anomalous signals (log:N -> log), <= 3 log
  templates, recent-deploy flag; similarity = 0.30 service + 0.30 category + 0.25 Jaccard(signals) +
  0.10 Jaccard(templates) + 0.05 deploy flag (a different service or category can never reach 0.75).
  Every verification outcome updates the most similar entry for the same action (or creates one). At
  planning time the best match (>= 0.75) is stored as `kb` evidence (the incident detail's `kb_match`,
  stable even after the incident's own outcome updates the entry) and moves the action that resolved
  it to the front when its success rate is > 0.5. Operator feedback (up/down, one per incident) is
  kept inside the entry's fingerprint JSON under a reserved key (no migration needed).
- **Reason:** cheap, explainable matching ("Seen before: INC-0001, resolved by restart_service
  (success 3/3)") that improves planning without an embedding model.

## D-052 S8 deploy age comes from a container label (Phase 6)
- **Choice:** `scripts/chaos.sh S8` deploys payments v2 with label `sentinel.deployed_at` = now - 45 min;
  the change tracker dates the version change from that label (only ever earlier than the start
  event), so neither the 10 min heuristic nor the 30 min fallback rule calls it a recent deploy. The
  deployment ledger still records the version when Sentinel observes it.
- **Reason:** implements D-005 without special-casing the planner or the Diagnoser.

## D-053 A recreate onto a new image drops the old image's ENV (Phase 6)
- **Problem:** Docker reports an image's `ENV` inside each container's `Config.Env`; D-009's clone
  copied it, so rolling payments back from v2 to v1 kept v2's `BUG_MODE=slow_query_and_500s` (found
  by S8: the rollback's verification failed with the same 29% errors; Phase 5's R2 only checked the
  image tag).
- **Choice:** when the image changes, the executor inspects the old image and drops exactly its
  `KEY=value` ENV entries from the copied env; compose-provided env is kept, and the new image
  applies its own defaults. Same image: env copied unchanged.
- **Reason:** a rollback must run the target version's code *and* configuration defaults.

## D-054 Every recreate stamps its deploy time (Phase 7)
- **Problem:** D-009 clones copy every label, so a rollback after S8 inherited the stale
  `sentinel.deployed_at` and its version change was backdated as well.
- **Choice:** deploy and rollback set `sentinel.deployed_at` on the new container (UTC, second
  precision). An operator deploy may pass a backdated `deployed_at` (catalog-validated pattern;
  Chaos Lab S8); the brain dates the deployment row and change record the same way. Optional
  params that are unset never appear in a ticket.
- **Reason:** the label always describes the running container, so D-052 cannot leak into later
  deploys.

## D-055 The Chaos Lab is an HTTP proxy, not Docker access (Phase 7)
- **Choice:** `POST /api/chaos/{S1..S9}` calls the shop services' token-guarded `/chaos/*`
  endpoints and the load generator over `shopnet` (the brain joins that network); S3/S8 deploy
  through the normal signed operator ticket. Disabled in production mode or with
  `CHAOS_ENABLED=false`; every call is audited.
- **Reason:** the brain stays without a Docker socket (least privilege: only the executor has one);
  everything that changes containers still goes through policy and the executor.

## D-056 Dashboard serving and end-to-end test (Phase 7)
- **Choice:** the SPA is built into nginx-unprivileged (read-only, port 8080, `127.0.0.1:3000`)
  which proxies `/api` and `/ws` to the brain, so the browser talks to one origin and no CORS is
  needed. The Playwright smoke test runs in the official `mcr.microsoft.com/playwright` image on the
  host network (the WSL host lacks Chromium's system libraries and has no sudo); credentials come
  from the environment only.
- **Reason:** same-origin serving keeps the token out of cross-origin requests; a pinned browser
  image makes the e2e run reproducible on any machine with Docker.
