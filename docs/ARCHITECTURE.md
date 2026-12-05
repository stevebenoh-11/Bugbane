# Architecture

How Sentinel is put together, as built. The plan it follows is [BUILD_PLAN.md](BUILD_PLAN.md)
section 6; every deviation is in [DECISIONS.md](DECISIONS.md). The cloud variant (Caddy in front,
one VM) is in [CLOUD_DEPLOYMENT.md](CLOUD_DEPLOYMENT.md).

## 1. Containers and networks

All containers come from [docker-compose.yml](../docker-compose.yml) (14 services).

```mermaid
flowchart TB
  browser([Browser])
  phone([Phone or browser])
  subgraph sentinelnet
    dash["dashboard<br/>nginx-unprivileged, read-only fs<br/>127.0.0.1:3000"]
    comp["companion (Flutter web)<br/>nginx-unprivileged, read-only fs<br/>127.0.0.1:3001"]
    brain["sentinel-brain :8000<br/>FastAPI, agents, REST, /ws<br/>127.0.0.1:8000"]
    sdb[("sentinel-db<br/>Postgres 16")]
    exec["sentinel-executor :8100<br/>not published"]
    proxy["docker-socket-proxy :2375<br/>POST=0 (GET only)"]
    prom["prometheus :9090<br/>127.0.0.1:9090"]
  end
  subgraph shopnet
    gw["gateway :8080"] --> orders["orders :8001"]
    gw --> inv["inventory :8003"]
    orders --> pay["payments :8002"]
    orders --> inv
    orders --> redis[("redis")]
    orders & pay & inv --> shopdb[("shop-db<br/>Postgres 16")]
    load["loadgen :8090"] --> gw
  end
  sock[("/var/run/docker.sock")]

  browser --> dash -- "/api, /ws (same origin)" --> brain
  phone --> comp -- "/api (same origin)" --> brain
  brain --> sdb
  brain -- "signed ticket (HMAC-SHA256)" --> exec
  brain -- "Docker API, GET" --> proxy -- "mounted :ro" --> sock
  brain -- "PromQL (allowlisted)" --> prom
  prom -- "docker_sd via proxy" --> proxy
  prom -- "scrape /metrics" --> gw & orders & pay & inv
  brain -- "Chaos Lab: /chaos/* (token), loadgen" --> gw & orders & pay & inv & load
  exec -- "read/write" --> sock
  exec -- "/admin/circuit (token), FLUSHDB" --> gw & orders & redis
```

| Container | Networks | Published | Docker access |
|---|---|---|---|
| `sentinel-brain` | sentinelnet, shopnet | `127.0.0.1:8000` | read-only, through `docker-socket-proxy` (GET only, D-032) |
| `sentinel-executor` | sentinelnet, shopnet | none (`expose: 8100`) | **the only writer**: mounts `/var/run/docker.sock`, runs as uid 10001 with only the socket's group (D-047) |
| `docker-socket-proxy` | sentinelnet | none | socket mounted `:ro`, `POST=0`; serves containers, networks, events, info, version |
| `prometheus` | sentinelnet, shopnet | `127.0.0.1:9090` | service discovery through the proxy (D-008, D-026) |
| `sentinel-db` | sentinelnet | none | none |
| `dashboard` | sentinelnet | `127.0.0.1:3000` | none; proxies `/api` and `/ws` to the brain (D-056) |
| `companion` | sentinelnet (+ edgenet in the cloud) | `127.0.0.1:3001` → `/companion/`; cloud: `https://<domain>/companion/` via Caddy | none; Flutter web build, proxies `/api` to the brain (D-086, D-088) |
| ShopLite `gateway`, `orders`, `payments`, `inventory` | shopnet | gateway only, `127.0.0.1:8080` | none |
| `shop-db`, `redis`, `loadgen` | shopnet | none | none |

Who can reach the Docker socket: the executor (read/write) and the socket proxy (read-only mount,
GET-only API). Nothing else mounts it. The brain, which talks to the LLM and parses untrusted
telemetry, reaches Docker only through the proxy, so even a fully compromised brain can change a
container only by sending the executor a ticket it accepts (see [SECURITY.md](SECURITY.md)).

