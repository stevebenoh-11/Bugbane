# Third-party components and AI tools

Hackathon rule (problem statement §7): every third-party component, model API, external service
and AI development tool used by or for Project Sentinel is listed here. Exact versions are pinned
in the lock files: [sentinel_brain/requirements.lock](../sentinel_brain/requirements.lock),
[sentinel_executor/requirements.lock](../sentinel_executor/requirements.lock),
[demo-app/service/requirements.lock](../demo-app/service/requirements.lock),
[demo-app/loadgen/requirements.lock](../demo-app/loadgen/requirements.lock),
[requirements-dev.lock](../requirements-dev.lock),
[dashboard/package-lock.json](../dashboard/package-lock.json) and
[companion/pubspec.lock](../companion/pubspec.lock). Versions below are copied from them; licences
from the installed package metadata.

Everything else (the brain, executor, agents, detectors, policy engine, dashboard, Flutter
companion app, eval harness, and the ShopLite demo shop in `demo-app/`) was written for this
project. ShopLite imitates no real product.

## 1. AI development tools (used to build the project)

| Tool | How it was used | Terms |
|---|---|---|
| **Claude Code** (Anthropic), model Claude Opus 5.5 | Pair-programmer for the whole build: scaffolding, code, tests, docs, verification scripts. From Phase 2, parallel Claude Code sub-agents built separate modules against contracts written first; the main session integrated, linted, tested and verified every result on the live stack (see the "How" lines in [PROGRESS.md](PROGRESS.md)). Every phase was gated by the acceptance checks in [BUILD_PLAN.md](BUILD_PLAN.md). | Anthropic commercial terms |
| **ECC Claude Code kit** (github.com/affaan-m/ECC, commit `4adeee6`, curated subset) | Markdown-only instructions for Claude Code: 27 skills in `.claude/skills/` (e.g. `agent-harness-construction`, `agent-security-hardening`, `cost-aware-llm-pipeline`, `tdd-workflow`, `verification-loop`, `security-review`), 13 sub-agent definitions in `.claude/agents/` (reviewers for Python, FastAPI, TypeScript, React, security, databases; `tdd-guide`, `silent-failure-hunter`, …), 10 slash commands in `.claude/commands/`, and coding rules in `docs/rules/`. No scripts, hooks, MCP servers or auto-update are included. Details: [KIT_README.md](KIT_README.md). | MIT ([ECC-LICENSE](../ECC-LICENSE)) |
| **AdoptionLab.AI** methodology (adoptionlabai.learnworlds.com) | Human-centred AI adoption training programme (PDSA cycle, people-first, governed pilots, GenAI belts) applied to how Sentinel is explained and rolled out: [ADOPTION.md](ADOPTION.md), the PDSA tags on the incident timeline. No software, API or SDK of theirs is used or shipped. | Course terms |

Instructions given to Claude Code live in [CLAUDE.md](../CLAUDE.md) and [BUILD_PLAN.md](BUILD_PLAN.md).

## 2. Model APIs and external services (runtime)

| Service | Used for | When |
|---|---|---|
| **Anthropic Claude API** (`claude-sonnet-5-5` RCA tier, `claude-haiku-5-5` fast tier by default; models set in `.env`) | Investigator tool loop, Diagnoser RCA, Ask Sentinel ([AI_IMPLEMENTATION.md](AI_IMPLEMENTATION.md)) | Only when `ANTHROPIC_API_KEY` is set and `LLM_PROVIDER=anthropic`; sanitized incident evidence is sent |
| **Google Gemini API** (optional; `gemini-3.8-flash` for both tiers by default, via the OpenAI-compatible endpoint, D-090) | Alternative LLM provider for the Investigator, Diagnoser and Ask Sentinel | Only when `GEMINI_API_KEY` is set and `LLM_PROVIDER=gemini`; sanitized incident evidence is sent (Gemini API terms) |
| **Groq API** (optional; `openai/gpt-oss-120b` RCA, `openai/gpt-oss-20b` fast by default, OpenAI-compatible endpoint, D-091) | Alternative LLM provider for the Investigator, Diagnoser and Ask Sentinel | Only when `GROQ_API_KEY` is set and `LLM_PROVIDER=groq`; sanitized incident evidence is sent (Groq API terms) |
| **Ollama** (optional, local models) | Alternative LLM provider, data stays on the machine | `LLM_PROVIDER=ollama` |
| **Let's Encrypt** (ACME, via Caddy) | TLS certificate for the cloud URL | Cloud deployment only |
| **sslip.io** (wildcard DNS: `<ip>.sslip.io` resolves to `<ip>`) | Public name for the cloud VM when no domain is configured | Cloud deployment only |
| **get.docker.com** install script | Installs Docker Engine + Compose on the VM if missing ([scripts/deploy_cloud.sh](../scripts/deploy_cloud.sh)) | Cloud deployment only |
| **api.ipify.org** | Finds the VM's public IPv4 for the default `<ip>.sslip.io` name (deploy script, on the VM) | Cloud deployment only, when `SENTINEL_DOMAIN` is not set |
| Docker Hub, Microsoft Container Registry, GitHub Container Registry, PyPI, npm registry, pub.dev, Ubuntu apt mirrors | Downloading the images and packages below | Build / deploy time |

