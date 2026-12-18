# שורת הגנה לגוף כל משימת פרסום מתוזמנת (להעתיק כמו שהיא, למלא את הפלייסהולדרים)

הפקודה הבסיסית לכל הצעדים:
`LEDGER="python3 ~/workspace/custom-skills/social_publishing_recurring_limits/scripts/publish_ledger.py --ledger {{ledger_path}}"`

לפני כל ניסיון פרסום לחשבון {{account}} הרץ:
`$LEDGER check --account {{account}} --date {{today_asia_jerusalem}}`
אם התוצאה BLOCK — אל תפרסם, אל תכין פריט חלופי לאותו חלון, ואל תדווח שוב אם כבר דווח היום. סיים בשקט עם סיבת החסימה.
אם ALLOW — פרסם קודם את הפריט הראשון בתור (next), בדוק בחשבון שהוא לא כבר פורסם, ומיד אחרי פרסום מוצלח רשום:
`$LEDGER record-published --account {{account}} --date {{today_asia_jerusalem}} --id {{item_id}} --kind {{post_reel_story}} --at {{iso_time}} --link {{link}}`
אם הפרסום נכשל ב-429 / מגבלה יומית:
`$LEDGER record-stop --account {{account}} --date {{today_asia_jerusalem}} --kind limit --at {{iso_time}} --note "HTTP 429"`
ואז שים את הפריט בראש התור למחר (גם אם כבר בתור):
`$LEDGER queue-add --account {{account}} --id {{item_id}} --kind {{post_reel_story}} --title "{{title}}" --at {{iso_time}} --front`
דווח לבעלים פעם אחת בלבד מה ממתין ומתי ייצא, ואז:
`$LEDGER mark-reported --account {{account}} --date {{today_asia_jerusalem}}`
אם החשבון לא מחובר:
`$LEDGER record-stop --account {{account}} --date {{today_asia_jerusalem}} --kind disconnected --at {{iso_time}}`
שלח לבעלים את מסלול החיבור פעם אחת, סמן `mark-reported` כנ"ל, ואל תנסה שוב עד בדיקה טרייה שמראה את החשבון המדויק מחובר.
