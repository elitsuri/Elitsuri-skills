PYTHON ?= python3
DB ?= repairdesk.db
export PYTHONPATH := src

.PHONY: help test compile demo dashboard serve clean

help:
	@echo "Targets: test, compile, demo, dashboard, serve, clean"
	@echo "Override the database with DB=path/to/file.db"

test:
	$(PYTHON) -m pytest -q

compile:
	$(PYTHON) -m compileall -q src tests

demo:
	$(PYTHON) -m repairdesk --db $(DB) init
	$(PYTHON) -m repairdesk --db $(DB) demo
	$(PYTHON) -m repairdesk --db $(DB) dashboard

dashboard:
	$(PYTHON) -m repairdesk --db $(DB) dashboard

serve:
	$(PYTHON) -m repairdesk --db $(DB) serve

clean:
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache build dist *.egg-info src/*.egg-info
