# ProfitDesk developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	$(PYTHON) -m profitdesk --db demo.db init
	$(PYTHON) -m profitdesk --db demo.db seed-demo
	$(PYTHON) -m profitdesk --db demo.db dashboard
	$(PYTHON) -m profitdesk --db demo.db report

# Requires PROFITDESK_TOKEN in the environment (16+ characters).
serve:
	$(PYTHON) -m profitdesk --db profitdesk.db serve --host 127.0.0.1 --port 8000

clean:
	rm -f demo.db demo.db-journal demo.db-wal demo.db-shm
	rm -f profitdesk.db profitdesk.db-journal profitdesk.db-wal profitdesk.db-shm
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