Labels: ShopLite containers carry `sentinel.service`, `sentinel.version` and
`sentinel.managed=true`. Collectors observe every container labelled `sentinel.service` (including
`shop-db` and `redis`); Prometheus scrapes, and the executor acts on, only `sentinel.managed=true`
containers (D-033). ShopLite runs with `restart: "no"` so failures stay visible until Sentinel
fixes them (D-024). Sentinel's own containers use `restart: unless-stopped` and healthchecks; the
brain runs with `init: true` so a crashed uvicorn is restarted by the policy (D-078).

## 2. Components

| Area | Code | Role |
|---|---|---|
| Collectors | [sentinel_brain/collectors/](../sentinel_brain/collectors/) | Every 5 s: one Prometheus poll (rps, p95, error rate, DB pool, call edges) and one Docker poll (CPU, memory, health, restarts) merged into a `ServiceSnapshot` per service in a 30-min ring buffer (D-034); Docker event stream; log streaming with Drain3 template mining |
| Catalog | [sentinel_brain/catalog.py](../sentinel_brain/catalog.py), [config/services.yaml](../config/services.yaml) | Services, criticality, SLOs, owners, declared dependencies |
| Detection | [sentinel_brain/detection/](../sentinel_brain/detection/), [config/detection.yaml](../config/detection.yaml) | EWMA z-score (3-sample persistence), hard SLO rules, multi-window burn rate, Drain3 log anomalies, Docker events, predictive memory exhaustion |
| Correlation | [sentinel_brain/correlation/](../sentinel_brain/correlation/) | Dependency graph (declared ∪ discovered), grouping (120 s, 2 hops), root-candidate ranking, category, priority 0–100 |
| Agents | [sentinel_brain/agents/](../sentinel_brain/agents/) | `MonitorAgent` (detect → correlate → open/update incidents), `InvestigationAgent` (evidence → RCA), `RemediationAgent` (plan → policy → executor → verify → KB), Ask Sentinel |
| Investigation | [sentinel_brain/investigation/](../sentinel_brain/investigation/) | Pre-collection, sanitizer, read-only tools, Investigator loop, Diagnoser, Grounding Verifier, confidence, deterministic fallback, agent trace |
| LLM layer | [sentinel_brain/llm/](../sentinel_brain/llm/), [config/llm.yaml](../config/llm.yaml) | Provider interface (Anthropic, Ollama, Mock, Broken), gateway with circuit breaker, budget, cost meter, versioned prompts |
| Safety | [sentinel_brain/safety/injection.py](../sentinel_brain/safety/injection.py) | Injection rules on folded text (D-060) |
| Policy | [sentinel_brain/policy/](../sentinel_brain/policy/), [config/policy.yaml](../config/policy.yaml) | Action catalog, rule engine (tiers T0–T3), ticket signing, executor client |
| Verification | [sentinel_brain/verification/](../sentinel_brain/verification/) | Per-action success criteria, pre-action capture, 60 s stability window |
| Knowledge base | [sentinel_brain/kb/](../sentinel_brain/kb/) | Fingerprints, weighted similarity, outcome statistics |
| Scribe | [sentinel_brain/scribe/report.py](../sentinel_brain/scribe/report.py) | Markdown incident report (deterministic, no LLM) |
| Audit | [sentinel_brain/audit/log.py](../sentinel_brain/audit/log.py) | Hash-chained append-only log, single writer (D-011) |
| API | [sentinel_brain/api/](../sentinel_brain/api/) | REST + WebSocket ([API.md](API.md)), JWT auth with roles |
| Chaos Lab | [sentinel_brain/chaos/](../sentinel_brain/chaos/) | HTTP proxy to ShopLite's token-guarded `/chaos/*` endpoints and the load generator (D-055) |

The executor ([sentinel_executor/](../sentinel_executor/)) is a separate FastAPI service: ticket
verification ([tickets.py](../sentinel_executor/tickets.py)), an idempotency ledger in SQLite on the
`executor-data` volume ([ledger.py](../sentinel_executor/ledger.py), D-007), the Docker adapter
([adapters/docker_adapter.py](../sentinel_executor/adapters/docker_adapter.py)) and one module per
catalog action ([actions/](../sentinel_executor/actions/)).

## 3. The closed loop

