import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "expense_guard.py"
spec = importlib.util.spec_from_file_location("expense_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def emp(**over):
    e = {"id": "emp-1", "name": "Dana Levi", "manager_name": "Maya Cohen",
         "approval_level": 0, "employment_start": "2024-01-01",
         "employment_end": None, "home_currency": "USD"}
    e.update(over)
    return e


def rcpt(**over):
    r = {"receipt_id": "rcpt-1", "receipt_hash": "hash-1",
         "amount_cents": 5000, "date": "2026-12-10", "itemized": True}
    r.update(over)
    return r


def exp(**over):
    x = {"id": "exp-1", "report_id": "rep-1", "date": "2026-12-10",
         "category": "supplies", "merchant": "Office Depot",
         "amount_cents": 5000, "currency": "USD", "receipt": rcpt(),
         "attendees": [], "business_purpose": None, "per_diem": None,
         "mileage": None, "description": None}
    x.update(over)
    return x


def report(**over):
    r = {"id": "rep-1", "employee_id": "emp-1", "status": "approved",
         "submitted_at": "2026-12-11T09:00:00+00:00", "currency": "USD",
         "declared_total_cents": None, "declared_category_totals": None,
         "reimbursement": {"paid_at": None, "amount_cents": None,
                           "payment_ref": None}}
    r.update(over)
    return r


def approval(**over):
    a = {"id": "appr-1", "report_id": "rep-1", "approver_name": "Maya Cohen",
         "approver_employee_id": None, "level": 1, "decision": "approved",
         "decided_at": "2026-12-12T09:00:00+00:00"}
    a.update(over)
    return a


def assemble(employees=None, reports=None, expenses=None, approvals=None,
             declare=True, **top):
    employees = employees if employees is not None else [emp()]
    reports = reports if reports is not None else [report()]
    expenses = expenses if expenses is not None else [exp()]
    approvals = approvals if approvals is not None else [approval()]
    if declare:
        for r in reports:
            mine = [x for x in expenses
                    if isinstance(x, dict) and x.get("report_id") == r.get("id")
                    and isinstance(x.get("amount_cents"), int)
                    and not isinstance(x.get("amount_cents"), bool)]
            if r.get("declared_total_cents") is None:
                r["declared_total_cents"] = sum(x["amount_cents"] for x in mine)
            if r.get("declared_category_totals") is None:
                cats = {}
                for x in mine:
                    cats[x["category"]] = cats.get(x["category"], 0) + \
                        x["amount_cents"]
                r["declared_category_totals"] = cats
    data = {"generated_at": "2026-12-20T10:00:00+00:00",
            "employees": employees, "reports": reports,
            "expenses": expenses, "approvals": approvals}
    data.update(top)
    return data


def evaluate(data, policy=None, now=NOW, masked=False):
    ev = guard.Evaluator(data, policy, now, masked=masked)
    return ev, ev.run()


def rules(report_dict):
    return [f["rule"] for f in report_dict["findings"]]


def has(report_dict, rule, severity=None):
    return any(f["rule"] == rule and
               (severity is None or f["severity"] == severity)
               for f in report_dict["findings"])


class HealthyTests(unittest.TestCase):
    def test_minimal_healthy_passes(self):
        _, rep = evaluate(assemble())
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])
        self.assertEqual(rep["summary"]["receipt_coverage"], "1/1")
        self.assertEqual(rep["summary"]["approval_coverage"], "1/1")

    def test_example_healthy_passes(self):
        data = json.loads((ROOT / "examples" / "healthy.json").read_text())
        _, rep = evaluate(data)
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])
        self.assertEqual(rep["summary"]["receipt_coverage"], "6/6")

    def test_example_breaking_fails_with_many_rules(self):
        data = json.loads((ROOT / "examples" / "breaking.json").read_text())
        _, rep = evaluate(data)
        self.assertEqual(rep["verdict"], "FAIL")
        for rule in ("duplicate-expense", "duplicate-receipt",
                     "split-transaction", "restricted-category",
                     "self-approval", "declared-total-mismatch",
                     "declared-summary-mismatch", "policy-weakening",
                     "unknown-policy-field", "future-expense",
                     "lodging-meals-cap", "invalid-waiver",
                     "employee-without-reports"):
            self.assertTrue(has(rep, rule), rule)

    def test_template_passes_with_policy_template(self):
        data = json.loads((ROOT / "templates" /
                           "export-template.json").read_text())
        policy = json.loads((ROOT / "templates" /
                             "policy-template.json").read_text())
        # JSON floats must become Decimal like the loader does.
        policy = {k: guard.Decimal(str(v)) if isinstance(v, float) else v
                  for k, v in policy.items()}
        _, rep = evaluate(data, policy=policy)
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])

    def test_skipped_checks_reported(self):
        _, rep = evaluate(assemble())
        checks = {s["check"] for s in rep["skipped"]}
        self.assertIn("category-caps", checks)
        self.assertIn("declared-summary", checks)
        self.assertGreater(rep["summary"]["skipped_checks"], 0)


class SchemaTests(unittest.TestCase):
    def test_unknown_fields_everywhere(self):
        for mutate in (
                lambda d: d.update(bogus=1),
                lambda d: d["employees"][0].update(bogus=1),
                lambda d: d["reports"][0].update(bogus=1),
                lambda d: d["expenses"][0].update(bogus=1),
                lambda d: d["expenses"][0]["receipt"].update(bogus=1),
                lambda d: d["approvals"][0].update(bogus=1),
                lambda d: d["reports"][0]["reimbursement"].update(bogus=1)):
            data = assemble()
            mutate(data)
            _, rep = evaluate(data)
            self.assertTrue(has(rep, "schema-validation", "fail"))
            self.assertEqual(rep["verdict"], "FAIL")

    def test_missing_required_field(self):
        data = assemble()
        del data["expenses"][0]["merchant"]
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))

    def test_present_but_null_not_nullable(self):
        for field in ("merchant", "amount_cents", "date", "category",
                      "attendees"):
            data = assemble()
            data["expenses"][0][field] = None
            _, rep = evaluate(data)
            self.assertTrue(has(rep, "schema-validation"), field)

    def test_nullable_fields_accept_null(self):
        data = assemble(expenses=[exp(receipt=None, amount_cents=1000)],
                        declare=True)
        _, rep = evaluate(data)
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])

    def test_boolean_is_not_cents(self):
        data = assemble(expenses=[exp(amount_cents=True)], declare=False)
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))

    def test_float_is_not_cents(self):
        data = assemble(expenses=[exp(amount_cents=guard.Decimal("50.00"))],
                        declare=False)
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))

    def test_negative_and_zero_amount(self):
        for amount in (-100, 0):
            data = assemble(expenses=[exp(amount_cents=amount)], declare=False)
            _, rep = evaluate(data)
            self.assertTrue(has(rep, "schema-validation"), amount)

    def test_bad_category_status_currency(self):
        data = assemble(expenses=[exp(category="yachts")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))
        data = assemble(reports=[report(status="paid")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))
        data = assemble(expenses=[exp(currency="usd")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "schema-validation"))

    def test_duplicate_ids(self):
        data = assemble(employees=[emp(), emp()])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-id"))
        data = assemble(expenses=[exp(), exp()])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-id"))
        data = assemble(reports=[report(), report()])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-id"))
        data = assemble(approvals=[approval(), approval()])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-id"))

    def test_dangling_references(self):
        data = assemble(reports=[report(employee_id="ghost")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "dangling-reference"))
        data = assemble(expenses=[exp(report_id="ghost")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "dangling-reference"))
        data = assemble(approvals=[approval(report_id="ghost")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "dangling-reference"))
        data = assemble(approvals=[approval(approver_employee_id="ghost")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "dangling-reference"))

    def test_empty_export(self):
        data = assemble(employees=[], reports=[], expenses=[], approvals=[])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "empty-export"))
        self.assertEqual(rep["verdict"], "FAIL")

    def test_stale_and_future_export(self):
        data = assemble()
        data["generated_at"] = "2026-12-01T10:00:00+00:00"
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "stale-export"))
        data = assemble()
        data["generated_at"] = "2026-12-25T10:00:00+00:00"
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "future-export"))

    def test_missing_generated_at_is_input_error(self):
        data = assemble()
        del data["generated_at"]
        with self.assertRaises(guard.InputError):
            evaluate(data)
        data = assemble()
        data["generated_at"] = "2026-12-20T10:00:00"  # naive
        with self.assertRaises(guard.InputError):
            evaluate(data)

    def test_currency_mismatch(self):
        data = assemble(expenses=[exp(currency="EUR")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "currency-mismatch"))

    def test_per_currency_totals_never_mixed(self):
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        reports = [report(), report(id="rep-2", employee_id="emp-2",
                                     currency="EUR")]
        expenses = [exp(), exp(id="exp-2", report_id="rep-2", currency="EUR",
                                amount_cents=7000,
                                receipt=rcpt(receipt_id="rcpt-2",
                                             receipt_hash="hash-2",
                                             amount_cents=7000))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(employees, reports, expenses, approvals))
        buckets = {b["currency"]: b for b in rep["metrics"]["per_currency"]}
        self.assertEqual(buckets["USD"]["total_cents"], 5000)
        self.assertEqual(buckets["EUR"]["total_cents"], 7000)
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])


