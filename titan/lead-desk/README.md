# LeadDesk — ניהול לידים מקומי ל-System Business

כלי CLI בפייתון (stdlib בלבד) שנבנה בניסוי TITAN אמיתי בידי צוות של 10 סוכנים:
ציון ליד, רשימת "מי צריך פולואפ", טיוטות הודעות בעברית וסטטיסטיקה כנה.
הכלי לא שולח הודעות ולא ניגש לרשת — כל פנייה נעשית בידי אדם.

## הרצה
```bash
PYTHONPATH=src python3 -m lead_desk.cli --db leads.json add --name "עסק לדוגמה" --business-type "מספרה" --interest 80
PYTHONPATH=src python3 -m lead_desk.cli --db leads.json due
PYTHONPATH=src python3 -m lead_desk.cli --db leads.json message --name "עסק לדוגמה"
PYTHONPATH=src python3 -m lead_desk.cli --db leads.json stats
```

## בדיקות
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## כללי עצירה
ליד בסטטוס do_not_contact/won/lost לא יופיע בפולואפ ולא תיווצר לו הודעה.
אחרי 3 פולואפים בלי מענה — עוצרים. קובץ JSON פגום עוצר את הכלי (fail-closed), לא מאפס נתונים.

מסמכים: docs/PRD.md, docs/ARCHITECTURE.md, docs/SECURITY.md, docs/REVIEW.md, docs/MEETING.md
