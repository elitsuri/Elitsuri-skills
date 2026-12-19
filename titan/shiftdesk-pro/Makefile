# ShiftDesk Pro developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite (unit + CLI integration).
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database with fictional seed data and show it.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m shiftdesk --db demo.db init
	$(PYTHON) -m shiftdesk --db demo.db seed-demo
	$(PYTHON) -m shiftdesk --db demo.db dashboard
	$(PYTHON) -m shiftdesk --db demo.db employee list

## Serve the local web UI on 127.0.0.1:8000.
## Requires SHIFT_DESK_TOKEN in the environment, e.g.:
##   SHIFT_DESK_TOKEN=<a long random value> make serve
serve:
	$(PYTHON) -m shiftdesk --db shiftdesk.db serve --host 127.0.0.1 --port 8000

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f shiftdesk.db shiftdesk.db-journal shiftdesk.db-wal shiftdesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
