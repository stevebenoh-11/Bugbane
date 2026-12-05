# Third-party components and AI tools

Hackathon rule: every third-party component, model API and AI development tool is listed here as it is
added. Exact versions are pinned in `*/requirements.lock`, `requirements-dev.lock` and
`dashboard/package-lock.json`.

## AI development tools
| Tool | Use | Licence / terms |
|---|---|---|
| Claude Code (Anthropic), model Claude Opus 5.5 | Pair-programming: scaffolding, code, tests, docs. From Phase 2, parallel Claude Code sub-agents build separate modules against contracts written first; every result is integrated, linted, tested and verified live by the main session | Anthropic commercial terms |
| ECC Claude Code kit (github.com/affaan-m/ECC, commit `4adeee6`, curated subset) | Skills, agents, commands and coding rules in `.claude/` and `docs/rules/` | MIT (`ECC-LICENSE`) |

## Model APIs (runtime)
| API | Use | Added in |
|---|---|---|
| Anthropic Claude API (`claude-sonnet-5-5`, `claude-haiku-5-5` by default) | RCA, planning, log summaries, reports | Phase 4 (configured from Phase 0) |
| Ollama (optional, local models) | Alternative LLM provider (`LLM_PROVIDER=ollama`) | Phase 4 |

Safeguards around the model (Phase 4): telemetry is sanitized and wrapped as untrusted data, the model
only has read-only tools (≤ 8 calls, 90 s), every claim is checked by a deterministic Grounding
Verifier, a circuit breaker and a daily budget switch to a deterministic fallback, and the RCA itself
never executes anything.

## Python (backend)
| Package | Use | Licence |
|---|---|---|
| FastAPI | Brain and executor HTTP APIs | MIT |
| Uvicorn | ASGI server | BSD-3-Clause |
| Pydantic v2 | Typed models and validation | MIT |
| HTTPX | HTTP client, async test client | BSD-3-Clause |
| pytest, pytest-asyncio, pytest-cov | Tests | MIT / Apache-2.0 / MIT |
| Ruff | Lint + format | MIT |
| mypy | Static typing | MIT |
| uv | Dependency locking | MIT / Apache-2.0 |
| prometheus-client | ShopLite `/metrics` exposition (Phase 1) | Apache-2.0 |
| asyncpg, asyncpg-stubs | ShopLite Postgres access, its type stubs (Phase 1) | Apache-2.0 / BSD-3-Clause |
| redis-py | ShopLite price cache (Phase 1) | MIT |
| SQLAlchemy 2 | Sentinel ORM, async engine (Phase 2) | MIT |
| Alembic | Database migrations (Phase 2) | MIT |
| PyYAML (+ types-PyYAML) | `config/*.yaml` loading (Phase 2) | MIT / Apache-2.0 |
| Drain3 (+ its pins cachetools, jsonpickle) | Log template mining (Phase 2) | MIT / MIT / BSD-3-Clause |
| aiosqlite | SQLite driver for DB tests (Phase 2, dev only) | MIT |
| websockets | WebSocket server (via uvicorn[standard]) and the Phase 2 acceptance client | BSD-3-Clause |
| anthropic (Anthropic Python SDK, + httpx2) | Claude API client for the Investigator and Diagnoser (Phase 4) | MIT |
| PyJWT | HS256 login tokens for the brain API (Phase 5) | MIT |

## Frontend (dashboard)
| Package | Use | Licence |
|---|---|---|
| React, React DOM | UI | MIT |
| Vite, @vitejs/plugin-react | Dev server and build | MIT |
| TypeScript | Types | Apache-2.0 |
| oxlint | Lint | MIT |
| Vitest | Tests | MIT |

## Container images
| Image | Use | Licence |
|---|---|---|
| `python:3.12.16-slim` | Base for brain, executor, ShopLite and loadgen | PSF + Debian |
| `postgres:16.16-alpine` | Sentinel database and ShopLite `shop-db` | PostgreSQL Licence |
| `redis:7.4.12-alpine` | ShopLite cache (Phase 1) | BSD-3-Clause (Redis 7.4 server: RSALv2/SSPLv1, used unmodified for local demo only) |
| `prom/prometheus:v3.16.0` | Metrics scraping with Docker discovery (Phase 1) | Apache-2.0 |
| `tecnativa/docker-socket-proxy` (pinned by digest) | Read-only Docker API for Prometheus and the brain (Phase 1) | Apache-2.0 |

ShopLite (`demo-app/`) is written for this project; it imitates no real product.

## Platform tools
| Tool | Use |
|---|---|
| Docker Desktop + Docker Compose | Local runtime |
| WSL2, Ubuntu 24.04 | Development OS |
| nvm, Node.js 24 | Dashboard toolchain |
