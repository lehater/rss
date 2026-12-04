PYTHON ?= python

.PHONY: up down logs status test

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
