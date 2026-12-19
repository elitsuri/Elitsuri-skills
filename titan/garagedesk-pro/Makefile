PYTHON ?= python3
DB ?= garagedesk.db
PORT ?= 8765

.PHONY: help install test demo dashboard serve clean

help:
	@echo "Targets: install, test, demo, dashboard, serve, clean"

install:
	$(PYTHON) -m pip install .

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

demo:
	PYTHONPATH=src $(PYTHON) -m garagedesk --db $(DB) init
	PYTHONPATH=src $(PYTHON) -m garagedesk --db $(DB) demo
	PYTHONPATH=src $(PYTHON) -m garagedesk --db $(DB) dashboard

dashboard:
	PYTHONPATH=src $(PYTHON) -m garagedesk --db $(DB) dashboard

serve:
	PYTHONPATH=src $(PYTHON) -m garagedesk --db $(DB) serve --host 127.0.0.1 --port $(PORT)

clean:
	rm -rf build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
