# MenuDesk developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

## Run the full test suite.
test:
	$(PYTHON) -m unittest discover -s tests -v

## Create a throwaway demo database and show dashboard + report.
demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m menudesk --db demo.db seed-demo
	$(PYTHON) -m menudesk --db demo.db report
	$(PYTHON) -m menudesk --db demo.db alerts

## Serve the Hebrew RTL web UI on 127.0.0.1:8000.
## Requires MENUDESK_TOKEN in the environment.
serve:
	$(PYTHON) -m menudesk --db menudesk.db serve --host 127.0.0.1 --port 8000

## Remove local databases and bytecode caches.
clean:
	rm -f demo.db* menudesk.db*
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
