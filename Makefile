# Sentinel. Run `make help` for targets. Recipes assume bash on Linux / WSL2.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

COMPOSE := docker compose
VENV := .venv
BIN := $(VENV)/bin
DASH := dashboard
PYPINS := --python-version 3.12

.PHONY: help install lock check-node up down reset logs ps test test-py test-ui lint lint-py lint-ui fmt \
	    demo chaos eval deploy

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | \
	    awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-9s\033[0m %s\n", $$1, $$2}'

# ---------- setup ----------
.env:
	@./scripts/init_env.sh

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

lock: $(BIN)/.installed ## Re-pin Python dependencies from the *.in files
	$(BIN)/uv pip compile -q $(PYPINS) sentinel_brain/requirements.in -o sentinel_brain/requirements.lock
	$(BIN)/uv pip compile -q $(PYPINS) sentinel_executor/requirements.in -o sentinel_executor/requirements.lock
	$(BIN)/uv pip compile -q $(PYPINS) requirements-dev.in \
	    -c sentinel_brain/requirements.lock -c sentinel_executor/requirements.lock -o requirements-dev.lock

# ---------- stack ----------
up: .env ## Build and start the stack, wait until healthy
	$(COMPOSE) up -d --build --wait
	@$(COMPOSE) ps

down: ## Stop the stack (keeps data)
	$(COMPOSE) down --remove-orphans

reset: .env ## Wipe all state and start clean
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

# ---------- later phases ----------
chaos: ## Inject a scenario: make chaos S=S1 (Phase 1)
	@echo "make chaos arrives in Phase 1."; exit 1

eval: ## Run the evaluation harness (Phase 10)
	@echo "make eval arrives in Phase 10."; exit 1

deploy: ## Deploy to the cloud VM (Phase 11)
	@echo "make deploy arrives in Phase 11."; exit 1

demo: ## Reset, start load, wait for baseline, print scenario order (Phase 12)
	@echo "make demo arrives in Phase 12."; exit 1
