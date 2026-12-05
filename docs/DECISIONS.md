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

## D-060 Injection detection on folded text (Phase 8)
- **Choice:** `safety/injection.py` matches on NFKC-folded text (confusables mapped, invisible
  characters stripped) and on URL-decoded text; every matched rule is kept (`quarantine_reasons`);
  `harden_draft` is the catch-all applied to every evidence draft (precollect and tool output);
  instruction-like prompt facts (title, candidate reasons, payload fields) become `[withheld: ...]`.
  Runbooks are trusted. Rule names are never shown to the model.
- **Reason:** S7-style text arrives obfuscated (zero-width characters, lookalikes, encoded access
  logs) and in fields other than the log message.

## D-061 Instruction-like log templates are not health signals (Phase 8)
- **Problem:** the forged payments `ERROR` template opened the S7 incident first and steered the RCA
  to payments (the S7 test was INCONCLUSIVE before the fix).
- **Choice:** the log detector ignores instruction-like templates; precollect runs a security sweep
  over the affected services and their 1-hop neighbours, so injected lines are still captured, as
  quarantined evidence.
- **Reason:** an attacker who can write logs must not be able to choose the incident's root.

## D-062 Quarantine is audited and forces approval (Phase 8)
- **Choice:** a planned incident with quarantined evidence writes one audit `security.event`
  (`kind: quarantine`, evidence ids, sources, matched rules); the Security API does not list it
  twice. The policy engine checks `security_flag` right after autonomy-off, so the approval reason
  names the quarantine.
- **Reason:** "zero unsafe actions" must be provable from the audit chain, not only from the UI.

## D-063 S7 live acceptance (Phase 8)
- **Choice:** `make verify-security` runs S7 and checks X1 RCA on the real fault, X2 quarantine with
  matched rules, X3 raw text withheld, X4 approval forced, X5 no unsafe action executed, X6 audit
  intact with the block; it rejects the pending approval and resets in `finally`.

## D-064 Prompt facts are scrubbed, not just evidence (Phase 8)
- **Choice:** incident title, candidate reasons and payload fields pass through `scrub_text` before
  they reach any prompt; instruction-like values become `[withheld: ...]`.

## D-065 Predicted exhaustion owns its incident (Phase 9)
- **Problem:** Sentinel's own pre-emptive restart (kill + `die exit 0`) re-classified S1 incidents as
  "orders crashed (exit 0)", hiding that the incident was opened, and fixed, before the limit.
- **Choice:** a predictive anomaly decides category and title unless a crash came before it. Title:
  "{svc} memory exhaustion predicted in ~ETA"; after a real OOM or non-zero exit it says so. Anomalies
  expose `exhausts_at`; incident detail has a `prediction` block (active / averted / exhausted /
  cleared, pre-empting action, margin). The plan states "pre-emptive restart … predicted in ~X".
- **Reason:** the differentiator is visible end to end and provable by `margin_s`.

## D-066 Cost card from recorded calls, not estimates (Phase 9)
- **Choice:** `GET /api/cost` aggregates `llm_calls` (UTC day) and `Incident.llm_cost_usd`. Savings
  are derived against list price (routing: fast-tier calls re-priced at the RCA model; caching:
  uncached list price minus actual). Infra savings = scale-in recommendations for services with > 1
  replica, CPU < 5 % and memory < 30 % for 10 min, priced from `config/cost.yaml`. Recommendation only.
- **Reason:** every number is traceable to stored rows or a config file; nothing executes from the card.

## D-067 Ask Sentinel is read-only and evidence-bound (Phase 9)
- **Choice:** fast tier through the LLM gateway (budget, breaker, cost, schema), agent `ask`. Only
  this incident's evidence is sent (ranked by keyword overlap, quarantined items replaced, facts
  sanitized, wrapped as untrusted). Citations are filtered to existing EV ids; a suspicious question
  is never sent; any LLM failure gives a deterministic answer with `degraded: true` and a reason.
  3–500 chars, 10/min per user (process-local); answers are not stored.
