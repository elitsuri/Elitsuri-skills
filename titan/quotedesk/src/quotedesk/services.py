"""Business operations on top of the store (shared by CLI and web)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .domain import (
    DEFAULT_VAT_RATE, LineItem, check_transition, clean_text, compute_totals,
    days_waiting, default_valid_until, is_expired, parse_date, parse_decimal,
    parse_money, parse_percent, parse_quantity, q2, reminder_due,
    validate_dealer_number, validate_email, validate_phone, ZERO,
)
from .errors import ValidationError
from .store import Store


class QuoteService:
    def __init__(self, store: Store):
        self.store = store

    # -- profile ---------------------------------------------------------
    def set_profile(self, **fields) -> dict:
        cleaned = {}
        if "business_name" in fields:
            cleaned["business_name"] = clean_text(
                fields["business_name"], "business name", max_len=200)
        if "dealer_number" in fields:
            cleaned["dealer_number"] = validate_dealer_number(
                fields["dealer_number"])
        if "phone" in fields:
            cleaned["phone"] = validate_phone(fields["phone"])
        if "email" in fields:
            cleaned["email"] = validate_email(fields["email"])
        if "address" in fields:
            cleaned["address"] = clean_text(fields["address"], "address",
                                            max_len=300)
        if "logo_path" in fields:
            cleaned["logo_path"] = clean_text(fields["logo_path"], "logo path",
                                              max_len=1000)
        if "number_prefix" in fields:
            prefix = clean_text(fields["number_prefix"], "number prefix",
                                required=True, max_len=10)
            from .domain import quote_number
            quote_number(prefix, 2000, 1)  # validates characters
            cleaned["number_prefix"] = prefix
        if "default_payment_terms" in fields:
            cleaned["default_payment_terms"] = clean_text(
                fields["default_payment_terms"], "payment terms", max_len=1000)
        if "default_validity_days" in fields:
            days = fields["default_validity_days"]
            if isinstance(days, str):
                if not days.strip().lstrip("-").isdigit():
                    raise ValidationError("validity days must be a whole number")
                days = int(days)
            if not isinstance(days, int) or isinstance(days, bool) \
                    or not 0 <= days <= 3650:
                raise ValidationError("validity days must be between 0 and 3650")
            cleaned["default_validity_days"] = days
        if "default_vat_rate" in fields:
            cleaned["default_vat_rate"] = str(parse_percent(
                fields["default_vat_rate"], "VAT rate"))
        return self.store.update_profile(cleaned)

    def profile(self) -> dict:
        return self.store.get_profile()

    # -- catalog ---------------------------------------------------------
    def add_catalog_item(self, name, unit_price, description="",
                         category="", unit="") -> dict:
        return self.store.add_catalog_item(
            clean_text(name, "catalog item name", required=True, max_len=200),
            parse_money(unit_price, "unit price"),
            clean_text(description, "description", max_len=500),
            clean_text(category, "category", max_len=100),
            clean_text(unit, "unit", max_len=30))

    def update_catalog_item(self, item_id, **fields) -> dict:
        cleaned = {}
        if "name" in fields:
            cleaned["name"] = clean_text(fields["name"], "name",
                                         required=True, max_len=200)
        if "unit_price" in fields:
            cleaned["unit_price"] = parse_money(fields["unit_price"],
                                                "unit price")
        for key in ("description", "category", "unit"):
            if key in fields:
                cleaned[key] = clean_text(fields[key], key, max_len=500)
        if "active" in fields:
            cleaned["active"] = 1 if fields["active"] else 0
        return self.store.update_catalog_item(item_id, cleaned)

    # -- quotes ----------------------------------------------------------
    def _resolve_items(self, specs) -> list:
        """Specs: dicts with catalog_id+quantity, or free-text fields."""
        items = []
        for spec in specs or []:
            if not isinstance(spec, dict):
                raise ValidationError("each item must be a mapping")
            if spec.get("catalog_id"):
                entry = self.store.get_catalog_item(int(spec["catalog_id"]))
                if not entry["active"]:
                    raise ValidationError(
                        f"catalog item {entry['id']} is inactive")
                items.append(LineItem.build(
                    spec.get("description") or entry["name"],
                    spec.get("quantity", 1),
                    spec.get("unit_price", entry["unit_price"]),
                    spec.get("unit", entry["unit"]),
                    catalog_id=entry["id"]))
            else:
                if "description" not in spec or "unit_price" not in spec:
                    raise ValidationError(
                        "free-text items need description and unit_price")
                items.append(LineItem.build(
                    spec["description"], spec.get("quantity", 1),
                    spec["unit_price"], spec.get("unit", "")))
        return items

    def create_quote(self, *, client_name, items, client_phone="",
                     client_email="", client_address="", issue_date=None,
                     validity_days=None, valid_until=None, payment_terms=None,
                     notes="", discount_percent=0, discount_amount=0,
                     vat_rate=None, vat_included=False,
                     status="draft") -> dict:
        profile = self.profile()
        issue = parse_date(issue_date, "issue date") if issue_date else date.today()
        if valid_until:
            until = parse_date(valid_until, "valid until")
        else:
            days = (profile["default_validity_days"] if validity_days is None
                    else validity_days)
            if isinstance(days, str):
                if not days.strip().lstrip("-").isdigit():
                    raise ValidationError("validity days must be a whole number")
                days = int(days)
            until = default_valid_until(issue, days)
        if until < issue:
            raise ValidationError("valid-until date is before the issue date")
        if status not in ("draft", "sent"):
            raise ValidationError("a new quote starts as draft or sent")
        rate = (parse_decimal(profile["default_vat_rate"], "VAT rate")
                if vat_rate is None else vat_rate)
        line_items = self._resolve_items(items)
        totals = compute_totals(line_items, discount_percent=discount_percent,
                                discount_amount=discount_amount,
                                vat_rate=rate, vat_included=vat_included)
        client = {
            "name": clean_text(client_name, "client name", required=True,
                               max_len=200),
            "phone": validate_phone(client_phone, "client phone"),
            "email": validate_email(client_email, "client email"),
            "address": clean_text(client_address, "client address",
                                  max_len=300),
        }
        terms = (profile["default_payment_terms"] if payment_terms is None
                 else clean_text(payment_terms, "payment terms", max_len=1000))
        return self.store.create_quote(
            client=client, items=line_items, totals=totals, issue_date=issue,
            valid_until=until, payment_terms=terms,
            notes=clean_text(notes, "notes", max_len=2000),
            discount_percent=parse_percent(discount_percent,
                                           "discount percent"),
            discount_amount=parse_money(discount_amount, "discount amount"),
            status=status,
            sent_date=issue if status == "sent" else None,
            prefix=profile["number_prefix"] or "QD")

    def set_status(self, quote_id, target, *, today=None) -> dict:
        quote = self.store.get_quote(quote_id)
        check_transition(quote["status"], target)
        when = today or date.today()
        sent = when if target == "sent" else quote["sent_date"]
        decided = when if target in ("approved", "rejected") else None
        return self.store.update_quote_status(
            quote["id"], target, sent_date=sent, decided_date=decided)

    def duplicate_quote(self, quote_id, *, issue_date=None) -> dict:
        quote = self.store.get_quote(quote_id)
        specs = [{"description": i["description"], "quantity": i["quantity"],
                  "unit_price": i["unit_price"], "unit": i["unit"]}
                 for i in quote["items"]]
        return self.create_quote(
            client_name=quote["client_name"], items=specs,
            client_phone=quote["client_phone"],
            client_email=quote["client_email"],
            client_address=quote["client_address"], issue_date=issue_date,
            payment_terms=quote["payment_terms"], notes=quote["notes"],
            discount_percent=quote["discount_percent"],
            discount_amount=quote["discount_amount"],
            vat_rate=quote["vat_rate"], vat_included=quote["vat_included"])

    def reminders(self, days: int = 7, *, today=None) -> list:
        """Sent quotes with no decision for at least ``days`` days."""
        if days < 0:
            raise ValidationError("reminder days must not be negative")
        when = today or date.today()
        result = []
        for quote in self.store.list_quotes(status="sent", limit=5000):
            if reminder_due(quote["status"], quote["sent_date"],
                            quote["issue_date"], days, when):
                quote = dict(quote)
                quote["days_waiting"] = days_waiting(
                    quote["sent_date"], quote["issue_date"], when)
                quote["expired"] = is_expired(
                    quote["valid_until"], quote["status"], when)
                result.append(quote)
        result.sort(key=lambda q: -q["days_waiting"])
        return result

    # -- reporting -------------------------------------------------------
    def dashboard(self, *, today=None, reminder_days: int = 7) -> dict:
        when = today or date.today()
        quotes = self.store.list_quotes(limit=5000)
        by_status = {s: 0 for s in ("draft", "sent", "approved", "rejected")}
        sums = {s: ZERO for s in by_status}
        for quote in quotes:
            by_status[quote["status"]] += 1
            sums[quote["status"]] += quote["grand_total"]
        decided = by_status["approved"] + by_status["rejected"]
        conversion = (q2(Decimal(by_status["approved"]) * 100 / decided)
                      if decided else None)
        expiring = [q for q in quotes
                    if q["status"] in ("draft", "sent") and q["valid_until"]
                    and when <= q["valid_until"] <= when + timedelta(days=7)]
        expired = [q for q in quotes
                   if is_expired(q["valid_until"], q["status"], when)]
        return {
            "total_quotes": len(quotes),
            "by_status": by_status,
            "totals_by_status": sums,
            "approved_total": sums["approved"],
            "pending_total": sums["sent"],
            "conversion_percent": conversion,
            "average_quote": (q2(sum(sums.values(), ZERO) / len(quotes))
                              if quotes else ZERO),
            "reminders_due": len(self.reminders(reminder_days, today=when)),
            "expiring_within_7_days": len(expiring),
            "expired_open": len(expired),
            "catalog_items": len(self.store.list_catalog()),
        }

    def report(self, *, today=None) -> dict:
        when = today or date.today()
        quotes = self.store.list_quotes(limit=5000)
        by_month: dict = {}
        for quote in quotes:
            key = quote["issue_date"].strftime("%Y-%m")
            bucket = by_month.setdefault(
                key, {"quotes": 0, "approved": 0, "approved_total": ZERO,
                      "quoted_total": ZERO})
            bucket["quotes"] += 1
            bucket["quoted_total"] += quote["grand_total"]
            if quote["status"] == "approved":
                bucket["approved"] += 1
                bucket["approved_total"] += quote["grand_total"]
        return {"dashboard": self.dashboard(today=when),
                "by_month": dict(sorted(by_month.items()))}

    # -- demo ------------------------------------------------------------
    def seed_demo(self, *, today=None) -> dict:
        """Fictional demo data. Refuses to run twice on a non-empty DB."""
        if self.store.count_quotes() or self.store.list_catalog(
                include_inactive=True):
            raise ValidationError(
                "demo seed refused: database already has data")
        when = today or date.today()
        self.set_profile(
            business_name="אור חשמל ושיפוצים",
            dealer_number="512345678", phone="050-1234567",
            email="office@example.co.il", address="רחוב הדוגמה 12, ירושלים",
            default_payment_terms="50% עם אישור ההצעה, 50% בסיום העבודה. "
                                  "תשלום בהעברה בנקאית או בביט.",
            default_validity_days=30)
        catalog = [
            ("ביקור חשמלאי ואיתור תקלה", "חשמל", "ביקור", "350"),
            ("החלפת לוח חשמל חד-פאזי", "חשמל", "יחידה", "2800"),
            ("נקודת חשמל חדשה", "חשמל", "נקודה", "450"),
            ("התקנת מזגן עילי עד 2.5 כ\"ס", "מיזוג", "יחידה", "1200"),
            ("ניקוי וטיפול תקופתי למזגן", "מיזוג", "יחידה", "300"),
            ("צביעת חדר כולל חומרים", "שיפוצים", "חדר", "1800"),
            ("ריצוף קרמיקה", "שיפוצים", "מ\"ר", "220"),
            ("צילום אירוע עד 4 שעות", "צילום", "אירוע", "2500"),
            ("עיצוב לוגו וזהות חזותית", "עיצוב", "פרויקט", "3200"),
        ]
        ids = {}
        for name, category, unit, price in catalog:
            ids[name] = self.add_catalog_item(
                name, price, category=category, unit=unit)["id"]
        created = []
        specs = [
            ("משפחת כהן (דוגמה)", "052-1112233",
             [{"catalog_id": ids["החלפת לוח חשמל חד-פאזי"], "quantity": 1},
              {"catalog_id": ids["נקודת חשמל חדשה"], "quantity": 4}],
             0, "sent", 12),
            ("דנה לוי (דוגמה)", "054-4445566",
             [{"catalog_id": ids["התקנת מזגן עילי עד 2.5 כ\"ס"], "quantity": 2},
              {"description": "צנרת נחושת נוספת", "quantity": "3.5",
               "unit_price": "90", "unit": "מטר"}],
             5, "sent", 3),
            ("מסעדת הטעמים (דוגמה)", "02-5556677",
             [{"catalog_id": ids["צביעת חדר כולל חומרים"], "quantity": 3},
              {"catalog_id": ids["ריצוף קרמיקה"], "quantity": 40}],
             10, "approved", 20),
            ("יוסי אברהם (דוגמה)", "050-7778899",
             [{"catalog_id": ids["צילום אירוע עד 4 שעות"], "quantity": 1}],
             0, "draft", 1),
            ("סטודיו נועה (דוגמה)", "053-9990011",
             [{"catalog_id": ids["עיצוב לוגו וזהות חזותית"], "quantity": 1}],
             0, "sent", 30),
        ]
        for client, phone, items, discount, status, days_ago in specs:
            quote = self.create_quote(
                client_name=client, client_phone=phone, items=items,
                issue_date=when - timedelta(days=days_ago),
                discount_percent=discount,
                notes="נתוני דוגמה בדיוניים להדגמה בלבד.",
                status="sent" if status in ("sent", "approved") else "draft")
            if status == "approved":
                quote = self.set_status(
                    quote["id"], "approved",
                    today=when - timedelta(days=days_ago - 2))
            created.append(quote["number"])
        return {"catalog_items": len(catalog), "quotes": created}