class DuplicateSplitTests(unittest.TestCase):
    def two_expenses(self, second, **top):
        expenses = [exp(), second]
        return assemble(expenses=expenses, **top)

    def test_exact_duplicate(self):
        data = self.two_expenses(exp(id="exp-2", receipt=rcpt(
            receipt_id="rcpt-2", receipt_hash="hash-2")))
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-expense", "fail"))

    def test_duplicate_merchant_normalization(self):
        data = self.two_expenses(exp(
            id="exp-2", merchant="office depot, INC.",
            receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2")))
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-expense"))

    def test_duplicate_receipt_id_and_hash(self):
        data = self.two_expenses(exp(id="exp-2", date="2026-12-09",
                                     amount_cents=3000,
                                     receipt=rcpt(amount_cents=3000,
                                                  date="2026-12-09")))
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-receipt"))
        # hash-only reuse
        data = self.two_expenses(exp(
            id="exp-2", date="2026-12-09", amount_cents=3000,
            receipt=rcpt(receipt_id="other", amount_cents=3000,
                         date="2026-12-09")))
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "duplicate-receipt"))

    def test_receipt_reuse_across_employees(self):
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        reports = [report(), report(id="rep-2", employee_id="emp-2")]
        expenses = [exp(), exp(id="exp-2", report_id="rep-2",
                                merchant="Other Store", amount_cents=3000,
                                receipt=rcpt(amount_cents=3000))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(employees, reports, expenses, approvals))
        self.assertTrue(has(rep, "duplicate-receipt"))

    def test_rejected_report_excluded_from_duplicates(self):
        reports = [report(), report(id="rep-2", status="rejected")]
        expenses = [exp(), exp(id="exp-2", report_id="rep-2",
                                receipt=rcpt(receipt_id="rcpt-2",
                                             receipt_hash="hash-2"))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2",
                                          decision="rejected")]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=approvals))
        self.assertFalse(has(rep, "duplicate-expense"))

    def test_near_duplicate(self):
        data = self.two_expenses(exp(
            id="exp-2", date="2026-12-08",
            receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2",
                         date="2026-12-08")))
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "near-duplicate-expense", "warn"))
        self.assertFalse(has(rep, "duplicate-expense"))

    def test_near_duplicate_outside_window(self):
        data = assemble(
            reports=[report(submitted_at="2026-12-11T09:00:00+00:00")],
            expenses=[exp(date="2026-11-20",
                          receipt=rcpt(date="2026-11-20")),
                      exp(id="exp-2", date="2026-12-10",
                          receipt=rcpt(receipt_id="rcpt-2",
                                       receipt_hash="hash-2"))])
        _, rep = evaluate(data)
        self.assertFalse(has(rep, "near-duplicate-expense"))

    def test_split_transaction_same_day(self):
        expenses = [exp(amount_cents=6000,
                        receipt=rcpt(amount_cents=6000)),
                    exp(id="exp-2", amount_cents=5500,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=5500))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "split-transaction", "fail"))

    def test_split_transaction_rolling_window(self):
        expenses = [exp(date="2026-12-08", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000, date="2026-12-08")),
                    exp(id="exp-2", date="2026-12-10", amount_cents=5500,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=5500))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "split-transaction"))

    def test_split_outside_window_ok(self):
        expenses = [exp(date="2026-12-01", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000, date="2026-12-01")),
                    exp(id="exp-2", date="2026-12-10", amount_cents=5500,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=5500))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "split-transaction"))

    def test_split_not_flagged_when_item_above_threshold(self):
        expenses = [exp(amount_cents=15000,
                        receipt=rcpt(amount_cents=15000)),
                    exp(id="exp-2", amount_cents=5500,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=5500))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "split-transaction"))

    def test_split_exact_duplicates_not_double_counted_as_split(self):
        expenses = [exp(amount_cents=6000,
                        receipt=rcpt(amount_cents=6000)),
                    exp(id="exp-2", amount_cents=6000,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=6000))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "duplicate-expense"))
        self.assertFalse(has(rep, "split-transaction"))


class ApprovalTests(unittest.TestCase):
    def test_self_approval_by_id(self):
        data = assemble(approvals=[approval(approver_employee_id="emp-1",
                                            approver_name="Someone Else")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "self-approval"))

    def test_self_approval_name_variants(self):
        for name in ("Dana Levi", "Levi, Dana", "D. Levi", "DANA LEVI",
                     "Dana Lévi"):
            data = assemble(approvals=[approval(approver_name=name)])
            _, rep = evaluate(data)
            self.assertTrue(has(rep, "self-approval"), name)

    def test_self_approval_homoglyph(self):
        # Cyrillic а in "Dana".
        data = assemble(approvals=[approval(approver_name="Dаna Levi")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "self-approval"))

    def test_self_approval_nickname(self):
        employees = [emp(name="Samuel Ortiz")]
        data = assemble(employees=employees,
                        approvals=[approval(approver_name="Sam Ortiz")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "self-approval"))

    def test_distinct_people_not_merged(self):
        for submitter, approver in (("Emma Blair", "Ethan Blair"),
                                    ("Ann Lee", "Anna Lee"),
                                    ("Dana Levi", "Dana Cohen")):
            data = assemble(employees=[emp(name=submitter)],
                            approvals=[approval(approver_name=approver)])
            _, rep = evaluate(data)
            self.assertFalse(has(rep, "self-approval"),
                             (submitter, approver))

    def test_approval_before_submission(self):
        data = assemble(approvals=[approval(
            decided_at="2026-12-10T09:00:00+00:00")])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "approval-before-submission"))

    def test_approval_after_reimbursement(self):
        reports = [report(status="reimbursed", reimbursement={
            "paid_at": "2026-12-13T09:00:00+00:00", "amount_cents": 5000,
            "payment_ref": "pay-1"})]
        approvals = [approval(decided_at="2026-12-14T09:00:00+00:00")]
        _, rep = evaluate(assemble(reports=reports, approvals=approvals))
        self.assertTrue(has(rep, "approval-after-reimbursement"))

    def test_missing_approval_above_threshold(self):
        expenses = [exp(amount_cents=20000,
                        receipt=rcpt(amount_cents=20000))]
        _, rep = evaluate(assemble(expenses=expenses, approvals=[]))
        self.assertTrue(has(rep, "missing-approval", "fail"))

    def test_missing_approval_below_threshold_warns(self):
        _, rep = evaluate(assemble(approvals=[]))
        self.assertTrue(has(rep, "missing-approval", "warn"))
        self.assertEqual(rep["verdict"], "PASS_WITH_WARNINGS")

    def test_approver_level_insufficient(self):
        expenses = [exp(amount_cents=60000,
                        receipt=rcpt(amount_cents=60000))]
        tiers = [{"min_amount_cents": 0, "required_level": 1},
                 {"min_amount_cents": 50000, "required_level": 2}]
        _, rep = evaluate(assemble(expenses=expenses,
                                   approval_tiers=tiers))
        self.assertTrue(has(rep, "approver-level-insufficient"))
        _, rep = evaluate(assemble(
            expenses=expenses, approval_tiers=tiers,
            approvals=[approval(level=2)]))
        self.assertFalse(has(rep, "approver-level-insufficient"))

    def test_approver_level_inflated(self):
        employees = [emp(), emp(id="emp-2", name="Maya Cohen",
                                approval_level=1)]
        approvals = [approval(approver_employee_id="emp-2", level=3)]
        _, rep = evaluate(assemble(employees=employees, approvals=approvals))
        self.assertTrue(has(rep, "approver-level-inflated"))

    def test_rejected_decision_on_approved_report(self):
        _, rep = evaluate(assemble(approvals=[approval(decision="rejected")]))
        self.assertTrue(has(rep, "approval-state-inconsistent"))

    def test_approval_on_draft(self):
        reports = [report(status="draft", submitted_at=None)]
        _, rep = evaluate(assemble(reports=reports))
        self.assertTrue(has(rep, "approval-state-inconsistent"))

    def test_pending_approval_stale(self):
        reports = [report(status="submitted",
                          submitted_at="2026-11-20T09:00:00+00:00")]
        expenses = [exp(date="2026-11-18", receipt=rcpt(date="2026-11-18"))]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=[]))
        self.assertTrue(has(rep, "pending-approval-stale"))

    def test_stale_approved_unreimbursed(self):
        reports = [report(submitted_at="2026-11-10T09:00:00+00:00")]
        expenses = [exp(date="2026-11-09", receipt=rcpt(date="2026-11-09"))]
        approvals = [approval(decided_at="2026-11-11T09:00:00+00:00")]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=approvals))
        self.assertTrue(has(rep, "stale-approved-unreimbursed", "warn"))


