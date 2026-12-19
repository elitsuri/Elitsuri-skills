# PharmacyDesk Pro - developer tasks
# Price: $49. License: MIT, TITAN Software Labs.

PYTHON ?= python3
export PYTHONPATH := src

.PHONY: help install test demo run clean

help:
	@echo "Targets:"
	@echo "  install  Install the package in editable mode"
	@echo "  test     Run the full test suite (unittest discovery)"
	@echo "  demo     Create a demo database and show the dashboard"
	@echo "  run      Start the local web interface on port 8771"
	@echo "  clean    Remove caches and build artifacts"

install:
	$(PYTHON) -m pip install -e .

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) -m pharmacydesk --db pharmacydesk-demo.db init
	$(PYTHON) -m pharmacydesk --db pharmacydesk-demo.db demo
	$(PYTHON) -m pharmacydesk --db pharmacydesk-demo.db dashboard

run:
	$(PYTHON) -m pharmacydesk --db pharmacydesk.db serve --host 127.0.0.1 --port 8771

clean:
	rm -rf build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	find . -name '*.pyc' -delete
