"""Tests for gymdesk.io_csv and gymdesk.web (Builder C).

CSV tests run against a real Store/GymService on a temp file.
Web tests run a real server on a loopback ephemeral port only.
All data is fictional and DEMO-prefixed where it is a name.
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

from gymdesk import io_csv, web
from gymdesk.errors import ValidationError
from gymdesk.services import GymService
from gymdesk.store import Store

TOKEN = "test-token-0123456789abcdef"


def make_store(directory: str, name: str = "test.db"):
    path = os.path.join(directory, name)
    store = Store(path)
    store.init_schema()
    return path, store, GymService(store)


def seed_gym(service: GymService):
    """One plan/member/trainer/subscription/session.

    Subscription runs 2026-01-01..2026-01-30 (30-day plan).
    Returns (plan, member, trainer, subscription, session).
    """
    plan = service.create_plan(
        name="DEMO Monthly", duration_days=30, price_cents=10000,
        max_checkins=0,
    )
    member = service.create_member(
        name="DEMO Member", email="member@example.com",
        phone="+1 (555) 010-2030", joined_on="2026-01-01",
    )
    trainer = service.create_trainer(
        name="DEMO Trainer", specialty="Yoga")
    subscription = service.create_subscription(
        member_id=member.id, plan_id=plan.id, start_on="2026-01-01")
    session = service.create_session(
        trainer_id=trainer.id, title="DEMO Yoga",
        session_on="2026-01-10", start_time="10:00",
        duration_min=60, capacity=1, room="Studio A",
    )
    return plan, member, trainer, subscription, session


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
    def test_export_members_header_and_row(self) -> None:
        seed_gym(self.service)
        text = io_csv.export_csv(self.store, "members")
        lines = text.strip().split("\n")
        self.assertEqual(lines[0], "id,name,email,phone,status,joined_on")
        self.assertIn("DEMO Member", lines[1])
        self.assertIn("member@example.com", lines[1])
        self.assertTrue(text.endswith("\n"))

    def test_export_plans_header(self) -> None:
        seed_gym(self.service)
        text = io_csv.export_csv(self.store, "plans")
        self.assertEqual(
            text.split("\n")[0],
            "id,name,duration_days,price_cents,max_checkins,status",
        )
        self.assertIn("DEMO Monthly,30,10000,0,active", text)

    def test_export_trainers_header(self) -> None:
        seed_gym(self.service)
        text = io_csv.export_csv(self.store, "trainers")
        self.assertEqual(text.split("\n")[0], "id,name,specialty,status")
        self.assertIn("DEMO Trainer,Yoga,active", text)

    def test_export_payments_header(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        self.service.record_payment(
            subscription_id=sub.id, amount_cents=10000,
            paid_on="2026-01-05", method="card", reference="REF-1")
        text = io_csv.export_csv(self.store, "payments")
        self.assertEqual(
            text.split("\n")[0],
            "id,subscription_id,amount_cents,paid_on,method,reference",
        )
        self.assertIn("REF-1", text)

    def test_export_empty_entity_is_header_only(self) -> None:
        text = io_csv.export_csv(self.store, "trainers")
        self.assertEqual(text, "id,name,specialty,status\n")

    def test_export_unknown_entity_rejected(self) -> None:
        for bad in ("subscriptions", "sessions", "", "Members", None, 3):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                io_csv.export_csv(self.store, bad)

    def test_export_formula_injection_guarded(self) -> None:
        for name in ("=cmd", "+cmd", "-cmd", "@cmd", "'=cmd", "''=cmd"):
            self.service.create_trainer(name=name)
        text = io_csv.export_csv(self.store, "trainers")
        for guarded in ("'=cmd", "'+cmd", "'-cmd", "'@cmd",
                        "''=cmd", "'''=cmd"):
            self.assertIn(guarded, text)
        for line in text.strip().split("\n")[1:]:
            cell = line.split(",", 2)[1]
            self.assertTrue(cell.startswith("'"), line)

    def test_guard_unguard_round_trip_units(self) -> None:
        for value in ("", "plain", "=x", "'=x", "''=x", "'''@x", "\tx",
                      "\rx", "'\tx", "a=b", "'plain", "''plain"):
            self.assertEqual(io_csv._unguard(io_csv._guard(value)), value)

    def test_export_quotes_commas_and_quotes(self) -> None:
        self.service.create_trainer(
            name='DEMO "Quoted", Coach', specialty="Spin, HIIT")
        text = io_csv.export_csv(self.store, "trainers")
        store2, service2 = self.fresh()
        result = io_csv.import_csv(service2, "trainers", text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        imported = store2.list_trainers()[0]
        self.assertEqual(imported.name, 'DEMO "Quoted", Coach')
        self.assertEqual(imported.specialty, "Spin, HIIT")

    def test_export_ordered_by_id(self) -> None:
        for name in ("DEMO B", "DEMO A", "DEMO C"):
            self.service.create_trainer(name=name)
        lines = io_csv.export_csv(self.store, "trainers").strip().split("\n")[1:]
        self.assertEqual([line.split(",")[0] for line in lines],
                         ["1", "2", "3"])


class TestCsvImport(CsvBase):
    def test_import_members_ignores_id_and_applies_status(self) -> None:
        text = (
            "id,name,email,phone,status,joined_on\n"
            "999,DEMO Member,member@example.com,,active,2026-01-01\n"
            ",DEMO Old,,,archived,2025-06-01\n"
        )
        result = io_csv.import_csv(self.service, "members", text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        members = self.store.list_members()
        self.assertEqual([m.id for m in members], [1, 2])
        self.assertEqual(members[1].status, "archived")
        self.assertEqual(members[1].email, "")

    def test_import_plans_archived_and_defaults(self) -> None:
        text = (
            "id,name,duration_days,price_cents,max_checkins,status\n"
            "7,DEMO Annual,365,90000,,archived\n"
            "8,DEMO Monthly,30,10000,12,ACTIVE\n"
        )
        result = io_csv.import_csv(self.service, "plans", text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        plans = self.store.list_plans()
        self.assertEqual(plans[0].status, "archived")
        self.assertEqual(plans[0].max_checkins, 0)
        self.assertEqual(plans[1].max_checkins, 12)
        self.assertEqual(plans[1].status, "active")

    def test_import_duplicate_plan_name_row_error(self) -> None:
        text = (
            "id,name,duration_days,price_cents,max_checkins,status\n"
            "1,DEMO Monthly,30,10000,0,active\n"
            "2,DEMO Monthly,30,10000,0,active\n"
            "3,DEMO Other,30,10000,0,active\n"
        )
        result = io_csv.import_csv(self.service, "plans", text)
        self.assertEqual(result["imported"], 2)
        self.assertEqual([e["row"] for e in result["errors"]], [3])
        self.assertEqual(len(self.store.list_plans()), 2)

    def test_import_trainers_empty_specialty_and_status(self) -> None:
        text = (
            "id,name,specialty,status\n"
            "1,DEMO Coach,,archived\n"
            "2,DEMO Two,Pilates,\n"
        )
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        trainers = self.store.list_trainers()
        self.assertEqual(trainers[0].status, "archived")
        self.assertEqual(trainers[0].specialty, "")
        self.assertEqual(trainers[1].status, "active")

    def test_invalid_status_validated_before_creation(self) -> None:
        # A bogus status must not leave a half-created row behind.
        text = (
            "id,name,email,phone,status,joined_on\n"
            "1,DEMO Member,,,deleted,2026-01-01\n"
        )
        result = io_csv.import_csv(self.service, "members", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(self.store.list_members(), [])

    def test_import_payments_valid_and_defaults(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            f"99,{sub.id},5000,2026-01-05,CARD,REF-9\n"
            f"100,{sub.id},5000,2026-01-06,,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result, {"imported": 2, "errors": []})
        payments = self.store.list_payments()
        self.assertEqual(payments[0].method, "card")
        self.assertEqual(payments[1].method, "card")  # empty -> card

    def test_import_payment_unknown_subscription_row_error(self) -> None:
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            "1,987654,10000,2026-01-05,card,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(result["errors"][0]["row"], 2)
        self.assertEqual(set(result["errors"][0]), {"row", "message"})

    def test_import_payment_cancelled_subscription_row_error(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        self.service.cancel_subscription(subscription_id=sub.id)
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            f"1,{sub.id},10000,2026-01-05,card,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(self.store.list_payments(), [])

    def test_duplicate_payment_reimport_blocked(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            f"1,{sub.id},10000,2026-01-05,card,REF-1\n"
        )
        first = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(first, {"imported": 1, "errors": []})
        second = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(second["imported"], 0)
        self.assertIn("duplicate payment", second["errors"][0]["message"])
        self.assertEqual(len(self.store.list_payments()), 1)

    def test_duplicate_payment_within_one_file(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        row = f"1,{sub.id},10000,2026-01-05,card,REF-1\n"
        text = ("id,subscription_id,amount_cents,paid_on,method,"
                "reference\n" + row + row)
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [3])

    def test_payment_distinct_reference_not_duplicate(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            f"1,{sub.id},10000,2026-01-05,card,REF-1\n"
            f"2,{sub.id},10000,2026-01-05,card,REF-2\n"
            f"3,{sub.id},10000,2026-01-05,cash,REF-1\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result, {"imported": 3, "errors": []})

    def test_formula_names_round_trip_exactly(self) -> None:
        names = ["=cmd", "'=cmd", "''=cmd", "+plus", "-minus", "@at"]
        for name in names:
            self.service.create_trainer(name=name)
        text = io_csv.export_csv(self.store, "trainers")
        store2, service2 = self.fresh()
        result = io_csv.import_csv(service2, "trainers", text)
        self.assertEqual(result, {"imported": len(names), "errors": []})
        self.assertEqual([t.name for t in store2.list_trainers()], names)

    def test_formula_payment_reference_round_trip(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        self.service.record_payment(
            subscription_id=sub.id, amount_cents=100,
            paid_on="2026-01-05", method="card", reference="=SUM(A1:A2)")
        text = io_csv.export_csv(self.store, "payments")
        self.assertIn("'=SUM(A1:A2)", text)
        store2, service2 = self.fresh()
        _p2, _m2, _t2, sub2, _s2 = seed_gym(service2)
        self.assertEqual(sub2.id, sub.id)
        result = io_csv.import_csv(service2, "payments", text)
        self.assertEqual(result, {"imported": 1, "errors": []})
        self.assertEqual(store2.list_payments()[0].reference, "=SUM(A1:A2)")

    def test_full_round_trip_all_entities(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        self.service.record_payment(
            subscription_id=sub.id, amount_cents=10000,
            paid_on="2026-01-05", reference="REF-1")
        exports = {entity: io_csv.export_csv(self.store, entity)
                   for entity in io_csv.ENTITIES}
        store2, service2 = self.fresh()
        for entity in ("members", "plans", "trainers"):
            result = io_csv.import_csv(service2, entity, exports[entity])
            self.assertEqual(result["errors"], [], entity)
        # Subscriptions are not a CSV entity; recreate one (same id
        # in a fresh database) so subscription_id resolves.
        member2 = store2.list_members()[0]
        plan2 = store2.list_plans()[0]
        sub2 = service2.create_subscription(
            member_id=member2.id, plan_id=plan2.id, start_on="2026-01-01")
        self.assertEqual(sub2.id, sub.id)
        result = io_csv.import_csv(service2, "payments", exports["payments"])
        self.assertEqual(result, {"imported": 1, "errors": []})
        self.assertEqual(store2.list_payments()[0].amount_cents, 10000)

    def test_header_mismatch_raises_and_imports_nothing(self) -> None:
        text = "name,specialty,status\nDEMO Coach,,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(self.store.list_trainers(), [])

    def test_header_must_match_exactly_whitespace(self) -> None:
        text = "id, name,specialty,status\n1,DEMO Coach,,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "trainers", text)

    def test_bom_tolerated(self) -> None:
        text = "\ufeffid,name,specialty,status\n1,DEMO Coach,,active\n"
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 1)

    def test_empty_input_raises(self) -> None:
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "trainers", "")

    def test_non_text_input_raises(self) -> None:
        for bad in (b"id,name\n", None, 42, ["id"]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                io_csv.import_csv(self.service, "trainers", bad)

    def test_unknown_entity_import_raises(self) -> None:
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "subscriptions", "id\n1\n")

    def test_size_bound_raises_before_import(self) -> None:
        header = "id,name,specialty,status\n"
        text = header + "1," + "x" * io_csv.MAX_IMPORT_BYTES + ",,active\n"
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(self.store.list_trainers(), [])

    def test_row_bound_raises_before_import(self) -> None:
        rows = "".join(f"{i},DEMO Coach {i},,active\n"
                       for i in range(io_csv.MAX_IMPORT_ROWS + 1))
        text = "id,name,specialty,status\n" + rows
        with self.assertRaises(ValidationError):
            io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(self.store.list_trainers(), [])

    def test_wrong_column_count_is_row_error(self) -> None:
        text = (
            "id,name,specialty,status\n"
            "1,DEMO Short\n"
            "2,DEMO Fine,,active\n"
            "3,DEMO Long,,active,extra\n"
        )
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2, 4])

    def test_blank_lines_skipped_row_numbers_kept(self) -> None:
        text = (
            "id,name,specialty,status\n"
            "\n"
            "1,,,active\n"
            "2,DEMO Fine,,active\n"
        )
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["errors"][0]["row"], 3)

    def test_strict_integer_parsing(self) -> None:
        header = ("id,name,duration_days,price_cents,max_checkins,"
                  "status\n")
        for bad in ("2.0", "1_0", "true", "1e3", "99999999999999999999",
                    "0x10", ""):
            text = header + f"1,DEMO Plan,{bad},10000,0,active\n"
            result = io_csv.import_csv(self.service, "plans", text)
            self.assertEqual(result["imported"], 0, bad)
            self.assertIn("duration_days", result["errors"][0]["message"],
                          bad)

    def test_integer_bounds(self) -> None:
        header = ("id,name,duration_days,price_cents,max_checkins,"
                  "status\n")
        cases = [
            "1,DEMO A,0,10000,0,active\n",          # duration < 1
            "1,DEMO A,731,10000,0,active\n",        # duration > 730
            "1,DEMO A,30,0,0,active\n",             # price not > 0
            f"1,DEMO A,30,{10 ** 12 + 1},0,active\n",  # price cap
            "1,DEMO A,30,10000,10001,active\n",     # max_checkins cap
            "1,DEMO A,30,10000,-1,active\n",        # negative checkins
        ]
        for row in cases:
            result = io_csv.import_csv(self.service, "plans", header + row)
            self.assertEqual(result["imported"], 0, row)
        ok = header + f"1,DEMO MAX,730,{10 ** 12},10000,active\n"
        result = io_csv.import_csv(self.service, "plans", ok)
        self.assertEqual(result, {"imported": 1, "errors": []})

    def test_payment_amount_must_be_positive(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        header = ("id,subscription_id,amount_cents,paid_on,method,"
                  "reference\n")
        for amount in ("0", "-100", "10.5"):
            text = header + f"1,{sub.id},{amount},2026-01-05,card,\n"
            result = io_csv.import_csv(self.service, "payments", text)
            self.assertEqual(result["imported"], 0, amount)

    def test_choice_validation(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        text = (
            "id,subscription_id,amount_cents,paid_on,method,reference\n"
            f"1,{sub.id},100,2026-01-05,bitcoin,\n"
            f"2,{sub.id},100,2026-01-05,Bank,\n"
        )
        result = io_csv.import_csv(self.service, "payments", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2])
        self.assertEqual(self.store.list_payments()[0].method, "bank")

    def test_empty_required_and_overlong_text(self) -> None:
        text = (
            "id,name,email,phone,status,joined_on\n"
            "1,,,,active,2026-01-01\n"
            f"2,{'x' * 201},,,active,2026-01-01\n"
            f"3,DEMO Fine,{'a' * 190}@example.com,,active,2026-01-01\n"
        )
        result = io_csv.import_csv(self.service, "members", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 3)

    def test_nul_and_oversized_cells_rejected(self) -> None:
        text = ("id,name,specialty,status\n"
                "1,DEMO\x00Coach,,active\n")
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 0)
        text = ("id,name,specialty,status\n"
                f"1,{'x' * (io_csv.MAX_CELL_CHARS + 1)},,active\n")
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 0)
        self.assertIn("cell exceeds", result["errors"][0]["message"])

    def test_lone_surrogate_is_row_error_not_crash(self) -> None:
        text = (
            "id,name,specialty,status\n"
            "1,DEMO \ud800Coach,,active\n"
            "2,DEMO Fine,,active\n"
        )
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2])
        # The error message itself must be UTF-8 encodable.
        result["errors"][0]["message"].encode("utf-8")

    def test_junk_id_is_row_error_empty_id_ok(self) -> None:
        text = (
            "id,name,specialty,status\n"
            "abc,DEMO Bad,,active\n"
            "-1,DEMO Negative,,active\n"
            ",DEMO Fine,,active\n"
        )
        result = io_csv.import_csv(self.service, "trainers", text)
        self.assertEqual(result["imported"], 1)
        self.assertEqual([e["row"] for e in result["errors"]], [2, 3])

    def test_invalid_email_and_phone_row_errors(self) -> None:
        text = (
            "id,name,email,phone,status,joined_on\n"
            "1,DEMO A,not-an-email,,active,2026-01-01\n"
            "2,DEMO B,,call-me,active,2026-01-01\n"
        )
        result = io_csv.import_csv(self.service, "members", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 2)

    def test_invalid_dates_row_errors(self) -> None:
        text = (
            "id,name,email,phone,status,joined_on\n"
            "1,DEMO A,,,active,2026-02-30\n"
            "2,DEMO B,,,active,01/01/2026\n"
            "3,DEMO C,,,active,\n"
        )
        result = io_csv.import_csv(self.service, "members", text)
        self.assertEqual(result["imported"], 0)
        self.assertEqual(len(result["errors"]), 3)

    def test_convenience_wrappers(self) -> None:
        seed_gym(self.service)
        self.assertIn("DEMO Member",
                      io_csv.export_members_csv(self.store))
        self.assertIn("DEMO Monthly", io_csv.export_plans_csv(self.store))
        self.assertIn("DEMO Trainer",
                      io_csv.export_trainers_csv(self.store))
        self.assertTrue(io_csv.export_payments_csv(self.store).startswith(
            "id,subscription_id"))
        result = io_csv.import_trainers_csv(
            self.service, "id,name,specialty,status\n1,DEMO New,,active\n")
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
        status, plan = self.post_json("/api/plans", {
            "name": "DEMO Monthly", "duration_days": 30,
            "price_cents": 10000,
        })
        self.assertEqual(status, 201, plan)
        status, member = self.post_json("/api/members", {
            "name": "DEMO Member", "email": "member@example.com",
            "joined_on": "2026-01-01",
        })
        self.assertEqual(status, 201, member)
        status, trainer = self.post_json("/api/trainers", {
            "name": "DEMO Trainer", "specialty": "Yoga"})
        self.assertEqual(status, 201, trainer)
        status, subscription = self.post_json("/api/subscriptions", {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_on": "2026-01-01",
        })
        self.assertEqual(status, 201, subscription)
        status, session = self.post_json("/api/sessions", {
            "trainer_id": trainer["id"], "title": "DEMO Yoga",
            "session_on": "2026-01-10", "start_time": "10:00",
            "duration_min": 60, "capacity": 1, "room": "Studio A",
        })
        self.assertEqual(status, 201, session)
        return plan, member, trainer, subscription, session


class TestWebAuth(WebBase):
    def test_unauthenticated_api_401_json(self) -> None:
        status, payload = self.get_json("/api/members", headers={})
        self.assertEqual(status, 401)
        self.assertIn("error", payload)

    def test_wrong_bearer_401(self) -> None:
        status, _ = self.get_json(
            "/api/members",
            headers={"Authorization": "Bearer wrong-token-0123456789"})
        self.assertEqual(status, 401)

    def test_token_in_query_never_authenticates(self) -> None:
        status, _ = self.get_json(f"/api/members?token={TOKEN}",
                                  headers={})
        self.assertEqual(status, 401)

    def test_master_token_in_cookie_rejected(self) -> None:
        status, _ = self.get_json(
            "/api/members",
            headers={"Cookie": f"gymdesk_session={TOKEN}"})
        self.assertEqual(status, 401)

    def test_bearer_auth_works_case_insensitive_scheme(self) -> None:
        status, payload = self.get_json(
            "/api/members",
            headers={"Authorization": f"bearer {TOKEN}"})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"members": []})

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
        status, payload = self.get_json("/api/members",
                                        headers={"Cookie": cookie})
        self.assertEqual(status, 200)

    def test_login_form_redirects_with_cookie(self) -> None:
        status, headers, _data = self.request(
            "POST", "/login", raw_body=urlencode({"token": TOKEN}),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        self.assertIn("gymdesk_session=", headers["set-cookie"])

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
        status, _ = self.get_json("/api/members",
                                  headers={"Cookie": cookie})
        self.assertEqual(status, 401)

    def test_logout_revokes_session(self) -> None:
        cookie, csrf, _h = self.login()
        status, _headers, _d = self.request(
            "POST", "/logout", body={},
            headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 200)
        status, _ = self.get_json("/api/members",
                                  headers={"Cookie": cookie})
        self.assertEqual(status, 401)

    def test_duplicate_session_cookie_rejected(self) -> None:
        cookie, _csrf, _h = self.login()
        status, _ = self.get_json(
            "/api/members", headers={"Cookie": f"{cookie}; {cookie}"})
        self.assertEqual(status, 401)

    def test_cookie_secure_env_flag(self) -> None:
        with mock.patch.dict(os.environ,
                             {"GYMDESK_COOKIE_SECURE": "1"}):
            _cookie, _csrf, headers = self.login()
        self.assertIn("Secure", headers["set-cookie"])

    def test_csrf_required_for_cookie_post(self) -> None:
        cookie, csrf, _h = self.login()
        body = {"name": "DEMO Trainer"}
        status, _ = self.post_json("/api/trainers", body,
                                   headers={"Cookie": cookie})
        self.assertEqual(status, 403)
        status, _ = self.post_json(
            "/api/trainers", body,
            headers={"Cookie": cookie, "X-CSRF-Token": "bogus"})
        self.assertEqual(status, 403)
        status, payload = self.post_json(
            "/api/trainers", body,
            headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 201, payload)

    def test_csrf_via_json_field(self) -> None:
        cookie, csrf, _h = self.login()
        status, payload = self.post_json(
            "/api/trainers", {"name": "DEMO Trainer", "csrf_token": csrf},
            headers={"Cookie": cookie})
        self.assertEqual(status, 201, payload)

    def test_bearer_post_exempt_from_csrf(self) -> None:
        status, payload = self.post_json("/api/trainers",
                                         {"name": "DEMO Trainer"})
        self.assertEqual(status, 201, payload)

    def test_csrf_token_for_helper(self) -> None:
        self.assertEqual(web.csrf_token_for(TOKEN), self.server.csrf_token)
        self.assertNotIn(TOKEN, web.csrf_token_for(TOKEN))


class TestWebSecurity(WebBase):
    def test_security_headers(self) -> None:
        _status, headers, _d = self.request(
            "GET", "/api/members", headers=self.bearer())
        self.assertEqual(headers["content-security-policy"],
                         "default-src 'self'")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertEqual(headers["cache-control"], "no-store")

    def test_security_headers_on_framework_error(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"FOO /api/members HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\nConnection: close\r\n\r\n")
            response = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        head = response.split(b"\r\n\r\n")[0].lower()
        self.assertIn(b"content-security-policy: default-src 'self'", head)
        self.assertIn(b"x-frame-options: deny", head)

    def test_host_allowlist(self) -> None:
        for host, expected in (("127.0.0.1", 200),
                               (f"127.0.0.1:{self.port}", 200),
                               ("localhost", 200),
                               ("evil.example.com", 403),
                               ("127.0.0.1.evil.com", 403),
                               ("user@127.0.0.1", 403)):
            status, _h, _d = self.request(
                "GET", "/api/members",
                headers=self.bearer({"Host": host}))
            self.assertEqual(status, expected, host)

    def test_missing_host_rejected(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"GET /api/members HTTP/1.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Connection: close\r\n\r\n")
            response = sock.recv(4096)
        self.assertIn(b"403", response.split(b"\r\n")[0])

    def test_allow_any_host_env(self) -> None:
        with mock.patch.dict(os.environ,
                             {"GYMDESK_ALLOW_ANY_HOST": "1"}):
            status, _h, _d = self.request(
                "GET", "/api/members",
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
            "DELETE", "/api/members", headers=self.bearer())
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "GET")
        status, headers, _d = self.request(
            "GET", "/api/payments", headers=self.bearer())
        self.assertEqual(status, 405)
        self.assertEqual(headers["allow"], "POST")

    def test_dashboard_html_escapes_user_text(self) -> None:
        self.service.create_member(
            name="<script>alert(1)</script>", joined_on="2026-01-01")
        self.service.create_trainer(name="<b>DEMO</b> & Co")
        status, _h, data = self.request(
            "GET", "/?as_of=2026-06-01", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertNotIn(b"<script>alert(1)</script>", data)
        self.assertIn(b"&lt;script&gt;", data)
        self.assertIn(b"&lt;b&gt;DEMO&lt;/b&gt; &amp; Co", data)

    def test_body_size_bound(self) -> None:
        # Raw socket: declare an over-limit Content-Length but send
        # only a fragment.  The server must reject from the header
        # alone (400) without waiting for the whole body; sending
        # the full megabyte through http.client would race the
        # server closing the connection (broken pipe).
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"POST /api/trainers HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: "
                + str(web.MAX_BODY_BYTES + 1).encode() + b"\r\n"
                b"\r\n"
                b'{"name": "x')
            response = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        self.assertIn(b"400", response.split(b"\r\n")[0])
        self.assertIn(b"exceeds", response)

    def test_chunked_body_rejected(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"POST /api/trainers HTTP/1.1\r\n"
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
                b"POST /api/trainers HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Authorization: Bearer " + TOKEN.encode() + b"\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: abc\r\n"
                b"Connection: close\r\n\r\n")
            response = sock.recv(4096)
        self.assertIn(b"400", response.split(b"\r\n")[0])

    def test_early_error_closes_connection(self) -> None:
        # Unauthenticated POST with a body: the 401 is sent before
        # the body is consumed, so the connection must close rather
        # than parse the body as the next keep-alive request.
        body = b'{"name": "DEMO Trainer"}'
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sock:
            sock.sendall(
                b"POST /api/trainers HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                b"\r\n" + body)
            response = b""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                response += chunk
        head = response.split(b"\r\n\r\n")[0].lower()
        self.assertIn(b"401", head.split(b"\r\n")[0])
        self.assertIn(b"connection: close", head)

    def test_connection_cap_returns_503(self) -> None:
        slots = self.server._connection_slots
        acquired = 0
        try:
            while slots.acquire(blocking=False):
                acquired += 1
            self.assertEqual(acquired, web.MAX_CONNECTIONS)
            status, headers, _d = self.request(
                "GET", "/api/members", headers=self.bearer())
            self.assertEqual(status, 503)
            self.assertEqual(headers["x-frame-options"], "DENY")
        finally:
            for _ in range(acquired):
                slots.release()

    def test_socket_timeout_constant(self) -> None:
        self.assertGreater(web.HANDLER_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(web.HANDLER_TIMEOUT_SECONDS, 120)
        self.assertGreater(web.MAX_CONNECTIONS, 0)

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
            "GET", "/api/members", port=port,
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
            "POST", "/api/trainers", body={"name": "DEMO Trainer"},
            headers=self.bearer(), port=port)
        self.assertEqual(status, 201, data)
        status, _h, data = self.request(
            "GET", "/api/trainers", headers=self.bearer(), port=port)
        self.assertEqual(len(json.loads(data)["trainers"]), 1)


class TestWebApi(WebBase):
    def test_create_chain_and_lists(self) -> None:
        plan, member, trainer, subscription, session = self.create_chain()
        self.assertEqual(subscription["status"], "active")
        self.assertEqual(subscription["end_on"], "2026-01-30")
        self.assertEqual(subscription["price_cents"], 10000)
        for path, key in (("/api/members", "members"),
                          ("/api/plans", "plans"),
                          ("/api/trainers", "trainers"),
                          ("/api/subscriptions", "subscriptions"),
                          ("/api/sessions", "sessions")):
            status, payload = self.get_json(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(len(payload[key]), 1, path)

    def test_dashboard_arrears_expiring(self) -> None:
        _p, _m, _t, sub, _s = self.create_chain()
        status, payload = self.get_json("/api/dashboard?as_of=2026-01-15")
        self.assertEqual(status, 200)
        self.assertIn("counts", payload)
        status, payload = self.get_json("/api/arrears?as_of=2026-01-15")
        self.assertEqual(status, 200)
        self.assertEqual(payload["as_of"], "2026-01-15")
        self.assertEqual(len(payload["arrears"]), 1)
        self.assertIn("DEMO Member", json.dumps(payload["arrears"]))
        status, payload = self.get_json(
            "/api/expiring?as_of=2026-01-15&within_days=30")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["expiring"]), 1)
        status, payload = self.get_json(
            "/api/expiring?as_of=2026-01-15&within_days=7")
        self.assertEqual(payload["expiring"], [])

    def test_as_of_validation(self) -> None:
        for path in ("/api/dashboard?as_of=2026-02-30",
                     "/api/dashboard?as_of=15-03-2026",
                     "/api/arrears?as_of=1999-01-01",
                     "/api/expiring?within_days=abc",
                     "/api/expiring?within_days=-1",
                     "/api/dashboard?as_of=2026-01-01&as_of=2026-01-02",
                     "/api/dashboard?bogus=1",
                     "/api/sessions?session_on=2026-13-01"):
            status, payload = self.get_json(path)
            self.assertEqual(status, 400, path)
            self.assertIn("error", payload)

    def test_list_filters(self) -> None:
        plan, member, trainer, sub, session = self.create_chain()
        status, payload = self.get_json("/api/members?status=active")
        self.assertEqual(len(payload["members"]), 1)
        status, payload = self.get_json("/api/members?status=archived")
        self.assertEqual(payload["members"], [])
        status, payload = self.get_json(
            f"/api/subscriptions?member_id={member['id']}&status=active")
        self.assertEqual(len(payload["subscriptions"]), 1)
        status, payload = self.get_json(
            f"/api/sessions?trainer_id={trainer['id']}"
            "&session_on=2026-01-10")
        self.assertEqual(len(payload["sessions"]), 1)
        status, payload = self.get_json(
            "/api/sessions?session_on=2026-01-11")
        self.assertEqual(payload["sessions"], [])
        for path in ("/api/members?status=bogus",
                     "/api/subscriptions?member_id=abc",
                     "/api/subscriptions?member_id=0",
                     "/api/subscriptions?status=bogus",
                     "/api/trainers?bogus=1",
                     "/api/sessions?trainer_id=-1"):
            status, _payload = self.get_json(path)
            self.assertEqual(status, 400, path)

    def test_create_member_defaults_and_archived(self) -> None:
        status, member = self.post_json("/api/members", {
            "name": "DEMO Archived", "status": "archived"})
        self.assertEqual(status, 201, member)
        self.assertEqual(member["status"], "archived")
        self.assertRegex(member["joined_on"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(member["email"], "")

    def test_create_plan_and_trainer_archived(self) -> None:
        status, plan = self.post_json("/api/plans", {
            "name": "DEMO Old Plan", "duration_days": 30,
            "price_cents": 5000, "status": "archived"})
        self.assertEqual(status, 201, plan)
        self.assertEqual(plan["status"], "archived")
        self.assertEqual(plan["max_checkins"], 0)
        status, trainer = self.post_json("/api/trainers", {
            "name": "DEMO Old Coach", "status": "archived"})
        self.assertEqual(status, 201, trainer)
        self.assertEqual(trainer["status"], "archived")

    def test_invalid_status_creates_nothing(self) -> None:
        status, _payload = self.post_json("/api/members", {
            "name": "DEMO Member", "status": "deleted"})
        self.assertEqual(status, 400)
        status, payload = self.get_json("/api/members")
        self.assertEqual(payload["members"], [])

    def test_overlapping_subscription_conflict_409(self) -> None:
        plan, member, _t, _sub, _s = self.create_chain()
        status, payload = self.post_json("/api/subscriptions", {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_on": "2026-01-15"})
        self.assertEqual(status, 409, payload)
        self.assertIn("error", payload)

    def test_trainer_session_overlap_conflict_409(self) -> None:
        _p, _m, trainer, _sub, _s = self.create_chain()
        status, payload = self.post_json("/api/sessions", {
            "trainer_id": trainer["id"], "title": "DEMO Spin",
            "session_on": "2026-01-10", "start_time": "10:30",
            "duration_min": 60, "capacity": 10})
        self.assertEqual(status, 409, payload)
        # Back-to-back is fine.
        status, payload = self.post_json("/api/sessions", {
            "trainer_id": trainer["id"], "title": "DEMO Spin",
            "session_on": "2026-01-10", "start_time": "11:00",
            "duration_min": 60, "capacity": 10})
        self.assertEqual(status, 201, payload)

    def test_booking_waitlist_and_duplicate(self) -> None:
        plan, member, _t, _sub, session = self.create_chain()
        status, booking = self.post_json("/api/bookings", {
            "session_id": session["id"], "member_id": member["id"]})
        self.assertEqual(status, 201, booking)
        self.assertEqual(booking["status"], "booked")
        self.assertEqual(booking["booked_on"], "2026-01-10")
        # Duplicate booking conflicts.
        status, _payload = self.post_json("/api/bookings", {
            "session_id": session["id"], "member_id": member["id"]})
        self.assertEqual(status, 409)
        # Second subscribed member is waitlisted (capacity 1).
        status, member2 = self.post_json("/api/members", {
            "name": "DEMO Member Two", "joined_on": "2026-01-01"})
        self.assertEqual(status, 201, member2)
        status, _sub2 = self.post_json("/api/subscriptions", {
            "member_id": member2["id"], "plan_id": plan["id"],
            "start_on": "2026-01-01"})
        self.assertEqual(status, 201, _sub2)
        status, booking2 = self.post_json("/api/bookings", {
            "session_id": session["id"], "member_id": member2["id"],
            "booked_on": "2026-01-02"})
        self.assertEqual(status, 201, booking2)
        self.assertEqual(booking2["status"], "waitlisted")

    def test_booking_without_subscription_rejected(self) -> None:
        _p, _m, _t, _sub, session = self.create_chain()
        status, member2 = self.post_json("/api/members", {
            "name": "DEMO No Sub", "joined_on": "2026-01-01"})
        self.assertEqual(status, 201, member2)
        status, _payload = self.post_json("/api/bookings", {
            "session_id": session["id"], "member_id": member2["id"]})
        self.assertIn(status, (400, 409))

    def test_checkin_and_duplicate(self) -> None:
        _p, member, _t, _sub, _s = self.create_chain()
        status, checkin = self.post_json("/api/checkins", {
            "member_id": member["id"], "checked_on": "2026-01-10",
            "method": "card"})
        self.assertEqual(status, 201, checkin)
        self.assertEqual(checkin["method"], "card")
        status, _payload = self.post_json("/api/checkins", {
            "member_id": member["id"], "checked_on": "2026-01-10"})
        self.assertEqual(status, 409)

    def test_checkin_without_covering_subscription(self) -> None:
        _p, member, _t, _sub, _s = self.create_chain()
        status, _payload = self.post_json("/api/checkins", {
            "member_id": member["id"], "checked_on": "2026-03-01"})
        self.assertIn(status, (400, 409))

    def test_record_payment_and_errors(self) -> None:
        _p, _m, _t, sub, _s = self.create_chain()
        status, payment = self.post_json("/api/payments", {
            "subscription_id": sub["id"], "amount_cents": 10000,
            "paid_on": "2026-01-05"})
        self.assertEqual(status, 201, payment)
        self.assertEqual(payment["method"], "card")
        self.assertEqual(payment["reference"], "")
        status, _ = self.post_json("/api/payments", {
            "subscription_id": 987654, "amount_cents": 1,
            "paid_on": "2026-01-05"})
        self.assertIn(status, (400, 404))

    def test_payment_on_cancelled_subscription_rejected(self) -> None:
        _p, _m, _t, sub, _s = seed_gym(self.service)
        self.service.cancel_subscription(subscription_id=sub.id)
        status, _payload = self.post_json("/api/payments", {
            "subscription_id": sub.id, "amount_cents": 100,
            "paid_on": "2026-01-05"})
        self.assertIn(status, (400, 409))

    def test_unknown_parent_ids(self) -> None:
        cases = [
            ("/api/subscriptions", {"member_id": 987654, "plan_id": 1,
                                    "start_on": "2026-01-01"}),
            ("/api/sessions", {"trainer_id": 987654, "title": "DEMO X",
                               "session_on": "2026-01-10",
                               "start_time": "10:00", "duration_min": 60,
                               "capacity": 5}),
            ("/api/bookings", {"session_id": 987654, "member_id": 1}),
            ("/api/checkins", {"member_id": 987654,
                               "checked_on": "2026-01-10"}),
        ]
        for path, body in cases:
            status, _payload = self.post_json(path, body)
            self.assertIn(status, (400, 404), (path, status))

    def test_strict_json_types(self) -> None:
        cases = [
            ("/api/trainers", {"name": "DEMO", "bogus": 1}),       # unknown
            ("/api/trainers", {}),                                  # missing
            ("/api/trainers", {"name": 42}),                        # str type
            ("/api/trainers", {"name": None}),
            ("/api/plans", {"name": "DEMO", "duration_days": True,
                            "price_cents": 100}),                   # bool int
            ("/api/plans", {"name": "DEMO", "duration_days": 30.0,
                            "price_cents": 100}),                   # float int
            ("/api/plans", {"name": "DEMO", "duration_days": "30",
                            "price_cents": 100}),                   # string int
            ("/api/subscriptions", {"member_id": "1", "plan_id": 1,
                                    "start_on": "2026-01-01"}),
            ("/api/bookings", {"session_id": 1, "member_id": 1,
                               "booked_on": 20260110}),
            ("/api/checkins", {"member_id": True}),
            ("/api/payments", {"subscription_id": 1,
                               "amount_cents": 10.5,
                               "paid_on": "2026-01-01"}),
        ]
        for path, body in cases:
            status, payload = self.post_json(path, body)
            self.assertEqual(status, 400, (path, body, payload))

    def test_malformed_json_bodies(self) -> None:
        for raw in ("{not json", "[1,2]", '"text"', "42", "",
                    '{"name": "A", "name": "B"}',
                    '{"name": NaN}', '{"name": Infinity}',
                    '{"name": "\\ud800"}',
                    '{"name": "ok", "\\ud800": 1}'):
            status, _h, data = self.request(
                "POST", "/api/trainers", raw_body=raw,
                headers=self.bearer({"Content-Type": "application/json"}))
            self.assertEqual(status, 400, raw)

    def test_json_content_type_required(self) -> None:
        status, _h, _d = self.request(
            "POST", "/api/trainers", raw_body='{"name": "DEMO"}',
            headers=self.bearer({"Content-Type": "text/plain"}))
        self.assertEqual(status, 400)
        status, _h, _d = self.request(
            "POST", "/api/trainers", raw_body='{"name": "DEMO"}',
            headers=self.bearer(
                {"Content-Type": "application/json; charset=utf-8"}))
        self.assertEqual(status, 201)

    def test_domain_validation_400(self) -> None:
        cases = [
            ("/api/members", {"name": "DEMO", "email": "nope"}),
            ("/api/trainers", {"name": "   "}),
            ("/api/plans", {"name": "DEMO", "duration_days": 0,
                            "price_cents": 100}),
            ("/api/plans", {"name": "DEMO", "duration_days": 30,
                            "price_cents": 0}),
            ("/api/sessions", {"trainer_id": 1, "title": "DEMO X",
                               "session_on": "2026-01-10",
                               "start_time": "25:00", "duration_min": 60,
                               "capacity": 5}),
            ("/api/checkins", {"member_id": 1, "method": "telepathy"}),
        ]
        for path, body in cases:
            status, _payload = self.post_json(path, body)
            self.assertEqual(status, 400, (path, body))

    def test_dashboard_html_authenticated(self) -> None:
        self.create_chain()
        status, headers, data = self.request(
            "GET", "/?as_of=2026-01-10", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn(b"DEMO Member", data)
        self.assertIn(b"DEMO Yoga", data)
        self.assertIn("text/html", headers["content-type"])

    def test_error_responses_are_json_without_traceback(self) -> None:
        status, headers, data = self.request(
            "POST", "/api/trainers", body={"name": 1},
            headers=self.bearer())
        self.assertEqual(status, 400)
        self.assertIn("application/json", headers["content-type"])
        self.assertNotIn(b"Traceback", data)
        self.assertEqual(set(json.loads(data)), {"error"})


if __name__ == "__main__":
    unittest.main()