class EvidenceCapTests(unittest.TestCase):
    def test_receipt_missing_above_threshold(self):
        expenses = [exp(amount_cents=3000, receipt=None)]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "receipt-missing"))
        expenses = [exp(amount_cents=2500, receipt=None)]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "receipt-missing"))

    def test_receipt_amount_and_date_mismatch(self):
        expenses = [exp(receipt=rcpt(amount_cents=4999))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "receipt-mismatch"))
        expenses = [exp(receipt=rcpt(date="2026-11-01"))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "receipt-mismatch"))

    def test_itemized_meal_receipt(self):
        expenses = [exp(category="meals", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000, itemized=False),
                        attendees=["Client"], business_purpose="Lunch")]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "itemized-receipt-missing"))

    def test_attendees_purpose_required(self):
        for category in ("entertainment", "meals"):
            expenses = [exp(category=category, amount_cents=6000,
                            receipt=rcpt(amount_cents=6000))]
            _, rep = evaluate(assemble(expenses=expenses))
            self.assertTrue(has(rep, "attendees-purpose-missing"), category)
        expenses = [exp(category="meals", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000),
                        attendees=["Client"], business_purpose="Lunch")]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "attendees-purpose-missing"))

    def test_restricted_and_personal(self):
        expenses = [exp(category="personal")]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "restricted-category"))
        expenses = [exp(category="alcohol")]
        _, rep = evaluate(assemble(expenses=expenses,
                                   restricted_categories=["alcohol"]))
        self.assertTrue(has(rep, "restricted-category"))
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "restricted-category"))

    def test_category_daily_and_monthly_caps(self):
        caps = [{"category": "meals", "currency": "USD",
                 "daily_cap_cents": 10000, "monthly_cap_cents": 10000}]
        expenses = [
            exp(category="meals", amount_cents=6000, merchant="A Diner",
                receipt=rcpt(amount_cents=6000), attendees=["C"],
                business_purpose="Lunch"),
            exp(id="exp-2", category="meals", amount_cents=5000,
                merchant="B Diner",
                receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2",
                             amount_cents=5000),
                attendees=["C"], business_purpose="Dinner")]
        _, rep = evaluate(assemble(expenses=expenses, category_caps=caps))
        self.assertTrue(has(rep, "category-cap-exceeded"))
        # Monthly cap across days.
        expenses[1]["date"] = "2026-12-09"
        expenses[1]["receipt"]["date"] = "2026-12-09"
        _, rep = evaluate(assemble(expenses=expenses, category_caps=caps))
        self.assertTrue(has(rep, "category-cap-exceeded"))

    def test_single_lodging_cap(self):
        caps = [{"category": "lodging", "currency": "USD",
                 "daily_cap_cents": 20000, "monthly_cap_cents": None}]
        expenses = [exp(category="lodging", amount_cents=25000,
                        receipt=rcpt(amount_cents=25000))]
        _, rep = evaluate(assemble(expenses=expenses, category_caps=caps))
        self.assertTrue(has(rep, "lodging-meals-cap"))
        self.assertFalse(has(rep, "category-cap-exceeded"))

    def test_cap_currency_not_converted(self):
        caps = [{"category": "meals", "currency": "EUR",
                 "daily_cap_cents": 100, "monthly_cap_cents": None}]
        expenses = [exp(category="meals", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000),
                        attendees=["C"], business_purpose="Lunch")]
        _, rep = evaluate(assemble(expenses=expenses, category_caps=caps))
        self.assertFalse(has(rep, "category-cap-exceeded"))
        self.assertIn("category-cap-currency",
                      {s["check"] for s in rep["skipped"]})

    def test_per_diem_recompute_and_rate(self):
        expenses = [exp(category="per_diem", amount_cents=30000,
                        receipt=None,
                        per_diem={"days": 3, "rate_cents": 10000})]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "per-diem-mismatch"))
        expenses[0]["amount_cents"] = 31000
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "per-diem-mismatch"))
        expenses = [exp(category="per_diem", amount_cents=20000,
                        receipt=None,
                        per_diem={"days": 1, "rate_cents": 20000})]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "per-diem-rate-exceeded"))

    def test_per_diem_overlap(self):
        expenses = [
            exp(category="per_diem", amount_cents=30000, receipt=None,
                date="2026-12-07",
                per_diem={"days": 3, "rate_cents": 10000}),
            exp(id="exp-2", category="per_diem", amount_cents=10000,
                receipt=None, date="2026-12-09",
                per_diem={"days": 1, "rate_cents": 10000})]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "per-diem-overlap"))

    def test_mileage_recompute_rounding(self):
        # 33.3 km x 65c = 2164.5c -> 2165 half-up.
        mileage = {"distance_km": guard.Decimal("33.3"),
                   "rate_cents_per_km": 65, "commute": False,
                   "odometer_start_km": None, "odometer_end_km": None}
        expenses = [exp(category="mileage", amount_cents=2165, receipt=None,
                        mileage=mileage)]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "mileage-mismatch"), rep["findings"])
        expenses[0]["amount_cents"] = 2164
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "mileage-mismatch"))

    def test_mileage_commute_rate_odometer(self):
        mileage = {"distance_km": 100, "rate_cents_per_km": 150,
                   "commute": True, "odometer_start_km": 1000,
                   "odometer_end_km": 1050}
        expenses = [exp(category="mileage", amount_cents=15000,
                        receipt=None, mileage=mileage)]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "mileage-commute"))
        self.assertTrue(has(rep, "mileage-rate-exceeded"))
        self.assertTrue(has(rep, "mileage-odometer-mismatch"))


