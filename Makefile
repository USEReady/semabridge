.PHONY: test gates build-ui bundle-ui wheel serve dev-api dev-ui run run-frontend smoke check-migrations

PYTHON ?= .venv/bin/python
PYTEST ?= PYTHONPATH=src .venv/bin/pytest

gates:
	$(PYTEST) tests/architectural

test:
	$(PYTEST) tests

build-ui:
	npm --prefix frontend run build

bundle-ui: build-ui
	rm -rf src/semabridge/_ui
	mkdir -p src/semabridge/_ui
	cp -R frontend/dist/* src/semabridge/_ui/

wheel: bundle-ui
	$(PYTHON) -m pip wheel --no-deps -w dist .

check-migrations:
	PYTHONPATH=src $(PYTHON) Scripts/check_migrations.py

# Local development only: explicit dev auth (the Docker image defaults to SEMABRIDGE_ENV=production,
# where dev auth is off and `docker run` needs -e SEMABRIDGE_ENCRYPTION_KEY=<fernet key>
# and -e SEMABRIDGE_JWT_SECRET=<secret>, plus -e SEMABRIDGE_DATABASE_URL for a shared Postgres).
serve:
	SEMABRIDGE_DEV_AUTH=1 PYTHONPATH=src $(PYTHON) -m semabridge.cli.app serve --host 127.0.0.1 --port 8002

dev-api:
	SEMABRIDGE_DEV_AUTH=1 PYTHONPATH=src $(PYTHON) -m uvicorn semabridge.api.app:create_app --factory --reload --port 8002

dev-ui:
	npm --prefix frontend run dev

run: dev-api

run-frontend: dev-ui
