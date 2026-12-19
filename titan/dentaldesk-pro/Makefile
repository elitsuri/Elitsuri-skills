.PHONY: test demo serve clean

test:
	python -m pytest -q

demo:
	PYTHONPATH=src python -c "from dentaldesk.cli import main_entry; main_entry()" demo

serve:
	PYTHONPATH=src python -c "from dentaldesk.cli import main_entry; main_entry()" serve --host 127.0.0.1 --port 8765

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info src/*.egg-info
