"""Demo shop seed data (idempotent).

The demo dataset lives in ``examples/demo-data.json`` so buyers can
read exactly what will be created. Seeding runs once; a second call
reports ``already_seeded`` and changes nothing.
"""
from __future__ import annotations

import json
import os
import sys

from .errors import ValidationError


def find_demo_data():
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(
            meipass, "examples", "demo-data.json"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(
        here, "..", "..", "examples", "demo-data.json"))
    candidates.append(os.path.join(
        os.getcwd(), "examples", "demo-data.json"))
    for path in candidates:
        if os.path.exists(path):
            return os.path.normpath(path)
    return None


def load_demo_data(path=None):
    path = path or find_demo_data()
    if not path or not os.path.exists(path):
        raise ValidationError(
            "demo-data.json not found (looked in examples/)",
            "DEMO")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def seed_demo(service, data=None):
    if service.settings().get("demo_seeded") == "1":
        return {"already_seeded": True}
    data = data if data is not None else load_demo_data()
    with service.store.transaction():
        if data.get("settings"):
            service.update_settings(**data["settings"])
        customers = [service.add_customer(**spec)
                     for spec in data.get("customers", [])]
        staff = [service.add_staff(**spec)
                 for spec in data.get("staff", [])]
        for spec in data.get("services", []):
            service.add_service(**spec)
        inventory = [service.add_inventory_item(**spec)
                     for spec in data.get("inventory", [])]
        jobs = []
        for spec in data.get("jobs", []):
            spec = dict(spec)
            customer = customers[spec.pop("customer_index", 0)]
            stage = spec.pop("stage", "received")
            pay = spec.pop("pay", None)
            deposit = spec.pop("deposit", False)
            job = service.create_job(customer["id"], **spec)
            job_id = job["id"]
            if deposit:
                service.collect_deposit(job_id, method="card")
            order = ("received", "assessed", "in_progress",
                     "quality_check", "ready")
            if stage in order[1:]:
                service.advance_job(job_id, "assessed")
                service.approve_estimate(job_id)
                for target in order[2:order.index(stage) + 1]:
                    if target == "ready":
                        service.record_qc(
                            job_id, "pass",
                            rate_seconds_per_day=3,
                            amplitude_deg=285,
                            beat_error_x10_ms=1,
                            water_test="pass")
                    else:
                        service.advance_job(job_id, target)
            if pay == "full":
                balance = service.job_detail(
                    job_id)["balance_cents"]
                if balance > 0:
                    service.add_payment(
                        balance, job_id=job_id, method="card",
                        staff_id=staff[0]["id"] if staff else None)
            jobs.append(service.job_detail(job_id))
        for spec in data.get("expenses", []):
            service.add_expense(**spec)
        gift_cards = [service.issue_gift_card(**spec)
                      for spec in data.get("gift_cards", [])]
        service.store.set_setting("demo_seeded", "1")
        return {
            "already_seeded": False,
            "customers": len(customers), "staff": len(staff),
            "services": len(data.get("services", [])),
            "inventory_items": len(inventory),
            "jobs": [job["claim_number"] for job in jobs],
            "gift_cards": [card["code"] for card in gift_cards],
        }
