# Progress

| Phase | Name | Status | Verified |
|---|---|---|---|
| 0 | Scaffolding | **done** 2026-12-05 | `make up`, `make test`, `make lint` all exit 0 |
| 1 | Demo app, chaos, load | **done** 2026-12-05 | `make up` 12/12 healthy, `make verify-chaos` 10/10, `make test`, `make lint` exit 0 |
| 2 | Collectors, storage, catalog, dependency graph | not started | |
| 3 | Detection, alerts, correlation, incidents | not started | |
| 4 | Investigation, LLM RCA, grounding, fallback | not started | |
| 5 | Policy, executor, approvals, audit | not started | |
| 6 | Verification, alternatives, knowledge base | not started | |
| 7 | Dashboard | not started | |
| 8 | Security hardening + injection scenario | not started | |
| 9 | Differentiators (only if time allows) | not started | |
| 10 | Evaluation harness | not started | |
| 11 | Cloud deployment & self-resilience | not started | |
| 12 | Docs, demo script, polish | not started | |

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
