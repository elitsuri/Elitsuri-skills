"""Tests for propertydesk.io_csv and propertydesk.web (Builder C).

CSV tests run against a real Store/PropertyService on a temp file.
Web tests run a real server on a loopback ephemeral port only.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from unittest import mock
from urllib.parse import urlencode

from propertydesk import io_csv, web
from propertydesk.errors import ValidationError
from propertydesk.services import PropertyService
from propertydesk.store import Store

TOKEN = "test-token-0123456789abcdef"


def make_store(directory: str, name: str = "test.db"):
    path = os.path.join(directory, name)
    store = Store(path)
    store.init_schema()
    return path, store, PropertyService(store)


def seed_lease(service: PropertyService, *, activate: bool = True):
    """One property/unit/tenant/lease; returns (property, unit, tenant, lease)."""
    prop = service.create_property(
        "DEMO House", "1 Demo Street", "Demotown", "residential",
        created_on="2026-01-01",
    )
    unit = service.create_unit(prop.id, "1A", bedrooms=2, bathrooms=1,
                               area_sqm=80, monthly_rent_cents=150000)
    tenant = service.create_tenant("DEMO Tenant", email="tenant@example.com")
    lease = service.create_lease(
        unit.id, tenant.id, "2026-01-01", "2026-12-31", 150000,
        deposit_cents=150000, rent_due_day=1, activate=activate,
    )
    return prop, unit, tenant, lease


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

class CsvBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path, self.store, self.service = make_store(self._tmp.name)
        self.addCleanup(self.store.close)

    def fresh(self, name: str = "fresh.db"):
        _path, store, service = make_store(self._tmp.name, name)
        self.addCleanup(store.close)
        return store, service


class TestCsvExport(CsvBase):
    def test_export_properties_header_and_row(self) -> None:
        seed_lease(self.service)
        text = io_csv.export_csv(self.store, "properties")
        lines = text.strip().split("\n")
        self.assertEqual(lines[0], "id,name,address,city,kind,status,created_on")
        self.assertIn("DEMO House", lines[1])
        self.assertIn("residential", lines[1])
        self.assertTrue(text.endswith("\n"))

    def test_export_units_header(self) -> None:
        seed_lease(self.service)
        text = io_csv.export_csv(self.store, "units")
        self.assertEqual(
            text.split("\n")[0],
            "id,property_id,label,bedrooms,bathrooms,area_sqm,"
            "monthly_rent_cents,status",
        )
        self.assertIn("1A", text)
        self.assertIn("150000", text)

    def test_export_tenants_header(self) -> None:
        seed_lease(self.service)
        text = io_csv.export_csv(self.store, "tenants")
        self.assertEqual(text.split("\n")[0], "id,name,email,phone,status")
        self.assertIn("tenant@example.com", text)

    def test_export_payments_header(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        self.service.record_payment(lease.id, 150000, "2026-01-05",
                                    reference="REF-1")
        text = io_csv.export_csv(self.store, "payments")
        self.assertEqual(
            text.split("\n")[0],
            "id,lease_id,amount_cents,paid_on,period,method,reference",
        )
        self.assertIn("2026-01", text)
        self.assertIn("REF-1", text)

    def test_export_empty_entity_is_header_only(self) -> None:
        text = io_csv.export_csv(self.store, "tenants")
        self.assertEqual(text, "id,name,email,phone,status\n")

    def test_export_unknown_entity_rejected(self) -> None:
        for bad in ("leases", "expenses", "", "Properties", None, 3):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                io_csv.export_csv(self.store, bad)

    def test_export_formula_injection_guarded(self) -> None:
        for name in ("=cmd", "+cmd", "-cmd", "@cmd", "'=cmd", "''=cmd"):
            self.service.create_tenant(name)
        text = io_csv.export_csv(self.store, "tenants")
        for guarded in ("'=cmd", "'+cmd", "'-cmd", "'@cmd",
                        "''=cmd", "'''=cmd"):
            self.assertIn(guarded, text)
        # No unguarded formula cell at a field start.
        for line in text.strip().split("\n")[1:]:
            cell = line.split(",", 2)[1]
            self.assertTrue(cell.startswith("'"), line)

    def test_guard_unguard_round_trip_units(self) -> None:
        for value in ("", "plain", "=x", "'=x", "''=x", "'''@x", "\tx",
                      "\rx", "'\tx", "a=b", "'plain", "''plain"):
            self.assertEqual(io_csv._unguard(io_csv._guard(value)), value)

    def test_export_quotes_commas_and_quotes(self) -> None:
        self.service.create_property(
            'DEMO "Quoted", House', "1 Demo Street, Apt 2", "Demotown",
            "mixed", created_on="2026-01-01",
        )
        text = io_csv.export_csv(self.store, "properties")
        store2, service2 = self.fresh()
        result = io_csv.import_csv(service2, "properties", text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        imported = store2.list_properties()[0]
        self.assertEqual(imported.name, 'DEMO "Quoted", House')
        self.assertEqual(imported.address, "1 Demo Street, Apt 2")

    def test_export_ordered_by_id(self) -> None:
        for name in ("DEMO B", "DEMO A", "DEMO C"):
            self.service.create_tenant(name)
        lines = io_csv.export_csv(self.store, "tenants").strip().split("\n")[1:]
        self.assertEqual([line.split(",")[0] for line in lines],
                         ["1", "2", "3"])


class TestCsvImport(CsvBase):
    def test_import_properties_ignores_id_and_applies_status(self) -> None:
        text = (
            "id,name,address,city,kind,status,created_on\n"
            "999,DEMO House,1 Demo Street,Demotown,residential,active,2026-01-01\n"
            ",DEMO Old,2 Demo Street,Demotown,commercial,archived,2025-06-01\n"
        )
        result = io_csv.import_csv(self.service, "properties", text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        props = self.store.list_properties()
        self.assertEqual([p.id for p in props], [1, 2])
        self.assertEqual(props[1].status, "archived")

    def test_import_tenants_archived_and_empty_contact(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "7,DEMO Tenant,,,archived\n"
            "8,DEMO Two,two@example.com,+1 (555) 010-2030,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 2)
        tenants = self.store.list_tenants()
        self.assertEqual(tenants[0].status, "archived")
        self.assertEqual(tenants[0].email, "")
        self.assertEqual(tenants[1].phone, "+1 (555) 010-2030")

    def test_import_units_status_and_reference(self) -> None:
        prop, _u, _t, _l = seed_lease(self.service)
        text = (
            "id,property_id,label,bedrooms,bathrooms,area_sqm,"
            "monthly_rent_cents,status\n"
            f"50,{prop.id},2B,3,2,120,200000,maintenance\n"
        )
        result = io_csv.import_csv(self.service, "units", text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        unit = [u for u in self.store.list_units() if u.label == "2B"][0]
        self.assertEqual(unit.status, "maintenance")
        self.assertEqual(unit.monthly_rent_cents, 200000)

    def test_import_units_unknown_property_row_error(self) -> None:
        prop, _u, _t, _l = seed_lease(self.service)
        text = (
            "id,property_id,label,bedrooms,bathrooms,area_sqm,"
            "monthly_rent_cents,status\n"
            "1,424242,XX,1,1,40,90000,vacant\n"
            f"2,{prop.id},OK,1,1,40,90000,vacant\n"
        )
        result = io_csv.import_csv(self.service, "units", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["row"], 2)
        self.assertEqual(set(result["errors"][0]), {"row", "message"})

    def test_import_units_duplicate_label_conflict(self) -> None:
        prop, unit, _t, _l = seed_lease(self.service)
        text = (
            "id,property_id,label,bedrooms,bathrooms,area_sqm,"
            "monthly_rent_cents,status\n"
            f"9,{prop.id},{unit.label},1,1,40,90000,vacant\n"
        )
        result = io_csv.import_csv(self.service, "units", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_import_payments_valid(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        text = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
            f"99,{lease.id},150000,2026-02-03,2026-02,card,REF-9\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        payment = self.store.list_payments()[0]
        self.assertEqual(payment.method, "card")
        self.assertEqual(payment.period, "2026-02")

    def test_import_payment_period_out_of_range(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        text = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
            f"1,{lease.id},150000,2027-02-03,2027-02,bank,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("period", result["errors"][0]["message"])

    def test_import_payment_draft_lease_rejected(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service, activate=False)
        text = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
            f"1,{lease.id},150000,2026-02-03,2026-02,bank,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 1)

    def test_import_payment_empty_period_and_method_default(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        text = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
            f"1,{lease.id},150000,2026-03-10,,,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 1)
        payment = self.store.list_payments()[0]
        self.assertEqual(payment.period, "2026-03")
        self.assertEqual(payment.method, "bank")

    def test_import_payment_unknown_lease_row_error(self) -> None:
        text = (
            "id,lease_id,amount_cents,paid_on,period,method,reference\n"
            "1,987654,150000,2026-03-10,2026-03,bank,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)

    def test_formula_names_round_trip_exactly(self) -> None:
        names = ["=cmd", "'=cmd", "''=cmd", "+plus", "-minus", "@at"]
        for name in names:
            self.service.create_tenant(name)
        text = io_csv.export_csv(self.store, "tenants")
        store2, service2 = self.fresh()
        result = io_csv.import_csv(service2, "tenants", text)
        self.assertEqual(result, {"imported": len(names), "errors": []})
        self.assertEqual([t.name for t in store2.list_tenants()], names)

    def test_full_round_trip_properties_units_tenants_payments(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        self.service.record_payment(lease.id, 150000, "2026-01-05")
        exports = {entity: io_csv.export_csv(self.store, entity)
                   for entity in io_csv.ENTITIES}
        store2, service2 = self.fresh()
        for entity in ("properties", "units", "tenants"):
            result = io_csv.import_csv(service2, entity, exports[entity])
            self.assertEqual(result["errors"], [], entity)
        # Leases are not a CSV entity; recreate it (same ids in a
        # fresh database) so the payment lease_id resolves.
        unit2 = store2.list_units()[0]
        tenant2 = store2.list_tenants()[0]
        lease2 = service2.create_lease(
            unit2.id, tenant2.id, "2026-01-01", "2026-12-31", 150000)
        self.assertEqual(lease2.id, lease.id)
        result = io_csv.import_csv(service2, "payments", exports["payments"])
        self.assertEqual(result, {"imported": 1, "errors": []})
        self.assertEqual(store2.list_payments()[0].amount_cents, 150000)

    def test_header_mismatch_raises_and_imports_nothing(self) -> None:
        text = "name,email,phone,status\nDEMO Tenant,,,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(self.store.list_tenants(), [])

    def test_header_must_match_exactly_whitespace(self) -> None:
        text = "id, name,email,phone,status\n1,DEMO Tenant,,,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "tenants", text)

    def test_bom_tolerated(self) -> None:
        text = "\ufeffid,name,email,phone,status\n1,DEMO Tenant,,,active\n"
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)

    def test_empty_input_raises(self) -> None:
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "tenants", "")

    def test_non_text_input_raises(self) -> None:
        for bad in (b"id,name\n", None, 42, ["id"]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                io_csv.import_csv(self.service, "tenants", bad)

    def test_unknown_entity_import_raises(self) -> None:
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "leases", "id\n1\n")

    def test_size_bound_raises_before_import(self) -> None:
        header = "id,name,email,phone,status\n"
        text = header + "1," + "x" * io_csv.MAX_IMPORT_BYTES + ",,,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(self.store.list_tenants(), [])

    def test_row_bound_raises_before_import(self) -> None:
        rows = "".join(f"{i},DEMO Tenant {i},,,active\n"
                       for i in range(io_csv.MAX_IMPORT_ROWS + 1))
        text = "id,name,email,phone,status\n" + rows
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(self.store.list_tenants(), [])

    def test_wrong_column_count_is_row_error(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "1,DEMO Short,only@example.com\n"
            "2,DEMO Fine,,,active\n"
            "3,DEMO Long,,,active,extra\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2, 4])

    def test_blank_lines_skipped_row_numbers_kept(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "\n"
            "1,,,,active\n"
            "2,DEMO Fine,,,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_strict_integer_parsing(self) -> None:
        prop, _u, _t, _l = seed_lease(self.service)
        header = ("id,property_id,label,bedrooms,bathrooms,area_sqm,"
                  "monthly_rent_cents,status\n")
        for bad in ("2.0", "1_0", "true", "1e3", "99999999999999999999",
                    "0x10", ""):
            text = header + f"1,{prop.id},XX,{bad},1,40,90000,vacant\n"
            result = io_csv.import_csv(self.service, "units", text)
            self.assertEqual(result["imported"], 0, bad)
            self.assertIn("bedrooms", result["errors"][0]["message"], bad)

    def test_integer_bounds(self) -> None:
        prop, _u, _t, _l = seed_lease(self.service)
        header = ("id,property_id,label,bedrooms,bathrooms,area_sqm,"
                  "monthly_rent_cents,status\n")
        cases = [
            f"1,{prop.id},A,51,1,40,90000,vacant\n",      # bedrooms > 50
            f"1,{prop.id},A,1,1,100001,90000,vacant\n",   # area too big
            f"1,{prop.id},A,1,1,40,-1,vacant\n",          # negative rent
            f"1,{prop.id},A,1,1,40,{10 ** 12 + 1},vacant\n",  # rent cap
            "1,0,A,1,1,40,90000,vacant\n",                # property_id 0
        ]
        for row in cases:
            result = io_csv.import_csv(self.service, "units", header + row)
            self.assertEqual(result["imported"], 0, row)
        # Boundary values are accepted.
        ok = header + f"1,{prop.id},MAX,50,50,100000,{10 ** 12},vacant\n"
        result = io_csv.import_csv(self.service, "units", ok)
        self.assertEqual(result, {"imported": 1, "errors": []})

    def test_payment_amount_must_be_positive(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service)
        header = "id,lease_id,amount_cents,paid_on,period,method,reference\n"
        for amount in ("0", "-100", "10.5"):
            text = header + f"1,{lease.id},{amount},2026-01-05,2026-01,bank,\n"
            result = io_csv.import_csv(self.service, "payments", text)
            self.assertEqual(result["imported"], 0, amount)

    def test_choice_validation_and_case_insensitivity(self) -> None:
        text = (
            "id,name,address,city,kind,status,created_on\n"
            "1,DEMO A,1 Street,Demotown,RESIDENTIAL,Active,2026-01-01\n"
            "2,DEMO B,1 Street,Demotown,castle,active,2026-01-01\n"
            "3,DEMO C,1 Street,Demotown,mixed,deleted,2026-01-01\n"
            "4,DEMO D,1 Street,Demotown,,active,2026-01-01\n"
        )
        result = io_csv.import_csv(self.service, "properties", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3, 4, 5])
        self.assertEqual(self.store.list_properties()[0].kind, "residential")

    def test_empty_required_and_overlong_text(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "1,,,,active\n"
            f"2,{'x' * 201},,,active\n"
            f"3,DEMO Fine,{'a' * 190}@example.com,,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 3)

    def test_nul_and_oversized_cells_rejected(self) -> None:
        text = ("id,name,email,phone,status\n"
                "1,DEMO\x00Tenant,,,active\n")
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 0)
        text = ("id,name,email,phone,status\n"
                f"1,{'x' * (io_csv.MAX_CELL_CHARS + 1)},,,active\n")
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("cell exceeds", result["errors"][0]["message"])

    def test_junk_id_is_row_error_empty_id_ok(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "abc,DEMO Bad,,,active\n"
            "-1,DEMO Negative,,,active\n"
            ",DEMO Fine,,,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2, 3])

    def test_invalid_email_and_phone_row_errors(self) -> None:
        text = (
            "id,name,email,phone,status\n"
            "1,DEMO A,not-an-email,,active\n"
            "2,DEMO B,,call-me,active\n"
        )
        result = io_csv.import_csv(self.service, "tenants", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 2)

    def test_invalid_dates_row_errors(self) -> None:
        text = (
            "id,name,address,city,kind,status,created_on\n"
            "1,DEMO A,1 Street,Demotown,mixed,active,2026-02-30\n"
            "2,DEMO B,1 Street,Demotown,mixed,active,01/01/2026\n"
            "3,DEMO C,1 Street,Demotown,mixed,active,\n"
        )
        result = io_csv.import_csv(self.service, "properties", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 3)

    def test_convenience_wrappers(self) -> None:
        seed_lease(self.service)
        self.assertIn("DEMO House", io_csv.export_properties_csv(self.store))
        self.assertIn("1A", io_csv.export_units_csv(self.store))
        self.assertIn("DEMO Tenant", io_csv.export_tenants_csv(self.store))
        self.assertTrue(
            io_csv.export_payments_csv(self.store).startswith("id,lease_id"))
        result = io_csv.import_tenants_csv(
            self.service, "id,name,email,phone,status\n1,DEMO New,,,active\n")
        self.assertEqual(result["imported"], 1)


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------

class WebBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path, self.store, self.service = make_store(self._tmp.name)
        self.addCleanup(self.store.close)
        self.server = web.make_server(self.db_path, "127.0.0.1", 0,
                                      token=TOKEN)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self._thread.start()
        self.addCleanup(self._stop, self.server, self._thread)

    @staticmethod
    def _stop(server, thread) -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def start_extra_server(self, **kwargs):
        server = web.make_server(self.db_path, "127.0.0.1", 0, **kwargs)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        return server, server.server_address[1]

    def request(self, method, path, body=None, headers=None, port=None,
                raw_body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", port or self.port, timeout=10)
        payload = raw_body
        hdrs = dict(headers or {})
        if body is not None:
            payload = json.dumps(body)
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        response = conn.getresponse()
        data = response.read()
        response_headers = {k.lower(): v for k, v in response.getheaders()}
        conn.close()
        return response.status, response_headers, data

    def bearer(self, extra=None):
        headers = {"Authorization": f"Bearer {TOKEN}"}
        headers.update(extra or {})
        return headers

    def get_json(self, path, headers=None):
        status, _h, data = self.request(
            "GET", path,
            headers=self.bearer() if headers is None else headers)
        return status, json.loads(data)

    def post_json(self, path, body, headers=None):
        status, _h, data = self.request(
            "POST", path, body=body,
            headers=self.bearer() if headers is None else headers)
        return status, json.loads(data)

    def login(self, port=None):
        status, headers, data = self.request(
            "POST", "/login", body={"token": TOKEN}, port=port)
        self.assertEqual(status, 200, data)
        cookie = headers["set-cookie"].split(";")[0]
        return cookie, json.loads(data)["csrf_token"], headers

    def create_chain(self):
        status, prop = self.post_json("/api/properties", {
            "name": "DEMO House", "address": "1 Demo Street",
            "city": "Demotown", "kind": "residential",
            "created_on": "2026-01-01",
        })
        self.assertEqual(status, 201, prop)
        status, unit = self.post_json("/api/units", {
            "property_id": prop["id"], "label": "1A", "bedrooms": 2,
            "bathrooms": 1, "area_sqm": 80, "monthly_rent_cents": 150000,
        })
        self.assertEqual(status, 201, unit)
        status, tenant = self.post_json("/api/tenants", {
            "name": "DEMO Tenant", "email": "tenant@example.com"})
        self.assertEqual(status, 201, tenant)
        status, lease = self.post_json("/api/leases", {
            "unit_id": unit["id"], "tenant_id": tenant["id"],
            "start_on": "2026-01-01", "end_on": "2026-12-31",
            "monthly_rent_cents": 150000, "deposit_cents": 150000,
        })
        self.assertEqual(status, 201, lease)
        return prop, unit, tenant, lease


class TestWebAuth(WebBase):
    def test_unauthenticated_api_401_json(self) -> None:
        status, payload = self.get_json("/api/properties", headers={})
        self.assertEqual(status, 401)
        self.assertIn("error", payload)

    def test_wrong_bearer_401(self) -> None:
        status, _ = self.get_json(
            "/api/properties",
            headers={"Authorization": "Bearer wrong-token-0123456789"})
        self.assertEqual(status, 401)

    def test_token_in_query_never_authenticates(self) -> None:
        status, _ = self.get_json(f"/api/properties?token={TOKEN}",
                                  headers={})
        self.assertEqual(status, 401)

    def test_master_token_in_cookie_rejected(self) -> None:
        status, _ = self.get_json(
            "/api/properties",
            headers={"Cookie": f"propertydesk_session={TOKEN}"})
        self.assertEqual(status, 401)

    def test_bearer_auth_works_case_insensitive_scheme(self) -> None:
        status, payload = self.get_json(
            "/api/properties",
            headers={"Authorization": f"bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"properties": []})

    def test_unauthenticated_root_is_login_page_401(self) -> None:
        status, headers, data = self.request("GET", "/")
        self.assertEqual(status, 401)
        self.assertIn(b"Access token", data)
        self.assertNotIn(TOKEN.encode(), data)

    def test_login_page_get(self) -> None:
        status, _h, data = self.request("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn(b"<form", data)
        self.assertIn(b'name="token"', data)

    def test_login_json_sets_session_cookie(self) -> None:
        cookie, csrf, headers = self.login()
        set_cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn("Path=/", set_cookie)
        session_value = cookie.split("=", 1)[1]
        self.assertNotEqual(session_value, TOKEN)
        self.assertNotIn(TOKEN, set_cookie)
        self.assertEqual(headers["x-csrf-token"], csrf)
        status, payload = self.get_json("/api/properties",
                                        headers={"Cookie": cookie})
        self.assertEqual(status, 200)

    def test_login_form_redirects_with_cookie(self) -> None:
        status, headers, _data = self.request(
            "POST", "/login", raw_body=urlencode({"token": TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        self.assertIn("propertydesk_session=", headers["set-cookie"])

    def test_login_wrong_token_401_no_cookie(self) -> None:
        status, headers, _data = self.request(
            "POST", "/login", body={"token": "wrong-token-0123456789"})
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)

    def test_login_unknown_field_and_non_string_token(self) -> None:
        status, _ = self.post_json("/login", {"token": TOKEN, "extra": 1},
                                   headers={})
        self.assertEqual(status, 400)
        status, _ = self.post_json("/login", {"token": 123}, headers={})
        self.assertEqual(status, 400)

    def test_login_throttle_locks_out(self) -> None:
        server, port = self.start_extra_server(
            token=TOKEN, login_max_failures=3, login_lockout_seconds=60)
        for _ in range(3):
            status, _h, _d = self.request(
                "POST", "/login", body={"token": "wrong-token-0123456789"},
                port=port)
            self.assertEqual(status, 401)
        status, headers, _d = self.request(
            "POST", "/login", body={"token": TOKEN}, port=port)
        self.assertEqual(status, 429)
        self.assertIn("retry-after", headers)

    def test_session_expiry(self) -> None:
        cookie, _csrf, _h = self.login()
        for session_id in list(self.server.sessions._sessions):
            self.server.sessions._sessions[session_id] = 0
        status, _ = self.get_json("/api/properties",
                                  headers={"Cookie": cookie})
        self.assertEqual(status, 401)

    def test_logout_revokes_session(self) -> None:
        cookie, csrf, _h = self.login()
        status, _headers, _d = self.request(
            "POST", "/logout", body={},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 200)
        status, _ = self.get_json("/api/properties",
                                  headers={"Cookie": cookie})
        self.assertEqual(status, 401)

    def test_duplicate_session_cookie_rejected(self) -> None:
        cookie, _csrf, _h = self.login()
        status, _ = self.get_json(
            "/api/properties", headers={"Cookie": f"{cookie}; {cookie}"})
        self.assertEqual(status, 401)

    def test_cookie_secure_env_flag(self) -> None:
        with mock.patch.dict(os.environ,
                             {"PROPERTYDESK_COOKIE_SECURE": "1"}):
            _cookie, _csrf, headers = self.login()
        self.assertIn("Secure", headers["set-cookie"])

    def test_csrf_required_for_cookie_post(self) -> None:
        cookie, csrf, _h = self.login()
        body = {"name": "DEMO Tenant"}
        status, _ = self.post_json("/api/tenants", body,
                                   headers={"Cookie": cookie})
        self.assertEqual(status, 403)
        status, _ = self.post_json(
            "/api/tenants", body,
            headers={"Cookie": cookie, "X-CSRF-Token": "bogus"})
        self.assertEqual(status, 403)
        status, payload = self.post_json(
            "/api/tenants", body,
            headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 201, payload)

    def test_csrf_via_json_field(self) -> None:
        cookie, csrf, _h = self.login()
        status, payload = self.post_json(
            "/api/tenants", {"name": "DEMO Tenant", "csrf_token": csrf},
            headers={"Cookie": cookie})
        self.assertEqual(status, 201, payload)

    def test_bearer_post_exempt_from_csrf(self) -> None:
        status, payload = self.post_json("/api/tenants",
                                         {"name": "DEMO Tenant"})
        self.assertEqual(status, 201, payload)

    def test_csrf_token_for_helper(self) -> None:
        self.assertEqual(web.csrf_token_for(TOKEN), self.server.csrf_token)
        self.assertNotIn(TOKEN, web.csrf_token_for(TOKEN))


class TestWebSecurity(WebBase):
    def test_security_headers(self) -> None:
        _status, headers, _d = self.request(
            "GET", "/api/properties", headers=self.bearer())
        self.assertEqual(headers["content-security-policy"],
                         "default-src 'self'")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertEqual(headers["cache-control"], "no-store")

    def test_host_allowlist(self) -> None:
        for host, expected in (("127.0.0.1", 200),
                               (f"127.0.0.1:{self.port}", 200),
                               ("localhost", 200),
                               ("evil.example.com", 403),
                               ("127.0.0.1.evil.com", 403),
                               ("user@127.0.0.1", 403)):
            status, _h, _d = self.request(
                "GET", "/api/properties",
                headers=self.bearer({"Host": host}))
            self.assertEqual(status, expected, host)

    def test_missing_host_rejected(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"GET /api/properties HTTP/1.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Connection: close\r\n\r\n")
            response = sock.recv(4096)
        self.assertIn(b"403", response.split(b"\r\n")[0])

    def test_allow_any_host_env(self) -> None:
        with mock.patch.dict(os.environ,
                             {"PROPERTYDESK_ALLOW_ANY_HOST": "1"}):
            status, _h, _d = self.request(
                "GET", "/api/properties",
                headers=self.bearer({"Host": "proxy.example.com"}))
        self.assertEqual(status, 200)

    def test_unknown_route_auth_first(self) -> None:
        status, _ = self.get_json("/api/nope", headers={})
        self.assertEqual(status, 401)
        status, payload = self.get_json("/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", payload)

    def test_method_not_allowed(self) -> None:
        status, headers, _d = self.request(
            "DELETE", "/api/properties", headers=self.bearer())
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET")
        status, headers, _d = self.request(
            "GET", "/api/payments", headers=self.bearer())
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "POST")

    def test_dashboard_html_escapes_user_text(self) -> None:
        self.service.create_property(
            "<script>alert(1)</script>", "1 Demo Street", "Demotown",
            "residential", created_on="2026-01-01")
        self.service.create_tenant("<b>DEMO</b> & Co")
        status, _h, data = self.request(
            "GET", "/?as_of=2026-06-01", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script>alert(1)</script>", data)
        self.assertIn(b"&lt;script&gt;", data)
        self.assertIn(b"&lt;b&gt;DEMO&lt;/b&gt; &amp; Co", data)

    def test_body_size_bound(self) -> None:
        raw = json.dumps({"name": "x" * (web.MAX_BODY_BYTES + 1)})
        status, _h, data = self.request(
            "POST", "/api/tenants", raw_body=raw,
            headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(status, 400)
        self.assertIn(b"exceeds", data)

    def test_chunked_body_rejected(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"POST /api/tenants HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Connection: close\r\n\r\n")
            response = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        self.assertIn(b"400", response.split(b"\r\n")[0])

    def test_invalid_content_length_rejected(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"POST /api/tenants HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: abc\r\n"
                b"Connection: close\r\n\r\n")
            response = sock.recv(4096)
        self.assertIn(b"400", response.split(b"\r\n")[0])

    def test_token_validation_and_bind_rules(self) -> None:
        with self.assertRaises(ValueError):
            web.make_server(self.db_path, "127.0.0.1", 0, token="short")
        with self.assertRaises(ValueError):
            web.make_server(self.db_path, "127.0.0.1", 0,
                            token="has spaces in it........")
        with self.assertRaises(ValueError):
            web.make_server(self.db_path, "0.0.0.0", 0, token=None)
        with self.assertRaises(ValueError):
            web.make_server(self.db_path, "192.0.2.1", 0, token=None)
        for bad_port in (-1, 65536, True, "8765"):
            with self.assertRaises(ValueError, msg=repr(bad_port)):
                web.make_server(self.db_path, "127.0.0.1", bad_port,
                                token=TOKEN)
        with self.assertRaises(ValueError):
            web.make_server(self.db_path, "", 0, token=TOKEN)

    def test_generated_token_loopback(self) -> None:
        server, port = self.start_extra_server(token=None)
        self.assertGreaterEqual(len(server.token), 32)
        status, _h, _d = self.request(
            "GET", "/api/properties", port=port,
            headers={"Authorization": f"Bearer {server.token}"})
        self.assertEqual(status, 200)

    def test_serve_prints_generated_token_once(self) -> None:
        fake = mock.Mock()
        fake.token = "generated-token-0123456789"
        stderr = io.StringIO()
        with mock.patch.object(web, "make_server", return_value=fake), \
                redirect_stderr(stderr):
            web.serve(self.db_path, token=None)
        self.assertEqual(stderr.getvalue().count(fake.token), 1)
        fake.serve_forever.assert_called_once()
        fake.server_close.assert_called_once()

    def test_serve_with_token_prints_nothing(self) -> None:
        fake = mock.Mock()
        fake.token = TOKEN
        stderr = io.StringIO()
        with mock.patch.object(web, "make_server", return_value=fake), \
                redirect_stderr(stderr):
            web.serve(self.db_path, token=TOKEN)
        self.assertNotIn(TOKEN, stderr.getvalue())

    def test_is_loopback_host(self) -> None:
        for host in ("127.0.0.1", "127.5.0.9", "localhost", "LOCALHOST.",
                     "::1", "[::1]"):
            self.assertTrue(web.is_loopback_host(host), host)
        for host in ("0.0.0.0", "::", "192.168.1.1", "example.com", "",
                     None, 42):
            self.assertFalse(web.is_loopback_host(host), repr(host))

    def test_memory_database_server(self) -> None:
        server = web.make_server(":memory:", "127.0.0.1", 0, token=TOKEN)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        thread.start()
        self.addCleanup(self._stop, server, thread)
        port = server.server_address[1]
        status, _h, data = self.request(
            "POST", "/api/tenants", body={"name": "DEMO Tenant"},
            headers=self.bearer(), port=port)
        self.assertEqual(status, 201, data)
        status, _h, data = self.request(
            "GET", "/api/tenants", headers=self.bearer(), port=port)
        self.assertEqual(len(json.loads(data)["tenants"]), 1)


class TestWebApi(WebBase):
    def test_create_chain_and_lists(self) -> None:
        prop, unit, tenant, lease = self.create_chain()
        self.assertEqual(lease["status"], "active")
        for path, key in (("/api/properties", "properties"),
                          ("/api/units", "units"),
                          ("/api/tenants", "tenants"),
                          ("/api/leases", "leases"),
                          ("/api/maintenance", "maintenance")):
            status, payload = self.get_json(path)
            self.assertEqual(status, 200, path)
            self.assertIsInstance(payload[key], list, path)
        status, payload = self.get_json("/api/units")
        self.assertEqual(payload["units"][0]["status"], "occupied")

    def test_dashboard_and_arrears(self) -> None:
        _p, _u, _t, lease = self.create_chain()
        status, payload = self.get_json("/api/dashboard?as_of=2026-03-15")
        self.assertEqual(status, 200)
        self.assertIn("counts", payload)
        self.assertEqual(payload["arrears_count"], 1)
        status, payload = self.get_json("/api/arrears?as_of=2026-03-15")
        self.assertEqual(status, 200)
        self.assertEqual(payload["as_of"], "2026-03-15")
        self.assertEqual(len(payload["arrears"]), 1)
        self.assertEqual(payload["arrears"][0]["lease_id"], lease["id"])

    def test_as_of_validation(self) -> None:
        for path in ("/api/dashboard?as_of=2026-02-30",
                     "/api/dashboard?as_of=15-03-2026",
                     "/api/arrears?as_of=1999-01-01",
                     "/api/dashboard?as_of=2026-01-01&as_of=2026-01-02",
                     "/api/dashboard?bogus=1"):
            status, payload = self.get_json(path)
            self.assertEqual(status, 400, path)
            self.assertIn("error", payload)

    def test_list_filters(self) -> None:
        prop, unit, tenant, lease = self.create_chain()
        status, payload = self.get_json("/api/units?status=occupied")
        self.assertEqual(len(payload["units"]), 1)
        status, payload = self.get_json("/api/units?status=vacant")
        self.assertEqual(payload["units"], [])
        status, payload = self.get_json(
            f"/api/leases?unit_id={unit['id']}&tenant_id={tenant['id']}"
            "&status=active")
        self.assertEqual(len(payload["leases"]), 1)
        status, payload = self.get_json(
            f"/api/units?property_id={prop['id']}")
        self.assertEqual(len(payload["units"]), 1)
        for path in ("/api/units?status=bogus", "/api/units?property_id=abc",
                     "/api/units?property_id=0", "/api/tenants?bogus=1",
                     "/api/leases?unit_id=-1"):
            status, _payload = self.get_json(path)
            self.assertEqual(status, 400, path)

    def test_create_property_defaults_and_status(self) -> None:
        status, prop = self.post_json("/api/properties", {
            "name": "DEMO Archived", "address": "1 Demo Street",
            "city": "Demotown", "kind": "commercial", "status": "archived",
        })
        self.assertEqual(status, 201, prop)
        self.assertEqual(prop["status"], "archived")
        self.assertRegex(prop["created_on"], r"^\d{4}-\d{2}-\d{2}$")

    def test_create_tenant_archived(self) -> None:
        status, tenant = self.post_json("/api/tenants", {
            "name": "DEMO Old", "status": "archived"})
        self.assertEqual(status, 201, tenant)
        self.assertEqual(tenant["status"], "archived")

    def test_create_lease_draft_via_status_and_activate_flag(self) -> None:
        prop, unit, tenant, _lease = self.create_chain()
        status, unit2 = self.post_json("/api/units", {
            "property_id": prop["id"], "label": "2B", "bedrooms": 1,
            "bathrooms": 1, "area_sqm": 50, "monthly_rent_cents": 90000})
        self.assertEqual(status, 201, unit2)
        base = {"unit_id": unit2["id"], "tenant_id": tenant["id"],
                "start_on": "2026-01-01", "end_on": "2026-12-31",
                "monthly_rent_cents": 90000}
        status, draft = self.post_json("/api/leases",
                                       {**base, "status": "draft"})
        self.assertEqual(status, 201, draft)
        self.assertEqual(draft["status"], "draft")
        status, payload = self.post_json(
            "/api/leases", {**base, "status": "ended"})
        self.assertEqual(status, 400)
        status, payload = self.post_json(
            "/api/leases", {**base, "status": "draft", "activate": True})
        self.assertEqual(status, 400)

    def test_overlapping_active_lease_conflict_409(self) -> None:
        _p, unit, tenant, _l = self.create_chain()
        status, payload = self.post_json("/api/leases", {
            "unit_id": unit["id"], "tenant_id": tenant["id"],
            "start_on": "2026-06-01", "end_on": "2027-05-31",
            "monthly_rent_cents": 150000})
        self.assertEqual(status, 409, payload)
        self.assertIn("error", payload)

    def test_record_payment_and_errors(self) -> None:
        _p, _u, _t, lease = self.create_chain()
        status, payment = self.post_json("/api/payments", {
            "lease_id": lease["id"], "amount_cents": 150000,
            "paid_on": "2026-01-05"})
        self.assertEqual(status, 201, payment)
        self.assertEqual(payment["period"], "2026-01")
        self.assertEqual(payment["method"], "bank")
        status, _ = self.post_json("/api/payments", {
            "lease_id": 987654, "amount_cents": 1, "paid_on": "2026-01-05"})
        self.assertEqual(status, 404)
        status, _ = self.post_json("/api/payments", {
            "lease_id": lease["id"], "amount_cents": 1,
            "paid_on": "2027-01-05", "period": "2027-01"})
        self.assertEqual(status, 400)

    def test_payment_on_draft_lease_409(self) -> None:
        _p, _u, _t, lease = seed_lease(self.service, activate=False)
        status, _payload = self.post_json("/api/payments", {
            "lease_id": lease.id, "amount_cents": 100,
            "paid_on": "2026-01-05"})
        self.assertEqual(status, 409)

    def test_maintenance_and_expense_creation(self) -> None:
        prop, unit, _t, _l = self.create_chain()
        status, req = self.post_json("/api/maintenance", {
            "unit_id": unit["id"], "title": "DEMO leak",
            "priority": "urgent", "reported_on": "2026-02-01"})
        self.assertEqual(status, 201, req)
        self.assertEqual(req["status"], "open")
        status, payload = self.get_json("/api/maintenance?status=open")
        self.assertEqual(len(payload["maintenance"]), 1)
        status, expense = self.post_json("/api/expenses", {
            "property_id": prop["id"], "unit_id": unit["id"],
            "category": "repairs", "amount_cents": 25000,
            "incurred_on": "2026-02-02", "vendor": "DEMO Vendor"})
        self.assertEqual(status, 201, expense)
        status, expense = self.post_json("/api/expenses", {
            "property_id": prop["id"], "unit_id": None,
            "category": "tax", "amount_cents": 100000,
            "incurred_on": "2026-02-02"})
        self.assertEqual(status, 201, expense)

    def test_expense_unit_of_other_property_400(self) -> None:
        prop, unit, _t, _l = self.create_chain()
        status, other = self.post_json("/api/properties", {
            "name": "DEMO Other", "address": "9 Demo Street",
            "city": "Demotown", "kind": "mixed",
            "created_on": "2026-01-01"})
        self.assertEqual(status, 201, other)
        status, _payload = self.post_json("/api/expenses", {
            "property_id": other["id"], "unit_id": unit["id"],
            "category": "tax", "amount_cents": 100,
            "incurred_on": "2026-02-02"})
        self.assertEqual(status, 400)

    def test_unknown_parent_ids(self) -> None:
        status, _ = self.post_json("/api/units", {
            "property_id": 987654, "label": "X", "bedrooms": 1,
            "bathrooms": 1, "area_sqm": 10, "monthly_rent_cents": 1})
        self.assertIn(status, (400, 404))
        status, _ = self.post_json("/api/maintenance", {
            "unit_id": 987654, "title": "DEMO leak"})
        self.assertEqual(status, 404)
        status, _ = self.post_json("/api/expenses", {
            "property_id": 987654, "category": "tax", "amount_cents": 1,
            "incurred_on": "2026-01-01"})
        self.assertEqual(status, 404)

    def test_strict_json_types(self) -> None:
        cases = [
            ("/api/tenants", {"name": "DEMO", "bogus": 1}),       # unknown
            ("/api/tenants", {}),                                  # missing
            ("/api/tenants", {"name": 42}),                        # str type
            ("/api/tenants", {"name": None}),
            ("/api/units", {"property_id": True, "label": "X",
                            "bedrooms": 1, "bathrooms": 1, "area_sqm": 1,
                            "monthly_rent_cents": 1}),             # bool int
            ("/api/units", {"property_id": 1.0, "label": "X",
                            "bedrooms": 1, "bathrooms": 1, "area_sqm": 1,
                            "monthly_rent_cents": 1}),             # float int
            ("/api/units", {"property_id": "1", "label": "X",
                            "bedrooms": 1, "bathrooms": 1, "area_sqm": 1,
                            "monthly_rent_cents": 1}),             # string int
            ("/api/leases", {"unit_id": 1, "tenant_id": 1,
                             "start_on": "2026-01-01",
                             "end_on": "2026-12-31",
                             "monthly_rent_cents": 1,
                             "activate": "yes"}),                  # bool type
            ("/api/payments", {"lease_id": 1, "amount_cents": 1,
                               "paid_on": "2026-01-01", "period": 202601}),
            ("/api/expenses", {"property_id": 1, "unit_id": "1",
                               "category": "tax", "amount_cents": 1,
                               "incurred_on": "2026-01-01"}),
        ]
        for path, body in cases:
            status, payload = self.post_json(path, body)
            self.assertEqual(status, 400, (path, body, payload))

    def test_malformed_json_bodies(self) -> None:
        for raw in ("{not json", "[1,2]", '"text"', "42", "",
                    '{"name": "A", "name": "B"}',
                    '{"name": NaN}', '{"name": Infinity}'):
            status, _h, data = self.request(
                "POST", "/api/tenants", raw_body=raw,
                headers=self.bearer({"Content-Type": "application/json"}))
            self.assertEqual(status, 400, raw)

    def test_json_content_type_required(self) -> None:
        status, _h, _d = self.request(
            "POST", "/api/tenants", raw_body='{"name": "DEMO"}',
            headers=self.bearer({"Content-Type": "text/plain"}))
        self.assertEqual(status, 400)
        status, _h, _d = self.request(
            "POST", "/api/tenants", raw_body='{"name": "DEMO"}',
            headers=self.bearer(
                {"Content-Type": "application/json; charset=utf-8"}))
        self.assertEqual(status, 201)

    def test_domain_validation_400(self) -> None:
        status, _ = self.post_json("/api/properties", {
            "name": "DEMO", "address": "1 Street", "city": "Demotown",
            "kind": "castle", "created_on": "2026-01-01"})
        self.assertEqual(status, 400)
        status, _ = self.post_json("/api/tenants",
                                   {"name": "DEMO", "email": "nope"})
        self.assertEqual(status, 400)
        status, _ = self.post_json("/api/tenants", {"name": "   "})
        self.assertEqual(status, 400)

    def test_dashboard_html_authenticated(self) -> None:
        self.create_chain()
        status, headers, data = self.request(
            "GET", "/?as_of=2026-03-15", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn(b"DEMO House", data)
        self.assertIn(b"DEMO Tenant", data)
        self.assertIn("text/html", headers["content-type"])

    def test_error_responses_are_json_without_traceback(self) -> None:
        status, headers, data = self.request(
            "POST", "/api/tenants", body={"name": 1},
            headers=self.bearer())
        self.assertEqual(status, 400)
        self.assertIn("application/json", headers["content-type"])
        self.assertNotIn(b"Traceback", data)
        self.assertEqual(set(json.loads(data)), {"error"})


if __name__ == "__main__":
    unittest.main()
