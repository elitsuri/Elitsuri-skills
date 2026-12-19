# SystemDesk Ops — מפרט מחייב לצוות (TITAN, 2026-12-18)

מוצר: מערכת הפעלה עסקית מקומית ל-System Business. Python 3.11+ stdlib בלבד, SQLite.
אין שליחת הודעות, אין רשת חיצונית, אין פרטים אישיים, אין הבטחות הכנסה. נתוני דמו מסומנים כדמו.
כל הכספים ILS (float>=0), תאריכים ISO-8601 string, now פרמטר אופציונלי (datetime) לבדיקות דטרמיניסטיות.

## טבלאות ושדות (domain.TABLES)
- leads: id,name*,business_type,track(business|student),source,status(new|contacted|qualified|proposal|negotiation|won|lost|do_not_contact),interest(0-100),budget_ils,last_contact_at,followups(int>=0),next_followup_at,notes,created_at,updated_at
- clients: id,name*,track,status(active|paused|churned),monthly_value_ils,started_at,notes,created_at,updated_at
- projects: id,client_id,title*,status(discovery|build|review|live|maintenance|done|cancelled),value_ils,due_at,progress(0-100),created_at,updated_at
- tasks: id,title*,project_id,assignee,status(todo|doing|blocked|done),priority(low|normal|high|critical),due_at,created_at,updated_at
- quotes: id,client_id,lead_id,title*,amount_ils,status(draft|sent|accepted|rejected|expired),valid_until,probability(0-100),created_at,updated_at
- payments: id,client_id,quote_id,amount_ils,status(pending|paid|overdue|refunded|cancelled),due_at,paid_at,method,created_at,updated_at
- automations: id,name*,client_id,platform,status(active|paused|failed),last_run_at,last_success_at,expected_interval_hours(>0),sla_hours(>0),created_at,updated_at
- automation_runs: id,automation_id*,status(success|failed|running),started_at,finished_at,error,created_at,updated_at
- content_items: id,title*,channel,status(idea|draft|review|scheduled|published),scheduled_at,published_at,leads_generated(int>=0),created_at,updated_at
- tutoring_sessions: id,student_alias*,subject*,status(scheduled|done|cancelled|no_show),starts_at*,duration_min(int>0),price_ils,paid(0|1),created_at,updated_at
- audit_log: id,table_name,record_id,action,at,details (קריאה בלבד ללקוח)

## API מחייב
- errors.ValidationError(ValueError), NotFoundError(KeyError)
- domain.TABLES: dict[str,dict] עם fields/statuses/required/numeric/int_fields; domain.validate(table,data,partial=False)->dict נקי (זורק ValidationError; דוחה שדות לא מוכרים, bool כמספר, NaN/inf, סטטוס לא תקין, ערכים שליליים היכן שאסור); domain.parse_dt(s)->datetime|None (תומך Z)
- store.Store(path): __init__ יוצר סכמה; add(table,data)->dict; get(table,id)->dict (NotFoundError); list(table,filters=None,limit=None)->list[dict] ממוין id; update(table,id,data)->dict; delete(table,id)->bool; count(table)->int; all_data()->dict[str,list]; export_json()->str; import_json(text,replace=False)->dict ספירות; backup(dest)->str; close(); context manager. כל כתיבה רושמת audit_log. audit_log לא ניתן לכתיבה ישירה. SQLite עם WAL, foreign_keys, פרמטרים בלבד (בלי f-string SQL על קלט).
- pipeline.lead_score(lead,now=None)->int 0-100 (do_not_contact/lost=0); due_followups(leads,now=None)->list (ממוין ציון יורד, עוצר אחרי 3 פולואפים, לא won/lost/do_not_contact, רק next_followup_at עבר או אין last_contact); pipeline_forecast(quotes,now=None)->dict{weighted_ils,open_ils,count_by_status}; conversion_stats(leads)->dict{total,by_status,win_rate}; next_action(lead,now=None)->str עברית
- finance.finance_summary(payments,clients,quotes,now=None)->dict{paid_total,pending_total,overdue_total,mrr,arr,collection_rate,accepted_quotes_total,active_clients}; overdue_payments(payments,now=None)->list; monthly_series(payments)->list[dict{month,paid_ils,count}]
- ops.project_health(projects,tasks,now=None)->list[dict{id,title,health(green|yellow|red),reasons,open_tasks,blocked_tasks}]; automation_alerts(automations,runs,now=None)->list[dict{automation_id,name,severity,reason}]; content_calendar(items)->dict status->count + upcoming; tutoring_summary(sessions)->dict{total,done,revenue_ils,unpaid_ils,no_show_rate}; schedule_conflicts(sessions)->list[tuple/list של זוגות id חופפים]; task_board(tasks)->dict status->list
- reports.dashboard_dict(data,now=None)->dict (משתמש במנועים); reports.kpi_report(data,now=None)->str Markdown עברית עם מספרים אמיתיים מהנתונים בלבד, כולל אזהרה שזה לא ייעוץ מס/חשבונאות
- io_csv.export_csv(rows)->str; io_csv.import_csv(text,table)->list[dict] (המרת טיפוסים + validate)
- web.create_server(db_path,host="127.0.0.1",port=0,token=None)->HTTPServer; web.serve(db_path,host,port,token=None). נתיבים: GET / (דשבורד HTML עברית RTL, escaped), GET /api/health, GET /api/dashboard, GET /api/report, GET /api/<table>, GET /api/<table>/<id>, POST /api/<table>, PATCH /api/<table>/<id>, DELETE /api/<table>/<id>. אם token מוגדר: X-Token או Authorization: Bearer, אחרת 401 (health פתוח). שגיאות JSON {error}. מגבלת גוף 1MB. כותרות אבטחה.
- cli.main(argv=None)->int. פקודות: --db PATH (ברירת מחדל systemdesk.db); init; add TABLE --json '{...}'; list TABLE; get TABLE ID; update TABLE ID --json; delete TABLE ID; dashboard; report [--out FILE]; due; alerts; export [--out]; import FILE [--replace]; backup DEST; seed-demo (נתוני דמו מסומנים); serve [--host --port --token-env]. פלט JSON בעברית? מפתחות אנגלית, הודעות עברית. קוד יציאה 0/2 בשגיאת ולידציה.

## בעלות קבצים
A core: src/systemdesk/__init__.py,errors.py,domain.py,store.py
B engines: pipeline.py,finance.py,ops.py
C interfaces: web.py,cli.py,__main__.py
D reports: reports.py,io_csv.py,examples/demo-data.json
E QA: tests/test_core.py,test_engines.py,test_web_cli.py (לפחות 60 בדיקות)
F docs/devops: README.md,pyproject.toml,.gitignore,Makefile,Dockerfile,.github/workflows/ci.yml,docs/PRD.md,docs/ARCHITECTURE.md,docs/SECURITY.md,docs/USER_GUIDE.md
אסור לגעת בקבצים של אחרים. בלי פרטים אישיים (לא שם אמיתי/מייל/טלפון).
