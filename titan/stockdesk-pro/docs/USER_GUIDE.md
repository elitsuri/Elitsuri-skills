# StockDesk Pro — מדריך למשתמש

<div dir="rtl">

## התחלה מהירה
```bash
python3 -m pip install -e .     # מתוך תיקיית הפרויקט
stockdesk init                  # יצירת מסד נתונים
stockdesk seed-demo             # נתוני דמו מסומנים (אופציונלי)
stockdesk serve                 # ממשק ווב: http://127.0.0.1:8000
```
בלי התקנה: `PYTHONPATH=src python3 -m stockdesk --db stockdesk.db low-stock`
הדגל `--db` בא לפני שם הפקודה.

> כל סכום כסף הוא מספר שלם של **אגורות**: `18000` = 180.00 ₪.

## עבודה יומיומית
```bash
# ספק ומוצר
stockdesk add-supplier --json '{"name":"דמו — ספק א","lead_time_days":5}'
stockdesk add-product  --json '{"sku":"DEMO-001","name":"דמו — מוצר א","supplier_id":1,"cost_agorot":1200,"price_agorot":2500,"reorder_point":10,"reorder_qty":50}'

# הזמנת רכש: יצירה -> שליחה (ידנית לספק) -> קליטה
stockdesk create-po --json '{"supplier_id":1,"items":[{"product_id":1,"qty_ordered":50,"unit_cost_agorot":1200}]}'
stockdesk po-doc 1 --out po-1.md     # מסמך להדפסה/שליחה ידנית
stockdesk send-po 1
stockdesk receive-po 1               # קליטה מלאה; חלקית: --json '{"1":20}'

# מכירה וספירה
stockdesk sale   --product 1 --qty 3
stockdesk adjust --product 1 --to 40 --note "ספירת מדף"

# מה צריך להזמין ומה שווה המלאי
stockdesk low-stock
stockdesk reorder-plan
stockdesk valuation
stockdesk dead-stock --days 90
stockdesk dashboard --out dashboard.md
```

## CSV
```bash
stockdesk export products --out products.csv
stockdesk import products products.csv   # upsert לפי SKU, שורות שגויות מדווחות
stockdesk export suppliers --out suppliers.csv
stockdesk import suppliers suppliers.csv
```

## שאלות נפוצות
- **למה אי אפשר למכור יותר ממה שיש?** כדי שהמלאי לא ישקר. אם הספירה
  שגויה, תקנו עם `adjust` (נרשם כספירה, עם עקבות).
- **איפה הנתונים?** בקובץ `stockdesk.db` (או מה שנתתם ב-`--db`).
  גיבוי = העתקת הקובץ כשהשרת כבוי.
- **אפשר לפתוח מהטלפון ברשת הביתית?** כן, אבל רק עם טוקן:
  `stockdesk serve --host 0.0.0.0 --port 8000` יידחה בלי טוקן;
  הגדירו `STOCKDESK_TOKEN` (וגם `STOCKDESK_ALLOWED_HOSTS` עם כתובת
  המחשב) והיכנסו פעם אחת עם `?token=` + הטוקן — אחר כך הדפדפן
  ממשיך עם cookie. אל תחשפו לאינטרנט.
- **המערכת שולחת הזמנה לספק?** לא. היא מכינה מסמך; אתם שולחים.

</div>
