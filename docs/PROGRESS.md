# Progress

| Phase | Name | Status | Verified |
|---|---|---|---|
| 0 | Scaffolding | **done** 2026-12-05 | `make up`, `make test`, `make lint` all exit 0 |
| 1 | Demo app, chaos, load | not started | |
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
