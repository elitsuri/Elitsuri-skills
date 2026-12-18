"""Unit tests for the shared daily publishing ledger rules.

Runs with the standard library (`python3 -m unittest`) and under pytest.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import publish_ledger as pl

ACCT = "@example-business"
DAY = "2026-12-18"
NEXT = "2026-12-19"


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.ledger = {"accounts": {ACCT: {"daily_budget": 2, "days": {}, "queue": []}}}

    def test_unknown_account_blocks(self):
        allowed, reason, _, _ = pl.check(self.ledger, "@nope", DAY)
        self.assertFalse(allowed)
        self.assertEqual(reason, "unknown_account")

    def test_shared_budget_across_kinds(self):
        # A post job and a video job share one budget of 2.
        pl.record_published(self.ledger, ACCT, DAY, "post-1", "post", f"{DAY}T09:00+02:00")
        allowed, _, remaining, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 1)
        pl.record_published(self.ledger, ACCT, DAY, "reel-1", "reel", f"{DAY}T12:00+02:00")
        allowed, reason, remaining, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertFalse(allowed)
        self.assertEqual(reason, "budget_used")
        self.assertEqual(remaining, 0)

    def test_limit_stop_blocks_all_jobs_that_day(self):
        pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00", "HTTP 429")
        allowed, reason, _, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertFalse(allowed)
        self.assertEqual(reason, "stop_limit")

    def test_limit_stop_cannot_be_cleared_same_day(self):
        pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00")
        with self.assertRaises(SystemExit):
            pl.clear_stop(self.ledger, ACCT, DAY, verified=True)

    def test_disconnected_stop_needs_verified_clear(self):
        pl.record_stop(self.ledger, ACCT, DAY, "disconnected", f"{DAY}T13:15+02:00")
        allowed, reason, _, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertFalse(allowed)
        self.assertEqual(reason, "stop_disconnected")
        with self.assertRaises(SystemExit):
            pl.clear_stop(self.ledger, ACCT, DAY, verified=False)
        self.assertEqual(
            pl.clear_stop(self.ledger, ACCT, DAY, verified=True), "stop cleared"
        )
        allowed, _, _, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertTrue(allowed)

    def test_queue_survives_to_next_day_in_order(self):
        pl.queue_add(self.ledger, ACCT, "waiting-post", "post", "Waiting", f"{DAY}T15:00+02:00")
        pl.queue_add(self.ledger, ACCT, "waiting-reel", "reel", "Reel", f"{DAY}T16:00+02:00")
        pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00")
        allowed, _, remaining, nxt = pl.check(self.ledger, ACCT, NEXT)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 2)
        self.assertEqual(nxt, "waiting-post")

    def test_publishing_removes_item_from_queue(self):
        pl.queue_add(self.ledger, ACCT, "post-1", "post", "One", f"{DAY}T08:00+02:00")
        pl.record_published(self.ledger, ACCT, DAY, "post-1", "post", f"{DAY}T09:00+02:00")
        self.assertEqual(self.ledger["accounts"][ACCT]["queue"], [])

    def test_duplicate_published_id_rejected(self):
        pl.record_published(self.ledger, ACCT, DAY, "post-1", "post", f"{DAY}T09:00+02:00")
        with self.assertRaises(SystemExit):
            pl.record_published(self.ledger, ACCT, NEXT, "post-1", "post", f"{NEXT}T09:00+02:00")

    def test_manual_over_budget_publish_records_with_warning(self):
        pl.record_published(self.ledger, ACCT, DAY, "a", "post", f"{DAY}T09:00+02:00")
        pl.record_published(self.ledger, ACCT, DAY, "b", "post", f"{DAY}T10:00+02:00")
        warnings = pl.record_published(self.ledger, ACCT, DAY, "c", "story", f"{DAY}T11:00+02:00")
        self.assertEqual(warnings, ["published over daily budget"])

    def test_first_stop_of_day_stands(self):
        pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00", "429")
        stop = pl.record_stop(self.ledger, ACCT, DAY, "disconnected", f"{DAY}T16:15+02:00")
        self.assertEqual(stop["kind"], "limit")
        self.assertEqual(stop["at"], f"{DAY}T14:34+02:00")

    def test_limit_after_disconnected_upgrades_and_cannot_clear(self):
        pl.record_stop(self.ledger, ACCT, DAY, "disconnected", f"{DAY}T13:15+02:00")
        stop = pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00", "429")
        self.assertEqual(stop["kind"], "limit")
        with self.assertRaises(SystemExit):
            pl.clear_stop(self.ledger, ACCT, DAY, verified=True)
        allowed, reason, _, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertFalse(allowed)
        self.assertEqual(reason, "stop_limit")

    def test_invalid_date_fails_closed(self):
        for bad in ("not-a-date", "2026-13-45", "18-12-2026"):
            with self.assertRaises(SystemExit):
                pl.check(self.ledger, ACCT, bad)

    def test_queue_front_moves_existing_item(self):
        pl.queue_add(self.ledger, ACCT, "a", "post", "A", f"{DAY}T08:00+02:00")
        pl.queue_add(self.ledger, ACCT, "b", "reel", "B", f"{DAY}T08:05+02:00")
        order = pl.queue_add(self.ledger, ACCT, "b", "reel", "B", f"{DAY}T14:34+02:00", front=True)
        self.assertEqual(order, ["b", "a"])
        self.assertEqual(pl.queue_remove(self.ledger, ACCT, "b"), ["a"])

    def test_follow_does_not_eat_publishing_budget(self):
        with self.assertRaises(SystemExit):
            pl.record_published(self.ledger, ACCT, DAY, "f1", "follow", f"{DAY}T09:00+02:00")
        pl.set_budget(self.ledger, ACCT, action_kind="follow", action=10,
                      evidence="blocked after 10 follows on 2026-12-17")
        used, budget, warnings = pl.record_action(
            self.ledger, ACCT, DAY, "follow", f"{DAY}T09:00+02:00", count=11)
        self.assertEqual((used, budget), (11, 10))
        self.assertTrue(warnings)
        allowed, _, remaining, _ = pl.check(self.ledger, ACCT, DAY)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 2)

    def test_budget_change_needs_evidence_and_is_logged(self):
        with self.assertRaises(SystemExit):
            pl.set_budget(self.ledger, ACCT, daily=5, evidence="")
        pl.set_budget(self.ledger, ACCT, daily=3, evidence="3 clean days at budget 2")
        rec = self.ledger["accounts"][ACCT]
        self.assertEqual(rec["daily_budget"], 3)
        self.assertEqual(rec["budget_history"][0]["from"], 2)

    def test_reported_flag(self):
        stop = pl.record_stop(self.ledger, ACCT, DAY, "limit", f"{DAY}T14:34+02:00")
        self.assertFalse(stop["reported"])
        self.assertTrue(pl.mark_reported(self.ledger, ACCT, DAY)["reported"])

    def test_queue_front_puts_blocked_item_first(self):
        pl.queue_add(self.ledger, ACCT, "later", "post", "Later", f"{DAY}T08:00+02:00")
        order = pl.queue_add(
            self.ledger, ACCT, "blocked", "reel", "Blocked", f"{DAY}T14:34+02:00", front=True
        )
        self.assertEqual(order, ["blocked", "later"])


if __name__ == "__main__":
    unittest.main()