Safeguards around the model are described in [AI_IMPLEMENTATION.md](AI_IMPLEMENTATION.md) section
12 and [SECURITY.md](SECURITY.md): the model has only read-only tools, never chooses or runs an
action, every claim is grounded against evidence, telemetry is sanitized and wrapped as untrusted
data, and a circuit breaker and a daily budget switch to a deterministic fallback.

## 3. Python packages

Direct dependencies (from the `requirements*.in` files):

| Package | Version | Used by | Purpose | Licence |
|---|---|---|---|---|
| FastAPI | 0.165.1 | brain, executor, ShopLite, loadgen | HTTP APIs | MIT |
| Uvicorn (`[standard]`) | 0.55.0 | all four | ASGI server | BSD-3-Clause |
| Pydantic | 2.14.4 | all four | Typed models, validation, LLM output schemas | MIT |
| HTTPX | 0.29.0 | all four | Async HTTP client (Prometheus, Docker proxy, executor, Chaos Lab, ShopLite service-to-service calls), test client | BSD-3-Clause |
| SQLAlchemy (`[asyncio]`) | 2.1.10 | brain | ORM, async engine | MIT |
| Alembic | 1.20.1 | brain | Database migrations | MIT |
| asyncpg | 0.32.0 | brain, ShopLite | PostgreSQL driver | Apache-2.0 |
| PyYAML | 6.0.4 | brain | `config/*.yaml` | MIT |
| Drain3 | 0.9.11 | brain | Log template mining (D-035) | MIT |
| anthropic (Anthropic Python SDK) | 2.17.0 | brain | Claude API client | Apache-2.0 |
| PyJWT | 2.15.1 | brain | HS256 login tokens | MIT |
| prometheus-client | 0.26.0 | ShopLite | `/metrics` exposition | Apache-2.0 AND BSD-2-Clause |
| redis (redis-py) | 8.2.0 | ShopLite | Price cache | MIT |

Notable transitive dependencies: Starlette 1.10.0 (BSD-3-Clause, under FastAPI); uvloop 0.23.0,
httptools 0.9.0, watchfiles 1.3.0, websockets 17.4, python-dotenv 1.2.4 (via `uvicorn[standard]`;
websockets also serves `/ws`); httpx2 2.18.0, jiter 0.19.0, docstring-parser 0.18.0 (via
anthropic); cachetools 4.2.1 and jsonpickle 1.5.1 (old versions pinned by Drain3); greenlet 3.5.6,
Mako 1.4.3 (SQLAlchemy, Alembic); truststore 0.10.5; opentelemetry-api 1.46.1 (via FastAPI). The
complete list is in the lock files.

Development only ([requirements-dev.in](../requirements-dev.in)):

| Package | Version | Purpose | Licence |
|---|---|---|---|
| pytest | 9.2.0 | Tests | MIT |
| pytest-asyncio | 1.5.0 | Async tests | Apache-2.0 |
| pytest-cov (+ coverage 7.18.0) | 7.1.0 | Coverage | MIT (coverage: Apache-2.0) |
| Ruff | 0.17.6 | Lint + format | MIT |
| mypy | 2.4.1 | Static typing (strict) | MIT |
| asyncpg-stubs | 0.32.0 | Type stubs | BSD-3-Clause |
| types-PyYAML | 6.0.12.20261122 | Type stubs | Apache-2.0 |
| aiosqlite | 0.22.1 | SQLite driver for database tests | MIT |
| uv | 0.13.13 | Lock-file compilation (`make lock`) | MIT OR Apache-2.0 |

## 4. Dashboard (npm)

Direct dependencies from [dashboard/package.json](../dashboard/package.json), resolved versions from
`package-lock.json` (214 packages in total including transitive ones):

| Package | Version | Purpose | Licence |
|---|---|---|---|
| react, react-dom | 19.3.1 | UI | MIT |
| react-router | 8.5.3 | Routing | MIT |
| @xyflow/react (React Flow) | 13.0.3 | Service health map | MIT |
| recharts | 3.11.3 | Verification and evaluation charts | MIT |
| vite | 8.4.1 | Dev server and build | MIT |
| @vitejs/plugin-react | 6.3.1 | React support for Vite | MIT |
| typescript | 7.0.2 | Types (strict) | Apache-2.0 |
| oxlint | 1.96.0 | Lint (D-015) | MIT |
| vitest | 5.1.2 | Unit tests | MIT |
| jsdom | 31.0.1 | DOM for unit tests | MIT |
| @testing-library/react, /dom, /user-event | 16.3.3, 10.4.2, 14.6.14 | Component tests | MIT |
| @playwright/test | 1.65.2 | End-to-end tests | Apache-2.0 |
| @types/node, @types/react, @types/react-dom | 26.6.11, 19.3.3, 19.3.0 | Type definitions | MIT |

