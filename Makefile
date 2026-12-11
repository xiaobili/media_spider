# MediaSpider developer entry points.
#
# Quick start:
#   make install   # install backend + frontend dependencies
#   make dev       # run FastAPI (:8080) and Vite (:5173) together
#
# Common overrides:
#   make dev API_PORT=18080 WEB_PORT=5174 DATA_DIR=$PWD/.dev-data
#
# `make dev` starts both processes and Ctrl-C stops both.

SHELL := /bin/bash
.DEFAULT_GOAL := help

API_HOST ?= 127.0.0.1
API_PORT ?= 8080
WEB_HOST ?= 127.0.0.1
WEB_PORT ?= 5173
# Keep local dev data separate from ./data, which belongs to the Docker
# container and may be owned by uid 10001.
DATA_DIR ?= $(CURDIR)/data-dev
VITE_API_TARGET ?= http://$(API_HOST):$(API_PORT)
VITE_EXTRA_ARGS ?=
LOG_LEVEL ?= INFO

.PHONY: help install dev check-ports backend frontend test test-backend test-frontend \
	lint typecheck build gen-api docker

help:
	@echo "MediaSpider"
	@echo ""
	@echo "  make install       Install backend (uv) and frontend (npm) dependencies"
	@echo "  make dev           Run backend + Vite together (Ctrl-C stops both)"
	@echo "  make backend       Run only FastAPI with reload"
	@echo "  make frontend      Run only Vite dev server"
	@echo "  make test          Run backend pytest + frontend Vitest"
	@echo "  make lint          Run ruff, mypy, and vue-tsc"
	@echo "  make build         Build the production frontend bundle"
	@echo "  make gen-api       Regenerate TypeScript types from the OpenAPI snapshot"
	@echo "  make docker        Build and run the production Docker image"
	@echo ""
	@echo "Variables:"
	@echo "  API_HOST=$(API_HOST)  API_PORT=$(API_PORT)"
	@echo "  WEB_HOST=$(WEB_HOST)  WEB_PORT=$(WEB_PORT)"
	@echo "  DATA_DIR=$(DATA_DIR)"
	@echo "  VITE_API_TARGET=$(VITE_API_TARGET)"
	@echo ""
	@echo "If a port is busy, override it, e.g.:"
	@echo "  make dev API_PORT=18080 WEB_PORT=5174"

install:
	cd backend && uv sync --dev
	cd frontend && npm ci

check-ports:
	@if (echo >/dev/tcp/$(API_HOST)/$(API_PORT)) >/dev/null 2>&1; then \
		echo "API port $(API_PORT) is already in use. Stop it or run: make dev API_PORT=18080 WEB_PORT=5174"; \
		exit 1; \
	fi
	@if (echo >/dev/tcp/$(WEB_HOST)/$(WEB_PORT)) >/dev/null 2>&1; then \
		echo "Web port $(WEB_PORT) is already in use. Stop it or run: make dev API_PORT=18080 WEB_PORT=5174"; \
		exit 1; \
	fi

dev: check-ports
	@echo "Backend:  http://$(API_HOST):$(API_PORT)"
	@echo "Frontend: http://$(WEB_HOST):$(WEB_PORT)"
	@echo "Ctrl-C stops both."
	@setsid $(MAKE) backend & backend=$$!; \
	setsid $(MAKE) frontend & frontend=$$!; \
	stop() { kill -- -$$backend -$$frontend 2>/dev/null; wait 2>/dev/null; }; \
	trap 'stop; exit 0' INT TERM; \
	wait -n; \
	echo "One dev process exited; stopping the other."; \
	stop; \
	exit 1

backend:
	cd backend && MEDIASPIDER_DATA_DIR="$(DATA_DIR)" MEDIASPIDER_LOG_LEVEL="$(LOG_LEVEL)" \
		uv run uvicorn app.main:app --host "$(API_HOST)" --port "$(API_PORT)" --reload

frontend:
	cd frontend && VITE_API_TARGET="$(VITE_API_TARGET)" \
		npm run dev -- --host "$(WEB_HOST)" --port "$(WEB_PORT)" $(VITE_EXTRA_ARGS)

test: test-backend test-frontend

test-backend:
	cd backend && uv run pytest

test-frontend:
	cd frontend && npm run test:run

lint:
	cd backend && uv run ruff check . && uv run mypy app
	cd frontend && npm run typecheck

typecheck:
	cd frontend && npm run typecheck

build:
	cd frontend && npm run build

gen-api:
	cd frontend && npm run gen:api

docker:
	docker compose up --build