```mermaid
flowchart LR
  A["Collectors<br/>metrics, logs, events"] --> B["Detection<br/>anomaly + explanation"]
  B --> C["Correlation<br/>group, root candidates,<br/>priority"]
  C --> D["Incident OPEN"]
  D --> E["Pre-collection<br/>evidence EV-xxxx<br/>(sanitized, quarantined)"]
  E --> F["Investigator<br/>LLM, read-only tools<br/>(max 8 calls, 90 s)"]
  F --> G["Diagnoser<br/>RCAResult JSON"]
  G --> H["Grounding Verifier<br/>+ confidence"]
  E -. "no LLM / failure" .-> FB["Deterministic<br/>fallback RCA"]
  FB --> H
  H --> I["Planner<br/>category to catalog,<br/>KB boost"]
  I --> J{"Policy engine"}
  J -- "auto (T0/T1)" --> K["Signed ticket"]
  J -- "approval (T2, low<br/>confidence, quarantine)" --> L["Human approves<br/>with a reason"] --> K
  J -- "deny" --> M["ESCALATED<br/>(or recommendation only)"]
  K --> N["Executor<br/>catalog action"]
  N --> O["Verifier<br/>SLO window"]
  O -- success --> P["RESOLVED<br/>KB update"]
  O -- "failed / worse (undo)" --> Q["Re-diagnosis<br/>next plan (max 3)"] --> J
```

1. **Detection** ([detection/engine.py](../sentinel_brain/detection/engine.py)). Each 5 s tick runs
   every detector on the new snapshots. An anomaly opens only after its persistence rule (EWMA: 3
   consecutive samples with |z| ≥ 3) and always stores its explanation (signal, value, baseline,
   detector, threshold), which later becomes evidence. Only `warning`/`critical` anomalies may
   open an incident (D-038). The first 3 minutes are a learning period (`baseline.state:
   learning`, LEARNING BASELINE banner).
2. **Correlation** ([correlation/correlator.py](../sentinel_brain/correlation/correlator.py),
   [assess.py](../sentinel_brain/correlation/assess.py)). An anomaly joins an active incident when
   it starts within 120 s of the incident's last activity and is within 2 hops of one of its
   services (D-039); otherwise it opens a new one. Root candidates are scored
   0.45·downstream-most + 0.35·earliest + 0.20·recent change, with reasons. Priority =
   35·severity + 25·criticality + 20·blast radius + 20·user-facing.
3. **Investigation** ([agents/investigation.py](../sentinel_brain/agents/investigation.py)). 20 s
   after an incident opens (cascade anomalies join in the meantime, D-043), at most 2 at a time:
   deterministic pre-collection ([precollect.py](../sentinel_brain/investigation/precollect.py))
   stores evidence so RCA always has something to cite; then the LLM Investigator and Diagnoser, or
   the deterministic fallback. Details: [AI_IMPLEMENTATION.md](AI_IMPLEMENTATION.md).
4. **Planning and policy** ([agents/remediation.py](../sentinel_brain/agents/remediation.py),
   [policy/engine.py](../sentinel_brain/policy/engine.py)). The planner maps the top CONCLUSIVE
   hypothesis's category to catalog actions in a fixed order (D-046); a knowledge-base match moves
   the action that worked before to the front (D-051). The first proposal the policy engine does
   not deny becomes the plan (`auto` or `approval`); it is then dry-run on the executor
   (`/simulate`) and the simulated change is shown on the plan and the approval card.
   INCONCLUSIVE diagnoses are never acted on (D-042).
5. **Execution** ([policy/tickets.py](../sentinel_brain/policy/tickets.py),
   [policy/executor_client.py](../sentinel_brain/policy/executor_client.py)). The brain issues a
   ticket (`action_id`, params, incident, idempotency key, origin, issue and expiry times; TTL
   300 s by default) signed with HMAC-SHA256. The executor checks signature, expiry, params, the
   managed label and its idempotency ledger before acting.
6. **Verification** ([verification/verifier.py](../sentinel_brain/verification/verifier.py),
   [criteria.py](../sentinel_brain/verification/criteria.py)). Pre-action telemetry is captured;
   after the action the verifier waits for the container to be healthy (up to 90 s), then samples
   a 60 s window against per-action criteria (D-006, D-050). `success` → RESOLVED; `failed` →
   re-diagnosis and the next untried candidate; `worse` → the catalog inverse (if any), then the
   next candidate; after 3 attempts or with no candidate left → ESCALATED.
7. **Learning and record**. Every verification outcome updates the knowledge base
   ([kb/repo.py](../sentinel_brain/kb/repo.py)); the Scribe renders the report on demand
   (`GET /api/incidents/{id}/report.md`); every decision is in the audit chain.

