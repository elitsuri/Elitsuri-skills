# LeadDesk — מדריך שחרור (Release)

פרויקט פייתון מבוסס ספרייה סטנדרטית בלבד (stdlib), ללא תלויות חיצוניות.
מבנה הפרויקט: `src layout` — הקוד תחת `src/lead_desk/`, הבדיקות תחת `tests/`.

## דרישות

- Python 3.11 ומעלה (ה־CI מריץ 3.12).

## איך מריצים בדיקות

מהשורש של הפרויקט:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

ב־Windows (PowerShell):

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

כל הבדיקות חייבות לעבור (`OK`) לפני שחרור. אותו פקוד בדיוק רץ ב־CI
(`.github/workflows/ci.yml`) על כל `push` ו־`pull_request`.

## איך מתקינים

התקנה רגילה:

```bash
pip install .
```

התקנה למצב פיתוח (שינויים בקוד משתקפים מיד, בלי להתקין מחדש):

```bash
pip install -e .
```

לאחר ההתקנה זמינה פקודת הקונסולה:

```bash
lead-desk --help
```

אפשר גם להריץ בלי התקנה, ישירות מהקוד:

```bash
PYTHONPATH=src python -m lead_desk.cli --help
```

> הערה: אין צורך ב־`pip install -r requirements.txt` — אין תלויות חיצוניות.

## צ'ק־ליסט שחרור

- [ ] כל הבדיקות עוברות מקומית: `PYTHONPATH=src python -m unittest discover -s tests -v`
- [ ] ה־CI ירוק על ה־commit האחרון (Python 3.12).
- [ ] עודכן מספר הגרסה ב־`pyproject.toml` (`[project] version`) לפי SemVer:
      תיקון באג = patch, פיצ'ר תואם לאחור = minor, שינוי שובר = major.
- [ ] עודכן תיעוד רלוונטי (`README`, `docs/`) אם השתנה ממשק או התנהגות.
- [ ] אין סודות, מפתחות, סיסמאות או פרטים אישיים בקוד, בתיעוד או בהיסטוריית ה־git.
- [ ] אין קבצי נתונים מקומיים / קבצים זמניים ב־commit (בדוק `git status`).
- [ ] נבדקה התקנה נקייה: `pip install .` בסביבה וירטואלית חדשה, ו־`lead-desk --help` עובד.
- [ ] נוצר תג גרסה: `git tag vX.Y.Z` ונדחף למאגר (`git push origin vX.Y.Z`).
- [ ] נכתבו הערות שחרור קצרות: מה השתנה, מה נשבר (אם בכלל), ואיך משדרגים.
