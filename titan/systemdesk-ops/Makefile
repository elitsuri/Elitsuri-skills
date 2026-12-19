# SystemDesk Ops — פקודות פיתוח ותפעול
# Python 3.11+ stdlib בלבד; אין התקנת תלויות.
PYTHON ?= python3
DB ?= systemdesk.db
HOST ?= 127.0.0.1
PORT ?= 8000
export PYTHONPATH := src

.PHONY: help test compile init demo dashboard report due alerts serve backup export clean

help: ## הצגת הפקודות
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*## /\t/'

test: ## הרצת כל הבדיקות (unittest, דטרמיניסטי)
	$(PYTHON) -m unittest discover -s tests -v

compile: ## בדיקת תחביר של כל הקוד והבדיקות
	$(PYTHON) -m compileall -q src tests

init: ## אתחול מסד נתונים (DB=systemdesk.db)
	$(PYTHON) -m systemdesk --db $(DB) init

demo: ## טעינת נתוני דמו מסומנים
	$(PYTHON) -m systemdesk --db $(DB) seed-demo

dashboard: ## הדפסת דשבורד JSON
	$(PYTHON) -m systemdesk --db $(DB) dashboard

report: ## כתיבת דוח KPI ל-report.md
	$(PYTHON) -m systemdesk --db $(DB) report --out report.md

due: ## פולואפים שמגיע מועדם
	$(PYTHON) -m systemdesk --db $(DB) due

alerts: ## התראות אוטומציה
	$(PYTHON) -m systemdesk --db $(DB) alerts

serve: ## שרת מקומי (HOST=127.0.0.1 PORT=8000)
	$(PYTHON) -m systemdesk --db $(DB) serve --host $(HOST) --port $(PORT)

backup: ## גיבוי DB מתויג בזמן לתיקיית backups/
	mkdir -p backups
	$(PYTHON) -m systemdesk --db $(DB) backup backups/systemdesk-$$(date +%Y%m%d-%H%M%S).db

export: ## ייצוא JSON ל-export.json
	$(PYTHON) -m systemdesk --db $(DB) export --out export.json

clean: ## ניקוי מטמון Python בלבד (לא מוחק DB/גיבויים)
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
