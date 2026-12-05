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