class TimingReimbursementTests(unittest.TestCase):
    def test_weekend_and_holiday(self):
        expenses = [exp(date="2026-12-12",  # Saturday
                        receipt=rcpt(date="2026-12-12"))]
        reports = [report(submitted_at="2026-12-14T09:00:00+00:00")]
        approvals = [approval(decided_at="2026-12-15T09:00:00+00:00")]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=approvals))
        self.assertTrue(has(rep, "weekend-holiday-expense", "warn"))
        expenses = [exp(date="2026-12-10", receipt=rcpt())]
        _, rep = evaluate(assemble(
            expenses=expenses,
            holidays=[{"date": "2026-12-10", "name": "Founders Day"}]))
        self.assertTrue(has(rep, "weekend-holiday-expense"))
        # Lodging on a weekend is exempt.
        expenses = [exp(category="lodging", date="2026-12-12",
                        receipt=rcpt(date="2026-12-12"))]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=approvals))
        self.assertFalse(has(rep, "weekend-holiday-expense"))

    def test_future_expense(self):
        expenses = [exp(date="2026-12-24", receipt=rcpt(date="2026-12-24"))]
        reports = [report(status="draft", submitted_at=None)]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=[]))
        self.assertTrue(has(rep, "future-expense"))

    def test_outside_employment(self):
        employees = [emp(employment_start="2026-12-15")]
        _, rep = evaluate(assemble(employees=employees))
        self.assertTrue(has(rep, "expense-outside-employment"))
        employees = [emp(employment_end="2026-12-01")]
        _, rep = evaluate(assemble(employees=employees))
        self.assertTrue(has(rep, "expense-outside-employment"))

    def test_expense_after_submission(self):
        expenses = [exp(date="2026-12-14", receipt=rcpt(date="2026-12-14"))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "expense-after-submission"))

    def test_late_submission_warn_and_fail(self):
        reports = [report(submitted_at="2026-12-11T09:00:00+00:00")]
        expenses = [exp(date="2026-10-20", receipt=rcpt(date="2026-10-20"))]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses))
        self.assertTrue(has(rep, "late-submission", "warn"))
        expenses = [exp(date="2026-08-03", receipt=rcpt(date="2026-08-03"))]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses))
        self.assertTrue(has(rep, "late-submission", "fail"))

    def reimbursed(self, **reimb):
        base = {"paid_at": "2026-12-15T09:00:00+00:00",
                "amount_cents": 5000, "payment_ref": "pay-1"}
        base.update(reimb)
        return [report(status="reimbursed", reimbursement=base)]

    def test_reimbursement_happy(self):
        _, rep = evaluate(assemble(reports=self.reimbursed()))
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])

    def test_reimbursement_amount_mismatch(self):
        _, rep = evaluate(assemble(reports=self.reimbursed(
            amount_cents=5500)))
        self.assertTrue(has(rep, "reimbursement-amount-mismatch"))

    def test_reimbursement_before_approval(self):
        _, rep = evaluate(assemble(
            reports=self.reimbursed(paid_at="2026-12-11T12:00:00+00:00")))
        self.assertTrue(has(rep, "reimbursement-before-approval"))

    def test_reimbursement_without_approval(self):
        expenses = [exp(amount_cents=20000,
                        receipt=rcpt(amount_cents=20000))]
        reports = [report(status="reimbursed", reimbursement={
            "paid_at": "2026-12-15T09:00:00+00:00", "amount_cents": 20000,
            "payment_ref": "pay-1"})]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=[]))
        self.assertTrue(has(rep, "reimbursement-before-approval"))
        self.assertTrue(has(rep, "missing-approval"))

    def test_duplicate_payment_reference(self):
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        reports = self.reimbursed() + [report(
            id="rep-2", employee_id="emp-2", status="reimbursed",
            reimbursement={"paid_at": "2026-12-15T09:00:00+00:00",
                           "amount_cents": 5000, "payment_ref": "pay-1"})]
        expenses = [exp(), exp(id="exp-2", report_id="rep-2",
                                merchant="Other Store",
                                receipt=rcpt(receipt_id="rcpt-2",
                                             receipt_hash="hash-2"))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(employees, reports, expenses, approvals))
        self.assertTrue(has(rep, "duplicate-payment-reference"))

    def test_payment_on_non_reimbursed(self):
        reports = [report(reimbursement={
            "paid_at": "2026-12-15T09:00:00+00:00", "amount_cents": 5000,
            "payment_ref": "pay-1"})]
        _, rep = evaluate(assemble(reports=reports))
        self.assertTrue(has(rep, "approval-state-inconsistent"))

    def test_declared_totals_cross_check(self):
        data = assemble()
        data["reports"][0]["declared_total_cents"] = 4999
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "declared-total-mismatch"))
        data = assemble()
        data["reports"][0]["declared_category_totals"] = {"meals": 5000}
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "declared-category-mismatch"))

    def test_declared_summary_cross_check(self):
        summary = {"employee_count": 1, "report_count": 1,
                   "expense_count": 1,
                   "total_cents_by_currency": {"USD": 5000},
                   "reimbursed_cents_by_currency": {"USD": 0}}
        _, rep = evaluate(assemble(declared_summary=summary))
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])
        summary["total_cents_by_currency"] = {"EUR": 5000}
        _, rep = evaluate(assemble(declared_summary=summary))
        self.assertTrue(has(rep, "declared-summary-mismatch"))
        summary["total_cents_by_currency"] = {"USD": 5000, "EUR": 0}
        _, rep = evaluate(assemble(declared_summary=summary))
        self.assertFalse(has(rep, "declared-summary-mismatch"))

    def test_round_amount_and_threshold_skirting(self):
        expenses = [exp(amount_cents=20000, receipt=None)]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "round-amount"))
        expenses = [exp(amount_cents=9950, receipt=rcpt(amount_cents=9950))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "round-amount"))

    def test_empty_report_and_employee_without_reports(self):
        reports = [report(), report(id="rep-2", status="draft",
                                     submitted_at=None)]
        _, rep = evaluate(assemble(reports=reports))
        self.assertTrue(has(rep, "empty-report", "warn"))
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        _, rep = evaluate(assemble(employees=employees))
        self.assertTrue(has(rep, "employee-without-reports", "warn"))

    def test_employee_concentration(self):
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        reports = [report(), report(id="rep-2", employee_id="emp-2")]
        expenses = [exp(amount_cents=90000,
                        receipt=rcpt(amount_cents=90000)),
                    exp(id="exp-2", report_id="rep-2", merchant="Other",
                        amount_cents=5000,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2"))]
        approvals = [approval(level=2),
                     approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(employees, reports, expenses, approvals))
        self.assertTrue(has(rep, "employee-concentration", "warn"))

    def test_remediation_ordered_by_money(self):
        expenses = [exp(category="personal", amount_cents=3000,
                        receipt=rcpt(amount_cents=3000)),
                    exp(id="exp-2", category="personal", amount_cents=9000,
                        merchant="Other",
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=9000))]
        _, rep = evaluate(assemble(expenses=expenses))
        plan = rep["remediation_plan"]
        cents = [p["cents_at_risk"] or 0 for p in plan]
        self.assertEqual(cents, sorted(cents, reverse=True))
        self.assertEqual(plan[0]["cents_at_risk"], 9000)


class PolicyWaiverTests(unittest.TestCase):
    def test_embedded_policy_weakening_clamped(self):
        data = assemble(expenses=[exp(amount_cents=30000, receipt=None)],
                        policy={"receipt_required_above_cents": 999999})
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "policy-weakening"))
        self.assertTrue(has(rep, "receipt-missing"))
        self.assertEqual(rep["policy"]["effective"]
                         ["receipt_required_above_cents"], "10000")

    def test_unknown_embedded_policy_field(self):
        _, rep = evaluate(assemble(policy={"nope": 1}))
        self.assertTrue(has(rep, "unknown-policy-field"))

    def test_external_policy_wins_and_weakening_clamped(self):
        data = assemble(policy={"late_submission_days": 10})
        _, rep = evaluate(data, policy={"late_submission_days": 500})
        self.assertTrue(has(rep, "policy-weakening"))
        self.assertEqual(rep["policy"]["effective"]["late_submission_days"],
                         "90")
        self.assertEqual(rep["policy"]["attempted"]["late_submission_days"],
                         "500")

    def test_floor_field_weakening(self):
        _, rep = evaluate(assemble(policy={"split_window_days": 0}))
        self.assertTrue(has(rep, "policy-weakening"))
        self.assertEqual(rep["policy"]["effective"]["split_window_days"], "1")

    def waiver(self, **over):
        w = {"rule": "weekend-holiday-expense", "employee_id": "emp-1",
             "report_id": None, "expense_id": None,
             "approver": "Maya Cohen", "requested_by": "Dana Levi",
             "reason": "Conference travel required weekend work documented",
             "expires_at": "2027-03-01T00:00:00+00:00",
             "approved_at": "2026-12-19T00:00:00+00:00"}
        w.update(over)
        return w

    def weekend_data(self, **top):
        reports = [report(submitted_at="2026-12-14T09:00:00+00:00")]
        expenses = [exp(date="2026-12-12", receipt=rcpt(date="2026-12-12"))]
        approvals = [approval(decided_at="2026-12-15T09:00:00+00:00")]
        return assemble(reports=reports, expenses=expenses,
                        approvals=approvals, **top)

    def test_valid_waiver(self):
        _, rep = evaluate(self.weekend_data(waivers=[self.waiver()]))
        self.assertEqual(rep["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(rep["summary"]["findings_waived"], 1)

    def test_waiver_self_approved_filler_expired(self):
        for over in ({"approver": "Dana Levi"}, {"reason": "ok"},
                     {"expires_at": "2026-12-01T00:00:00+00:00"},
                     {"rule": "no-such-rule"},
                     {"employee_id": "ghost"},
                     {"expires_at": "2028-01-01T00:00:00+00:00"}):
            _, rep = evaluate(self.weekend_data(
                waivers=[self.waiver(**over)]))
            self.assertTrue(has(rep, "invalid-waiver"), over)
            self.assertEqual(rep["verdict"], "FAIL")

    def test_waiver_integrity_attempt(self):
        data = assemble()
        data["reports"][0]["declared_total_cents"] = 1
        data["waivers"] = [self.waiver(rule="declared-total-mismatch")]
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "waiver-integrity-attempt"))
        self.assertTrue(has(rep, "declared-total-mismatch", "fail"))

    def test_unused_waiver_warns(self):
        _, rep = evaluate(assemble(waivers=[self.waiver()]))
        self.assertTrue(has(rep, "unused-waiver", "warn"))
        self.assertEqual(rep["verdict"], "PASS_WITH_WARNINGS")

    def test_waiver_scope_mismatch_does_not_waive(self):
        _, rep = evaluate(self.weekend_data(
            waivers=[self.waiver(expense_id="exp-1",
                                 employee_id=None)]))
        self.assertEqual(rep["verdict"], "PASS_WITH_WAIVERS")
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        data = self.weekend_data(waivers=[self.waiver(employee_id="emp-2")])
        data["employees"] = employees
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "weekend-holiday-expense", "warn"))
        self.assertFalse(any(f["waived"] for f in rep["findings"]))


