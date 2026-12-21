"""Shared fixtures for the KeyDesk Pro test suite."""
from datetime import datetime, timedelta, timezone

from keydesk import KeyService


class Clock:
    """Mutable fixed clock so tests control 'today' exactly."""

    def __init__(self, moment=None):
        self.moment = moment or datetime(2026, 3, 2, 10, 0,
                                         tzinfo=timezone.utc)

    def __call__(self):
        return self.moment

    def advance_days(self, days):
        self.moment += timedelta(days=days)

    def advance_hours(self, hours):
        self.moment += timedelta(hours=hours)


def make_service(clock=None):
    clock = clock or Clock()
    service = KeyService(":memory:", clock=clock)
    service.clock = clock
    return service


def seed_catalog(service):
    service.add_service("KEY-HOUSE", "House key duplication",
                        "key_cutting", "key", 900, 0)
    service.add_service("KEY-CODE", "Key originated by code",
                        "key_cutting", "key", 3500, 1)
    service.add_service("KEY-TRANSPONDER",
                        "Transponder key + programming",
                        "transponder_programming", "key", 14500, 1)
    service.add_service("LOCKOUT-HOME", "Home lockout entry",
                        "lockout", "visit", 8500, 0)
    service.add_service("REKEY", "Rekey cylinder", "rekeying",
                        "lock", 2400, 1)
    service.add_service("INSTALL", "Install deadbolt",
                        "installation", "lock", 6500, 2)
    service.add_service("SAFE-OPEN", "Safe opening", "safe_work",
                        "visit", 22000, 2)
    service.add_service("MASTER", "Master-keyed cylinder",
                        "master_keying", "lock", 4200, 3)
    return service


def seed_customer(service, name="Emma Wilson", phone="555-0201",
                  email="emma@example.com", **kwargs):
    return service.add_customer(name, phone=phone, email=email,
                                **kwargs)


def seed_staff(service):
    master = service.add_staff(
        "Marta Vidal", role="master_locksmith",
        hourly_rate_cents=4200, piece_rate_bps=2000,
        commission_bps=500, licence_number="LK-1001",
        licence_expires_on="2027-06-30",
        insurance_expires_on="2027-03-31")
    smith = service.add_staff(
        "Devon Price", role="locksmith", hourly_rate_cents=3200,
        piece_rate_bps=2500, commission_bps=400,
        licence_expires_on="2027-01-15",
        insurance_expires_on="2026-12-31")
    counter = service.add_staff("Priya Nair", role="counter",
                                hourly_rate_cents=2000)
    return master, smith, counter


def seed_inventory(service):
    kw1 = service.add_inventory_item(
        "BLANK-KW1", "KW1 blank", "key_blank", "piece",
        quantity=100, reorder_level=20, cost_cents=45,
        keyway_profile="kwickset_kw1")
    restricted = service.add_inventory_item(
        "BLANK-MED-R", "Restricted blank", "key_blank", "piece",
        quantity=20, reorder_level=5, cost_cents=850,
        keyway_profile="medeco", restricted=True)
    padlock = service.add_inventory_item(
        "PADLOCK-50", "50mm padlock", "padlock", "piece",
        quantity=10, reorder_level=3, cost_cents=700,
        retail_price_cents=1900)
    lube = service.add_inventory_item(
        "LUBE", "Graphite lubricant", "lubricant", "piece",
        quantity=2, reorder_level=5, cost_cents=250,
        retail_price_cents=900)
    return kw1, restricted, padlock, lube


def make_job(service, customer_id, code="KEY-HOUSE", kind="key_cutting",
             quantity=2, **kwargs):
    kwargs.setdefault("key_type", "house")
    kwargs.setdefault("key_origin", "duplication")
    return service.create_job(
        customer_id, kind,
        [{"service_code": code, "quantity": quantity}], **kwargs)


def advance_to_ready(service, job_id):
    """Walk a bench/site job to ready via QC pass."""
    order = ("received", "assessed", "scheduled", "dispatched",
             "on_site", "in_progress", "quality_check")
    job = service.get_job(job_id)
    from keydesk.domain import JOB_TRANSITIONS
    while job["status"] != "ready":
        allowed = JOB_TRANSITIONS[job["kind"]][job["status"]]
        if job["status"] == "quality_check":
            service.record_qc(job_id, "pass")
        else:
            nxt = [s for s in allowed
                   if s not in ("cancelled", "completed",
                                "disposed", "ready")][0]
            service.advance_job(job_id, nxt)
        job = service.get_job(job_id)
    return service.job_detail(job_id)


def pay_in_full(service, job_id, method="cash"):
    balance = service.job_detail(job_id)["balance_cents"]
    if balance > 0:
        service.add_payment(balance, job_id=job_id, method=method)
    return service.job_detail(job_id)
