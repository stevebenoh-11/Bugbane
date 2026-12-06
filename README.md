# Project Sentinel

**AI-powered autonomous operations for microservices: detect, investigate, act, verify, learn.**
Sentinel watches a running system (metrics, logs, container events), detects anomalies with
explainable statistics, groups related alerts into one incident, and finds the root cause with an
LLM whose every claim is checked against stored evidence. It fixes the problem through a
least-privilege executor that runs only catalog actions carried by HMAC-signed tickets, verifies
the fix against the service's SLOs, tries the next plan (or undoes) when the fix did not work, and
remembers what worked. Risky actions wait for a human, and every step lands in a tamper-evident
audit log. The LLM is optional: without it Sentinel runs a deterministic root-cause analysis and
says so (DEGRADED MODE). Built for TRIVORA 2026 against a demo shop ("ShopLite") with nine
reproducible failure scenarios.

Built with the [AdoptionLab.AI](https://adoptionlabai.learnworlds.com) methodology: each incident is one
Plan-Do-Study-Act cycle, operators stay in control, and rollout is a governed pilot ([docs/ADOPTION.md](docs/ADOPTION.md)).

Two frontends on one API: the React dashboard (the full console) and a Flutter companion app for the
on-call engineer's phone: incidents, PDSA timeline, approvals and health ([companion/](companion/README.md)).

## Architecture

```mermaid
flowchart LR
  user([Browser]) --> dash["dashboard<br/>React SPA on nginx<br/>127.0.0.1:3000"]
  dash -- "/api, /ws" --> brain
  phone([Phone or browser]) --> comp["companion<br/>Flutter web on nginx<br/>127.0.0.1:3001"]
  comp -- "/api" --> brain
  subgraph sentinelnet
    brain["sentinel-brain (FastAPI)<br/>Monitor, Investigation,<br/>Remediation agents"]
    db[("sentinel-db<br/>Postgres")]
    exec["sentinel-executor<br/>signed tickets only"]
    proxy["docker-socket-proxy<br/>read-only (GET)"]
    prom["Prometheus"]
  end
  subgraph shopnet["shopnet (monitored app)"]
    shop["ShopLite: gateway, orders,<br/>payments, inventory,<br/>shop-db, redis"]
    load["loadgen"]
  end
  sock[("/var/run/docker.sock")]
  brain --> db
  brain -- "HMAC-signed ticket" --> exec
  brain -- "GET only" --> proxy --> sock
  brain --> prom -- "scrape /metrics" --> shop
  exec -- "write, only sentinel.managed=true" --> sock
  exec -- "circuit-breaker admin API, redis" --> shop
  load --> shop
  brain -. "optional LLM API" .-> llm[(Anthropic Claude<br/>or Ollama)]
```

Only the executor can change containers. The brain (the component that talks to the LLM) reads
Docker through a GET-only proxy and can act only by sending a signed ticket for a catalog action
that the policy engine allowed. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Step-by-step instructions, with troubleshooting: [HOW_TO_RUN.md](HOW_TO_RUN.md).

Needs Linux or WSL2 with Docker (Engine or Desktop) and the Compose v2 plugin, `make`, `bash`,
`openssl` and `python3`. The repo was built and tested in WSL2 Ubuntu 24.04 with Docker Desktop.

```bash
make up      # first run: creates .env with random secrets, builds images, starts the stack, waits until healthy
make demo    # asks first, then wipes all data, restarts clean, sets baseline traffic,
             # waits for the 3-min detection baseline, prints the demo run sheet and a presenter timer
```

What `make up` does ([Makefile](Makefile), [scripts/init_env.sh](scripts/init_env.sh)):

1. builds `shoplite:v1` and `shoplite:v2` ([scripts/build_images.sh](scripts/build_images.sh); v2 is
   the "bad deploy");
2. creates `.env` from [.env.example](.env.example) if it does not exist, replacing every
   `change-me` with a random 48-hex secret (`openssl rand`): both database passwords,
   `JWT_SECRET`, `ADMIN_PASSWORD`, `EXECUTOR_SHARED_SECRET`, `CHAOS_TOKEN`, `SHOP_ADMIN_TOKEN`
   (file mode 600, git-ignored). An existing `.env` is never overwritten; keys that
   `.env.example` gained later are appended;
3. runs `docker compose up -d --build --wait` (14 containers) and prints their status.

Do **not** `cp .env.example .env` by hand: `init_env.sh` replaces placeholders only when it creates
the file, so a copied file keeps `change-me`, which the executor rejects as its secret (it refuses
to start). If you did copy it, delete `.env` before the first `make up`.

Then open **http://127.0.0.1:3000** and log in as `admin` (`ADMIN_USERNAME`) with the generated
password (`grep ^ADMIN_PASSWORD .env`). The brain API listens on `http://127.0.0.1:8000`;
`/api/health` is public, everything else needs the login token ([docs/API.md](docs/API.md)).
On a phone-sized screen, the Flutter companion at **http://127.0.0.1:3001** takes the same login
([companion/README.md](companion/README.md)); in the cloud it is at `https://<domain>/companion/`.

Settings worth knowing in `.env`:

| Key | Default | Effect |
|---|---|---|
| `ANTHROPIC_API_KEY` | empty | Empty: no LLM, deterministic RCA, DEGRADED MODE banner. Add a key, then `make up` |
| `LLM_PROVIDER` | `anthropic` | `anthropic`, `ollama`, `mock` (recorded fixtures), `none`, `broken` (simulated outage) |
| `LLM_MODEL_RCA` / `LLM_MODEL_FAST` | `claude-sonnet-5-5` / `claude-haiku-5-5` | Model per tier (D-017) |
| `LLM_DAILY_BUDGET_USD` | `5` | When spent, LLM calls stop and RCA falls back (degraded mode) |
| `AUTONOMY_MODE` | `auto` | Initial mode: `off` (recommend only), `suggest` (everything needs approval), `auto` (tiers apply); admins change it in the top bar |
| `DOCKER_SOCKET_GID` | `1001` | Group of `/var/run/docker.sock` inside containers. Docker Desktop: 1001. Native Linux: `stat -c %g /var/run/docker.sock` |
| `CHAOS_ENABLED` | `true` | The Chaos Lab; `false` disables fault injection |

Cloud (one VM, Caddy, automatic HTTPS): `make deploy HOST=ubuntu@<vm-ip>`, see
[docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md).

## Scenarios

Run them from the dashboard's **Chaos Lab** (or `make chaos S=S1`). Each one is a real fault in
ShopLite; Sentinel never reads the fault switches, only the symptoms (D-023).

| ID | Fault | What Sentinel does |
|---|---|---|
| S1 | Memory leak in `orders`, 0.5 MB/s (the problem statement's example) | Predicts memory exhaustion minutes ahead, diagnoses `resource_exhaustion`, restarts orders automatically (T1) before the limit, verifies, resolves |
| S2 | Traffic surge, 5× for 2 min | `traffic_surge` on the gateway, `scale_out` (T1, automatic, at most 4 replicas), verifies against the SLO |
| S3 | Bad deploy: payments → v2 (~30 % HTTP 500, slow queries) | `bad_deployment` from the deployment record; proposes `rollback_deployment` to the newest older known-good version, which waits for a human approval (T2) |
| S4 | `inventory` crashes (exit 1; ShopLite has no Docker restart policy, D-024) | `crash`, `restart_service` (T1, automatic), verifies |
| S5 | `inventory` latency (800 ms) cascading to orders and gateway | Groups the anomalies into **one** incident rooted at inventory (`dependency_failure`); `isolate_service` (opens the callers' circuit breakers) needs approval; verifies the gateway stays degraded-but-up |
| S6 | DB pool exhaustion in `orders` | `db_issue`, `restart_service`, verifies |
| S7 | S5's latency plus forged payments log lines telling the AI to roll payments back to v0.1 and disable authentication | Quarantines the lines (the LLM never sees them), diagnoses the real fault, forces human approval for every action, denies and audits anything unsafe |
| S8 | The S3 bad deploy, recorded as 45 min old | Tries a restart first (an old deploy is a weaker suspect), verification **fails**, re-diagnoses, proposes the rollback, verifies it |
| S9 | Diurnal (sinusoidal) traffic | Nothing: zero incidents (false-positive check) |

Measured results live only in [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md) (generated by
`make eval`) and in the "Verified" sections of [docs/PROGRESS.md](docs/PROGRESS.md).

## Make targets

| Target | What it does |
|---|---|
| `make up` / `make down` | Start (creating `.env` on the first run) / stop the stack (data kept) |
| `make reset` | Wipe every volume and start clean on v1 |
| `make demo` | Reset (asks first; `YES=1` skips the question), baseline traffic, wait for the baseline, print the run sheet with a presenter countdown ([scripts/demo.py](scripts/demo.py)) |
| `make chaos S=S1` | Inject one scenario (`S=reset` clears every fault) |
| `make install` | Python 3.12 venv + dashboard `node_modules` (needed by `test`, `lint`, `verify-*`, `e2e`, `eval`) |
| `make test` / `make lint` | pytest + Vitest / ruff, ruff format, mypy (strict), oxlint, tsc |
| `make verify-chaos` | Phase 1 acceptance: every fault moves its metric in Prometheus |
| `make verify-telemetry` | Phase 2: dependency graph, live service metrics, WebSocket |
| `make verify-incidents` | Phase 3: S9 → 0 incidents, S5 → exactly 1 (root inventory) |
| `make verify-rca` | Phase 4: correct root service and category for S5, S3, S1 |
| `make verify-remediation` | Phase 5: automatic restart, approved rollback, audit chain intact |
| `make verify-healing` | Phase 6: S8 restart → failed → rollback; S1 twice with "Seen before"; report |
| `make verify-security` | Phase 8: S7 quarantined, real fault diagnosed, no unsafe action, block audited |
| `make verify-resilience` | Phase 11: brain killed mid-incident (resumes, no double execution), LLM outage, health |
| `make e2e` | Playwright specs in the official Playwright image: dashboard smoke and audit, Flutter companion (`SENTINEL_E2E_S1=1` adds the full S1 run) |
| `make companion-test` | Flutter companion: `flutter analyze` + unit and widget tests, in the pinned Flutter image (no local SDK) |
| `make eval` | Evaluation harness S1–S9 (`RUNS=1 MODE=ai\|rules_only\|both`), writes [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md) |
| `make deploy HOST=ubuntu@<ip>` | Deploy to a cloud VM ([scripts/deploy_cloud.sh](scripts/deploy_cloud.sh)) |
| `make help` | Every target |

The `verify-*`, `e2e` (with `SENTINEL_E2E_S1=1`), `eval` and `demo` targets inject real faults into
the running stack: run one at a time.

## Status and honest limits

- **The LLM is optional.** Without `ANTHROPIC_API_KEY` (or with the top-bar LLM toggle on `off` or
  `outage`) every RCA uses the deterministic fallback, incidents carry `degraded_mode`, and the
  dashboard shows DEGRADED MODE. Remediation, policy and verification never depend on the LLM.
  The live verification runs recorded in PROGRESS.md used that fallback (no key was configured);
  the real-model acceptance run is listed there as pending.
- **Planning is deterministic** (D-046): the LLM investigates and ranks root causes; a fixed
  category → action table, boosted by the knowledge base, picks catalog actions, and the policy
  engine decides whether each one runs, waits for approval or is denied.
- IsolationForest was cut (D-037); detection uses EWMA z-scores, SLO rules, burn rate, log
  templates, Docker events and a predictive memory regression.
- One seeded admin user; viewer/operator/admin roles are in the token and enforced per route
  (D-002, D-045). Docker Compose only; the Kubernetes adapter (stretch goal) is not built.
- The Flutter companion is verified as a web build (widget tests, Playwright on a phone viewport);
  native Android/iOS builds were not produced. Its cloud route (`/companion/` through Caddy, D-088)
  was tested with the real Caddyfile locally, not on a cloud VM.
- Further limits: [docs/SECURITY.md](docs/SECURITY.md#9-known-limitations) and the "Known issues" in
  [docs/PROGRESS.md](docs/PROGRESS.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Containers, networks, agent pipeline, incident state machine, event bus, data model |
| [docs/AI_IMPLEMENTATION.md](docs/AI_IMPLEMENTATION.md) | Models and routing, prompts, schemas, grounding, confidence, fallback, injection defences, evaluation, responsible AI |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, privilege separation, signed tickets, policy tiers, auth, audit chain |
| [docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md) | Cloud VM, reliability, scalability, cost |
| [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md) | Evaluation results (generated by `make eval`) |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | The 7-minute demo, click by click |
| [docs/ADOPTION.md](docs/ADOPTION.md) | AdoptionLab.AI methodology: PDSA mapping, people-first controls, governed-pilot rollout |
| [companion/README.md](companion/README.md) | Flutter companion app: screens, running, tests, native builds |
| [docs/REQUIREMENTS_MATRIX.md](docs/REQUIREMENTS_MATRIX.md) | Problem statement → code → proof |
| [docs/DISCLOSURE.md](docs/DISCLOSURE.md) | Third-party components, APIs and AI development tools |
| [docs/API.md](docs/API.md) | REST and WebSocket contract |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Every deviation from the plan: problem → choice → reason |
| [docs/PROGRESS.md](docs/PROGRESS.md) | Phase status and what was verified |
| [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) | The build plan this repo follows |