class MaskingFingerprintTests(unittest.TestCase):
    def breaking(self):
        return json.loads((ROOT / "examples" / "breaking.json").read_text())

    def test_masked_report_hides_sensitive_values(self):
        ev, rep = evaluate(self.breaking(), masked=True)
        masked = guard.mask_report(rep, ev.sensitive)
        text = json.dumps(masked)
        for secret in ("Dana Levi", "Maya Cohen", "Bistro Verde", "emp-1",
                       "rep-1", "exp-1", "rcpt-1", "hash-rcpt-1", "pay-1001",
                       "bogus_field", "Client A"):
            self.assertNotIn(secret, text, secret)
        self.assertIn("redacted-", text)
        self.assertIn("duplicate-expense", text)  # rule ids stay
        self.assertIn("USD", text)

    def test_masked_fingerprint_salted(self):
        data = assemble()
        a = guard.compute_fingerprint(data, None, masked=True)
        b = guard.compute_fingerprint(data, None, masked=True)
        self.assertNotEqual(a, b)

    def test_fingerprint_order_insensitive(self):
        data = json.loads((ROOT / "examples" / "healthy.json").read_text())
        shuffled = copy.deepcopy(data)
        for field in ("employees", "reports", "expenses", "approvals"):
            shuffled[field] = list(reversed(shuffled[field]))
        shuffled["generated_at"] = "2026-12-19T10:00:00+00:00"
        self.assertEqual(guard.compute_fingerprint(data, None),
                         guard.compute_fingerprint(shuffled, None))

    def test_fingerprint_binds_policy_and_content(self):
        data = assemble()
        base = guard.compute_fingerprint(data, None)
        self.assertNotEqual(base, guard.compute_fingerprint(
            data, {"late_submission_days": 10}))
        changed = assemble(expenses=[exp(amount_cents=5001,
                                         receipt=rcpt(amount_cents=5001))])
        self.assertNotEqual(base, guard.compute_fingerprint(changed, None))
        # int 5000 vs float 5000.0 stay distinct
        floated = assemble(expenses=[exp(
            amount_cents=guard.Decimal("5000.0"))], declare=False)
        self.assertNotEqual(base, guard.compute_fingerprint(floated, None))


class CliHostileTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, timeout=60)

    def write_tmp(self, content, binary=False):
        fh = tempfile.NamedTemporaryFile(
            "wb" if binary else "w", suffix=".json", delete=False)
        fh.write(content)
        fh.close()
        return fh.name

    def test_cli_healthy_breaking_exit_codes(self):
        ok = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                          "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("Verdict: PASS", ok.stdout)
        bad = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                           "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("Verdict: FAIL", bad.stdout)

    def test_cli_formats_and_masked(self):
        for fmt in ("text", "json", "md"):
            proc = self.run_cli("check",
                                str(ROOT / "examples" / "breaking.json"),
                                "--now", "2026-12-20T12:00:00+00:00",
                                "--format", fmt, "--masked")
            self.assertEqual(proc.returncode, 1, fmt)
            self.assertNotIn("Dana Levi", proc.stdout, fmt)
            self.assertNotIn("Traceback", proc.stderr)
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--now", "2026-12-20T12:00:00+00:00",
                            "--format", "json")
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["verdict"], "PASS")
        self.assertIn("fingerprint", parsed)

    def test_cli_shareable_alias_and_explain_fingerprint(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "breaking.json"),
                            "--now", "2026-12-20T12:00:00+00:00",
                            "--shareable")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Bistro Verde", proc.stdout)
        proc = self.run_cli("explain", "split-transaction")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("split-transaction", proc.stdout)
        proc = self.run_cli("explain", "no-such-rule")
        self.assertEqual(proc.returncode, 2)
        proc = self.run_cli("fingerprint",
                            str(ROOT / "examples" / "healthy.json"))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(len(proc.stdout.strip()), 64)

    def test_hostile_inputs_exit_2_no_traceback(self):
        cases = [
            "{not json",
            '{"a": 1, "a": 2}',                       # duplicate keys
            '{"generated_at": NaN}',
            '{"generated_at": Infinity}',
            '{"x": 1e999}',
            '{"x": 123456789012345678901234567890}',
            '{"x": "\\ud800"}',                       # lone surrogate
            "[" * 150 + "]" * 150,                    # nesting
            '"just a string"',
            '{"generated_at": "2026-12-20T10:00:00+00:00"}',  # missing lists
        ]
        for content in cases:
            path = self.write_tmp(content)
            proc = self.run_cli("check", path,
                                "--now", "2026-12-20T12:00:00+00:00")
            self.assertEqual(proc.returncode, 2, content)
            self.assertNotIn("Traceback", proc.stderr, content)

    def test_hostile_binary_and_size(self):
        path = self.write_tmp(b"\xff\xfe{}", binary=True)
        proc = self.run_cli("check", path)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)
        path = self.write_tmp(b" " * (5 * 1024 * 1024 + 1), binary=True)
        proc = self.run_cli("check", path)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("5 MB", proc.stderr)

    def test_naive_now_and_missing_file(self):
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--now", "2026-12-20T12:00:00")
        self.assertEqual(proc.returncode, 2)
        proc = self.run_cli("check", "/nonexistent/export.json")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

    def test_external_policy_unknown_field_not_echoed(self):
        path = self.write_tmp(json.dumps({"secret_field_name": 1}))
        proc = self.run_cli("check", str(ROOT / "examples" / "healthy.json"),
                            "--policy", path,
                            "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("secret_field_name", proc.stderr)

    def test_extreme_dates_no_traceback(self):
        data = assemble(
            employees=[emp(employment_start="0001-01-01",
                           employment_end="9999-12-31")],
            expenses=[exp(date="9999-12-31",
                          receipt=rcpt(date="9999-12-31"))],
            reports=[report(status="draft", submitted_at=None)],
            approvals=[])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "future-expense"))
        data = assemble(expenses=[exp(date="0001-01-01",
                                      receipt=rcpt(date="0001-01-01"))])
        _, rep = evaluate(data)
        self.assertTrue(has(rep, "late-submission", "fail"))

    def test_huge_cents_cap(self):
        data = assemble(expenses=[exp(amount_cents=10 ** 16)], declare=False)
        with self.assertRaises(guard.InputError):
            evaluate(data)

    def test_persons_match_units(self):
        self.assertTrue(guard.persons_match("Lee, Sam", "Sam Lee"))
        self.assertTrue(guard.persons_match("S. Lee", "Sam Lee"))
        self.assertFalse(guard.persons_match("Emma Blair", "Ethan Blair"))
        self.assertFalse(guard.persons_match("", "Sam Lee"))
        self.assertEqual(guard.norm_merchant("Acme, Inc."), "acme")
        self.assertTrue(guard.filler_reason("ok"))
        self.assertFalse(guard.filler_reason(
            "Documented conference travel exception for Q4"))


