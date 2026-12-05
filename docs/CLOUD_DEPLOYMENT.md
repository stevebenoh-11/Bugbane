# Cloud deployment

Phase 11. How Sentinel runs on a public VM, how it survives its own failures, how it would scale,
and what it costs. Files: `docker-compose.cloud.yml`, `deploy/Caddyfile`, `scripts/deploy_cloud.sh`,
`scripts/verify_resilience.py`. Decisions: D-075 to D-079 in `DECISIONS.md`.

## 1. Default plan: one VM

| Item | Choice |
|---|---|
| VM | 2 vCPU / 8 GB RAM, 40 GB SSD, Ubuntu 24.04 LTS, region near the judges (e.g. Mumbai) |
| Runtime | Docker Engine + Compose plugin: `docker-compose.yml` + `docker-compose.cloud.yml` |
| Edge | Caddy 2: automatic HTTPS (Let's Encrypt) for `SENTINEL_DOMAIN`, HTTP → HTTPS redirect, HSTS |
| Name | your domain (an `A` record to the VM), or `<public-ip>.sslip.io` with no DNS setup at all |
| Firewall | ufw + the cloud firewall: 80/443 from anywhere, 22 only from your IP; nothing else |
| Apps | the dashboard at `https://<domain>/`, the Flutter companion at `https://<domain>/companion/` (D-088) |
| Login | dashboard login (JWT, D-045), the same for the companion; admin password generated on the VM or passed by you |
| Chaos Lab | on for the demo (`CHAOS_ENABLED=true`), behind an operator login; `false` turns it off |

The whole demo (Sentinel + ShopLite + load generator + Prometheus) used under 1 GB of RAM at
steady state when measured locally; 8 GB leaves ample room for `scale_out` replicas, image builds
and the S1 memory leak. On disk the largest item is the Flutter build image used to build the
companion (about 7 GB unpacked, pulled on the first deploy).

### Managed-services alternative

For a longer-lived deployment, keep the same containers but move state out of the VM:

| Concern | Single VM (default) | Managed alternative |
|---|---|---|
| Sentinel DB | `sentinel-db` container + volume | Managed Postgres (RDS / Cloud SQL / Azure Database), PITR backups |
| TLS + edge | Caddy on the VM | Cloud load balancer + managed certificate (Caddy removed) |
| Metrics | Prometheus container, 6 h retention | Managed Prometheus (AMP / GMP) via `remote_write` |
| Secrets | `.env` on the VM, mode 600 | Secret Manager / SSM Parameter Store injected as env |
| Logs | json-file, 3 × 10 MB per container | CloudWatch / Cloud Logging driver |
| Brain + dashboard | containers on the VM | any container service (ECS, Cloud Run with min 1 instance) |
| Executor | container with the Docker socket | must stay next to the workload it changes (on the VM, or as the Kubernetes adapter in the cluster) |

The brain only needs `SENTINEL_DB_URL`, `PROMETHEUS_URL`, `EXECUTOR_URL` and its secrets, so the move
is configuration, not code.

## 2. Architecture

```mermaid
flowchart LR
  user([Browser]) -- "HTTPS :443 (HTTP :80 -> redirect)" --> caddy
  subgraph vm["Ubuntu VM (ufw: 80, 443, 22 from admin IP)"]
    subgraph edgenet
      caddy["caddy<br/>Let's Encrypt, HSTS"]
    end
    subgraph sentinelnet
      dash["dashboard<br/>nginx: SPA, /api + /ws proxy"]
      comp["companion<br/>nginx: Flutter web app"]
      brain["sentinel-brain<br/>agents, API, WS<br/>init: true"]
      db[("sentinel-db<br/>Postgres: incidents, ledger refs, audit")]
      exec["sentinel-executor<br/>signed tickets, idempotency ledger"]
      sock["docker-socket-proxy<br/>read-only"]
      prom["prometheus"]
    end
    subgraph shopnet
      shop["ShopLite: gateway, orders,<br/>payments, inventory, shop-db, redis"]
      load["loadgen"]
    end
  end
  caddy -- "everything else" --> dash
  caddy -- "/companion/*" --> comp
  dash --> brain
  brain --> db
  brain -- "HMAC-signed ticket" --> exec
  brain --> prom
  brain --> sock
  exec -- "Docker API (only sentinel.managed=true)" --> shop
  prom --> shop
  load --> shop
  brain -. "LLM API (optional)" .-> llm[(Anthropic)]
```

Only Caddy publishes ports. The base file's loopback ports (brain 8000, Prometheus 9090, gateway
8080, dashboard 3000, companion 3001) are dropped with `ports: !reset []`; the dashboard and the
companion join `edgenet` so Caddy can reach them. Caddy sends `/companion*` to the companion and
everything else to the dashboard; the companion's own API calls (`/api`) take the dashboard route,
so the brain still has a single way in (D-088). Docker publishes 80/443 itself (Docker's iptables
rules bypass ufw), which is why nothing else may be published on the VM.