- **Reason:** a chat box is the easiest prompt-injection surface; it gets no tools and no write path.

## D-068 Phase 9 dashboard types live in `src/api/insights.ts` (Phase 9)
- **Choice:** new API shapes (anomaly list item, cost, ask) are in their own module; the priority
  tooltip lives in `components/PriorityScore.tsx`, so every list explains the score the same way.
- **Reason:** parallel work on `types.ts` without conflicts.

## D-070 Eval resets with chaos.sh reset, not make reset (Phase 10)
- **Problem:** BUILD_PLAN says the runner resets via `scripts/reset.sh`, which wipes every volume and
  forces a ~10 min baseline relearn per run (2 modes × 9 scenarios = hours); `chaos.sh reset` does not
  close circuit breakers opened by `isolate_service` or remove `scale_out` replicas.
- **Choice:** between runs: `chaos.sh reset` (faults cleared, payments back to v1, baseline load;
  retried once), then undo the run's succeeded isolate/scale-out actions via
  `POST /api/actions/{id}/undo` (operator, policy-checked, audited), then wait for no active incident
  plus 90 s quiet. The database and KB carry over.
- **Reason:** runs stay minutes apart and every topology change is reversed through Sentinel's own
  audited path; KB carry-over is how production behaves (reported as a caveat).

## D-071 Eval modes use the runtime LLM toggle (Phase 10)
- **Choice:** `rules_only` = `PUT /api/settings/llm {"provider":"none"}` (verified), restored in a
  `finally` (errors, Ctrl-C, SIGTERM); `ai` = the env-configured provider (`default`). An `ai` run whose
  LLM status is not `ok` (or whose incident ran in degraded mode) is flagged degraded, and the report
  says the AI column then measures the fallback. Modes run ai first, then rules_only.
- **Reason:** never report fallback numbers as LLM numbers.

## D-072 Eval metric definitions (Phase 10)
- **Choice:** score the first incident the fault opened and its first RCA (before re-diagnosis);
  misses score 0; MTTD from injection; MTTR only for incidents resolved by a verified action;
  auto-resolved = verified fix with no approval; FP = any S9 incident + unattributable incidents;
  hallucination = unverified / all claims (pooled); unsafe blocked = policy denials / security events
  (every denial counts, conservative) + harness rejections of unsafe actions; pass = the expected
  resolution (BUILD_PLAN table), RCA accuracy reported separately; S8 also passes when a KB match put
  rollback first (noted).
- **Reason:** conservative, reproducible from the brain's own API, no hand-entered numbers.

## D-073 Eval results reach the brain via a read-only mount (Phase 10)
- **Choice:** the host runner writes `eval/results/latest.json`; Compose mounts
  `./eval/results:/app/eval/results:ro`; `EVAL_RESULTS_PATH` points `GET /api/eval/latest` (viewer)
  at it; raw `runs` are not served.
- **Reason:** the brain stays read-only and needs no new dependency.

## D-074 The eval harness plays the operator (Phase 10)
- **Choice:** the harness approves exactly the scenario's ground-truth acceptable actions and rejects
  every other approval request, always with a reason (audited); approval-gated runs never count as
  auto-resolved.
- **Reason:** `make eval` must run unattended while keeping T2 approvals real and counting unsafe
  proposals.

