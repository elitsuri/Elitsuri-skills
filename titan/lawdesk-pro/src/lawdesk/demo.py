"""Fictional demo data. No real people, no real cases."""
from datetime import date, timedelta


def seed_demo(service):
    if service.list_clients():
        return {"seeded": False, "reason": "database is not empty"}
    today = date.today()
    dana = service.add_client("דנה לוי (דוגמה)", phone="050-0000001",
                              email="dana@example.com")
    noam = service.add_client("נועם כהן (דוגמה)", phone="050-0000002")
    m1 = service.add_matter(
        dana, "תביעת נזיקין — דוגמה", area="civil", court="שלום תל אביב",
        case_number="12345-01-26", opposing_party="חברת ביטוח לדוגמה",
        attorney="עו\"ד הדגמה", hourly_rate_cents=45000,
        opened_on=today - timedelta(days=40))
    service.set_matter_status(m1, "active")
    m2 = service.add_matter(
        noam, "רכישת דירה — דוגמה", area="real_estate",
        opposing_party="מוכר לדוגמה", attorney="עו\"ד הדגמה",
        hourly_rate_cents=40000, opened_on=today - timedelta(days=10))
    service.add_deadline(
        m1, "דיון הוכחות", f"{today + timedelta(days=3)}T09:30",
        kind="hearing", duration_minutes=120, priority="critical")
    service.add_deadline(
        m1, "הגשת סיכומים", f"{today + timedelta(days=12)}T12:00",
        kind="filing", priority="high")
    service.add_deadline(
        m2, "חתימת חוזה", f"{today + timedelta(days=1)}T16:00",
        kind="meeting", priority="normal")
    service.log_time(m1, 90, "פגישת הכנה עם הלקוחה",
                     worked_on=today - timedelta(days=2))
    service.log_time(m1, 45, "ניסוח בקשה", worked_on=today - timedelta(days=1))
    service.log_time(m2, 60, "בדיקת נסח טאבו",
                     worked_on=today - timedelta(days=1))
    service.add_trust_entry(dana, "deposit", 500000, matter_id=m1,
                            reference="DEMO-TRUST-1")
    service.add_charge(m2, 300000, kind="retainer",
                       description="מקדמה לטיפול ברכישה (דוגמה)")
    service.add_payment(m2, 200000, method="bank_transfer",
                        reference="DEMO-PAY-1")
    return {"seeded": True, "clients": 2, "matters": 2}
