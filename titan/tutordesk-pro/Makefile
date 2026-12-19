PYTHON ?= python3
DB ?= tutordesk.db

.PHONY: help install test run demo dashboard serve docker clean

help:
	@echo "make install   - editable install (no dependencies)"
	@echo "make test      - run unittest suite (no network)"
	@echo "make demo      - seed marked demo data into $(DB)"
	@echo "make dashboard - print Hebrew dashboard for $(DB)"
	@echo "make serve     - local web UI on 127.0.0.1:8000"
	@echo "make docker    - build Docker image tutordesk-pro"
	@echo "make clean     - remove caches (never touches *.db)"

install:
	$(PYTHON) -m pip install -e .

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

demo:
	PYTHONPATH=src $(PYTHON) -m tutordesk --db $(DB) seed-demo

dashboard:
	PYTHONPATH=src $(PYTHON) -m tutordesk --db $(DB) dashboard

run: dashboard

serve:
	PYTHONPATH=src $(PYTHON) -m tutordesk --db $(DB) serve --host 127.0.0.1 --port 8000

docker:
	docker build -t tutordesk-pro .

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info src/*.egg-info
