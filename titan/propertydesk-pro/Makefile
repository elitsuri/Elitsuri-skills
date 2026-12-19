# PropertyDesk Pro developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite (unit + CLI integration).
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m propertydesk --db demo.db init
	$(PYTHON) -m propertydesk --db demo.db demo
	$(PYTHON) -m propertydesk --db demo.db dashboard --as-of 2026-04-15
	$(PYTHON) -m propertydesk --db demo.db arrears --as-of 2026-04-15
	$(PYTHON) -m propertydesk --db demo.db property-list

## Serve the local web UI on 127.0.0.1:8765.
## Set PROPERTYDESK_TOKEN in the environment, or (loopback only) one is
## generated and printed once to stderr, e.g.:
##   PROPERTYDESK_TOKEN='<paste-generated-token-here>' make serve
serve:
	$(PYTHON) -m propertydesk --db propertydesk.db serve --host 127.0.0.1 --port 8765

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f propertydesk.db propertydesk.db-journal propertydesk.db-wal propertydesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