## 3. Reliability: Sentinel watching itself

| Failure | What happens | Where |
|---|---|---|
| Brain process crashes mid-incident | `restart: unless-stopped` brings it back; on start the brain resumes every open incident from Postgres. An action that was `executing` is re-sent with the same idempotency key, so the executor answers `duplicate` instead of acting twice. | D-076, `RemediationAgent.resume` |
| Brain dies while verifying | the pending verification row (with its pre-action snapshot) is completed after the restart | D-076 |
| Brain dies with an approval pending | the approval keeps its original expiry; housekeeping expires it on time | D-076 |
| Executor dies mid-action | its ledger (volume `executor-data`) keeps the key; a replay returns the stored result | D-007, D-049 |
| LLM outage / no key / budget spent | the gateway's circuit breaker opens; RCA falls back to the deterministic diagnoser + knowledge base. Remediation, policy and verification never need the LLM | D-003, D-044, D-075 |
| Postgres down | brain health reports `db: down` and the dashboard shows SENTINEL DOWN; Postgres comes back through its restart policy and its data volume | health API |
| Prometheus / socket proxy down | collectors degrade (fewer signals), health shows the component `down` | health API |
| VM reboot | Docker starts on boot; every container has `restart: unless-stopped` (ShopLite services keep `restart: "no"` on purpose, D-024, so a crash stays visible until Sentinel fixes it) | compose |
| Container hangs (not dead) | each Sentinel container has a healthcheck; status is visible in `docker compose ps` and K3 | compose, K3 |

Note on the kill test: `docker kill` is an API stop, and Docker deliberately does not restart a
container stopped that way. A real crash is a process dying on its own, so the brain runs with
`init: true` (base compose file and cloud override), and `verify_resilience.py` (K1, `--kill=auto`) SIGKILLs uvicorn inside
the container. The restart policy then applies (D-078). `--kill=docker` keeps the literal
`docker kill` and restarts the container itself if Docker does not.

Runtime LLM toggle: an admin can switch the provider in the top bar (`on` / `off` / `outage`), or call
`PUT /api/settings/llm`. It is audited (`settings.llm`) and shows up in `/api/health` at once. It is
not persisted, so a restart goes back to `LLM_PROVIDER` (D-075).

## 4. Scalability

The demo runs one brain. The path to many services and teams is incremental:

1. **Stateless brain workers + Postgres.** All incident, action, approval and verification state
   is already in Postgres, and the crash-resume logic (D-076) rebuilds a worker's in-memory work from
   it. More workers need one lease per incident (`SELECT … FOR UPDATE SKIP LOCKED` on an
   `incident_leases` table, or Postgres advisory locks) so exactly one worker drives an incident.
   The API/WS layer scales horizontally behind the load balancer; WS fan-out moves from the
   in-process bus to Postgres `LISTEN/NOTIFY` (or Redis pub/sub).
