PYTHON ?= python3
DB ?= salon.db
PORT ?= 8765

.PHONY: test install demo serve

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

install:
	$(PYTHON) -m pip install .

demo:
	PYTHONPATH=src $(PYTHON) -m salondesk --db $(DB) demo
	PYTHONPATH=src $(PYTHON) -m salondesk --db $(DB) dashboard

serve:
	PYTHONPATH=src $(PYTHON) -m salondesk --db $(DB) serve --host 127.0.0.1 --port $(PORT)
