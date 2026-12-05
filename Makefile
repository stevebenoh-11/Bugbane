# Sentinel. Run `make help` for targets. Recipes assume bash on Linux / WSL2.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

COMPOSE := docker compose
VENV := .venv
BIN := $(VENV)/bin
DASH := dashboard
PYPINS := --python-version 3.12

.PHONY: help install lock check-node images up down reset logs ps test test-py test-ui lint lint-py \
	    lint-ui fmt chaos verify-chaos verify-telemetry verify-incidents verify-rca verify-remediation \
	    verify-healing e2e demo eval deploy

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | \
	    awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-9s\033[0m %s\n", $$1, $$2}'

# ---------- setup ----------
$(BIN)/.installed: requirements-dev.lock
	@test -d $(VENV) || python3.12 -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip uv
	$(BIN)/uv pip install -q --python $(BIN)/python -r requirements-dev.lock
	@touch $@

# Windows' node/npm leak into WSL's PATH; refuse them (they cannot run inside \\wsl.localhost paths).
NPM_PATH := $(shell command -v npm 2>/dev/null)
check-node:
	@case "$(NPM_PATH)" in \
	    ""|/mnt/*) echo "ERROR: Linux npm not found (got '$(NPM_PATH)'). Run: source ~/.nvm/nvm.sh"; exit 1;; \
	esac

$(DASH)/node_modules/.installed: $(DASH)/package-lock.json | check-node
	cd $(DASH) && npm ci --no-audit --no-fund
	@touch $@

install: $(BIN)/.installed $(DASH)/node_modules/.installed ## Install Python + dashboard dev dependencies

COMPONENT_LOCKS := sentinel_brain/requirements.lock sentinel_executor/requirements.lock \
                   demo-app/service/requirements.lock demo-app/loadgen/requirements.lock

lock: $(BIN)/.installed ## Re-pin Python dependencies from the *.in files
	for lock in $(COMPONENT_LOCKS); do \
	    $(BIN)/uv pip compile -q $(PYPINS) "$${lock%.lock}.in" -o "$$lock"; \
	done
	$(BIN)/uv pip compile -q $(PYPINS) requirements-dev.in \
	    $(foreach l,$(COMPONENT_LOCKS),-c $(l)) -o requirements-dev.lock

# ---------- stack ----------
images: ## Build shoplite:v1 and shoplite:v2
	./scripts/build_images.sh

up: images ## Build and start the stack, wait until healthy
	@./scripts/init_env.sh
	$(COMPOSE) up -d --build --wait
	@$(COMPOSE) ps --format 'table {{.Name}}\t{{.Image}}\t{{.Status}}'

down: ## Stop the stack (keeps data)
	$(COMPOSE) down --remove-orphans

reset: ## Wipe all state (every volume) and start clean on v1
	./scripts/reset.sh

logs: ## Follow logs (S=<service> for one service)
	$(COMPOSE) logs -f --tail=100 $(S)

ps: ## Show container status
	$(COMPOSE) ps

# ---------- quality ----------
test: test-py test-ui ## Run all tests

test-py: $(BIN)/.installed
	$(BIN)/pytest

test-ui: check-node $(DASH)/node_modules/.installed
	cd $(DASH) && npm test

lint: lint-py lint-ui ## ruff, mypy, eslint, tsc

lint-py: $(BIN)/.installed
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	$(BIN)/mypy

lint-ui: check-node $(DASH)/node_modules/.installed
	cd $(DASH) && npm run lint && npm run typecheck

fmt: $(BIN)/.installed ## Auto-format and auto-fix Python
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

# ---------- chaos ----------
chaos: ## Inject a scenario: make chaos S=S1 … S9 | reset
	@test -n "$(S)" || { echo "usage: make chaos S=S1 (S1…S9 or reset)"; exit 2; }
	./scripts/chaos.sh $(S)

verify-chaos: $(BIN)/.installed ## Phase 1 acceptance: each fault moves its metric in Prometheus
	$(BIN)/python scripts/verify_chaos.py

verify-telemetry: $(BIN)/.installed ## Phase 2 acceptance: graph, live service metrics, WebSocket
	$(BIN)/python scripts/verify_telemetry.py

verify-incidents: $(BIN)/.installed ## Phase 3 acceptance: S9 -> 0 incidents, S5 -> 1 (root inventory)
	$(BIN)/python scripts/verify_incidents.py

verify-rca: $(BIN)/.installed ## Phase 4 acceptance: S5/S3/S1 -> correct root + category (S="S5 S3" to pick)
	$(BIN)/python scripts/verify_rca.py $(S)

verify-remediation: $(BIN)/.installed ## Phase 5 acceptance: auto restart, approved rollback, audit chain (S="R1 R3" to pick)
	$(BIN)/python scripts/verify_remediation.py $(S)

verify-healing: $(BIN)/.installed ## Phase 6 acceptance: S8 restart->rollback, S1 twice "Seen before", report (S="V1" to pick)
	$(BIN)/python scripts/verify_healing.py $(S)

e2e: $(BIN)/.installed $(DASH)/node_modules/.installed ## Playwright e2e in the official image against :3000 (SENTINEL_E2E_S1=1 adds the full S1 run; ARGS=...)
	$(BIN)/python scripts/run_e2e.py $(ARGS)

# ---------- later phases ----------
eval: ## Run the evaluation harness (Phase 10)
	@echo "make eval arrives in Phase 10."; exit 1

deploy: ## Deploy to the cloud VM (Phase 11)
	@echo "make deploy arrives in Phase 11."; exit 1

demo: ## Reset, start load, wait for baseline, print scenario order (Phase 12)
	@echo "make demo arrives in Phase 12."; exit 1
