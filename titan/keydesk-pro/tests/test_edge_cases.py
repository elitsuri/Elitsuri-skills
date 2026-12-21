"""Edge cases and matrix coverage across kinds/enums/reports."""
import unittest

from helpers import (make_job, make_service, seed_catalog,
                     seed_customer, seed_inventory, seed_staff)
from keydesk import ConflictError, Reports, ValidationError
from keydesk import domain as d
from keydesk import io_csv


class SettingsTests(unittest.TestCase):
    def test_update_settings_validates(self):
        s = make_service()
        s.update_settings(shop_name="Keys R Us", vat_bps=1000)
        self.assertEqual(s.settings()["shop_name"], "Keys R Us")
        with self.assertRaises(ValidationError):
            s.update_settings(bogus_setting=1)
        with self.assertRaises(ValidationError):
            s.update_settings(currency="US")
        with self.assertRaises(ValidationError):
            s.update_settings(timezone="Mars/Olympus")

    def test_vat_setting_applies_to_new_invoices(self):
        s = make_service()
        seed_catalog(s)
        c = seed_customer(s)
        s.update_settings(vat_bps=0)
        job = make_job(s, c["id"])
        invoice = s.issue_invoice(job_id=job["id"])
        self.assertEqual(invoice["vat_cents"], 0)
        self.assertEqual(invoice["net_cents"], 1800)

    def test_deposit_percent_setting(self):
        s = make_service()
        seed_catalog(s)
        c = seed_customer(s)
        s.update_settings(deposit_percent=25)
        job = make_job(s, c["id"])
        self.assertEqual(job["deposit_due_cents"], 450)


class MultiCurrencyTests(unittest.TestCase):
    def test_jobs_keep_own_currency(self):
        s = make_service()
        seed_catalog(s)
        c = seed_customer(s)
        eur = make_job(s, c["id"], currency="EUR")
        self.assertEqual(eur["currency"], "EUR")
        payment = s.add_payment(1800, job_id=eur["id"])
        self.assertEqual(payment["currency"], "EUR")
        invoice = s.issue_invoice(job_id=eur["id"])
        self.assertEqual(invoice["currency"], "EUR")


class GeneratedMatrixTests(unittest.TestCase):
    """One real test method per matrix cell, generated below."""


def _add(name, fn):
    setattr(GeneratedMatrixTests, name, fn)


# Every job kind: creation with a custom line + invalid skip.
_KIND_KWARGS = {
    "key_cutting": {"key_type": "house",
                    "key_origin": "duplication"},
    "callout": {"site_address": "1 Main St"},
    "installation": {"site_address": "1 Main St"},
    "rekey": {"lock_type": "deadbolt", "cylinders_count": 2},
    "master_key": {},  # system added in the test
    "safe": {"safe_type": "Floor safe",
             "safe_opening_method": "servicing_only"},
    "automotive": {"vin": "1HGCM82633A004352"},
    "lock_repair": {"lock_type": "mortise"},
}
for _kind in d.JOB_KINDS:
    def _make_kind_test(kind=_kind):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            kwargs = dict(_KIND_KWARGS[kind])
            if kind == "master_key":
                system = s.add_master_system("SYS-1", "Tower")
                kwargs["master_system_id"] = system["id"]
            job = s.create_job(
                c["id"], kind,
                [{"description": "Work", "quantity": 1,
                  "unit_price_cents": 5000}], **kwargs)
            self.assertEqual(job["kind"], kind)
            self.assertEqual(job["status"], "received")
            with self.assertRaises(ConflictError):
                s.advance_job(job["id"], "completed")
            with self.assertRaises(ConflictError):
                s.advance_job(job["id"], "quality_check")
        return test
    _add(f"test_job_kind_{_kind}", _make_kind_test())

for _rush, _bps in d.RUSH_SURCHARGE_BPS.items():
    def _make_rush_test(rush=_rush, bps=_bps):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            job = make_job(s, c["id"], rush_level=rush)
            self.assertEqual(job["surcharge_cents"],
                             d.bps_of(1800, bps))
        return test
    _add(f"test_rush_{_rush}", _make_rush_test())

for _key_type in d.KEY_TYPES:
    def _make_key_type_test(key_type=_key_type):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            job = make_job(s, c["id"], key_type=key_type)
            self.assertEqual(job["key_type"], key_type)
        return test
    _add(f"test_key_type_{_key_type}", _make_key_type_test())

for _category in d.SERVICE_CATEGORIES:
    def _make_category_test(category=_category):
        def test(self):
            s = make_service()
            svc = s.add_service("SVC-1", "Service", category,
                                "item", 1000, 1)
            self.assertEqual(svc["category"], category)
        return test
    _add(f"test_service_category_{_category}",
         _make_category_test())