### Sequence: S1 (predicted memory exhaustion, automatic fix)

```mermaid
sequenceDiagram
  autonumber
  participant C as Collectors
  participant M as MonitorAgent
  participant I as InvestigationAgent
  participant L as LLM gateway
  participant R as RemediationAgent
  participant P as Policy engine
  participant X as Executor
  participant A as Audit chain
  participant UI as Dashboard (/ws)
  C->>M: telemetry.tick (every 5 s)
  M->>M: predictive detector: orders memory slope, ETA under 5 min
  M->>UI: anomaly.new, incident.created (OPEN)
  Note over M,I: 20 s settle (D-043)
  M->>I: investigate the incident
  I->>I: pre-collect evidence EV-xxxx (sanitized)
  I->>L: Investigator tool loop (read-only, max 8 calls)
  I->>L: Diagnoser: RCAResult (JSON schema)
  L-->>I: hypotheses + claims (or failure, then fallback)
  I->>I: Grounding Verifier + confidence
  I->>UI: agent.trace, incident.updated (DIAGNOSED)
  I->>R: diagnosed
  R->>P: restart_service(orders), T1, confidence >= 0.7
  P-->>R: auto
  R->>X: POST /simulate (signed ticket)
  R->>A: plan.created, policy.decision
  R->>X: POST /execute {ticket, signature}
  X->>X: verify HMAC, expiry, params, managed label, idempotency key
  X-->>R: succeeded
  R->>A: action.executed
  R->>UI: action.executed, incident.updated (VERIFYING)
  loop 5 s samples, 60 s window
    R->>UI: verification.update
  end
  R->>R: KB outcome (fingerprint, restart_service, success)
  R->>UI: incident.updated (RESOLVED)
```

## 4. Incident state machine

Defined in [agents/state_machine.py](../sentinel_brain/agents/state_machine.py). Every transition
is checked before it is persisted, so the brain can resume after a crash (D-076).

```mermaid
stateDiagram-v2
  [*] --> OPEN
  OPEN --> INVESTIGATING
  OPEN --> RESOLVED: symptoms cleared, no action (D-040)
  INVESTIGATING --> DIAGNOSED
  INVESTIGATING --> RESOLVED: symptoms cleared
  DIAGNOSED --> REMEDIATING: policy auto
  DIAGNOSED --> AWAITING_APPROVAL: policy approval
  DIAGNOSED --> RESOLVED: symptoms cleared (D-042)
  AWAITING_APPROVAL --> REMEDIATING: approved with a reason
  REMEDIATING --> VERIFYING
  VERIFYING --> RESOLVED: verification success
  VERIFYING --> INVESTIGATING: failed or worse, next plan
  RESOLVED --> [*]
  ESCALATED --> [*]
  FAILED --> [*]
  note right of ESCALATED
    reachable from every non-terminal state:
    policy deny, approval rejected or expired,
    3 attempts used, no candidate left
  end note
```

An INCONCLUSIVE RCA stays in `DIAGNOSED` with an "escalated to on-call" timeline entry instead of
the terminal state, so later anomalies still join the incident a human is looking at (D-042).
With autonomy `off`, a plan is a recommendation only and the incident stays `DIAGNOSED`.

## 5. Event bus and WebSocket

[sentinel_brain/bus.py](../sentinel_brain/bus.py) is an in-process asyncio pub/sub; publishing
never blocks (a slow subscriber loses its oldest events). Internal events: `telemetry.tick`,
`docker.event`, `log.template`. API-shaped events are forwarded to the dashboard by
[api/ws.py](../sentinel_brain/api/ws.py) over `/ws?token=<JWT>`:

| WebSocket type | Sent when |
|---|---|
| `metrics.tick` | every telemetry tick (services + graph edges) |
| `anomaly.new` | the Monitor opens an anomaly |
| `incident.created` / `incident.updated` | an incident opens / changes |
| `agent.trace` | every agent step (agent, step, input/output summary, duration, model, tokens) |
| `approval.requested` | a plan needs a human |
| `action.executed` | an action has run |
| `verification.update` | each verification sample while pending, and the result |

[API.md](API.md) also lists `health.update` and `security.quarantine`; the brain does not publish
them (the dashboard re-reads `/api/health` every 15 s; the Security page loads
`/api/security/events`). The dashboard keeps one WebSocket with backoff and polls every 5 s while it
is down. Everything that must survive a restart (incidents, timeline, evidence, hypotheses, plans,
actions, approvals, verifications, KB, audit, agent trace, LLM calls) is written to Postgres, not
kept on the bus.

