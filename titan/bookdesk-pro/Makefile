# BookDesk Pro developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite (unit + CLI integration).
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m bookdesk --db demo.db init
	$(PYTHON) -m bookdesk --db demo.db seed-demo
	$(PYTHON) -m bookdesk --db demo.db dashboard
	$(PYTHON) -m bookdesk --db demo.db bookings

## Serve the local web UI on 127.0.0.1:8000.
## Requires BOOKDESK_TOKEN in the environment, e.g.:
##   BOOKDESK_TOKEN=$$(python3 -c "import secrets; print(secrets.token_urlsafe(32))") make serve
serve:
	$(PYTHON) -m bookdesk --db bookdesk.db serve --host 127.0.0.1 --port 8000

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f bookdesk.db bookdesk.db-journal bookdesk.db-wal bookdesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