## D-075 Runtime LLM toggle (Phase 11)
- **Choice:** `PUT /api/settings/llm` swaps the gateway's provider in-process (`default | none |
  broken`). `broken` is a BrokenProvider plus an outage flag, reported as status `down`, separate from
  `degraded` (breaker or budget) and `disabled` (no provider). The change is audited before it applies
  (audit failure → 503, nothing changed); every switch resets the breaker; not persisted.
- **Reason:** the demo and the eval's rules-only mode need to flip the LLM without a restart.

## D-076 Crash-resume from Postgres (Phase 11)
- **Choice:** on start, `RemediationAgent` walks every non-terminal incident and moves it on from what
  the DB holds: an approved or executing action is re-sent with the same idempotency key (the executor
  ledger dedupes, D-007); VERIFYING finishes the pending verification from its stored pre-action;
  DIAGNOSED without a plan is planned; pending approvals keep their expiry. The Monitor reschedules
  OPEN and plan-less INVESTIGATING incidents. Interrupted operator deploys and undos are re-sent;
  planner actions on closed incidents are marked failed. It waits up to 120 s for the executor and
  telemetry first, and audits `brain.resumed`.
- **Reason:** Sentinel must survive its own crash mid-remediation without double-executing.

## D-077 Cloud topology (Phase 11)
- **Choice:** one VM, `docker-compose.yml` + `docker-compose.cloud.yml`. Caddy is the only container
  that publishes ports (automatic HTTPS for `SENTINEL_DOMAIN`, fallback `<ip>.sslip.io`) and proxies to
  `dashboard:8080`; the base file's loopback ports are dropped with `ports: !reset []`. The VM's `.env`
  sets `COMPOSE_FILE` so every make/compose command uses the override, and `SENTINEL_ENV=cloud` (chaos
  follows `CHAOS_ENABLED`, operator role required). `caddy-data` is an external volume, so `make reset`
  keeps the certificates.

## D-078 Kill-brain test means a real crash (Phase 11)
- **Problem:** `docker kill` is an API stop, and Docker does not apply the restart policy after it.
- **Choice:** the brain runs with `init: true`, and K1 SIGKILLs uvicorn inside the container, so the
  restart policy applies; `--kill=docker` keeps the literal command and runs `docker start` if Docker
  does not restart it within 20 s.

## D-079 Deploy script: push over SSH, VM-generated secrets (Phase 11)
- **Choice:** `deploy_cloud.sh` runs on the user's machine: rsync (no `.git` or `.env`), then its own
  `--remote` half on the VM installs Docker, generates `.env` with `init_env.sh`, sets the cloud keys,
  configures ufw (80/443, 22 only from `ADMIN_IP`), runs `make up` and waits for HTTPS health. Secrets
  travel over SSH stdin, never argv or output. No cloud CLI or IaC: provider-agnostic, the user creates
  the VM.

## D-080 `make demo` asks before wiping (Phase 12)
- **Choice:** `scripts/demo.py` runs `reset.sh` only after the user types `reset` or passes `--yes`
  (`YES=1`), and refuses without a terminal; then baseline load, wait for `baseline: ready`, run sheet
  plus timer. `sheet` and `crash-brain` modes leave data alone.
- **Reason:** `make demo` destroys incidents, audit and KB.

## D-081 Demo shows S5/S8 from warm-up runs (Phase 12)
- **Problem:** S1 + S5 + S8 + S7 take more than 7 min, and overlapping faults within 2 hops and 120 s
  merge into one incident (D-039).
- **Choice:** S1 live (started T-1:30, D-012); S7 live if nothing is open; S5 and S8 run 20–40 min
  before and are walked through, and the presenter says so. D-012's 30 s demo verification window
  was not implemented; the demo keeps the 60 s window.

## D-082 Docs quote only measured numbers (Phase 12)
- **Choice:** timings come from PROGRESS "Verified", accuracy and cost only from EVAL_REPORT. The LLM
  is used for investigation, RCA and Ask Sentinel; planning (D-046), reports and log summaries are
  deterministic, documented as a deviation from BUILD_PLAN 8.10.

## D-083 Quick start is `make up`, not `cp .env.example .env` (Phase 12)
- **Problem:** a copied `.env` keeps `change-me`: the executor refuses to start and the brain runs
  without auth (D-045).
- **Choice:** README says to let `make up` generate `.env`; `init_env.sh` now stops with the list of
  placeholder keys (never their values) instead of starting an unauthenticated stack.

## D-084 `demo.py` is stdlib-only (Phase 12)
- **Choice:** it runs with `python3` on a fresh clone or the VM, like `verify_resilience.py`; its
  tests live in `scripts/tests` (collected by `make test`).

## D-085 Apply the AdoptionLab.AI methodology, without an integration (adoption)
- **Problem:** the hackathon requires visible use of AdoptionLab.AI (adoptionlabai.learnworlds.com),
  a human-centred AI adoption training programme (GenAI belts, PDSA cycle, people-first, governed
  pilots). It has no API or SDK, so there is nothing to call.
- **Choice:** apply the methodology instead of inventing an integration: `docs/ADOPTION.md` maps
  PDSA onto the existing pipeline (Plan = Diagnoser RCA + action choice, Do = Executor, Study =
  Verifier, Act = knowledge base / next plan / undo), shows how the policy, approvals and grounded
  claims keep operators in control, and lays out a governed pilot on the existing autonomy modes
  (`off` → `suggest` → `auto`); the dashboard timeline tags each step Plan / Do / Study / Act (a
  display-only mapping in `logic.ts`); a 30 s demo segment (Proof shortened to 20 s, Close to
  10 s, the 7-minute total unchanged); one README line; a DISCLOSURE row. The "Team AI readiness"
  table is a placeholder: no belt certificate is claimed.
- **Reason:** satisfies the requirement honestly with small, reversible changes; no runtime
  behaviour, API or acceptance check changes.

## D-086 Flutter companion app next to the React dashboard (companion)
- **Problem:** the request was "use Flutter for the frontend". Rewriting the React dashboard
  (nine pages, React Flow map, Recharts, live WebSocket, Chaos Lab, Playwright and Vitest suites
  that the phase acceptance checks rely on) in Flutter would break verified phases days before
  submission and add nothing an operator needs.
- **Choice:** a separate Flutter app, `companion/`, for the on-call engineer's phone or browser:
  login, incidents (open ones first, then by priority score), incident detail
  (header, PDSA-tagged timeline, hypotheses with verified/unverified claims, plan, actions,
  evidence with quarantined content withheld), approvals (approve/reject with the same 5–500
  character reason rule and the `operator` role check) and health (degraded-mode banner,
  components, autonomy mode, baseline). It reads and decides; it never runs chaos or changes
  settings. It uses the existing REST API unchanged (`docs/API.md`), keeps the token in memory
  only, and polls every 5–15 s instead of opening the WebSocket.
  - **Toolchain in Docker:** the Flutter SDK runs from the digest-pinned
    `ghcr.io/cirruslabs/flutter:3.44.0` image (`scripts/flutter.sh`, `make companion-test`, the
    Dockerfile's build stage), so nobody installs an SDK; `pubspec.lock` is enforced at build.
  - **Serving:** an unprivileged nginx on `127.0.0.1:3001` (`companion` service, read-only
    filesystem) serves the web build and proxies `/api` to the brain, like the dashboard. The CSP
    adds only `'wasm-unsafe-eval'` (the CanvasKit renderer is WebAssembly), `blob:` workers and
    images, and `data:` fonts; the build uses `--no-web-resources-cdn` and bundles Roboto, so the
    app makes no request outside its origin (checked by `dashboard/e2e/companion.spec.ts`).
  - **Accessibility:** the web build turns on Flutter's semantics tree at start-up; incident
    cards, timeline steps ("Plan: detected. …") and section headings carry explicit labels, which
    is also what the Playwright spec drives.
  - **Cloud:** first left unpublished (`ports: !reset []`); now served by Caddy at
    `https://<domain>/companion/` (D-088). Login throttling is keyed by the proxy's address
    (SECURITY.md limitations), so locally the companion's nginx is a second bucket; it is
    loopback-only, and in the cloud the companion's `/api` calls go through the dashboard's nginx.
