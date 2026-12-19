# QuoteDesk developer shortcuts. No third-party tools required.
PYTHON ?= python3
export PYTHONPATH := src:tests

.PHONY: test demo serve clean

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	rm -f demo.db
	$(PYTHON) -m quotedesk --db demo.db init
	$(PYTHON) -m quotedesk --db demo.db seed-demo
	$(PYTHON) -m quotedesk --db demo.db dashboard
	$(PYTHON) -m quotedesk --db demo.db due-reminders --days 7

# Requires QUOTEDESK_TOKEN in the environment (16+ characters).
serve:
	$(PYTHON) -m quotedesk --db quotedesk.db serve --host 127.0.0.1 --port 8000

clean:
	rm -f demo.db quotedesk.db
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
