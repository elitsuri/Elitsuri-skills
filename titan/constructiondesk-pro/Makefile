.PHONY: test run demo clean

test:
	python -m pytest -q

run:
	PYTHONPATH=src python -c "from constructiondesk.cli import main_entry; main_entry()" --db constructiondesk.db serve --host 127.0.0.1 --port 8765

demo:
	PYTHONPATH=src python -c "from constructiondesk.cli import main_entry; main_entry()" --db demo.db init
	PYTHONPATH=src python -c "from constructiondesk.cli import main_entry; main_entry()" --db demo.db demo
	PYTHONPATH=src python -c "from constructiondesk.cli import main_entry; main_entry()" --db demo.db report dashboard

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
	rm -rf build dist *.egg-info src/*.egg-info
