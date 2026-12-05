# Project Sentinel

AI-powered autonomous operations for microservices: **detect → investigate → act → verify → learn**,
with every AI claim grounded in evidence, every action policy-checked and every step in a tamper-evident
audit log. Built for TRIVORA 2026.

> Work in progress. The full README (architecture image, scenario list, links) arrives in Phase 12.
> Build status: [docs/PROGRESS.md](docs/PROGRESS.md).

## Quick start (Linux or WSL2 with Docker)

```bash
make up        # creates .env with random secrets on first run, builds and starts the stack
make test      # Python + dashboard tests
make lint      # ruff, mypy, oxlint, tsc
make help      # every target
```

Brain API: http://localhost:8000/api/health. API contract: [docs/API.md](docs/API.md).