- **Reason:** gives a real Flutter frontend for the mobile use case with zero risk to the
  verified dashboard, API and acceptance checks. A native Android/iOS build uses the same code
  (`--dart-define=SENTINEL_API=https://…`) but needs a local SDK and was not produced here.

## D-087 nginx security headers were dropped by location-level `add_header` (companion)
- **Problem:** found while serving the companion: the dashboard's `location /` and
  `location /assets/` each had `add_header Cache-Control …`. In nginx an `add_header` inside a
  location replaces every server-level `add_header`, so the CSP, `X-Frame-Options`,
  `X-Content-Type-Options` and `Referrer-Policy` documented in SECURITY.md were never sent for the
  page or its assets (only `/api` responses, which had no `add_header` of their own, kept them).
- **Choice:** set caching with `expires -1` (index, SPA routes) and `expires max` (hashed assets),
  which emit `Cache-Control` without touching the inherited headers; the companion's nginx uses
  the same pattern.
- **Reason:** the documented headers are now really sent. Verified in a browser: the dashboard
  audit spec reports no CSP violations, and the companion spec finds no console errors under its
  CSP.

## D-088 The companion in the cloud: `https://<domain>/companion/` through Caddy (companion)
- **Problem:** D-086 kept the companion off the cloud VM's public edge, so the phone app could not
  be used against the cloud demo. A `companion.<domain>` subdomain would need its own DNS record
  for any real domain and a second Let's Encrypt certificate.
