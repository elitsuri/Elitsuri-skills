# GymDesk Pro developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite (unit + CLI integration).
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m gymdesk --db demo.db init
	$(PYTHON) -m gymdesk --db demo.db demo
	$(PYTHON) -m gymdesk --db demo.db dashboard
	$(PYTHON) -m gymdesk --db demo.db member-list
	$(PYTHON) -m gymdesk --db demo.db utilization

## Serve the local web UI on 127.0.0.1:8765.
## Set GYMDESK_TOKEN in the environment, or (loopback only) one is
## generated and printed once to stderr, e.g.:
##   GYMDESK_TOKEN=<your-token> make serve
serve:
	$(PYTHON) -m gymdesk --db gymdesk.db serve --host 127.0.0.1 --port 8765

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f gymdesk.db gymdesk.db-journal gymdesk.db-wal gymdesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
