PYTHON ?= python

.PHONY: up down logs status test frontend-build frontend-check

up:
	docker compose up --build --wait --wait-timeout 60

down:
	docker compose down

logs:
	docker compose logs rss

status:
	docker compose ps --all

test:
	$(PYTHON) -m pip check
	$(PYTHON) scripts/check_prerequisites.py
	$(PYTHON) -m pytest -q

frontend-build:
	npm --prefix frontend run build

frontend-check:
	RSS_PYTHON="$(PYTHON)" npm --prefix frontend run schema:check
	npm --prefix frontend run typecheck
	npm --prefix frontend run lint
	npm --prefix frontend run lint:boundaries
	npm --prefix frontend run test:boundaries
	npm --prefix frontend run test:transport
	$(MAKE) frontend-build