## 6. Data model

SQLAlchemy 2 models in [db/models.py](../sentinel_brain/db/models.py); Alembic migrations
[0001](../sentinel_brain/db/migrations/versions/0001_initial.py) to
[0004](../sentinel_brain/db/migrations/versions/0004_settings.py) run at brain startup. Integer
primary keys; the API formats prefixed ids (`INC-0001`, `EV-0001`, D-036). The same migrations run
on PostgreSQL (the stack) and SQLite (tests).

```mermaid
erDiagram
  services ||--o{ deployments : versions
  incidents ||--o{ incident_anomalies : groups
  anomalies ||--o{ incident_anomalies : joins
  incidents ||--o{ incident_events : timeline
  incidents ||--o{ evidence : cites
  incidents ||--o{ hypotheses : ranks
  incidents ||--o{ action_plans : plans
  action_plans ||--o{ actions : ledger
  actions ||--o| approvals : gated_by
  actions ||--o{ verifications : verified_by
  incidents ||--o{ agent_trace : steps
  incidents ||--o{ llm_calls : costs
```

| Table | Holds |
|---|---|
| `services` | catalog mirror: kind, criticality, SLOs, owner, declared deps, user-facing |
| `deployments` | every version seen or deployed, `known_good`, `active` / `rolled_back` (D-048); the only source of rollback targets |
| `anomalies`, `incident_anomalies` | detector hits with explanations; the incident each joined |
| `incidents` | state, severity, priority, root service, category, confidence, MTTD/MTTR, `degraded_mode`, tokens, cost |
| `incident_events` | the timeline (detected, correlated, …, resolved) |
| `evidence` | `EV-xxxx` items: kind, source, summary, payload, `quarantined` |
| `hypotheses` | ranked RCA with claims, LLM confidence, grounding score, final confidence, status |
| `action_plans`, `actions` | plans with policy decision and success criteria; the action ledger (`idempotency_key` unique, state) |
| `approvals` | card, decision, reason, decider, expiry |
| `verifications` | criteria, samples, pre-action snapshot, outcome |
| `kb_entries` | fingerprint, resolution action, success/failure counts, feedback |
| `audit_log` | `seq, ts, actor, event, payload, prev_hash, hash` |
| `agent_trace`, `llm_calls` | every agent step; every LLM call (model, tokens, cost, latency, prompt version) |
| `settings` | autonomy mode |
| `eval_runs` | in the schema per the plan; the harness writes JSON files instead (D-073) |

The executor keeps its own SQLite ledger of processed idempotency keys (`executor-data` volume),
independent of the brain's database (D-007).

## 7. Dashboard

React 19 + Vite + TypeScript (strict), React Flow for the service map, Recharts for charts
([dashboard/src/](../dashboard/src/)). Pages: Overview, Incidents, Incident detail, Approvals,
Chaos Lab, Security, Knowledge base, Evaluation, Audit log. It is built into an unprivileged nginx
image that serves the SPA with security headers and proxies `/api` and `/ws` to the brain, so the
browser talks to one origin ([dashboard/nginx.conf](../dashboard/nginx.conf), D-056).

**Companion app** ([companion/](../companion/), D-086): a Flutter app for the on-call engineer's
phone or browser with five screens (login, incidents, incident detail with the PDSA-tagged
timeline, approvals, health). It uses the same REST API, polls instead of opening the WebSocket,
and never runs chaos or changes settings. The web build is served the same way as the dashboard
([companion/nginx.conf](../companion/nginx.conf)); a native build points `SENTINEL_API` at the
brain's HTTPS URL.

## 8. Failure handling of Sentinel itself

The brain persists every state transition. After a crash, `RemediationAgent.resume` and the
Monitor continue every non-terminal incident from Postgres and re-send an interrupted action with
the same idempotency key, which the executor answers as a `duplicate` without acting again (D-076,
D-007). Detector state and the 30-min telemetry ring buffer live in memory, so detection re-learns
its 3-min baseline after a restart. An LLM failure never stops the loop (circuit breaker, budget,
deterministic fallback). Failure-mode table: [CLOUD_DEPLOYMENT.md](CLOUD_DEPLOYMENT.md) section 3.