2. **Partition by service.** Detection and correlation are per service. Shard services across
   workers by consistent hash of the service name; the dependency graph stays global (read-mostly),
   and the blast-radius computation reads it.
3. **Prometheus federation.** One Prometheus per cluster/region scrapes locally. A global
   Prometheus (or Thanos/Mimir) federates the aggregated `sentinel:*` recording rules the detectors
   need, so the brain queries one endpoint whatever the fleet size.
4. **Kubernetes adapter.** The executor already acts through an adapter interface (catalog actions,
   not raw Docker calls). A Kubernetes adapter maps `restart_service` → rollout restart,
   `scale_out` → replica patch, `rollback_deployment` → `kubectl rollout undo`, with a namespaced
   service account instead of the Docker socket. The policy engine and idempotency ledger stay
   unchanged.
5. **LLM cost scales with incidents, not with traffic.** RCA runs once per incident (bounded tool
   loop + `LLM_DAILY_BUDGET_USD`), and the knowledge base answers repeated incidents without a
   long call.

## 5. Cost

Approximate on-demand list prices for the default plan, rounded (check the provider's calculator
before quoting; prices vary by region and change over time).

| Item | Monthly | Notes |
|---|---|---|
| VM 2 vCPU / 8 GB, Mumbai (e.g. AWS `t3.large`, GCP `e2-standard-2`, Azure `B2ms`) | ≈ $50 – 70 | ≈ $1.7 – 2.3 a day for a hackathon week |
| 40 GB SSD | ≈ $3 – 5 | |
| Public IPv4 + egress (demo traffic) | ≈ $4 – 5 | |
| Domain | $0 with `sslip.io`, else ≈ $1 | |
| TLS certificate | $0 | Let's Encrypt via Caddy |
| LLM, per incident | **TBD from eval** <!-- EVAL: summary.ai.avg_cost_usd --> | `make eval` → `docs/EVAL_REPORT.md` |
| LLM tokens, per incident | **TBD from eval** <!-- EVAL: summary.ai.avg_tokens --> | |
| LLM, per month at N incidents/day | **TBD from eval** <!-- EVAL: avg_cost_usd × N × 30 --> | capped by `LLM_DAILY_BUDGET_USD` (default $5/day ⇒ ≤ $150) |
| Managed alternative (Postgres + LB + managed Prometheus) | ≈ +$60 – 120 | smallest tiers |

