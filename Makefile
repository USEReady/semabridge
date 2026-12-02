.PHONY: test gates build-ui bundle-ui wheel dev-api dev-ui smoke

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

dev-api:
	PYTHONPATH=src $(PYTHON) -m uvicorn semabridge.api.app:create_app --factory --reload --port 8002

dev-ui:
	npm --prefix frontend run dev