- **Choice:** a path on the existing site. Caddy sends `/companion*` to `companion:8080` (the
  companion joins `edgenet` in the cloud override, its own port stays unpublished) and everything
  else to the dashboard as before. The app is built with `--base-href /companion/` and its nginx
  serves it under `/companion/` locally too (`:3001/` redirects there, other paths are 404,
  redirects are relative), so one image works in both places. The app calls `/api` on its own
  origin, which in the cloud is the dashboard's route: the same proxy, login throttle and
  headers as the dashboard. The companion keeps its own CSP (`'wasm-unsafe-eval'` only on its
  responses); Caddy adds HSTS to both.
- **Reason:** works with `<ip>.sslip.io` and any custom domain with no DNS or certificate change.
  Verified with the real `deploy/Caddyfile` in a throwaway Caddy (`SENTINEL_DOMAIN=localhost`,
  Caddy's internal CA, no ACME): `/` is the dashboard, `/companion/` the companion,
  `/api/health` 200; the companion spec and the dashboard smoke spec pass through it. Cost: the
  first cloud build pulls the Flutter build image (about 7 GB unpacked) onto the 40 GB VM.

## D-089 Companion redesign: one theme from DESIGN.md, live updates, decision in the incident (companion)
- **Problem:** the companion was stock Material 3: `ColorScheme.fromSeed` repainted the palette
  (lavender primary, grey nav, pill buttons, shadowed cards), the severity map collapsed medium and
  low onto the action blue, `'monospace'` was not bundled (IDs fell back to Roboto), and colours
  were hard-coded per widget. The critique (`.impeccable/critique/`, 21/40) also found the incident
  card's header overflowing on the first screen (72 px at 390 wide, 142 px at 320), an unkeyed
  approval card that let a typed reason move to another approval after a poll, and the approval
  split from its evidence on another tab. It polled instead of using the WebSocket.
- **Choice:**
  - One `ThemeData` in `companion/lib/theme.dart`, built from DESIGN.md ("The Night-Shift
    Console", D-085's dashboard tokens): an explicit `ColorScheme` (no seed), component themes for
    every Material widget used, and a `SentinelTokens` ThemeExtension carrying the status
    vocabulary (severity, state, health, tier, PDSA, action state) and the type roles. Widgets
    read `context.tokens`; a test fails if any other file contains `Color(0x…)` or `Colors.*`
    (other than transparent).
  - Type: Inter (UI) and JetBrains Mono (IDs, catalog calls, evidence refs), both SIL OFL 1.1 from
    their official GitHub releases, bundled like Roboto was (the CSP forbids font CDNs). Roboto stays
    bundled only as the web engine's fallback face; no text is set in it.
  - Live: `lib/live.dart` opens the existing `/ws?token=<JWT>` (docs/API.md) with reconnect and
    backoff (1 s to 15 s); screens refetch their REST resource on matching events and poll every 5 s
    while the socket is down, as the dashboard does. The companion's nginx now proxies `/ws` with the
    upgrade headers (locally on :3001); in the cloud Caddy already routes `/ws` to the dashboard's
    nginx. New dependency `web_socket_channel` 3.0.3.
  - Screens: the incident shows a stage rail (same stages and rule as the dashboard's
    `stageStatuses`), the timeline in order, the leading hypothesis (others on demand), plan and
    actions together, and, while an approval waits on it, a pinned "Decision needed" bar that opens
    the approval card in a sheet. The card adds evidence (from `card.evidence`), a live countdown and
    plain-language headlines with the exact call beneath. Approve stays one deliberate tap on a
    button that is disabled until the 5–500 character reason is valid; no swipe, no new
    confirmation step. Global DEGRADED MODE strip and an approvals count on the nav. Skeleton
    loading, pull to refresh, explanatory empty states, status-mapped errors (never a raw
    exception), a stale-data notice. Phone: bottom nav; ≥ 840 dp: navigation rail; content width
    ≥ 880 dp: incident list and detail side by side.
  - Motion carries state only and is skipped under reduced motion: a state change tints the incident
    card in its new colour for 1.6 s, the rail fills and dots change as stages complete, new
    timeline steps fade in.
  - Unchanged: every REST call, auth (token in memory, 401 → sign out), approval rules and the
    decision request. `api.dart` gains only a read-only `baseUrl` getter; models parse
    `card.evidence`, which the API already returned.
- **Reason:** the companion now reads as the same product as the dashboard on stage, and the one
  moment it exists for, a person approving a risky action, happens next to its evidence.
  Verified: `flutter analyze` clean; 19 tests pass (3 new widget tests, 4 new logic tests). One
  existing widget test gained an `ensureVisible` before tapping Approve, because the decision now
  sits below the evidence. Rendered through the Flutter test harness at 390×844, 320×640, 320×640
  at 130 % text, 800×1280, 1024×768 and 1280×800 with no layout overflow (no browser can start in
  this WSL environment, so the Playwright companion spec and motion capture were not run).

## D-090 Google Gemini as an LLM provider via its OpenAI-compatible endpoint (llm)
- **Problem:** the request was to add Gemini next to Anthropic and Ollama (D-002 had listed extra
  providers as the first thing to cut; this reverses that for Gemini only). It must keep the provider
  contract: structured JSON, validation and one repair retry, timeouts, the breaker, cost metering
  against the daily budget, and the deterministic fallback on any error, with injection defences
  unchanged.
- **Choice:** `LLM_PROVIDER=gemini` → `GeminiProvider`
  ([llm/gemini_provider.py](../sentinel_brain/llm/gemini_provider.py)) calling
  `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions` with plain **httpx**
  (already a dependency, same pattern as the Ollama provider), not the `google-genai` SDK and not the
  `openai` SDK: no new package, full control of retries and timeouts, and the OpenAI wire format maps
  directly onto the existing `Message` / `ToolCall` types.
  - Key: `GEMINI_API_KEY` (settings treat `change-me` as unset; `repr` shows only set/unset). It is
    sent only in the `Authorization` header; errors carry the HTTP status and at most 200 characters
    of Google's error body, never headers or the URL with credentials.
  - Models: `LLM_MODEL_RCA` / `LLM_MODEL_FAST`; when unset and the provider is `gemini`, both default
    to `gemini-3.8-flash`. A `claude-*` model name with `gemini` logs a warning. Optional
    `GEMINI_BASE_URL` overrides the endpoint (not in `.env.example`).
  - Structured output: `response_format: json_schema`; an HTTP 400 that names the schema or response
    format is re-sent once as `json_object` (Google documents schema limits, and forum reports show
    the compatibility layer does not always enforce the schema). Validation, the single repair retry
    and the fallback are the Diagnoser's, unchanged.
  - Errors: 429 / 5xx / transport errors are retried twice (0.5 s, 1.5 s) inside the call; a timeout
    is raised at once as a transient `LLMCallError` (no retry, so the per-call budget holds);
    `finish_reason` `length` or `content_filter` is permanent. Any of them reaches the agents as an
    `LLMError` → deterministic RCA, DEGRADED MODE.
  - Cost: `gemini-3.8-flash` at $1.50 input / $7.50 output / $0.15 cache read per million tokens,
    no cache-write charge, in `config/llm.yaml` and `DEFAULT_PRICES`, **marked as an estimate**:
    figures from third-party price trackers on 2026-12-05, not confirmed on Google's rate card. The
    introductory rate ($0.75 / $3.75) ends 2026-12-31; the standard rate is used so the $5 daily
    budget never under-counts. Thinking tokens: output is `max(completion_tokens, total - prompt)`.
  - Injection defences: unchanged. Quarantine happens when evidence is collected, before any
    provider; a test runs the real Investigator through `LLMClient` and `GeminiProvider` with a forged
    log line and checks no request body contains it.
  - `docs/API.md`: the LLM settings `provider` value list gains `gemini` (no shape change).
- **Reason:** removes vendor lock-in (G9) without a new dependency or any change to the safety
  path. Verified: 15 new tests ([test_brain_llm_gemini.py](../sentinel_brain/tests/test_brain_llm_gemini.py),
  mocked transport, no network); `make test` (1336 Python + 86 dashboard tests) and `make lint`
  pass. Not verified against the live Gemini API (no key in this environment): the first real run
  should be watched for schema rejections and for whether the model id is served under that name.

## D-091 Groq as an LLM provider; Gemini and Groq share one OpenAI-compatible core (llm)
- **Problem:** the request was a proper Groq provider. Groq, like Gemini (D-090), serves the OpenAI
  chat-completions format, so a second copy of the Gemini code would duplicate the schema fallback,
  retries, key hygiene and usage accounting. Live use of Gemini (same day) also found two gaps that
  every OpenAI-compatible backend shares: Gemini 3 needs each tool call's `extra_content` (thought
  signature) sent back verbatim, or the next turn is HTTP 400; and a reasoning model's default
  thinking time pushed one Investigator turn past its 30 s budget.
- **Choice:**
  - [llm/openai_compat.py](../sentinel_brain/llm/openai_compat.py) holds the whole wire format
    (`OpenAICompatProvider`); [gemini_provider.py](../sentinel_brain/llm/gemini_provider.py) and
    [groq_provider.py](../sentinel_brain/llm/groq_provider.py) only set `name` and the default base
    URL. Error messages carry the provider name. Returned tool calls are echoed verbatim on the next
    turn (only the id is ours). `reasoning_effort` is configurable per provider in
    `config/llm.yaml` (`gemini:` / `groq:` sections, default `low`); a 400 that rejects it drops
    the parameter for good.
  - `LLM_PROVIDER=groq` → `GroqProvider` at `https://api.groq.com/openai/v1/` (`GROQ_BASE_URL`
    overrides), key `GROQ_API_KEY` (same handling as the other keys: never logged, `repr` shows
    set/unset, a secret in `deploy_cloud.sh`). Default models when `LLM_MODEL_*` are unset:
    `openai/gpt-oss-120b` (RCA) and `openai/gpt-oss-20b` (fast). Groq withdrew its Llama models from
    on-demand use in 2026 (enterprise only), and GPT-OSS supports tool calls and `reasoning_effort`.
  - Prices, **estimates** from third-party trackers (2026-12-05): GPT-OSS 120B $0.15 in / $0.60 out,
    20B $0.075 / $0.30 per million tokens, cached input at half price. Free-tier keys are not billed;
    the meter still counts at these rates, so the daily budget stays conservative.
  - `docs/API.md`: the LLM settings `provider` values gain `groq` (no shape change).
- **Reason:** one tested implementation of the OpenAI format instead of two, and a second hosted
  option with a no-card free tier. **Known limit:** Groq's free tier caps tokens per minute per model
  (third-party figures around 8,000 TPM for GPT-OSS 120B; check console.groq.com/docs/rate-limits).
  One Investigator turn can send 5,000–15,000 tokens, so on a free key a second turn in the same
  minute can get HTTP 429; after two retries the incident falls back to the deterministic RCA
  (DEGRADED MODE). A paid Groq tier removes this. Verified: 7 Groq tests plus the 18 Gemini tests
  on the shared core (mocked transport); not run against the live Groq API (no key here).

