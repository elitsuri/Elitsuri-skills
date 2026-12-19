"""שגיאות StockDesk Pro — היררכיית חריגים אחת, הודעות בעברית.

כל שגיאה צפויה במערכת (ולידציה, רשומה חסרה, קונפליקט, מלאי חסר)
יורשת מ־``StockDeskError`` כדי שה־CLI והווב יוכלו לתפוס אותה במקום
אחד ולהציג הודעה ידידותית בלי traceback.
"""


class StockDeskError(Exception):
    """שגיאת בסיס לכל שגיאות StockDesk Pro הצפויות."""


class ValidationError(StockDeskError):
    """קלט לא תקין: שדה חסר, טיפוס שגוי, ערך מחוץ לטווח וכדומה."""


class NotFoundError(StockDeskError):
    """הרשומה המבוקשת (מוצר, ספק, הזמנת רכש) לא קיימת."""


class ConflictError(StockDeskError):
    """קונפליקט עם מצב קיים: כפילות ייחודית או מעבר סטטוס אסור."""


class InsufficientStockError(StockDeskError):
    """הפעולה הייתה מורידה את המלאי מתחת לאפס ולכן נדחתה בלי כתיבה."""
