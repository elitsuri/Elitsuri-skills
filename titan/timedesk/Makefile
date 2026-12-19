# TimeDesk developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite (unit + CLI + web integration).
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m timedesk --db demo.db init
	$(PYTHON) -m timedesk --db demo.db seed-demo
	$(PYTHON) -m timedesk --db demo.db dashboard
	$(PYTHON) -m timedesk --db demo.db report --client 1 --month $$(date +%Y-%m)

## Serve the local web UI on 127.0.0.1:8000.
## Requires TIMEDESK_TOKEN in the environment (16+ characters).
serve:
	$(PYTHON) -m timedesk --db timedesk.db serve --host 127.0.0.1 --port 8000

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f timedesk.db timedesk.db-journal timedesk.db-wal timedesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