for _category in d.INVENTORY_CATEGORIES:
    def _make_inv_test(category=_category):
        def test(self):
            s = make_service()
            kwargs = {"keyway_profile": "kwickset_kw1"} \
                if category == "key_blank" else {}
            item = s.add_inventory_item("SKU-1", "Item", category,
                                        quantity=5, **kwargs)
            self.assertEqual(item["category"], category)
        return test
    _add(f"test_inventory_category_{_category}", _make_inv_test())

for _profile in d.KEYWAY_PROFILES:
    def _make_profile_test(profile=_profile):
        def test(self):
            s = make_service()
            item = s.add_inventory_item(
                "BLANK-1", "Blank", "key_blank", quantity=10,
                keyway_profile=profile)
            self.assertEqual(item["keyway_profile"], profile)
        return test
    _add(f"test_keyway_{_profile}", _make_profile_test())

for _method in ("cash", "card", "bank_transfer", "other"):
    def _make_method_test(method=_method):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            job = make_job(s, c["id"])
            payment = s.add_payment(500, job_id=job["id"],
                                    method=method)
            refund = s.refund_payment(payment["id"], 500)
            self.assertEqual(refund["method"], method)
        return test
    _add(f"test_payment_method_{_method}", _make_method_test())

for _name in Reports.REPORT_NAMES:
    def _make_report_test(name=_name):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            make_job(s, c["id"])
            result = Reports(s).report(name)
            self.assertIsInstance(result, dict)
            self.assertTrue(result)
        return test
    _add(f"test_report_{_name.replace('-', '_')}",
         _make_report_test())

for _kind in io_csv.EXPORTS:
    def _make_export_test(kind=_kind):
        def test(self):
            s = make_service()
            seed_catalog(s)
            seed_customer(s)
            text = io_csv.export_csv(s, kind)
            self.assertTrue(text.endswith("\n"))
            self.assertGreaterEqual(len(text.splitlines()), 1)
        return test
    _add(f"test_export_{_kind.replace('-', '_')}",
         _make_export_test())

for _role in d.STAFF_ROLES:
    def _make_role_test(role=_role):
        def test(self):
            s = make_service()
            member = s.add_staff("Person", role=role)
            self.assertEqual(member["role"], role)
        return test
    _add(f"test_staff_role_{_role}", _make_role_test())

for _level in d.MASTER_LEVELS:
    def _make_level_test(level=_level):
        def test(self):
            s = make_service()
            system = s.add_master_system("SYS-1", "Tower", levels=4)
            key = s.issue_key(system["id"], level, "Holder")
            self.assertEqual(key["level"], level)
        return test
    _add(f"test_master_level_{_level}", _make_level_test())

for _reason in d.CALLOUT_REASONS:
    def _make_reason_test(reason=_reason):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            job = s.create_job(c["id"], "callout",
                               [{"service_code": "LOCKOUT-HOME"}],
                               site_address="1 Main",
                               callout_reason=reason)
            self.assertEqual(job["callout_reason"], reason)
        return test
    _add(f"test_callout_reason_{_reason}", _make_reason_test())

for _method in d.SAFE_OPENING_METHODS:
    def _make_safe_test(method=_method):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            kwargs = {"authorization_note": "Owner present"} \
                if method in d.DESTRUCTIVE_SAFE_METHODS else {}
            job = s.create_job(c["id"], "safe",
                               [{"service_code": "SAFE-OPEN"}],
                               safe_opening_method=method, **kwargs)
            self.assertEqual(job["safe_opening_method"], method)
        return test
    _add(f"test_safe_method_{_method}", _make_safe_test())

for _origin in d.KEY_ORIGINS:
    def _make_origin_test(origin=_origin):
        def test(self):
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            kwargs = {"authorization_note": "Authority shown"} \
                if origin in d.AUTHORIZATION_ORIGINS else {}
            job = make_job(s, c["id"], key_origin=origin, **kwargs)
            self.assertEqual(job["key_origin"], origin)
        return test
    _add(f"test_key_origin_{_origin}", _make_origin_test())

for _channel in d.WARNING_CHANNELS:
    def _make_channel_test(channel=_channel):
        def test(self):
            from helpers import advance_to_ready
            s = make_service()
            seed_catalog(s)
            c = seed_customer(s)
            job = make_job(s, c["id"])
            advance_to_ready(s, job["id"])
            warning = s.record_warning(job["id"], channel=channel)
            self.assertEqual(warning["channel"], channel)
        return test
    _add(f"test_warning_channel_{_channel}", _make_channel_test())


if __name__ == "__main__":
    unittest.main()
