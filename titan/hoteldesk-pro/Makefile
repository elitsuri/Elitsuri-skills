PYTHON ?= python3
DB ?= hoteldesk.db

.PHONY: test run demo serve

# Requires pytest: pip install ".[dev]"
test:
	$(PYTHON) -m pytest -q

run:
	PYTHONPATH=src $(PYTHON) -m hoteldesk --db $(DB) dashboard

# If demo.db already exists, delete demo.db (and demo.db-wal/-shm) to reseed.
demo:
	PYTHONPATH=src $(PYTHON) -m hoteldesk --db demo.db demo
	PYTHONPATH=src $(PYTHON) -m hoteldesk --db demo.db dashboard

serve:
	PYTHONPATH=src $(PYTHON) -m hoteldesk --db $(DB) serve
