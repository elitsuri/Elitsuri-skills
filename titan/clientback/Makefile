# ClientBack developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite.
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m clientback --db demo.db init
	$(PYTHON) -m clientback --db demo.db seed-demo
	$(PYTHON) -m clientback --db demo.db dashboard
	$(PYTHON) -m clientback --db demo.db due

## Serve the local web UI on 127.0.0.1:8000.
## Requires CLIENTBACK_TOKEN in the environment (16+ characters).
serve:
	$(PYTHON) -m clientback --db clientback.db serve --host 127.0.0.1 --port 8000

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f clientback.db clientback.db-journal clientback.db-wal clientback.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
