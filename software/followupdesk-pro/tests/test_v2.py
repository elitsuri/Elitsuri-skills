import os, sys, tempfile, unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app import Store, message_templates, wa_link


class V2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.s = Store(self.tmp.name)
        self.t = date.today()

    def tearDown(self):
        self.s.db.close()
        os.unlink(self.tmp.name)

    def test_scoring_hot_vs_cold_with_reasons(self):
        cid = self.s.add_client("חם")
        hot = self.s.add_opp(cid, "עסקה גדולה", "quote_sent", "מעקב",
                             (self.t - timedelta(days=1)).isoformat(), 12000,
                             (self.t - timedelta(days=4)).isoformat())
        cold = self.s.add_opp(cid, "קטן", "new", "", "", None)
        hs, hl, hr = self.s.score_opp(self.s.get_opp(hot))
        cs, cl, _ = self.s.score_opp(self.s.get_opp(cold))
        self.assertEqual(hl, "hot")
        self.assertGreater(hs, cs)
        self.assertTrue(any("באיחור" in r for r in hr))
        won = self.s.add_opp(cid, "סגור", "won")
        self.assertEqual(self.s.score_opp(self.s.get_opp(won))[0], 0)

    def test_daily_actions_ranked_score_times_amount(self):
        cid = self.s.add_client("לקוח")
        self.s.add_opp(cid, "קטנה דחופה", "quote_sent", "מעקב",
                       (self.t - timedelta(days=1)).isoformat(), 500,
                       (self.t - timedelta(days=5)).isoformat())
        self.s.add_opp(cid, "גדולה", "quote_sent", "מעקב", self.t.isoformat(), 20000,
                       (self.t - timedelta(days=5)).isoformat())
        ranked = self.s.daily_actions()
        self.assertEqual(ranked[0]["opp"]["title"], "גדולה")
        self.assertIn("score", ranked[0])

    def test_analytics_funnel_revenue_stale(self):
        cid = self.s.add_client("לקוח")
        self.s.add_opp(cid, "א", "new")
        oid = self.s.add_opp(cid, "ב", "quote_sent", "מעקב", "", 3000,
                             (self.t - timedelta(days=2)).isoformat())
        self.s.set_stage(oid, "won")
        lost = self.s.add_opp(cid, "ג", "lost", quote_amount=1000)
        self.s.update_opp(lost, "ג", "lost", quote_amount=1000, lost_reason="מחיר")
        stale = self.s.add_opp(cid, "תקוע", "talked", "שיחה",
                               (self.t - timedelta(days=10)).isoformat(), 800)
        a = self.s.analytics()
        funnel = {f["stage"]: f["count"] for f in a["funnel"]}
        self.assertEqual(funnel["won"], 1)
        self.assertEqual(a["revenue_month"], 3000)
        self.assertEqual(a["avg_deal"], 3000)
        self.assertEqual(a["quote_to_won_rate"], 50)
        self.assertTrue(any(x["opp"]["id"] == stale for x in a["stale"]))
        self.assertEqual(a["lost_reasons"][0]["lost_reason"], "מחיר")

    def test_templates_filled_and_wa_link(self):
        cid = self.s.add_client("דנה לוי", phone="050-1234567")
        oid = self.s.add_opp(cid, "בניית אתר", "quote_sent", quote_amount=4900)
        templates = message_templates(self.s.get_client(cid), self.s.get_opp(oid))
        self.assertGreaterEqual(len(templates), 6)
        joined = " ".join(text for _, text in templates)
        self.assertIn("דנה לוי", joined)
        self.assertIn("בניית אתר", joined)
        self.assertIn("4,900", joined)
        link = wa_link("050-1234567", "היי")
        self.assertTrue(link.startswith("https://wa.me/972501234567?text="))
        self.assertEqual(wa_link("", "x"), "")

    def test_automations_apply_and_idempotent(self):
        cid = self.s.add_client("לקוח")
        self.s.add_opp(cid, "הצעה ישנה", "quote_sent", "", "", 2000,
                       (self.t - timedelta(days=5)).isoformat())
        self.s.add_opp(cid, "ליד בלי פעולה", "new")
        rules = self.s.automation_matches()
        self.assertTrue(any(r["matches"] for r in rules))
        applied = self.s.apply_automations()
        self.assertGreaterEqual(applied, 2)
        self.assertEqual(self.s.apply_automations(), 0)  # second run: nothing new
        actions = [o["next_action"] for o in self.s.opps_for(cid)]
        self.assertTrue(any("מעקב דחוף" in a for a in actions))
        self.assertTrue(any("שיחת היכרות" in a for a in actions))

    def test_tags_filter(self):
        self.s.add_client("א", tags="חם, מרפאה")
        self.s.add_client("ב", tags="קר")
        self.assertEqual(len(self.s.list_clients(tag="מרפאה")), 1)
        self.assertEqual(len(self.s.list_clients(tag="חם")), 1)

    def test_validate_csv_report(self):
        good = ("client_name,business,email,phone,notes,opp_title,stage,next_action,"
                "next_date,quote_amount,quote_sent_date\n"
                "דנה,,dana@example.co.il,,,אתר,quote_sent,מעקב,2027-01-05,1500,2027-01-01\n")
        r = self.s.validate_csv(good)
        self.assertEqual((r["ok"], len(r["errors"])), (1, 0))
        bad = ("client_name,email,stage,next_date,quote_amount\n"
               ",bad-email,weird,31/12/2026,-50\n")
        r = self.s.validate_csv(bad)
        self.assertEqual(r["ok"], 0)
        self.assertGreaterEqual(len(r["errors"]), 2)
        self.assertEqual(self.s.validate_csv("x,y\n1,2")["ok"], 0)


if __name__ == "__main__":
    unittest.main()
