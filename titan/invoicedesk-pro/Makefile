# InvoiceDesk Pro developer shortcuts.  No third-party tools required.
PYTHON ?= python3
DB ?= invoicedesk.db
HOST ?= 127.0.0.1
PORT ?= 8000
export PYTHONPATH := src

.PHONY: test compile demo serve clean

test:
	$(PYTHON) -m unittest discover -s tests -v

compile:
	$(PYTHON) -m compileall -q src tests

demo:
	$(PYTHON) -m invoicedesk --db demo.db seed-demo
	$(PYTHON) -m invoicedesk --db demo.db dashboard
	$(PYTHON) -m invoicedesk --db demo.db report aging

serve:
	@if [ -z "$$INVOICEDESK_TOKEN" ]; then \
		echo "Error: set INVOICEDESK_TOKEN (at least 16 characters) first."; \
		exit 2; \
	fi
	$(PYTHON) -m invoicedesk --db $(DB) serve --host $(HOST) --port $(PORT)

clean:
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info src/*.egg-info
