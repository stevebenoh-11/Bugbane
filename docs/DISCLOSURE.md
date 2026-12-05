# Third-party components and AI tools

Hackathon rule: every third-party component, model API and AI development tool is listed here as it is
added. Exact versions are pinned in `*/requirements.lock`, `requirements-dev.lock` and
`dashboard/package-lock.json`.

## AI development tools
| Tool | Use | Licence / terms |
|---|---|---|
| Claude Code (Anthropic), model Claude Opus 5.5 | Pair-programming: scaffolding, code, tests, docs | Anthropic commercial terms |
| ECC Claude Code kit (github.com/affaan-m/ECC, commit `4adeee6`, curated subset) | Skills, agents, commands and coding rules in `.claude/` and `docs/rules/` | MIT (`ECC-LICENSE`) |

## Model APIs (runtime)
| API | Use | Added in |
|---|---|---|
| Anthropic Claude API (`claude-sonnet-5-5`, `claude-haiku-5-5` by default) | RCA, planning, log summaries, reports | Phase 4 (configured from Phase 0) |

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
| `python:3.12.16-slim` | Base for brain and executor | PSF + Debian |
| `postgres:16.16-alpine` | Sentinel database | PostgreSQL Licence |

## Platform tools
| Tool | Use |
|---|---|
| Docker Desktop + Docker Compose | Local runtime |
| WSL2, Ubuntu 24.04 | Development OS |
| nvm, Node.js 24 | Dashboard toolchain |