Degraded mode costs $0 in LLM: with no key (or the toggle on `off`) Sentinel still detects,
remediates and verifies; only RCA quality drops (see the eval's no-LLM column).

## 6. Deploy, step by step

Prerequisites (you do these; Sentinel's scripts never touch a cloud account):

1. Create the VM (section 1). Add your SSH public key; the default user needs passwordless sudo.
2. In the cloud firewall / security group, allow TCP 80 and 443 (and UDP 443) from anywhere and
   TCP 22 from your IP only.
3. Optional: point a domain's `A` record at the VM's public IP. Otherwise use `<ip>.sslip.io`.

Then, from the repo on your machine (WSL2/Linux/macOS, with `rsync` and `ssh`):

```bash
# minimal: domain = <ip>.sslip.io, admin password generated on the VM, LLM key optional
ADMIN_IP=$(curl -4 -s https://api.ipify.org) \
ANTHROPIC_API_KEY=sk-ant-... \
./scripts/deploy_cloud.sh ubuntu@<vm-ip>

# with a domain and your own admin password
SENTINEL_DOMAIN=sentinel.example.com ADMIN_PASSWORD='…' ADMIN_IP=203.0.113.7 \
./scripts/deploy_cloud.sh ubuntu@<vm-ip>
```

What the script does (idempotent; re-run it after every change):

1. installs `rsync` on the VM, then copies the repo without `.git`, `.env`, `.venv`, `node_modules`
   or build caches (your local `.env` never leaves your machine);
2. installs Docker Engine + Compose (get.docker.com) if missing, adds you to the `docker` group;
3. creates the VM's own `.env` with `scripts/init_env.sh` (fresh random secrets), then sets
   `COMPOSE_FILE=docker-compose.yml:docker-compose.cloud.yml`, `SENTINEL_ENV=cloud`,
   `SENTINEL_DOMAIN`, `CHAOS_ENABLED`, `DOCKER_SOCKET_GID` (the socket's real group on Linux), and
   the admin login / LLM key you passed (over SSH stdin, never on a command line);
4. configures ufw: deny incoming, allow 80/443, allow 22 only from `ADMIN_IP` (default: the address
   you are connected from), removes open-to-all SSH rules, enables it;
5. runs `make up` (builds the images, starts everything, waits until healthy);
6. waits until `https://<domain>/api/health` answers 200 and prints the URL.

Because `.env` on the VM carries `COMPOSE_FILE`, every `docker compose …`, `make logs`, `make ps`,
`make reset` there uses the cloud override. `make reset` keeps the certificates (`sentinel-caddy-data`
is an external volume).

### Verify

1. Open `https://<domain>`: valid certificate, the login page, then the Overview with the service
   graph. Wait for the LEARNING BASELINE banner to clear (a few minutes). On a phone, open
   `https://<domain>/companion/` and sign in with the same account: the incident list, an
   incident's PDSA timeline, Approvals and Health.
2. Ports: from your machine, `nc -vz <vm-ip> 8000`, `9090` and `3001` must fail; 80 redirects to 443.
3. Chaos Lab → **S1** (memory leak) and **S3** (bad deploy): both reach RESOLVED on the cloud
   (BUILD_PLAN Phase 11 acceptance).
4. Resilience suite, on the VM (stdlib Python only, no venv needed):

   ```bash
   cd ~/sentinel
   SENTINEL_URL=https://<domain> python3 scripts/verify_resilience.py K3 K2 K1
   ```

   - **K3** health: every component reported; every Sentinel container (and `sentinel-caddy`) has a
     restart policy and a healthcheck and is healthy.
   - **K2** degraded: LLM switched to `outage` → health `llm: down`, `degraded_mode: true` → S4
     still RESOLVED on the deterministic fallback with 0 tokens → provider restored.
   - **K1** kill-brain: S4 → the brain is crashed while the incident is REMEDIATING/VERIFYING → it
     restarts and resumes → RESOLVED, `brain.resumed` audited, one ledger row and at most one
     executor run per idempotency key.

   Locally the same checks run with `make verify-resilience` (S="K3 K1" to pick).

### Operate

| Task | Command (on the VM, in `~/sentinel`) |
|---|---|
| Status | `make ps` |
| Logs | `make logs S=sentinel-brain` (or `S=caddy`) |
| Update | re-run `deploy_cloud.sh` from your machine |
| Clean demo state | `make reset` (certificates are kept) |
| Turn the Chaos Lab off | set `CHAOS_ENABLED=false` in `.env`, then `make up` |
| Stop | `make down` |

## 7. Security notes

- Only 80/443 are public. The executor (the one component with Docker write access) has no published
  port and accepts only HMAC-signed tickets for catalog actions on `sentinel.managed=true`
  containers.
- The VM's secrets are generated on the VM (`init_env.sh`, `openssl rand`), stored in `.env` with mode
  600, and never printed by the deploy script.
- HSTS is on; the dashboard's nginx adds CSP, `X-Frame-Options: DENY` and `nosniff` (sent since
  D-087), and the companion's nginx adds the same with its own CSP for the Flutter renderer.
- `SENTINEL_ENV=cloud` keeps the Chaos Lab under `CHAOS_ENABLED`; a production install would use
  `SENTINEL_ENV=production`, which disables it whatever `CHAOS_ENABLED` says.
- Let's Encrypt limits duplicate certificates (5 a week per name set); the external `caddy-data`
  volume avoids burning them on resets.