class BoundaryTests(unittest.TestCase):
    def test_every_policy_field_weakening_clamped(self):
        for field, (default, hard_min, hard_max) in guard.POLICY_SPEC.items():
            if field in guard.POLICY_FLOOR_FIELDS:
                attempt = int(hard_min) - 1
                expected = str(int(hard_min))
            else:
                attempt = int(hard_max) + 1000
                expected = str(int(hard_max))
            _, rep = evaluate(assemble(policy={field: attempt}))
            self.assertTrue(has(rep, "policy-weakening"), field)
            # receipt threshold may clamp further to approval threshold
            if field != "receipt_required_above_cents":
                self.assertEqual(rep["policy"]["effective"][field],
                                 expected, field)

    def test_threshold_boundaries(self):
        # receipt: at threshold ok, one cent above fails
        for amount, expected in ((2500, False), (2501, True)):
            _, rep = evaluate(assemble(expenses=[
                exp(amount_cents=amount, receipt=None)]))
            self.assertEqual(has(rep, "receipt-missing"), expected, amount)
        # itemized/attendee: at 5000 ok, 5001 fails
        for amount, expected in ((5000, False), (5001, True)):
            _, rep = evaluate(assemble(expenses=[exp(
                category="meals", amount_cents=amount,
                receipt=rcpt(amount_cents=amount, itemized=False))]))
            self.assertEqual(has(rep, "itemized-receipt-missing"),
                             expected, amount)
            self.assertEqual(has(rep, "attendees-purpose-missing"),
                             expected, amount)
        # per-diem rate at max ok, above fails
        for rate, expected in ((15000, False), (15001, True)):
            _, rep = evaluate(assemble(expenses=[exp(
                category="per_diem", amount_cents=rate, receipt=None,
                per_diem={"days": 1, "rate_cents": rate})]))
            self.assertEqual(has(rep, "per-diem-rate-exceeded"),
                             expected, rate)
        # mileage rate at max ok, above fails
        for rate, expected in ((100, False), (101, True)):
            _, rep = evaluate(assemble(expenses=[exp(
                category="mileage", amount_cents=100 * rate, receipt=None,
                mileage={"distance_km": 100, "rate_cents_per_km": rate,
                         "commute": False, "odometer_start_km": None,
                         "odometer_end_km": None})]))
            self.assertEqual(has(rep, "mileage-rate-exceeded"),
                             expected, rate)

    def test_split_sum_boundary(self):
        def split_case(second_amount):
            expenses = [exp(amount_cents=6000,
                            receipt=rcpt(amount_cents=6000)),
                        exp(id="exp-2", date="2026-12-09",
                            amount_cents=second_amount,
                            receipt=rcpt(receipt_id="rcpt-2",
                                         receipt_hash="hash-2",
                                         amount_cents=second_amount,
                                         date="2026-12-09"))]
            _, rep = evaluate(assemble(expenses=expenses))
            return has(rep, "split-transaction")
        self.assertFalse(split_case(4000))   # sum == threshold
        self.assertTrue(split_case(4001))    # sum crosses

    def test_cap_equal_is_not_exceeded(self):
        caps = [{"category": "meals", "currency": "USD",
                 "daily_cap_cents": 6000, "monthly_cap_cents": 6000}]
        expenses = [exp(category="meals", amount_cents=6000,
                        receipt=rcpt(amount_cents=6000),
                        attendees=["C"], business_purpose="Lunch")]
        _, rep = evaluate(assemble(expenses=expenses, category_caps=caps))
        self.assertFalse(has(rep, "category-cap-exceeded"))
        self.assertFalse(has(rep, "lodging-meals-cap"))

    def test_near_duplicate_window_boundary(self):
        def case(day):
            expenses = [exp(date="2026-12-03",
                            receipt=rcpt(date="2026-12-03")),
                        exp(id="exp-2", date=day,
                            receipt=rcpt(receipt_id="rcpt-2",
                                         receipt_hash="hash-2", date=day))]
            _, rep = evaluate(assemble(expenses=expenses))
            return has(rep, "near-duplicate-expense")
        self.assertTrue(case("2026-12-10"))   # exactly 7 days
        self.assertFalse(case("2026-12-11"))  # 8 days (after submission too)

    def test_late_submission_boundary(self):
        # submitted 2026-12-11; 30 days before is 2026-11-11
        for day, expected in (("2026-11-11", False), ("2026-11-10", True)):
            _, rep = evaluate(assemble(expenses=[
                exp(date=day, receipt=rcpt(date=day))]))
            self.assertEqual(has(rep, "late-submission"), expected, day)

    def test_approval_tier_boundary(self):
        tiers = [{"min_amount_cents": 50000, "required_level": 2}]
        for amount, expected in ((49999, False), (50000, True)):
            _, rep = evaluate(assemble(
                expenses=[exp(amount_cents=amount,
                              receipt=rcpt(amount_cents=amount))],
                approval_tiers=tiers))
            self.assertEqual(has(rep, "approver-level-insufficient"),
                             expected, amount)


