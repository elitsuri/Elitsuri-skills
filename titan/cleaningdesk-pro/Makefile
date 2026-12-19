.PHONY: test demo serve

test:
	PYTHONPATH=src python3 -m unittest discover -s tests -v

demo:
	PYTHONPATH=src python3 -m cleaningdesk --db demo.db demo
	PYTHONPATH=src python3 -m cleaningdesk --db demo.db dashboard

serve:
	PYTHONPATH=src python3 -m cleaningdesk --db cleaningdesk.db serve
