.PHONY: test demo serve clean
PYTHON ?= python3

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

demo:
	PYTHONPATH=src $(PYTHON) -m realtydesk --db /tmp/realtydesk-demo.db seed-demo
	PYTHONPATH=src $(PYTHON) -m realtydesk --db /tmp/realtydesk-demo.db due

serve:
	PYTHONPATH=src $(PYTHON) -m realtydesk --db realtydesk.db serve

clean:
	rm -rf build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