class Round1RegressionTests(unittest.TestCase):
    """Independent-gate round 1 (8.4 FAIL) findings."""

    def test_self_approval_extra_name_tokens(self):
        for name in ("Dana Levi Jr", "Dana Levi Sr", "Dana Levi II",
                     "Dana Levi MD", "Dr Dana Levi", "Mrs Dana Levi",
                     "Ms. Dana Levi", "Dana Levi Cohen",
                     "Dana Levi (Manager)", "Dana Levi, Manager",
                     "Prof. Dana Levi PhD"):
            _, rep = evaluate(assemble(
                approvals=[approval(approver_name=name)]))
            self.assertTrue(has(rep, "self-approval", "fail"), name)
            self.assertEqual(rep["verdict"], "FAIL", name)
        # Distinct people and a single common token never merge.
        for submitter, approver in (("Ann Lee", "Anna Lee"),
                                    ("Emma Blair", "Ethan Blair"),
                                    ("Dana Levi", "Levi")):
            _, rep = evaluate(assemble(
                employees=[emp(name=submitter)],
                approvals=[approval(approver_name=approver)]))
            self.assertFalse(has(rep, "self-approval"),
                             (submitter, approver))

    def test_waiver_self_approval_title_variant(self):
        waiver = {"rule": "weekend-holiday-expense", "employee_id": "emp-1",
                  "report_id": None, "expense_id": None,
                  "approver": "Dr Dana Levi", "requested_by": "Dana Levi",
                  "reason": "Conference travel required weekend work",
                  "expires_at": "2027-03-01T00:00:00+00:00",
                  "approved_at": "2026-12-19T00:00:00+00:00"}
        _, rep = evaluate(assemble(waivers=[waiver]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))

    def test_submitted_above_threshold_missing_approval(self):
        expenses = [exp(amount_cents=20000,
                        receipt=rcpt(amount_cents=20000))]
        _, rep = evaluate(assemble(
            reports=[report(status="submitted")], expenses=expenses,
            approvals=[]))
        self.assertTrue(has(rep, "missing-approval", "fail"))
        self.assertEqual(rep["verdict"], "FAIL")
        # Below threshold submitted is fine; rejected needs no approval.
        _, rep = evaluate(assemble(reports=[report(status="submitted")],
                                   approvals=[]))
        self.assertFalse(has(rep, "missing-approval"))
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])
        _, rep = evaluate(assemble(
            reports=[report(status="rejected")], expenses=expenses,
            approvals=[]))
        self.assertFalse(has(rep, "missing-approval"))

    def test_invented_approver_cannot_satisfy_tier(self):
        tiers = [{"min_amount_cents": 0, "required_level": 2}]
        expenses = [exp(amount_cents=60000,
                        receipt=rcpt(amount_cents=60000))]
        _, rep = evaluate(assemble(
            expenses=expenses, approval_tiers=tiers,
            approvals=[approval(level=10, approver_employee_id=None)]))
        self.assertTrue(has(rep, "approver-unverified", "fail"))
        self.assertEqual(rep["verdict"], "FAIL")
        # A verified approver at the required level passes clean.
        employees = [emp(), emp(id="emp-2", name="Maya Cohen",
                                approval_level=2)]
        _, rep = evaluate(assemble(
            employees=employees, expenses=expenses, approval_tiers=tiers,
            approvals=[approval(level=2, approver_employee_id="emp-2")]))
        self.assertFalse(has(rep, "approver-unverified"))
        self.assertFalse(has(rep, "approver-level-insufficient"))
        # Name not matching the approver employee record warns.
        _, rep = evaluate(assemble(
            employees=employees,
            approvals=[approval(approver_name="Invented Person",
                                approver_employee_id="emp-2", level=2)]))
        self.assertTrue(has(rep, "approver-unverified", "warn"))

    def test_hollow_receipt_incomplete(self):
        expenses = [exp(amount_cents=99999, receipt={
            "receipt_id": "x", "receipt_hash": None, "amount_cents": None,
            "date": None, "itemized": True})]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "receipt-incomplete", "fail"))
        self.assertEqual(rep["verdict"], "FAIL")
        self.assertEqual(rep["summary"]["receipt_coverage"], "0/1")

    def test_duplicate_receipt_normalized(self):
        expenses = [exp(),
                    exp(id="exp-2", date="2026-12-09", amount_cents=3000,
                        receipt=rcpt(receipt_id=" RCPT-1 ",
                                     receipt_hash="other",
                                     amount_cents=3000,
                                     date="2026-12-09"))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "duplicate-receipt", "fail"))

    def test_merchant_variants_duplicate(self):
        for merchant in ("The Office Depot", "Office Depot Store",
                         "Office Depot (Downtown)", "Office Depot #123",
                         "0ffice Dep0t"):
            expenses = [exp(), exp(
                id="exp-2", merchant=merchant,
                receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2"))]
            _, rep = evaluate(assemble(expenses=expenses))
            self.assertTrue(has(rep, "duplicate-expense", "fail"), merchant)
        # Subset / joined-word variants warn, never clean-PASS.
        for merchant in ("Office Depot Downtown", "OfficeDepot"):
            expenses = [exp(), exp(
                id="exp-2", merchant=merchant,
                receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2"))]
            _, rep = evaluate(assemble(expenses=expenses))
            self.assertTrue(has(rep, "near-duplicate-expense", "warn"),
                            merchant)
            self.assertNotEqual(rep["verdict"], "PASS", merchant)

    def test_near_amount_duplicate(self):
        for second in (5001, 5025):     # 1 cent, and 0.5% of ~5000
            expenses = [exp(), exp(
                id="exp-2", amount_cents=second,
                receipt=rcpt(receipt_id="rcpt-2", receipt_hash="hash-2",
                             amount_cents=second))]
            _, rep = evaluate(assemble(expenses=expenses))
            self.assertTrue(has(rep, "near-duplicate-expense", "warn"),
                            second)
        expenses = [exp(amount_cents=4000, receipt=rcpt(amount_cents=4000)),
                    exp(id="exp-2", amount_cents=4200,
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=4200))]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertFalse(has(rep, "near-duplicate-expense"))

    def test_latest_decision_wins(self):
        approvals = [approval(),
                     approval(id="appr-2", decision="rejected",
                              decided_at="2026-12-13T09:00:00+00:00")]
        _, rep = evaluate(assemble(approvals=approvals))
        self.assertTrue(has(rep, "approval-state-inconsistent", "fail"))
        # Rejection after reimbursement fails too.
        reports = [report(status="reimbursed", reimbursement={
            "paid_at": "2026-12-15T09:00:00+00:00", "amount_cents": 5000,
            "payment_ref": "pay-1"})]
        approvals = [approval(),
                     approval(id="appr-2", decision="rejected",
                              decided_at="2026-12-16T09:00:00+00:00")]
        _, rep = evaluate(assemble(reports=reports, approvals=approvals))
        self.assertTrue(has(rep, "approval-state-inconsistent", "fail"))
        self.assertTrue(has(rep, "approval-after-reimbursement", "fail"))
        # Rejection superseded by a later approval is consistent.
        approvals = [approval(decision="rejected"),
                     approval(id="appr-2",
                              decided_at="2026-12-13T09:00:00+00:00")]
        _, rep = evaluate(assemble(approvals=approvals))
        self.assertFalse(has(rep, "approval-state-inconsistent"))

    def test_cross_merchant_same_day_aggregate_warns(self):
        expenses = [exp(amount_cents=6000, receipt=rcpt(amount_cents=6000)),
                    exp(id="exp-2", category="mileage",
                        merchant="Personal Vehicle", amount_cents=5500,
                        receipt=None,
                        mileage={"distance_km": 100,
                                 "rate_cents_per_km": 55, "commute": False,
                                 "odometer_start_km": None,
                                 "odometer_end_km": None})]
        _, rep = evaluate(assemble(expenses=expenses))
        self.assertTrue(has(rep, "split-transaction", "warn"))
        self.assertFalse(has(rep, "split-transaction", "fail"))
        self.assertNotEqual(rep["verdict"], "PASS")

    def test_split_window_boundary_inclusive(self):
        def case(first_day):
            expenses = [exp(date=first_day, amount_cents=6000,
                            receipt=rcpt(amount_cents=6000, date=first_day)),
                        exp(id="exp-2", amount_cents=5500,
                            receipt=rcpt(receipt_id="rcpt-2",
                                         receipt_hash="hash-2",
                                         amount_cents=5500))]
            _, rep = evaluate(assemble(expenses=expenses))
            return has(rep, "split-transaction", "fail")
        self.assertTrue(case("2026-12-07"))    # exactly 3 days apart
        self.assertFalse(case("2026-12-06"))   # 4 days apart

    def test_cross_currency_aggregate_never_summed(self):
        reports = [report(), report(id="rep-2", currency="EUR")]
        expenses = [exp(amount_cents=6000, receipt=rcpt(amount_cents=6000)),
                    exp(id="exp-2", report_id="rep-2", merchant="Other",
                        amount_cents=6000, currency="EUR",
                        receipt=rcpt(receipt_id="rcpt-2",
                                     receipt_hash="hash-2",
                                     amount_cents=6000))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(reports=reports, expenses=expenses,
                                   approvals=approvals))
        self.assertFalse(has(rep, "split-transaction"))
        self.assertIn("cross-merchant-split-currency",
                      {s["check"] for s in rep["skipped"]})

    def test_waiver_approver_must_differ_from_beneficiary(self):
        base = {"rule": "weekend-holiday-expense", "employee_id": "emp-1",
                "report_id": None, "expense_id": None,
                "approver": "Dana Levi", "requested_by": "Maya Cohen",
                "reason": "Conference travel required weekend work",
                "expires_at": "2027-03-01T00:00:00+00:00",
                "approved_at": "2026-12-19T00:00:00+00:00"}
        _, rep = evaluate(assemble(waivers=[base]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))
        by_report = dict(base, employee_id=None, report_id="rep-1")
        _, rep = evaluate(assemble(waivers=[by_report]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))
        by_expense = dict(base, employee_id=None, expense_id="exp-1")
        _, rep = evaluate(assemble(waivers=[by_expense]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))

    def test_present_but_null_optional_sections_fail(self):
        for field in ("holidays", "category_caps", "approval_tiers",
                      "restricted_categories", "policy", "waivers",
                      "declared_summary"):
            _, rep = evaluate(assemble(**{field: None}))
            self.assertTrue(has(rep, "schema-validation", "fail"), field)
            self.assertEqual(rep["verdict"], "FAIL", field)

    def test_fractional_policy_rejected(self):
        _, rep = evaluate(assemble(policy={
            "receipt_required_above_cents": guard.Decimal("2500.5")}))
        self.assertTrue(has(rep, "schema-validation", "fail"))
        self.assertEqual(rep["policy"]["effective"]
                         ["receipt_required_above_cents"], "2500")
        with self.assertRaises(guard.InputError):
            evaluate(assemble(), policy={
                "receipt_required_above_cents": guard.Decimal("2500.5")})

    def test_duplicate_payment_reference_normalized(self):
        employees = [emp(), emp(id="emp-2", name="Tom Bar")]
        reports = [report(status="reimbursed", reimbursement={
                       "paid_at": "2026-12-15T09:00:00+00:00",
                       "amount_cents": 5000, "payment_ref": "pay-1"}),
                   report(id="rep-2", employee_id="emp-2",
                          status="reimbursed", reimbursement={
                              "paid_at": "2026-12-15T09:00:00+00:00",
                              "amount_cents": 5000,
                              "payment_ref": " PAY-1 "})]
        expenses = [exp(), exp(id="exp-2", report_id="rep-2",
                               merchant="Other Store",
                               receipt=rcpt(receipt_id="rcpt-2",
                                            receipt_hash="hash-2"))]
        approvals = [approval(), approval(id="appr-2", report_id="rep-2")]
        _, rep = evaluate(assemble(employees, reports, expenses, approvals))
        self.assertTrue(has(rep, "duplicate-payment-reference", "fail"))

    def test_restricted_default_wording_honest(self):
        self.assertIn("no category is restricted by default",
                      guard.RULES["restricted-category"][2])
        _, rep = evaluate(assemble(expenses=[exp(category="alcohol")]))
        self.assertFalse(has(rep, "restricted-category"))


class PostPassPolishTests(unittest.TestCase):
    """v1.1.1: null-scope waiver beneficiary, Unicode respelling of
    receipt/payment refs, integral-float policy values."""

    def weekend_data(self, **top):
        reports = [report(submitted_at="2026-12-14T09:00:00+00:00")]
        expenses = [exp(date="2026-12-12", receipt=rcpt(date="2026-12-12"))]
        approvals = [approval(decided_at="2026-12-15T09:00:00+00:00")]
        return assemble(reports=reports, expenses=expenses,
                        approvals=approvals, **top)

    def null_scope_waiver(self, **over):
        w = {"rule": "weekend-holiday-expense", "employee_id": None,
             "report_id": None, "expense_id": None,
             "approver": "Dana Levi", "requested_by": "Maya Cohen",
             "reason": "Conference travel required weekend work documented",
             "expires_at": "2027-03-01T00:00:00+00:00",
             "approved_at": "2026-12-19T00:00:00+00:00"}
        w.update(over)
        return w

    def test_null_scope_waiver_beneficiary_rejected(self):
        # Approver is the owner of the matched finding even though
        # every waiver scope is null: invalid, finding stays unwaived.
        _, rep = evaluate(self.weekend_data(
            waivers=[self.null_scope_waiver()]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))
        self.assertEqual(rep["verdict"], "FAIL")
        self.assertFalse(any(f["waived"] for f in rep["findings"]))
        self.assertTrue(has(rep, "weekend-holiday-expense", "warn"))

    def test_null_scope_waiver_beneficiary_name_variant_rejected(self):
        _, rep = evaluate(self.weekend_data(waivers=[
            self.null_scope_waiver(approver="Dr. Dana Levi")]))
        self.assertTrue(has(rep, "invalid-waiver", "fail"))
        self.assertFalse(any(f["waived"] for f in rep["findings"]))

    def test_null_scope_waiver_independent_approver_still_waives(self):
        _, rep = evaluate(self.weekend_data(waivers=[
            self.null_scope_waiver(approver="Maya Cohen",
                                   requested_by="Dana Levi")]))
        self.assertEqual(rep["verdict"], "PASS_WITH_WAIVERS")
        self.assertEqual(rep["summary"]["findings_waived"], 1)

    def two_expenses(self, receipt1, receipt2):
        expenses = [exp(receipt=receipt1),
                    exp(id="exp-2", merchant="Other Store",
                        amount_cents=3000, date="2026-12-09",
                        receipt=receipt2)]
        return assemble(expenses=expenses)

    def test_duplicate_receipt_unicode_respelling(self):
        # Fullwidth receipt id folds to the ASCII original (NFKC).
        _, rep = evaluate(self.two_expenses(
            rcpt(), rcpt(receipt_id="ｒｃｐｔ-1", receipt_hash="hash-2",
                         amount_cents=3000, date="2026-12-09")))
        self.assertTrue(has(rep, "duplicate-receipt", "fail"))
        # Zero-width characters inside the hash are stripped.
        _, rep = evaluate(self.two_expenses(
            rcpt(), rcpt(receipt_id="rcpt-2",
                         receipt_hash="ha\u200bsh-1\ufeff",
                         amount_cents=3000, date="2026-12-09")))
        self.assertTrue(has(rep, "duplicate-receipt", "fail"))
        # Internal whitespace collapses.
        _, rep = evaluate(self.two_expenses(
            rcpt(receipt_id="rcpt 1"),
            rcpt(receipt_id=" rcpt\t 1 ", receipt_hash="hash-2",
                 amount_cents=3000, date="2026-12-09")))
        self.assertTrue(has(rep, "duplicate-receipt", "fail"))

    def test_duplicate_payment_reference_unicode_respelling(self):
        for ref2 in ("ｐａｙ-1", "pay\u200b-1", "pay\u2060-1"):
            employees = [emp(), emp(id="emp-2", name="Tom Bar")]
            reports = [report(status="reimbursed", reimbursement={
                           "paid_at": "2026-12-15T09:00:00+00:00",
                           "amount_cents": 5000, "payment_ref": "pay-1"}),
                       report(id="rep-2", employee_id="emp-2",
                              status="reimbursed", reimbursement={
                                  "paid_at": "2026-12-15T09:00:00+00:00",
                                  "amount_cents": 5000,
                                  "payment_ref": ref2})]
            expenses = [exp(), exp(id="exp-2", report_id="rep-2",
                                   merchant="Other Store",
                                   receipt=rcpt(receipt_id="rcpt-2",
                                                receipt_hash="hash-2"))]
            approvals = [approval(),
                         approval(id="appr-2", report_id="rep-2")]
            _, rep = evaluate(assemble(employees, reports, expenses,
                                       approvals))
            self.assertTrue(has(rep, "duplicate-payment-reference",
                                "fail"), ref2)

    def test_integral_float_policy_rejected(self):
        # 2500.0 is a float: embedded schema FAIL, default kept.
        _, rep = evaluate(assemble(policy={
            "receipt_required_above_cents": guard.Decimal("2500.0")}))
        self.assertTrue(has(rep, "schema-validation", "fail"))
        self.assertEqual(rep["verdict"], "FAIL")
        self.assertEqual(rep["policy"]["effective"]
                         ["receipt_required_above_cents"], "2500")
        # Exponent form is still a float.
        _, rep = evaluate(assemble(policy={
            "receipt_required_above_cents": guard.Decimal("2.5E+3")}))
        self.assertTrue(has(rep, "schema-validation", "fail"))
        # External integral float is an input error (exit 2).
        with self.assertRaises(guard.InputError):
            evaluate(assemble(), policy={
                "receipt_required_above_cents": guard.Decimal("2500.0")})
        # A plain integer remains accepted.
        _, rep = evaluate(assemble(policy={
            "receipt_required_above_cents": 2500}))
        self.assertEqual(rep["verdict"], "PASS", rep["findings"])


if __name__ == "__main__":
    unittest.main()
