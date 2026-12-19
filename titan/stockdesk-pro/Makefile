PYTHON ?= python3
export PYTHONPATH := src

.PHONY: help test demo serve install clean

help:
	@echo "make test    — הרצת כל הבדיקות"
	@echo "make demo    — יצירת מסד דמו והדפסת דשבורד"
	@echo "make serve   — שרת מקומי על http://127.0.0.1:8000"
	@echo "make install — התקנת החבילה (פקודת stockdesk)"

test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) -m stockdesk --db demo.db init
	$(PYTHON) -m stockdesk --db demo.db seed-demo
	$(PYTHON) -m stockdesk --db demo.db dashboard

serve:
	$(PYTHON) -m stockdesk --db stockdesk.db serve --host 127.0.0.1 --port 8000

install:
	$(PYTHON) -m pip install .

clean:
	rm -rf build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
