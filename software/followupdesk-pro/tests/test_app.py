import os, sys, tempfile, unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import Store


class FollowUpDeskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.s = Store(self.tmp.name)

    def tearDown(self):
        self.s.db.close()
        os.unlink(self.tmp.name)

    def test_client_crud_and_validation(self):
        cid = self.s.add_client("דנה", "סטודיו", "dana@example.co.il", "050-1", "הערה")
        self.assertEqual(self.s.get_client(cid)["name"], "דנה")
        self.s.update_client(cid, "דנה לוי", "סטודיו", "dana@example.co.il", "050-2", "")
        self.assertEqual(self.s.get_client(cid)["name"], "דנה לוי")
        with self.assertRaises(ValueError):
            self.s.add_client("  ")
        with self.assertRaises(ValueError):
            self.s.add_client("x", email="not-an-email")
        self.s.delete_client(cid)
        self.assertIsNone(self.s.get_client(cid))

    def test_opp_stage_change_logs_activity(self):
        cid = self.s.add_client("יוסי")
        oid = self.s.add_opp(cid, "אתר", "new", "להתקשר", date.today().isoformat(), 3000)
        self.s.set_stage(oid, "quote_sent")
        o = self.s.get_opp(oid)
        self.assertEqual(o["stage"], "quote_sent")
        self.assertEqual(o["quote_sent_date"], date.today().isoformat())
        texts = [a["text"] for a in self.s.activities_for(cid)]
        self.assertTrue(any("השלב השתנה" in t for t in texts))
        with self.assertRaises(ValueError):
            self.s.add_opp(cid, "x", "bogus_stage")
        with self.assertRaises(ValueError):
            self.s.add_opp(cid, "x", "new", quote_amount=-5)
        with self.assertRaises(ValueError):
            self.s.add_opp(cid, "x", "new", next_date="31/12/2026")

    def test_dashboard_overdue_today_upcoming_pipeline_winrate(self):
        t = date.today()
        cid = self.s.add_client("לקוח")
        self.s.add_opp(cid, "באיחור", "quote_sent", "תזכורת",
                       (t - timedelta(days=1)).isoformat(), 1000, (t - timedelta(days=3)).isoformat())
        self.s.add_opp(cid, "היום", "talked", "שיחה", t.isoformat(), 2000)
        self.s.add_opp(cid, "עתידי", "new", "היכרות", (t + timedelta(days=5)).isoformat(), None)
        self.s.add_opp(cid, "נסגר", "won", "", "", 4000)
        self.s.add_opp(cid, "אבוד", "lost", "", "", 9000)
        d = self.s.dashboard()
        self.assertEqual(len(d["overdue"]), 1)
        self.assertEqual(len(d["today"]), 1)
        self.assertEqual(len(d["upcoming"]), 1)
        self.assertEqual(d["pipeline_value"], 3000)  # open only, won/lost excluded
        self.assertEqual(d["win_rate"], 50)
        self.assertEqual(d["won_value"], 4000)

    def test_snooze_moves_date_forward(self):
        cid = self.s.add_client("לקוח")
        oid = self.s.add_opp(cid, "x", "new", "y", (date.today() - timedelta(days=2)).isoformat())
        new = self.s.snooze(oid, 3)
        self.assertEqual(new, (date.today() + timedelta(days=3)).isoformat())

    def test_search_and_filters(self):
        cid = self.s.add_client("מיכל", "קליניקה")
        self.s.add_opp(cid, "דף נחיתה", "new", "שיחה",
                       (date.today() - timedelta(days=1)).isoformat())
        self.s.add_client("אחר")
        self.assertEqual(len(self.s.list_clients(q="מיכל")), 1)
        self.assertEqual(len(self.s.list_clients(stage="new")), 1)
        self.assertEqual(len(self.s.list_clients(filt="overdue")), 1)
        self.assertEqual(len(self.s.list_clients(filt="open")), 1)

    def test_csv_export_import_roundtrip_and_injection_guard(self):
        cid = self.s.add_client("=SUM(A1:A2)", "עסק", "a@b.co.il", "050", "")
        self.s.add_opp(cid, "הצעה", "quote_sent", "תזכורת", "2027-01-05", 1500, "2027-01-01")
        text = self.s.export_csv()
        self.assertTrue(text.startswith("﻿"))
        self.assertIn("'=SUM", text)  # formula injection neutralized
        s2 = Store(":memory:")
        r = s2.import_csv(text)
        self.assertEqual(r["opportunities"], 1)
        self.assertEqual(s2.dashboard()["pipeline_value"], 1500)
        with self.assertRaises(ValueError):
            s2.import_csv("foo,bar\n1,2")

    def test_backup_restore_roundtrip_and_validation(self):
        cid = self.s.add_client("לקוח גיבוי")
        self.s.add_opp(cid, "עסקה", "talked", "שיחה", date.today().isoformat(), 700)
        backup = self.s.backup_json()
        self.assertEqual(self.s.meta_get("last_backup"), date.today().isoformat())
        s2 = Store(":memory:")
        r = s2.restore_json(backup)
        self.assertEqual(r, {"clients": 1, "opportunities": 1})
        self.assertEqual(s2.list_clients()[0][0]["name"], "לקוח גיבוי")
        with self.assertRaises(ValueError):
            s2.restore_json('{"app":"other"}')
        with self.assertRaises(ValueError):
            s2.restore_json("not json")

    def test_seed_demo_is_fictional_and_idempotent(self):
        self.s.seed_demo()
        self.s.seed_demo()
        names = [c["name"] for c, _ in self.s.list_clients()]
        self.assertEqual(len(names), 4)
        self.assertTrue(all("דמו" in n for n in names))
        d = self.s.dashboard()
        self.assertEqual(len(d["overdue"]), 1)
        self.assertEqual(len(d["today"]), 1)


if __name__ == "__main__":
    unittest.main()