## 4a. Companion app (Flutter, pub.dev)

The phone/web companion in `companion/` (D-086). Direct dependencies from
[companion/pubspec.yaml](../companion/pubspec.yaml), resolved versions from `pubspec.lock`:

| Component | Version | Purpose | Licence |
|---|---|---|---|
| Flutter SDK (framework, engine, CanvasKit renderer, `flutter_test`) | 3.44.0 | UI toolkit; the web build bundles the engine | BSD-3-Clause; the build ships every third-party notice of the engine in `assets/NOTICES` |
| http | 1.6.0 | REST client for the brain's API | BSD-3-Clause |
| web_socket_channel (+ web_socket 1.0.1, crypto 3.0.8) | 3.0.3 | Live updates over the brain's `/ws` (D-089) | BSD-3-Clause |
| flutter_lints (+ lints 5.1.1) | 5.0.0 | Analyzer rules (development only) | BSD-3-Clause |
| Roboto font (Regular, Medium, Bold) | from the Flutter SDK's `material_fonts` | Bundled as the web engine's fallback face so it never fetches Google Fonts; no UI text uses it since D-089 ([licence](../companion/assets/fonts/Roboto_LICENSE.txt)) | Apache-2.0 |
| Inter font (Regular, Medium, SemiBold, Bold) | 4.1 (github.com/rsms/inter release) | UI typeface, as in DESIGN.md (D-089) ([licence](../companion/assets/fonts/Inter_LICENSE.txt)) | SIL OFL 1.1 |
| JetBrains Mono font (Regular, Medium) | 2.304 (github.com/JetBrains/JetBrainsMono release) | Identifiers, catalog calls and evidence references (D-089) ([licence](../companion/assets/fonts/JetBrainsMono_LICENSE.txt)) | SIL OFL 1.1 |
| Flutter `create` template files | 3.44.0 | `companion/web/` icons, favicon, manifest and `index.html` skeleton | BSD-3-Clause |

Transitive packages (all from pub.dev, licences read from each package's `LICENSE`):
material_color_utilities 0.13.0 (Apache-2.0); async, characters, collection, http_parser, meta,
path, source_span, string_scanner, term_glyph, typed_data, vector_math, web (BSD-3-Clause); and,
for the tests only, boolean_selector, leak_tracker*, matcher, stack_trace, stream_channel,
test_api, vm_service (BSD-3-Clause) plus clock and fake_async (Apache-2.0).

## 5. Container images

| Image | Used for | Licence |
|---|---|---|
| `python:3.12.16-slim` | Base of brain, executor, ShopLite, loadgen | PSF + Debian packages |
| `postgres:16.16-alpine` | `sentinel-db` and ShopLite `shop-db` | PostgreSQL Licence |
| `redis:7.4.12-alpine` | ShopLite cache | BSD-3-Clause (Redis 7.4 server: RSALv2/SSPLv1, used unmodified for a local demo) |
| `prom/prometheus:v3.16.0` | Metrics scraping with Docker discovery | Apache-2.0 |
| `tecnativa/docker-socket-proxy` (pinned by digest `sha256:be1ac64f…`) | Read-only Docker API for Prometheus and the brain | Apache-2.0 |
| `node:24-alpine` | Dashboard build stage only | MIT (Node.js) |
| `nginxinc/nginx-unprivileged:stable-alpine` | Serves the dashboard and the companion, proxies `/api` (and `/ws` for the dashboard) | BSD-2-Clause (nginx) |
| `ghcr.io/cirruslabs/flutter:3.44.0` (pinned by digest `sha256:46691e31…`) | Companion build stage, and `scripts/flutter.sh` (`make companion-test`): no local Flutter SDK needed | BSD-3-Clause (Flutter SDK); image published by Cirrus Labs |
| `caddy:2.10-alpine` (Caddy 2) | Cloud edge: automatic HTTPS, reverse proxy ([deploy/Caddyfile](../deploy/Caddyfile)) | Apache-2.0 |
| `mcr.microsoft.com/playwright:v1.65.2-noble` | Runs the Playwright e2e tests (`make e2e`; tag follows the installed `@playwright/test`) | Apache-2.0 |

## 6. Platform tools

| Tool | Use |
|---|---|
| Docker Engine / Docker Desktop + Docker Compose v2 | Runtime, local and cloud |
| WSL2, Ubuntu 24.04 | Development OS (D-001) |
| nvm, Node.js 24 | Dashboard toolchain |
| GNU Make, bash, OpenSSL (`openssl rand` for secrets), rsync, OpenSSH, ufw | Build, setup and cloud deploy scripts |
| Mermaid | Diagrams in the docs (rendered by the Git host) |
