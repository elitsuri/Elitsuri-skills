import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "firewall_rule_guard.py"
spec = importlib.util.spec_from_file_location("firewall_rule_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def rule(**over):
    r = {
        "id": "rule-a", "name": "app https", "direction": "ingress",
        "action": "allow", "protocol": "tcp",
        "source_cidrs": ["10.0.0.0/8"],
        "destination_cidrs": ["10.1.0.0/16"],
        "port_ranges": [{"from": 443, "to": 443}],
        "priority": 10, "enabled": True, "logging": True,
        "owner": "netops", "justification": "documented business need",
        "ticket_ref": "NET-100",
        "created_at": "2026-11-01T00:00:00+00:00", "expires_at": None,
        "last_hit_at": "2026-12-19T00:00:00+00:00", "hit_count": 500,
        "environment": "prod", "temporary": False,
    }
    r.update(over)
    return r


def export(rules=None, **top):
    data = {"generated_at": "2026-12-20T10:00:00+00:00",
            "rules": rules if rules is not None else [rule()]}
    data.update(top)
    return data


def evaluate(data, now=NOW, policy=None):
    parsed = json.loads(json.dumps(data), parse_float=Decimal)
    evaluator = guard.Evaluator(parsed, policy, now)
    report = evaluator.run()
    report["_evaluator"] = evaluator
    return report


def rules_of(report):
    return {f["rule"] for f in report["findings"]}


def findings(report, rule_id):
    return [f for f in report["findings"] if f["rule"] == rule_id]


def waiver(**over):
    w = {"rule": "unused-rule", "rule_id": "rule-a",
         "approver": "Maria Chen", "requested_by": "netops-lead",
         "reason": "Seasonal batch job; removal scheduled after January run.",
         "approved_at": "2026-12-01T00:00:00+00:00",
         "expires_at": "2027-02-01T00:00:00+00:00"}
    w.update(over)
    return w


OLD_UNUSED = dict(created_at="2025-06-01T00:00:00+00:00",
                  last_hit_at=None, hit_count=0)


class GuardTest(unittest.TestCase):
    def assertRule(self, report, rule_id):
        self.assertIn(rule_id, rules_of(report),
                      f"{rule_id} not in {sorted(rules_of(report))}")

    def assertNoRule(self, report, rule_id):
        self.assertNotIn(rule_id, rules_of(report))


class TestIntervalMath(unittest.TestCase):
    def test_merge_adjacent_and_overlapping(self):
        self.assertEqual(guard.merge_intervals([(5, 9), (0, 4), (20, 22)]),
                         [(0, 9), (20, 22)])
        self.assertEqual(guard.merge_intervals([]), [])
        self.assertEqual(guard.merge_intervals([(3, 3)]), [(3, 3)])

    def test_cover_by_union_of_halves(self):
        self.assertTrue(guard.intervals_cover([(0, 127), (128, 255)],
                                              [(0, 255)]))
        self.assertFalse(guard.intervals_cover([(0, 127), (129, 255)],
                                               [(0, 255)]))
        self.assertTrue(guard.intervals_cover([(0, 255)], [(10, 20),
                                                           (30, 40)]))
        self.assertFalse(guard.intervals_cover([(0, 10)], [(0, 11)]))

    def test_overlap(self):
        self.assertTrue(guard.intervals_overlap([(0, 10)], [(10, 20)]))
        self.assertFalse(guard.intervals_overlap([(0, 9)], [(10, 20)]))
        self.assertFalse(guard.intervals_overlap([], [(0, 1)]))

    def test_cidr_public_classification(self):
        cases = {
            "10.0.0.0/8": False, "192.168.0.0/16": False,
            "172.16.0.0/12": False, "127.0.0.0/8": False,
            "100.64.0.0/10": False, "169.254.0.0/16": False,
            "203.0.113.0/24": False, "198.51.100.0/24": False,
            "224.0.0.0/4": False, "0.0.0.0/0": True,
            "8.8.8.0/24": True, "45.33.10.0/24": True,
            "10.0.0.0/7": True,          # contains public 11.0.0.0/8
            "172.0.0.0/11": True,        # contains private + public space
            "fd00::/8": False, "fe80::/10": False,
            "2001:db8::/32": False, "::1/128": False, "::/0": True,
            "2001:4860::/32": True,
        }
        for text, expected in cases.items():
            with self.subTest(cidr=text):
                net, error = guard.parse_cidr(text)
                self.assertIsNone(error)
                self.assertEqual(guard.cidr_has_public(net), expected)

    def test_parse_cidr_strictness(self):
        for bad in ["10.0.0.1", "10.0.0.0/255.0.0.0", "10.0.0.0/33",
                    "999.0.0.0/8", "fe80::1%eth0/64", "::ffff:10.0.0.0/120",
                    "", "10.0.0.0/-1", None, 42]:
            with self.subTest(cidr=bad):
                net, error = guard.parse_cidr(bad)
                self.assertIsNone(net)
                self.assertIsNotNone(error)
        net, error = guard.parse_cidr("10.1.2.3/24")
        self.assertIsNone(net)
        self.assertIn("host bits", error)
        self.assertIn("10.1.2.0/24", error)
        net, error = guard.parse_cidr("2001:4860:4860::8888/128")
        self.assertIsNone(error)
        self.assertEqual(net.version, 6)


class TestHealthyAndVerdicts(GuardTest):
    def test_default_rule_passes(self):
        report = evaluate(export())
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["summary"]["rules_evaluated"], 1)

    def test_warning_only_verdict(self):
        report = evaluate(export([rule(**OLD_UNUSED)]))
        self.assertRule(report, "unused-rule")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_waived_verdict_never_clean_pass(self):
        report = evaluate(export([rule(**OLD_UNUSED)],
                                 waivers=[waiver()]))
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")
        self.assertTrue(findings(report, "unused-rule")[0]["waived"])

    def test_fail_verdict(self):
        report = evaluate(export([rule(owner=None)]))
        self.assertEqual(report["verdict"], "FAIL")

    def test_metrics_denominators(self):
        report = evaluate(export())
        m = report["metrics"]
        self.assertEqual(m["prod_allow_owner_coverage"], "1/1")
        self.assertEqual(m["deny_logging_coverage"], "0/0")
        self.assertEqual(m["ipv6_rule_coverage"], "0/1")
        self.assertEqual(m["hit_evidence_coverage"], "1/1")

    def test_skipped_checks_accounted(self):
        report = evaluate(export())
        skipped = {s["check"] for s in report["skipped"]}
        self.assertIn("declared-summary", skipped)
        self.assertIn("ipv6-parity", skipped)
        self.assertIn("waivers", skipped)
        self.assertGreater(report["summary"]["skipped_checks"], 0)


class TestSchema(GuardTest):
    def test_unknown_top_level_field(self):
        report = evaluate(export(extra_field=1))
        self.assertRule(report, "schema-validation")
        self.assertEqual(report["verdict"], "FAIL")

    def test_unknown_rule_field(self):
        report = evaluate(export([rule(surprise=True)]))
        self.assertRule(report, "schema-validation")

    def test_unknown_port_range_field(self):
        report = evaluate(export([rule(
            port_ranges=[{"from": 443, "to": 443, "label": "x"}])]))
        self.assertRule(report, "schema-validation")

    def test_missing_rule_field(self):
        r = rule()
        del r["owner"]
        report = evaluate(export([r]))
        self.assertRule(report, "schema-validation")

    def test_booleans_are_not_numbers(self):
        for field in ("priority", "hit_count"):
            with self.subTest(field=field):
                report = evaluate(export([rule(**{field: True})]))
                self.assertRule(report, "schema-validation")

    def test_numbers_are_not_booleans(self):
        for field in ("enabled", "logging", "temporary"):
            with self.subTest(field=field):
                report = evaluate(export([rule(**{field: 1})]))
                self.assertRule(report, "schema-validation")

    def test_null_where_not_nullable(self):
        for field in ("name", "direction", "created_at", "hit_count",
                      "source_cidrs"):
            with self.subTest(field=field):
                report = evaluate(export([rule(**{field: None})]))
                self.assertRule(report, "schema-validation")

    def test_invalid_enums(self):
        for field, value in (("direction", "inbound"), ("action", "permit"),
                             ("protocol", "sctp"),
                             ("environment", "staging")):
            with self.subTest(field=field):
                report = evaluate(export([rule(**{field: value})]))
                self.assertRule(report, "schema-validation")

    def test_empty_and_duplicate_cidrs(self):
        self.assertRule(evaluate(export([rule(source_cidrs=[])])),
                        "schema-validation")
        self.assertRule(evaluate(export([rule(
            source_cidrs=["10.0.0.0/8", "10.0.0.0/8"])])),
            "schema-validation")

    def test_host_bits_cidr_is_schema_finding(self):
        report = evaluate(export([rule(source_cidrs=["10.1.2.3/24"])]))
        self.assertRule(report, "schema-validation")
        self.assertTrue(any("host bits" in f["message"]
                            for f in findings(report, "schema-validation")))

    def test_port_range_validation(self):
        for ports in ([{"from": 100, "to": 50}], [{"from": -1, "to": 80}],
                      [{"from": 80, "to": 65536}], [],
                      [{"from": 80.5, "to": 90}]):
            with self.subTest(ports=ports):
                report = evaluate(export([rule(port_ranges=ports)]))
                self.assertRule(report, "schema-validation")

    def test_port_semantics_per_protocol(self):
        self.assertRule(evaluate(export([rule(
            protocol="icmp", port_ranges=[{"from": 8, "to": 8}])])),
            "schema-validation")
        self.assertRule(evaluate(export([rule(port_ranges=None)])),
                        "schema-validation")
        self.assertRule(evaluate(export([rule(
            protocol="any", port_ranges=[{"from": 1, "to": 2}])])),
            "schema-validation")
        ok = evaluate(export([rule(protocol="icmp", port_ranges=None)]))
        self.assertNoRule(ok, "schema-validation")

    def test_naive_timestamps_rejected(self):
        for field in ("created_at", "expires_at", "last_hit_at"):
            with self.subTest(field=field):
                report = evaluate(export([rule(
                    **{field: "2026-11-01T00:00:00"})]))
                self.assertRule(report, "schema-validation")

    def test_negative_values(self):
        self.assertRule(evaluate(export([rule(hit_count=-1)])),
                        "schema-validation")
        self.assertRule(evaluate(export([rule(priority=-5)])),
                        "schema-validation")

    def test_duplicate_id_keeps_first(self):
        report = evaluate(export([rule(), rule(name="second copy")]))
        self.assertRule(report, "duplicate-id")
        self.assertEqual(report["summary"]["rules_evaluated"], 1)
        self.assertTrue(findings(report, "duplicate-id")[0]["integrity"])

    def test_empty_export_fails(self):
        report = evaluate(export([]))
        self.assertRule(report, "empty-export")
        self.assertEqual(report["verdict"], "FAIL")

    def test_stale_and_future_export(self):
        stale = evaluate(export(generated_at="2026-12-01T10:00:00+00:00"))
        self.assertRule(stale, "stale-export")
        future = evaluate(export(generated_at="2026-12-21T10:00:00+00:00"))
        self.assertRule(future, "future-export")
        fresh = evaluate(export(generated_at="2026-12-20T12:30:00+00:00"))
        self.assertNoRule(fresh, "future-export")

    def test_missing_generated_at_is_input_error(self):
        data = export()
        del data["generated_at"]
        with self.assertRaises(guard.InputError):
            evaluate(data)
        with self.assertRaises(guard.InputError):
            evaluate(export(generated_at="2026-12-20T10:00:00"))

    def test_rules_must_be_list(self):
        with self.assertRaises(guard.InputError):
            evaluate(export(rules={"id": "x"}))

    def test_blank_strings(self):
        self.assertRule(evaluate(export([rule(name="  ")])),
                        "schema-validation")
        self.assertRule(evaluate(export([rule(id="")])),
                        "schema-validation")


class TestExposure(GuardTest):
    def test_any_any_prod_is_integrity(self):
        report = evaluate(export([rule(
            source_cidrs=["0.0.0.0/0"], destination_cidrs=["0.0.0.0/0"])]))
        found = findings(report, "any-any-allow")
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["integrity"])
        self.assertEqual(found[0]["severity"], "fail")

    def test_any_any_nonprod_not_integrity(self):
        report = evaluate(export([rule(
            environment="nonprod", source_cidrs=["::/0"],
            destination_cidrs=["::/0"])]))
        found = findings(report, "any-any-allow")
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]["integrity"])

    def test_any_any_disabled_not_flagged(self):
        report = evaluate(export([rule(
            enabled=False, created_at="2026-12-01T00:00:00+00:00",
            source_cidrs=["0.0.0.0/0"], destination_cidrs=["0.0.0.0/0"])]))
        self.assertNoRule(report, "any-any-allow")

    def test_sensitive_public_broad_fails(self):
        for port in (22, 23, 3389, 3306, 5432, 6379, 27017, 9200, 11211,
                     2375, 6443, 445, 21, 5900, 1433, 2049):
            with self.subTest(port=port):
                report = evaluate(export([rule(
                    source_cidrs=["0.0.0.0/0"],
                    port_ranges=[{"from": port, "to": port}])]))
                found = findings(report, "sensitive-port-public")
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["severity"], "fail")

    def test_sensitive_range_135_139(self):
        report = evaluate(export([rule(
            source_cidrs=["45.33.0.0/16"],
            port_ranges=[{"from": 130, "to": 140}])]))
        found = findings(report, "sensitive-port-public")
        self.assertEqual(len(found), 1)
        self.assertIn("135", found[0]["message"])
        self.assertIn("139", found[0]["message"])

    def test_sensitive_single_public_host_warns(self):
        report = evaluate(export([rule(
            source_cidrs=["45.33.10.7/32"],
            port_ranges=[{"from": 22, "to": 22}])]))
        found = findings(report, "sensitive-port-public")
        self.assertEqual(found[0]["severity"], "warn")
        self.assertRule(report, "management-plane-public")

    def test_sensitive_private_ok(self):
        report = evaluate(export([rule(
            port_ranges=[{"from": 22, "to": 22}])]))
        self.assertNoRule(report, "sensitive-port-public")
        self.assertEqual(report["verdict"], "PASS")

    def test_management_plane(self):
        report = evaluate(export([rule(
            source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 3389, "to": 3389}])]))
        self.assertRule(report, "management-plane-public")
        report = evaluate(export([rule(
            source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 3306, "to": 3306}])]))
        self.assertNoRule(report, "management-plane-public")

    def test_broad_cidr_boundary(self):
        broad = evaluate(export([rule(source_cidrs=["10.0.0.0/7"],
                                      port_ranges=[{"from": 8443,
                                                    "to": 8443}])]))
        self.assertRule(broad, "broad-cidr-allow")
        ok = evaluate(export([rule(source_cidrs=["10.0.0.0/8"],
                                   port_ranges=[{"from": 8443,
                                                 "to": 8443}])]))
        self.assertNoRule(ok, "broad-cidr-allow")
        # Fully non-global v6 (ULA) is exempt from broad-CIDR, like
        # private v4; a public-containing v6 /15 is broad.
        ula = evaluate(export([rule(
            source_cidrs=["fd00::/15"],
            destination_cidrs=["fd00:1::/64"],
            port_ranges=[{"from": 8443, "to": 8443}])]))
        self.assertNoRule(ula, "broad-cidr-allow")
        broad6 = evaluate(export([rule(
            source_cidrs=["2000::/15"],
            destination_cidrs=["fd00:1::/64"],
            port_ranges=[{"from": 8443, "to": 8443}])]))
        self.assertRule(broad6, "broad-cidr-allow")

    def test_public_web_exempt_from_broad(self):
        for port in (80, 443):
            with self.subTest(port=port):
                report = evaluate(export([rule(
                    source_cidrs=["0.0.0.0/0"],
                    port_ranges=[{"from": port, "to": port}])]))
                self.assertNoRule(report, "broad-cidr-allow")
        report = evaluate(export([rule(
            source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 8443, "to": 8443}])]))
        self.assertRule(report, "broad-cidr-allow")

    def test_all_ports(self):
        public = evaluate(export([rule(
            source_cidrs=["45.33.0.0/16"],
            port_ranges=[{"from": 0, "to": 65535}])]))
        self.assertEqual(findings(public, "all-ports-allow")[0]["severity"],
                         "fail")
        private = evaluate(export([rule(
            port_ranges=[{"from": 0, "to": 65535}])]))
        self.assertEqual(
            findings(private, "all-ports-allow")[0]["severity"], "warn")
        split = evaluate(export([rule(
            port_ranges=[{"from": 0, "to": 32767},
                         {"from": 32768, "to": 65535}])]))
        self.assertRule(split, "all-ports-allow")

    def test_protocol_any(self):
        private = evaluate(export([rule(protocol="any", port_ranges=None)]))
        self.assertEqual(
            findings(private, "protocol-any-allow")[0]["severity"], "warn")
        public = evaluate(export([rule(
            protocol="any", port_ranges=None,
            source_cidrs=["45.33.0.0/16"])]))
        self.assertEqual(
            findings(public, "protocol-any-allow")[0]["severity"], "fail")

    def test_broad_port_span(self):
        report = evaluate(export([rule(
            port_ranges=[{"from": 8000, "to": 9500}])]))
        self.assertRule(report, "broad-port-range")
        ok = evaluate(export([rule(
            port_ranges=[{"from": 8000, "to": 9023}])]))
        self.assertNoRule(ok, "broad-port-range")

    def test_extra_sensitive_port_policy(self):
        report = evaluate(export([rule(
            source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 12345, "to": 12345}])],
            policy={"extra_sensitive_ports": [12345]}))
        self.assertRule(report, "sensitive-port-public")

    def test_deny_public_sensitive_not_exposure(self):
        report = evaluate(export([rule(
            action="deny", source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 22, "to": 22}])]))
        self.assertNoRule(report, "sensitive-port-public")
        self.assertEqual(report["verdict"], "PASS")


class TestEgressAndDns(GuardTest):
    def egress(self, **over):
        base = dict(direction="egress", source_cidrs=["10.1.0.0/16"],
                    destination_cidrs=["45.33.10.0/24"])
        base.update(over)
        return rule(**base)

    def test_nonstandard_egress_warns(self):
        report = evaluate(export([self.egress(
            port_ranges=[{"from": 9000, "to": 9000}])]))
        found = findings(report, "egress-nonstandard-port")
        self.assertEqual(found[0]["severity"], "warn")

    def test_sensitive_egress_prod_fails(self):
        report = evaluate(export([self.egress(
            port_ranges=[{"from": 3389, "to": 3389}])]))
        self.assertEqual(
            findings(report, "egress-nonstandard-port")[0]["severity"],
            "fail")
        self.assertRule(report, "sensitive-port-public")

    def test_standard_egress_ok(self):
        for port in (80, 443, 587, 993):
            with self.subTest(port=port):
                report = evaluate(export([self.egress(
                    destination_cidrs=["0.0.0.0/0"],
                    port_ranges=[{"from": port, "to": port}])]))
                self.assertNoRule(report, "egress-nonstandard-port")

    def test_private_egress_nonstandard_ok(self):
        report = evaluate(export([self.egress(
            destination_cidrs=["10.9.0.0/16"],
            port_ranges=[{"from": 9000, "to": 9000}])]))
        self.assertNoRule(report, "egress-nonstandard-port")

    def test_dns_broad(self):
        broad = evaluate(export([self.egress(
            protocol="udp", destination_cidrs=["45.33.0.0/16"],
            port_ranges=[{"from": 53, "to": 53}])]))
        self.assertEqual(findings(broad, "dns-egress-broad")[0]["severity"],
                         "warn")
        anywhere = evaluate(export([self.egress(
            protocol="udp", destination_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 53, "to": 53}])]))
        self.assertEqual(
            findings(anywhere, "dns-egress-broad")[0]["severity"], "fail")

    def test_dns_declared_resolver_ok(self):
        report = evaluate(export([self.egress(
            protocol="udp", destination_cidrs=["8.8.8.0/24"],
            port_ranges=[{"from": 53, "to": 53}])],
            policy={"dns_resolver_cidrs": ["8.8.8.0/24"]}))
        self.assertNoRule(report, "dns-egress-broad")

    def test_dns_single_host_undeclared_warns_not_sensitive(self):
        # An undeclared resolver warns even as a single host; it is
        # still not a sensitive-port exposure (DNS egress carve-out).
        report = evaluate(export([self.egress(
            protocol="udp", destination_cidrs=["8.8.8.8/32"],
            port_ranges=[{"from": 53, "to": 53}])]))
        found = findings(report, "dns-egress-broad")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "warn")
        self.assertNoRule(report, "sensitive-port-public")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        declared = evaluate(export([self.egress(
            protocol="udp", destination_cidrs=["8.8.8.8/32"],
            port_ranges=[{"from": 53, "to": 53}])],
            policy={"dns_resolver_cidrs": ["8.8.8.8/32"]}))
        self.assertNoRule(declared, "dns-egress-broad")
        self.assertEqual(declared["verdict"], "PASS")

    def test_dns_ingress_public_is_sensitive(self):
        report = evaluate(export([rule(
            protocol="udp", source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 53, "to": 53}])]))
        self.assertRule(report, "sensitive-port-public")


class TestLifecycle(GuardTest):
    def test_unused_zero_hits_old(self):
        self.assertRule(evaluate(export([rule(**OLD_UNUSED)])),
                        "unused-rule")

    def test_unused_grace_for_young_rule(self):
        report = evaluate(export([rule(
            created_at="2026-12-15T00:00:00+00:00",
            last_hit_at=None, hit_count=0)]))
        self.assertNoRule(report, "unused-rule")

    def test_unused_stale_last_hit(self):
        report = evaluate(export([rule(
            created_at="2025-01-01T00:00:00+00:00",
            last_hit_at="2026-01-01T00:00:00+00:00", hit_count=10)]))
        self.assertRule(report, "unused-rule")

    def test_recent_hit_not_unused(self):
        report = evaluate(export([rule(
            created_at="2025-01-01T00:00:00+00:00")]))
        self.assertNoRule(report, "unused-rule")

    def test_hit_inconsistencies(self):
        cases = [
            dict(hit_count=0),  # last_hit_at present
            dict(last_hit_at=None),  # hit_count 500
            dict(last_hit_at="2027-01-01T00:00:00+00:00"),
            dict(last_hit_at="2026-10-01T00:00:00+00:00"),  # before created
            dict(created_at="2027-01-01T00:00:00+00:00",
                 last_hit_at="2027-01-02T00:00:00+00:00"),
        ]
        for over in cases:
            with self.subTest(over=over):
                self.assertRule(evaluate(export([rule(**over)])),
                                "hit-evidence-inconsistent")

    def test_expired_temporary_enabled(self):
        report = evaluate(export([rule(
            temporary=True, expires_at="2026-12-01T00:00:00+00:00")]))
        self.assertRule(report, "expired-temporary-rule")
        disabled = evaluate(export([rule(
            temporary=True, enabled=False,
            created_at="2026-11-01T00:00:00+00:00",
            expires_at="2026-12-01T00:00:00+00:00")]))
        self.assertNoRule(disabled, "expired-temporary-rule")

    def test_temporary_without_expiry(self):
        report = evaluate(export([rule(temporary=True)]))
        self.assertEqual(
            findings(report, "temporary-without-expiry")[0]["severity"],
            "fail")

    def test_temporary_too_long(self):
        report = evaluate(export([rule(
            temporary=True, created_at="2026-01-01T00:00:00+00:00",
            expires_at="2027-06-01T00:00:00+00:00")]))
        self.assertRule(report, "temporary-too-long")

    def test_temporary_expiring_soon(self):
        report = evaluate(export([rule(
            temporary=True, created_at="2026-12-01T00:00:00+00:00",
            expires_at="2026-12-25T00:00:00+00:00")]))
        self.assertRule(report, "temporary-expiring-soon")
        later = evaluate(export([rule(
            temporary=True, created_at="2026-12-01T00:00:00+00:00",
            expires_at="2027-02-01T00:00:00+00:00")]))
        self.assertNoRule(later, "temporary-expiring-soon")

    def test_expiry_on_permanent(self):
        report = evaluate(export([rule(
            expires_at="2027-06-01T00:00:00+00:00")]))
        self.assertRule(report, "expiry-on-permanent-rule")

    def test_expires_before_created_schema(self):
        report = evaluate(export([rule(
            temporary=True, expires_at="2026-10-01T00:00:00+00:00")]))
        self.assertRule(report, "schema-validation")

    def test_disabled_lingering(self):
        old = evaluate(export([rule(
            enabled=False, created_at="2025-01-01T00:00:00+00:00",
            last_hit_at="2025-02-01T00:00:00+00:00")]))
        self.assertRule(old, "disabled-rule-lingering")
        young = evaluate(export([rule(
            enabled=False, created_at="2026-12-01T00:00:00+00:00")]))
        self.assertNoRule(young, "disabled-rule-lingering")

    def test_accountability_severities(self):
        for field, rule_id in (("owner", "owner-missing"),
                               ("justification", "justification-missing"),
                               ("ticket_ref", "ticket-missing")):
            with self.subTest(field=field):
                prod = evaluate(export([rule(**{field: None})]))
                self.assertEqual(findings(prod, rule_id)[0]["severity"],
                                 "fail")
                nonprod = evaluate(export([rule(environment="nonprod",
                                                **{field: None})]))
                self.assertEqual(
                    findings(nonprod, rule_id)[0]["severity"], "warn")

    def test_deny_owner_missing_warns_only(self):
        report = evaluate(export([rule(action="deny", owner=None)]))
        self.assertEqual(findings(report, "owner-missing")[0]["severity"],
                         "warn")
        report = evaluate(export([rule(action="deny", ticket_ref=None)]))
        self.assertNoRule(report, "ticket-missing")

    def test_logging_checks(self):
        deny_prod = evaluate(export([rule(action="deny", logging=False)]))
        self.assertEqual(
            findings(deny_prod, "logging-disabled-deny")[0]["severity"],
            "fail")
        deny_nonprod = evaluate(export([rule(
            action="deny", logging=False, environment="nonprod")]))
        self.assertEqual(
            findings(deny_nonprod, "logging-disabled-deny")[0]["severity"],
            "warn")
        sensitive = evaluate(export([rule(
            logging=False, port_ranges=[{"from": 22, "to": 22}])]))
        self.assertRule(sensitive, "logging-disabled-sensitive")
        plain = evaluate(export([rule(logging=False)]))
        self.assertNoRule(plain, "logging-disabled-sensitive")
        self.assertEqual(plain["verdict"], "PASS")


class TestPairs(GuardTest):
    def pair(self, earlier_over, later_over):
        earlier = rule(id="earlier", name="earlier", priority=10,
                       **earlier_over)
        later = rule(id="later", name="later", priority=20, **later_over)
        return evaluate(export([earlier, later]))

    def test_shadowed_deny_prod_integrity(self):
        report = self.pair(
            dict(source_cidrs=["0.0.0.0/0"],
                 port_ranges=[{"from": 443, "to": 443}]),
            dict(action="deny"))
        found = findings(report, "shadowed-deny")
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["integrity"])
        self.assertEqual(found[0]["rule_id"], "later")

    def test_shadowed_deny_nonprod_not_integrity(self):
        report = self.pair(
            dict(environment="nonprod", source_cidrs=["0.0.0.0/0"]),
            dict(environment="nonprod", action="deny"))
        found = findings(report, "shadowed-deny")
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]["integrity"])

    def test_redundant_same_action(self):
        report = self.pair(dict(source_cidrs=["10.0.0.0/8"]),
                           dict(source_cidrs=["10.5.0.0/16"]))
        self.assertRule(report, "redundant-rule")
        self.assertNoRule(report, "shadowed-deny")

    def test_shadowed_allow_by_deny(self):
        report = self.pair(dict(action="deny",
                                source_cidrs=["10.0.0.0/8"]),
                           dict(source_cidrs=["10.5.0.0/16"]))
        self.assertRule(report, "shadowed-rule")

    def test_partial_overlap_conflict(self):
        report = self.pair(
            dict(source_cidrs=["10.20.0.0/16"],
                 port_ranges=[{"from": 8000, "to": 8100}]),
            dict(action="deny", source_cidrs=["10.20.128.0/17"],
                 port_ranges=[{"from": 8050, "to": 8200}]))
        self.assertRule(report, "overlapping-conflict")
        self.assertNoRule(report, "shadowed-deny")

    def test_no_overlap_no_pair_finding(self):
        report = self.pair(dict(port_ranges=[{"from": 443, "to": 443}]),
                           dict(action="deny",
                                port_ranges=[{"from": 22, "to": 22}]))
        for rule_id in ("shadowed-deny", "redundant-rule",
                        "overlapping-conflict", "shadowed-rule"):
            self.assertNoRule(report, rule_id)

    def test_protocol_any_covers_tcp(self):
        report = self.pair(dict(protocol="any", port_ranges=None),
                           dict(action="deny"))
        self.assertRule(report, "shadowed-deny")

    def test_tcp_does_not_cover_udp(self):
        report = self.pair(dict(), dict(action="deny", protocol="udp"))
        self.assertNoRule(report, "shadowed-deny")
        self.assertNoRule(report, "overlapping-conflict")

    def test_union_of_cidrs_covers(self):
        report = self.pair(
            dict(source_cidrs=["10.0.0.0/9", "10.128.0.0/9"]),
            dict(action="deny", source_cidrs=["10.0.0.0/8"]))
        self.assertRule(report, "shadowed-deny")

    def test_union_gap_does_not_cover(self):
        report = self.pair(
            dict(source_cidrs=["10.0.0.0/9"]),
            dict(action="deny", source_cidrs=["10.0.0.0/8"]))
        self.assertNoRule(report, "shadowed-deny")
        self.assertRule(report, "overlapping-conflict")

    def test_port_union_covers(self):
        report = self.pair(
            dict(port_ranges=[{"from": 8000, "to": 8049},
                              {"from": 8050, "to": 8100}]),
            dict(action="deny",
                 port_ranges=[{"from": 8025, "to": 8075}]))
        self.assertRule(report, "shadowed-deny")

    def test_v4_does_not_cover_v6(self):
        report = self.pair(
            dict(source_cidrs=["0.0.0.0/0"]),
            dict(action="deny", source_cidrs=["fd00::/8"],
                 destination_cidrs=["fd00:1::/64"]))
        self.assertNoRule(report, "shadowed-deny")

    def test_destination_must_also_be_covered(self):
        report = self.pair(
            dict(destination_cidrs=["10.1.0.0/16"]),
            dict(action="deny", destination_cidrs=["10.2.0.0/16"]))
        self.assertNoRule(report, "shadowed-deny")

    def test_disabled_earlier_does_not_shadow(self):
        report = self.pair(dict(enabled=False,
                                created_at="2026-12-01T00:00:00+00:00",
                                source_cidrs=["0.0.0.0/0"]),
                           dict(action="deny"))
        self.assertNoRule(report, "shadowed-deny")

    def test_duplicate_rule_severities(self):
        both = evaluate(export([rule(id="a", name="a", priority=10),
                                rule(id="b", name="b", priority=20)]))
        self.assertEqual(findings(both, "duplicate-rule")[0]["severity"],
                         "fail")
        one_off = evaluate(export([
            rule(id="a", name="a", priority=10),
            rule(id="b", name="b", priority=20, enabled=False,
                 created_at="2026-12-01T00:00:00+00:00")]))
        self.assertEqual(
            findings(one_off, "duplicate-rule")[0]["severity"], "warn")

    def test_duplicate_priority_and_env_separation(self):
        report = evaluate(export([rule(id="a", name="a"),
                                  rule(id="b", name="b",
                                       source_cidrs=["10.9.0.0/16"])]))
        self.assertRule(report, "duplicate-priority")
        separated = evaluate(export([
            rule(id="a", name="a"),
            rule(id="b", name="b", environment="nonprod",
                 source_cidrs=["10.9.0.0/16"])]))
        self.assertNoRule(separated, "duplicate-priority")

    def test_duplicate_name(self):
        report = evaluate(export([
            rule(id="a", priority=10),
            rule(id="b", priority=20, source_cidrs=["10.9.0.0/16"])]))
        self.assertRule(report, "duplicate-name")

    def test_family_mismatch(self):
        report = evaluate(export([rule(
            source_cidrs=["10.0.0.0/8"],
            destination_cidrs=["fd00:1::/64"])]))
        self.assertRule(report, "family-mismatch")
        mixed = evaluate(export([rule(
            source_cidrs=["10.0.0.0/8", "fd00::/8"],
            destination_cidrs=["fd00:1::/64"])]))
        self.assertNoRule(mixed, "family-mismatch")


class TestParity(GuardTest):
    def test_parity_gap(self):
        # Both families publicly exposed in ingress/prod, but the
        # services do not mirror each other.
        report = evaluate(export([
            rule(id="web4", name="web4", source_cidrs=["0.0.0.0/0"]),
            rule(id="ssh6", name="ssh6", priority=20,
                 source_cidrs=["::/0"],
                 destination_cidrs=["fd00:1::/64"],
                 port_ranges=[{"from": 22, "to": 22}]),
        ]))
        self.assertRule(report, "ipv6-parity-gap")
        # A merely private v6 rule creates no parity expectation.
        private6 = evaluate(export([
            rule(id="web4", name="web4", source_cidrs=["0.0.0.0/0"]),
            rule(id="internal6", name="internal6", priority=20,
                 source_cidrs=["fd00::/8"],
                 destination_cidrs=["fd00:1::/64"],
                 port_ranges=[{"from": 8443, "to": 8443}]),
        ]))
        self.assertNoRule(private6, "ipv6-parity-gap")

    def test_parity_counterpart_ok(self):
        report = evaluate(export([
            rule(id="web4", name="web4", source_cidrs=["0.0.0.0/0"]),
            rule(id="web6", name="web6", priority=20,
                 source_cidrs=["::/0"],
                 destination_cidrs=["fd00:1::/64"]),
        ]))
        self.assertNoRule(report, "ipv6-parity-gap")
        self.assertEqual(report["verdict"], "PASS")

    def test_parity_single_family_skipped(self):
        report = evaluate(export([rule(source_cidrs=["0.0.0.0/0"])]))
        self.assertNoRule(report, "ipv6-parity-gap")
        self.assertIn("ipv6-parity",
                      {s["check"] for s in report["skipped"]})


class TestSummaryAndPolicy(GuardTest):
    SUMMARY = {"rule_count": 1, "enabled_count": 1, "disabled_count": 0,
               "prod_allow_count": 1, "any_any_allow_count": 0}

    def test_summary_match_ok(self):
        report = evaluate(export(declared_summary=dict(self.SUMMARY)))
        self.assertNoRule(report, "declared-summary-mismatch")
        self.assertEqual(report["verdict"], "PASS")

    def test_summary_mismatch_is_integrity(self):
        summary = dict(self.SUMMARY, rule_count=2)
        report = evaluate(export(declared_summary=summary))
        found = findings(report, "declared-summary-mismatch")
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["integrity"])

    def test_summary_unknown_and_missing_fields(self):
        summary = dict(self.SUMMARY, extra=1)
        self.assertRule(evaluate(export(declared_summary=summary)),
                        "schema-validation")
        summary = dict(self.SUMMARY)
        del summary["rule_count"]
        self.assertRule(evaluate(export(declared_summary=summary)),
                        "schema-validation")

    def test_policy_weakening_high_clamped(self):
        report = evaluate(export(policy={"unused_rule_days": 9999}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["unused_rule_days"],
                         "180")
        self.assertEqual(report["policy"]["attempted"]["unused_rule_days"],
                         "9999")

    def test_policy_weakening_low_clamped(self):
        report = evaluate(export(policy={"min_prefix_v4": 0,
                                         "min_prefix_v6": 4,
                                         "expiry_warn_days": 0}))
        self.assertGreaterEqual(
            len(findings(report, "policy-weakening")), 3)
        self.assertEqual(report["policy"]["effective"]["min_prefix_v4"],
                         "8")
        self.assertEqual(report["policy"]["effective"]["min_prefix_v6"],
                         "16")

    def test_policy_stricter_accepted(self):
        report = evaluate(export(policy={"unused_rule_days": 30,
                                         "min_prefix_v4": 16}))
        self.assertNoRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["effective"]["unused_rule_days"],
                         "30")

    def test_unknown_embedded_policy_field(self):
        report = evaluate(export(policy={"bogus": 1}))
        self.assertRule(report, "unknown-policy-field")

    def test_embedded_policy_wrong_type(self):
        report = evaluate(export(policy={"unused_rule_days": "soon"}))
        self.assertRule(report, "schema-validation")

    def test_external_policy_wrong_type_is_input_error(self):
        with self.assertRaises(guard.InputError):
            evaluate(export(), policy={"unused_rule_days": "soon"})

    def test_allowlist_sensitive_egress_is_weakening(self):
        report = evaluate(export(policy={
            "extra_allowed_egress_ports": [22, 9000]}))
        self.assertRule(report, "policy-weakening")
        self.assertNotIn(22, report["policy"]["allowed_egress_ports"])
        self.assertIn(9000, report["policy"]["allowed_egress_ports"])

    def test_broad_resolver_is_weakening(self):
        report = evaluate(export(policy={
            "dns_resolver_cidrs": ["0.0.0.0/0", "8.8.8.8/32"]}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(report["policy"]["dns_resolver_count"], 1)

    def test_cross_field_policy_clamp(self):
        report = evaluate(export(policy={"unused_rule_days": 30,
                                         "unused_grace_days": 90}))
        self.assertRule(report, "policy-weakening")
        self.assertEqual(
            report["policy"]["effective"]["unused_grace_days"], "30")


class TestWaivers(GuardTest):
    def test_valid_waiver(self):
        report = evaluate(export([rule(**OLD_UNUSED)],
                                 waivers=[waiver()]))
        self.assertNoRule(report, "invalid-waiver")
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_waiver_scoped_to_rule(self):
        report = evaluate(export(
            [rule(**OLD_UNUSED),
             rule(id="other", name="other", priority=20,
                  source_cidrs=["10.9.0.0/16"], **OLD_UNUSED)],
            waivers=[waiver()]))
        unused = findings(report, "unused-rule")
        self.assertEqual(len(unused), 2)
        self.assertEqual(sum(1 for f in unused if f["waived"]), 1)
        # Verdict precedence: FAIL > PASS_WITH_WAIVERS >
        # PASS_WITH_WARNINGS > PASS (the unwaived warning still shows).
        self.assertEqual(report["verdict"], "PASS_WITH_WAIVERS")

    def test_integrity_attempt(self):
        report = evaluate(export(
            [rule(source_cidrs=["0.0.0.0/0"],
                  destination_cidrs=["0.0.0.0/0"])],
            waivers=[waiver(rule="any-any-allow")]))
        self.assertRule(report, "waiver-integrity-attempt")
        self.assertFalse(findings(report, "any-any-allow")[0]["waived"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_self_approval_variants(self):
        pairs = [("Sam Lee", "Sam Lee"), ("Lee, Sam", "Sam Lee"),
                 ("S. Lee", "Sam Lee"), ("Sam Lee", "S Lee"),
                 ("José García", "Jose Garcia"),
                 ("E. Blair", "Emma Jane Blair")]
        for approver, requested in pairs:
            with self.subTest(pair=(approver, requested)):
                self.assertTrue(guard.persons_match(approver, requested))
                report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
                    waiver(approver=approver, requested_by=requested)]))
                self.assertRule(report, "invalid-waiver")

    def test_distinct_people_do_not_match(self):
        for a, b in (("Emma Blair", "Ethan Blair"),
                     ("Ann Lee", "Anna Lee"),
                     ("Maria Chen", "netops-lead"),
                     ("Samuel Lee", "Sam Lee")):
            with self.subTest(pair=(a, b)):
                self.assertFalse(guard.persons_match(a, b))

    def test_filler_reasons(self):
        for reason in ("ok", "approved", "business reason", "x x x x x x",
                       "short", ""):
            with self.subTest(reason=reason):
                report = evaluate(export([rule(**OLD_UNUSED)],
                                         waivers=[waiver(reason=reason)]))
                self.assertRule(report, "invalid-waiver")

    def test_expired_and_overlong_waiver(self):
        expired = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(expires_at="2026-12-01T00:00:00+00:00")]))
        self.assertRule(expired, "invalid-waiver")
        overlong = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(expires_at="2028-01-01T00:00:00+00:00")]))
        self.assertRule(overlong, "invalid-waiver")

    def test_dangling_and_unknown_waiver(self):
        dangling = evaluate(export(waivers=[waiver(rule_id="ghost")]))
        self.assertRule(dangling, "dangling-reference")
        self.assertRule(dangling, "invalid-waiver")
        unknown = evaluate(export(waivers=[waiver(rule="no-such-check")]))
        self.assertRule(unknown, "invalid-waiver")

    def test_unused_waiver_warns(self):
        report = evaluate(export(waivers=[waiver()]))
        self.assertRule(report, "unused-waiver")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")

    def test_waiver_unknown_field(self):
        w = waiver()
        w["extra"] = 1
        report = evaluate(export([rule(**OLD_UNUSED)], waivers=[w]))
        self.assertRule(report, "schema-validation")


class TestMaskingAndFingerprint(GuardTest):
    def breaking_like(self):
        return export([rule(
            id="secret-rule-id", name="secret rule name",
            owner="secret-owner", ticket_ref="SECRET-42",
            justification="secret justification text",
            source_cidrs=["45.33.10.0/24"],
            port_ranges=[{"from": 22, "to": 22}])])

    def test_masked_report_leaks_nothing(self):
        report = evaluate(self.breaking_like())
        evaluator = report.pop("_evaluator")
        masked = guard.mask_report(report, evaluator.sensitive,
                                   evaluator.cidr_tokens)
        text = json.dumps(masked)
        for raw in ("secret-rule-id", "secret rule name", "secret-owner",
                    "SECRET-42", "45.33.10.0/24", "10.1.0.0/16"):
            self.assertNotIn(raw, text)
        self.assertIn("cidr-v4-prefix-24", text)
        self.assertIn("redacted-", text)
        self.assertTrue(masked["masked"])
        # Structural values survive.
        self.assertEqual(masked["verdict"], "FAIL")
        self.assertIn("sensitive-port-public",
                      {f["rule"] for f in masked["findings"]})

    def test_masked_structural_word_id(self):
        data = export([rule(id="verdict", name="findings", owner=None)])
        report = evaluate(data)
        evaluator = report.pop("_evaluator")
        masked = guard.mask_report(report, evaluator.sensitive,
                                   evaluator.cidr_tokens)
        self.assertIn("verdict", masked)          # key intact
        self.assertEqual(masked["verdict"], "FAIL")  # value intact
        self.assertIn("findings", masked)
        self.assertNotEqual(masked["rules"][0]["rule_id"], "verdict")

    def test_fingerprint_order_insensitive(self):
        a = export([rule(id="a", name="a", priority=10,
                         source_cidrs=["10.0.0.0/8", "10.9.0.0/16"]),
                    rule(id="b", name="b", priority=20)],
                   waivers=[waiver(rule_id="a")])
        b = export([rule(id="b", name="b", priority=20),
                    rule(id="a", name="a", priority=10,
                         source_cidrs=["10.9.0.0/16", "10.0.0.0/8"])],
                   generated_at="2026-12-19T10:00:00+00:00",
                   waivers=[waiver(rule_id="a")])
        pa = json.loads(json.dumps(a), parse_float=Decimal)
        pb = json.loads(json.dumps(b), parse_float=Decimal)
        self.assertEqual(guard.compute_fingerprint(pa, None),
                         guard.compute_fingerprint(pb, None))

    def test_fingerprint_binds_policy_and_content(self):
        base = json.loads(json.dumps(export()), parse_float=Decimal)
        changed = json.loads(json.dumps(export(
            [rule(priority=11)])), parse_float=Decimal)
        self.assertNotEqual(guard.compute_fingerprint(base, None),
                            guard.compute_fingerprint(changed, None))
        weakened = json.loads(json.dumps(export(
            policy={"unused_rule_days": 9999})), parse_float=Decimal)
        clamped = json.loads(json.dumps(export(
            policy={"unused_rule_days": 180})), parse_float=Decimal)
        self.assertNotEqual(guard.compute_fingerprint(weakened, None),
                            guard.compute_fingerprint(clamped, None))
        self.assertNotEqual(
            guard.compute_fingerprint(base, {"unused_rule_days": 30}),
            guard.compute_fingerprint(base, None))

    def test_masked_fingerprint_is_salted(self):
        base = json.loads(json.dumps(export()), parse_float=Decimal)
        self.assertNotEqual(
            guard.compute_fingerprint(base, None, masked=True),
            guard.compute_fingerprint(base, None, masked=True))
        self.assertNotEqual(
            guard.compute_fingerprint(base, None, masked=True),
            guard.compute_fingerprint(base, None))

    def test_remediation_ordered_by_severity_then_exposure(self):
        report = evaluate(export([
            rule(id="warn-rule", name="warn", priority=10, **OLD_UNUSED),
            rule(id="fail-rule", name="fail", priority=20,
                 source_cidrs=["0.0.0.0/0"],
                 destination_cidrs=["0.0.0.0/0"]),
        ]))
        plan = report["remediation_plan"]
        self.assertEqual(plan[0]["severity"], "fail")
        severities = [p["severity"] for p in plan]
        self.assertEqual(severities,
                         sorted(severities,
                                key=lambda s: 0 if s == "fail" else 1))


class TestRound1Regressions(GuardTest):
    """Regression tests for the independent quality-gate findings."""

    # Finding 1: union-of-earlier-rules coverage.
    def test_union_of_allows_shadows_deny(self):
        report = evaluate(export([
            rule(id="a1", name="a1", priority=10,
                 source_cidrs=["10.0.0.0/25"],
                 port_ranges=[{"from": 22, "to": 22}]),
            rule(id="a2", name="a2", priority=20,
                 source_cidrs=["10.0.0.128/25"],
                 port_ranges=[{"from": 22, "to": 22}]),
            rule(id="d", name="d", priority=30, action="deny",
                 source_cidrs=["10.0.0.0/24"],
                 port_ranges=[{"from": 22, "to": 22}]),
        ]))
        found = findings(report, "shadowed-deny")
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["integrity"])
        self.assertEqual(found[0]["severity"], "fail")
        self.assertIn("a1", found[0]["message"])
        self.assertIn("a2", found[0]["message"])
        self.assertNoRule(report, "overlapping-conflict")

    def test_port_union_shadows_deny(self):
        report = evaluate(export([
            rule(id="a1", name="a1", priority=10,
                 port_ranges=[{"from": 22, "to": 22}]),
            rule(id="a2", name="a2", priority=20,
                 port_ranges=[{"from": 23, "to": 23}]),
            rule(id="d", name="d", priority=30, action="deny",
                 port_ranges=[{"from": 22, "to": 23}]),
        ]))
        self.assertRule(report, "shadowed-deny")

    def test_redundant_via_union(self):
        report = evaluate(export([
            rule(id="a1", name="a1", priority=10,
                 source_cidrs=["10.0.0.0/25"]),
            rule(id="a2", name="a2", priority=20,
                 source_cidrs=["10.0.0.128/25"]),
            rule(id="a3", name="a3", priority=30,
                 source_cidrs=["10.0.0.0/24"]),
        ]))
        found = findings(report, "redundant-rule")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["rule_id"], "a3")

    def test_cross_product_hole_not_shadowed(self):
        # A x X plus B x Y does not cover (A|B) x (X|Y): exact
        # rectangle-union coverage must not claim a shadow.
        report = evaluate(export([
            rule(id="a1", name="a1", priority=10,
                 source_cidrs=["10.0.0.0/25"],
                 destination_cidrs=["10.1.0.0/24"]),
            rule(id="a2", name="a2", priority=20,
                 source_cidrs=["10.0.0.128/25"],
                 destination_cidrs=["10.2.0.0/24"]),
            rule(id="d", name="d", priority=30, action="deny",
                 source_cidrs=["10.0.0.0/24"],
                 destination_cidrs=["10.1.0.0/24", "10.2.0.0/24"]),
        ]))
        self.assertNoRule(report, "shadowed-deny")
        self.assertRule(report, "overlapping-conflict")

    # Finding 2: aggregate exposure, local side, CGNAT.
    def test_aggregate_split_256_slash8(self):
        rules = [rule(id=f"r{i}", name=f"r{i}", priority=i,
                      source_cidrs=[f"{i}.0.0.0/8"],
                      port_ranges=[{"from": 8080, "to": 8080}])
                 for i in range(256)]
        report = evaluate(export(rules))
        self.assertRule(report, "aggregate-exposure")
        self.assertEqual(report["verdict"], "FAIL")

    def test_aggregate_split_local_side(self):
        rules = [rule(id=f"r{i}", name=f"r{i}", priority=i,
                      destination_cidrs=[f"{i}.0.0.0/8"],
                      port_ranges=[{"from": 8080, "to": 8080}])
                 for i in range(256)]
        report = evaluate(export(rules))
        found = findings(report, "aggregate-exposure")
        self.assertTrue(any("local" in f["message"] for f in found))

    def test_broad_local_side(self):
        report = evaluate(export([rule(
            source_cidrs=["10.0.0.0/8"], destination_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 22, "to": 22}])]))
        self.assertRule(report, "broad-local-allow")
        self.assertEqual(report["verdict"], "FAIL")
        egress = evaluate(export([rule(
            direction="egress", source_cidrs=["0.0.0.0/0"],
            destination_cidrs=["45.33.10.7/32"],
            port_ranges=[{"from": 443, "to": 443}])]))
        self.assertRule(egress, "broad-local-allow")

    def test_cgnat_not_trusted_private(self):
        report = evaluate(export([rule(
            source_cidrs=["100.64.0.0/10"],
            port_ranges=[{"from": 22, "to": 22}])]))
        self.assertRule(report, "sensitive-port-public")
        self.assertRule(report, "management-plane-public")
        self.assertEqual(
            findings(report, "sensitive-port-public")[0]["severity"],
            "fail")
        single = evaluate(export([rule(
            source_cidrs=["100.64.1.7/32"],
            port_ranges=[{"from": 3306, "to": 3306}])]))
        self.assertEqual(
            findings(single, "sensitive-port-public")[0]["severity"],
            "warn")

    def test_aggregate_many_single_host_sensitive(self):
        rules = [rule(id=f"s{i}", name=f"s{i}", priority=i,
                      source_cidrs=[f"45.33.{i}.7/32"],
                      port_ranges=[{"from": 3306, "to": 3306}])
                 for i in range(256)]
        report = evaluate(export(rules))
        self.assertRule(report, "aggregate-exposure")
        self.assertEqual(report["verdict"], "FAIL")

    # Finding 3: masked canonical forms.
    def test_masked_canonical_ipv6_and_invalid_resolver(self):
        report = evaluate(export([rule(
            source_cidrs=["2001:4860:0000:0000:0000:0000:0000:0000/32"],
            destination_cidrs=["FD00:0000:0000:0000:0000:0000:0000:0000/16"],
            port_ranges=[{"from": 8443, "to": 8443}])],
            policy={"dns_resolver_cidrs": ["203.0.113.99/24"]}))
        evaluator = report.pop("_evaluator")
        masked = guard.mask_report(report, evaluator.sensitive,
                                   evaluator.cidr_tokens)
        text = json.dumps(masked)
        for raw in ("2001:4860::/32", "2001:4860:0000", "fd00::/16",
                    "FD00", "203.0.113.99/24", "203.0.113.0/24"):
            self.assertNotIn(raw, text)
        self.assertIn("cidr-v6-prefix-32", text)

    def test_masked_expanded_host_bits_corrected_form(self):
        report = evaluate(export([rule(
            source_cidrs=["2001:4860:0000:0000:0000:0000:0000:0001/32"],
            destination_cidrs=["fd00:1::/64"])]))
        evaluator = report.pop("_evaluator")
        masked = guard.mask_report(report, evaluator.sensitive,
                                   evaluator.cidr_tokens)
        text = json.dumps(masked)
        self.assertNotIn("2001:4860::/32", text)
        self.assertNotIn("2001:4860:0000", text)

    # Finding 4: icmp excluded from port checks; udp decisions.
    def test_icmp_public_no_port_findings(self):
        ingress = evaluate(export([rule(
            protocol="icmp", port_ranges=None, logging=False,
            source_cidrs=["45.33.0.0/16"])]))
        for rule_id in ("sensitive-port-public",
                        "management-plane-public",
                        "logging-disabled-sensitive", "all-ports-allow",
                        "ipv6-parity-gap"):
            self.assertNoRule(ingress, rule_id)
        self.assertEqual(ingress["verdict"], "PASS")
        egress = evaluate(export([rule(
            direction="egress", protocol="icmp", port_ranges=None,
            source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["45.33.0.0/16"])]))
        self.assertNoRule(egress, "egress-nonstandard-port")
        self.assertNoRule(egress, "dns-egress-broad")
        self.assertEqual(egress["verdict"], "PASS")

    def test_protocol_any_still_all_ports(self):
        report = evaluate(export([rule(
            protocol="any", port_ranges=None,
            source_cidrs=["45.33.0.0/16"])]))
        self.assertRule(report, "sensitive-port-public")
        self.assertRule(report, "all-ports-allow")

    def test_udp_web_exemption_quic_only(self):
        quic = evaluate(export([rule(
            protocol="udp", source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 443, "to": 443}])]))
        self.assertNoRule(quic, "broad-cidr-allow")
        self.assertEqual(quic["verdict"], "PASS")
        udp80 = evaluate(export([rule(
            protocol="udp", source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 80, "to": 80}])]))
        self.assertRule(udp80, "broad-cidr-allow")

    def test_udp_sensitive_ports_apply(self):
        report = evaluate(export([rule(
            protocol="udp", source_cidrs=["0.0.0.0/0"],
            port_ranges=[{"from": 161, "to": 161}])]))
        self.assertRule(report, "sensitive-port-public")
        self.assertRule(report, "management-plane-public")

    # Finding 5: bounded findings on large exports.
    def test_large_export_bounded_findings(self):
        rules = [rule(id=f"r{i}", name=f"r{i}", priority=i)
                 for i in range(2000)]
        start = time.time()
        report = evaluate(export(rules))
        elapsed = time.time() - start
        report.pop("_evaluator")
        blob = json.dumps(report)
        self.assertLessEqual(len(report["findings"]), 2005)
        self.assertLess(len(blob), 8 * 1024 * 1024)
        self.assertLess(elapsed, 30)
        redundant = findings(report, "redundant-rule")
        self.assertEqual(len(redundant), 1999)

    def test_overlapping_conflicts_aggregated_with_count(self):
        rules = [rule(id=f"a{i}", name=f"a{i}", priority=i,
                      source_cidrs=[f"10.{i}.0.0/16"],
                      port_ranges=[{"from": 8000, "to": 8100}])
                 for i in range(50)]
        rules.append(rule(id="d", name="d", priority=100, action="deny",
                          source_cidrs=["10.0.0.0/8"],
                          port_ranges=[{"from": 8000, "to": 8100}]))
        report = evaluate(export(rules))
        found = findings(report, "overlapping-conflict")
        self.assertEqual(len(found), 1)
        self.assertIn("50 earlier", found[0]["message"])

    # Finding 6: sensitive severity by total untrusted space.
    def test_sensitive_severity_breadth(self):
        cases = [
            (["45.33.10.0/25"], "fail"),
            (["45.33.10.7/32"], "warn"),
            (["45.33.10.7/32", "45.33.10.8/32"], "fail"),
        ]
        for cidrs, severity in cases:
            with self.subTest(cidrs=cidrs):
                report = evaluate(export([rule(
                    source_cidrs=cidrs,
                    port_ranges=[{"from": 3306, "to": 3306}])]))
                self.assertEqual(
                    findings(report, "sensitive-port-public")[0]
                    ["severity"], severity)
        v6 = evaluate(export([rule(
            source_cidrs=["2001:4860::/65"],
            destination_cidrs=["fd00:1::/64"],
            port_ranges=[{"from": 3306, "to": 3306}])]))
        self.assertEqual(
            findings(v6, "sensitive-port-public")[0]["severity"], "fail")
        v6_host = evaluate(export([rule(
            source_cidrs=["2001:4860:4860::8888/128"],
            destination_cidrs=["fd00:1::/64"],
            port_ranges=[{"from": 3306, "to": 3306}])]))
        self.assertEqual(
            findings(v6_host, "sensitive-port-public")[0]["severity"],
            "warn")
        # Splitting a /24 into two /25 rules cannot downgrade to warn.
        split = evaluate(export([
            rule(id="a", name="a", priority=10,
                 source_cidrs=["45.33.10.0/25"],
                 port_ranges=[{"from": 3306, "to": 3306}]),
            rule(id="b", name="b", priority=20,
                 source_cidrs=["45.33.10.128/25"],
                 port_ranges=[{"from": 3306, "to": 3306}]),
        ]))
        self.assertTrue(all(
            f["severity"] == "fail"
            for f in findings(split, "sensitive-port-public")))

    # Finding 7: waiver folding and filler.
    def test_self_approval_bypasses_closed(self):
        pairs = [("Sam Lee", "Lee"), ("Sam Lee", "Sam"),
                 ("sam.lee@corp.example", "Sam Lee"),
                 ("Dr Sam Lee", "Sam Lee"), ("Sam Lee Jr", "Sam Lee")]
        for approver, requested in pairs:
            with self.subTest(pair=(approver, requested)):
                self.assertTrue(guard.persons_match(approver, requested))
                report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
                    waiver(approver=approver, requested_by=requested)]))
                self.assertRule(report, "invalid-waiver")
        self.assertFalse(guard.persons_match("Ann Lee", "Anna Lee"))

    def test_filler_repeated_phrases(self):
        for reason in ("business reason business reason",
                       "approved approved approved ok"):
            with self.subTest(reason=reason):
                self.assertTrue(guard.filler_reason(reason))
                report = evaluate(export([rule(**OLD_UNUSED)],
                                         waivers=[waiver(reason=reason)]))
                self.assertRule(report, "invalid-waiver")

    # Finding 8: DNS undeclared host; accountability substance.
    def test_dns_undeclared_single_public_host_warns(self):
        report = evaluate(export([rule(
            direction="egress", protocol="udp",
            source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["45.33.10.7/32"],
            port_ranges=[{"from": 53, "to": 53}])]))
        found = findings(report, "dns-egress-broad")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "warn")
        private = evaluate(export([rule(
            direction="egress", protocol="udp",
            source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["10.0.0.53/32"],
            port_ranges=[{"from": 53, "to": 53}])]))
        self.assertNoRule(private, "dns-egress-broad")

    def test_placeholder_accountability_not_clean_pass(self):
        report = evaluate(export([rule(owner="x", justification="x",
                                       ticket_ref="x")]))
        for rule_id in ("owner-missing", "justification-missing",
                        "ticket-missing"):
            self.assertRule(report, rule_id)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(
            report["metrics"]["prod_allow_owner_coverage"], "0/1")
        self.assertEqual(
            report["metrics"]["prod_allow_ticket_coverage"], "0/1")

    # Finding 9: false positives.
    def test_ula_and_link_local_ssh_pass(self):
        for src, dst in (("fd00::/8", "fd00:1::/64"),
                         ("fe80::/10", "fe80::/64")):
            with self.subTest(src=src):
                report = evaluate(export([rule(
                    source_cidrs=[src], destination_cidrs=[dst],
                    port_ranges=[{"from": 22, "to": 22}])]))
                self.assertNoRule(report, "broad-cidr-allow")
                self.assertNoRule(report, "sensitive-port-public")
                self.assertEqual(report["verdict"], "PASS")

    def test_disabled_sharing_priority_no_fail(self):
        report = evaluate(export([
            rule(id="a", name="a"),
            rule(id="b", name="b", enabled=False,
                 created_at="2026-12-01T00:00:00+00:00",
                 source_cidrs=["10.9.0.0/16"]),
        ]))
        self.assertNoRule(report, "duplicate-priority")
        both_disabled = evaluate(export([
            rule(id="a", name="a", enabled=False,
                 created_at="2026-12-01T00:00:00+00:00"),
            rule(id="b", name="b", enabled=False,
                 created_at="2026-12-01T00:00:00+00:00",
                 source_cidrs=["10.9.0.0/16"]),
        ]))
        self.assertNoRule(both_disabled, "duplicate-priority")

    def test_parity_egress_https_private_v6_no_warn(self):
        report = evaluate(export([
            rule(id="e4", name="e4", direction="egress",
                 source_cidrs=["10.1.0.0/16"],
                 destination_cidrs=["0.0.0.0/0"]),
            rule(id="i6", name="i6", priority=20,
                 source_cidrs=["fd00::/8"],
                 destination_cidrs=["fd00:1::/64"],
                 port_ranges=[{"from": 8443, "to": 8443}]),
        ]))
        self.assertNoRule(report, "ipv6-parity-gap")
        self.assertEqual(report["verdict"], "PASS")

    # Finding 10: fingerprint canonicalization/shape, fractional
    # policy, version consistency.
    def test_fingerprint_canonicalizes_cidr_forms(self):
        a = export([rule(source_cidrs=["2001:db8::/32"],
                         destination_cidrs=["fd00:1::/64"])])
        b = export([rule(
            source_cidrs=["2001:0db8:0000:0000:0000:0000:0000:0000/32"],
            destination_cidrs=["FD00:0001:0000:0000:0000:0000:0000:0000/64"])])
        pa = json.loads(json.dumps(a), parse_float=Decimal)
        pb = json.loads(json.dumps(b), parse_float=Decimal)
        self.assertEqual(guard.compute_fingerprint(pa, None),
                         guard.compute_fingerprint(pb, None))

    def test_fingerprint_requires_minimal_shape(self):
        for bad in ({}, {"generated_at": "2026-12-20T10:00:00+00:00"},
                    {"rules": []},
                    {"generated_at": "2026-12-20T10:00:00",
                     "rules": []}):
            with self.subTest(bad=bad):
                with self.assertRaises(guard.InputError):
                    guard.compute_fingerprint(bad, None)

    def test_fractional_integer_policy_rejected(self):
        report = evaluate(export(policy={"min_prefix_v4": 8.9}))
        self.assertRule(report, "schema-validation")
        self.assertEqual(report["policy"]["effective"]["min_prefix_v4"],
                         "8")
        with self.assertRaises(guard.InputError):
            evaluate(export(), policy={"min_prefix_v4": Decimal("8.9")})
        # Fractional day windows remain legitimate.
        ok = evaluate(export(policy={"unused_rule_days": 30.5}))
        self.assertNoRule(ok, "schema-validation")

    def test_version_consistency(self):
        self.assertEqual(guard.__version__, "1.3.0")
        for name in ("SKILL.md", "skill.yaml", "README.md",
                     "docs/protocol.md"):
            text = (ROOT / name).read_text()
            self.assertIn("1.3.0", text, name)
            # No stale version string (word-boundary-ish, so CIDRs
            # such as 11.0.0.0/8 do not false-positive).
            self.assertIsNone(
                __import__("re").search(r"(?<![0-9.])1\.[012]\.0(?![0-9])",
                                        text), name)



class TestRound2Regressions(GuardTest):
    """Regression tests for the round-2 independent gate findings."""

    # N1: aggregate evasion inside one rule (many at-floor CIDRs).
    def test_one_rule_many_slash8_remote_fails(self):
        report = evaluate(export([rule(
            source_cidrs=[f"{i}.0.0.0/8" for i in range(1, 65)],
            port_ranges=[{"from": 8080, "to": 8080}])]))
        found = findings(report, "broad-cidr-allow")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "fail")
        self.assertIn("aggregate within the rule", found[0]["message"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_one_rule_many_v6_slash16_remote_fails(self):
        report = evaluate(export([rule(
            source_cidrs=[f"{0x2000 + i:x}::/16" for i in range(64)],
            destination_cidrs=["fd00:1::/64"],
            port_ranges=[{"from": 8080, "to": 8080}])]))
        found = findings(report, "broad-cidr-allow")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "fail")
        self.assertEqual(report["verdict"], "FAIL")

    def test_one_rule_many_slash8_local_fails_despite_web_port(self):
        report = evaluate(export([rule(
            source_cidrs=["45.33.10.0/24"],
            destination_cidrs=[f"{i}.0.0.0/8" for i in range(1, 65)],
            port_ranges=[{"from": 443, "to": 443}])]))
        found = findings(report, "broad-local-allow")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "fail")
        self.assertEqual(report["verdict"], "FAIL")

    def test_egress_two_slash8_plus_one_slash8_fails(self):
        report = evaluate(export([
            rule(id="e1", name="e1", priority=10, direction="egress",
                 source_cidrs=["10.1.0.0/16"],
                 destination_cidrs=["45.0.0.0/8", "46.0.0.0/8"],
                 port_ranges=[{"from": 8080, "to": 8080}]),
            rule(id="e2", name="e2", priority=20, direction="egress",
                 source_cidrs=["10.1.0.0/16"],
                 destination_cidrs=["47.0.0.0/8"],
                 port_ranges=[{"from": 8080, "to": 8080}]),
        ]))
        self.assertRule(report, "broad-cidr-allow")
        self.assertEqual(report["verdict"], "FAIL")
        # The per-rule broad finding already fails e1; the aggregate
        # must not duplicate it.
        self.assertNoRule(report, "aggregate-exposure")

    def test_union_at_floor_exactly_passes_and_overlaps_unioned(self):
        # One /8 is exactly the floor; two /9s union to one /8; an
        # overlapping /9 inside the /8 adds nothing (union, not sum).
        for cidrs in (["45.0.0.0/8"],
                      ["45.0.0.0/9", "45.128.0.0/9"],
                      ["45.0.0.0/8", "45.128.0.0/9"]):
            with self.subTest(cidrs=cidrs):
                report = evaluate(export([rule(
                    source_cidrs=cidrs,
                    port_ranges=[{"from": 8080, "to": 8080}])]))
                self.assertNoRule(report, "broad-cidr-allow")
                self.assertNoRule(report, "aggregate-exposure")
                self.assertEqual(report["verdict"], "PASS")
        over = evaluate(export([rule(
            source_cidrs=["45.0.0.0/9", "45.128.0.0/9", "46.0.0.0/9"],
            port_ranges=[{"from": 8080, "to": 8080}])]))
        self.assertRule(over, "broad-cidr-allow")
        self.assertEqual(over["verdict"], "FAIL")

    def test_aggregate_local_split_across_web_rules(self):
        # The web exemption is remote-side only: a broad local side
        # split across tcp/443 rules still aggregates to a fail.
        rules = [rule(id=f"w{i}", name=f"w{i}", priority=i,
                      source_cidrs=["45.33.10.0/24"],
                      destination_cidrs=[f"{i}.0.0.0/8"],
                      port_ranges=[{"from": 443, "to": 443}])
                 for i in range(256)]
        report = evaluate(export(rules))
        found = findings(report, "aggregate-exposure")
        self.assertTrue(any("local" in f["message"] for f in found))
        self.assertEqual(report["verdict"], "FAIL")

    # N2: DNS / non-standard egress to CGNAT is untrusted egress.
    def test_dns_egress_to_cgnat_undeclared_warns(self):
        for dest in ("100.64.0.7/32", "100.64.0.0/10"):
            with self.subTest(dest=dest):
                report = evaluate(export([rule(
                    direction="egress", protocol="udp",
                    source_cidrs=["10.1.0.0/16"],
                    destination_cidrs=[dest],
                    port_ranges=[{"from": 53, "to": 53}])]))
                found = findings(report, "dns-egress-broad")
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["severity"], "warn")
                self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        declared = evaluate(export([rule(
            direction="egress", protocol="udp",
            source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["100.64.0.7/32"],
            port_ranges=[{"from": 53, "to": 53}])],
            policy={"dns_resolver_cidrs": ["100.64.0.7/32"]}))
        self.assertNoRule(declared, "dns-egress-broad")
        self.assertEqual(declared["verdict"], "PASS")

    def test_nonstandard_egress_to_cgnat_warns(self):
        report = evaluate(export([rule(
            direction="egress", source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["100.64.0.7/32"],
            port_ranges=[{"from": 4444, "to": 4444}])]))
        found = findings(report, "egress-nonstandard-port")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "warn")
        self.assertEqual(report["verdict"], "PASS_WITH_WARNINGS")
        standard = evaluate(export([rule(
            direction="egress", source_cidrs=["10.1.0.0/16"],
            destination_cidrs=["100.64.0.7/32"],
            port_ranges=[{"from": 443, "to": 443}])]))
        self.assertNoRule(standard, "egress-nonstandard-port")
        self.assertEqual(standard["verdict"], "PASS")

    # N3: unhashable enum / field values are clean schema FAILs.
    def test_unhashable_enum_values_are_schema_fail(self):
        for field, value in (("direction", []), ("action", {}),
                             ("protocol", ["tcp"]),
                             ("environment", [])):
            with self.subTest(field=field):
                report = evaluate(export([rule(**{field: value})]))
                self.assertRule(report, "schema-validation")
                self.assertEqual(report["verdict"], "FAIL")

    def test_list_dict_values_for_every_rule_field(self):
        for field in rule():
            for value in ([], {}):
                with self.subTest(field=field, value=type(value).__name__):
                    report = evaluate(export([rule(**{field: value})]))
                    self.assertRule(report, "schema-validation")
                    self.assertEqual(report["verdict"], "FAIL")

    def test_unhashable_nested_and_waiver_values(self):
        nested = evaluate(export([rule(
            source_cidrs=[[], {}],
            port_ranges=[{"from": [], "to": {}}])]))
        self.assertRule(nested, "schema-validation")
        self.assertEqual(nested["verdict"], "FAIL")
        for field in waiver():
            with self.subTest(waiver_field=field):
                report = evaluate(export([rule(**OLD_UNUSED)],
                                         waivers=[waiver(**{field: []})]))
                self.assertEqual(report["verdict"], "FAIL")
                self.assertTrue(
                    {"invalid-waiver", "schema-validation"}
                    & rules_of(report))

    # N4: sensitive aggregate across ports and environments.
    def _single_host_sensitive(self, count, port, env, octet,
                               priority_base=0):
        return [rule(id=f"s{octet}-{port}-{env}-{i}",
                     name=f"s{octet}-{port}-{env}-{i}",
                     priority=priority_base + i, environment=env,
                     source_cidrs=[f"45.{octet}.{i}.7/32"],
                     port_ranges=[{"from": port, "to": port}])
                for i in range(count)]

    def test_sensitive_aggregate_across_ports(self):
        rules = (self._single_host_sensitive(200, 5432, "prod", 33)
                 + self._single_host_sensitive(200, 3306, "prod", 34,
                                               priority_base=200))
        report = evaluate(export(rules))
        found = findings(report, "aggregate-exposure")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["severity"], "fail")
        self.assertIn("5432", found[0]["message"])
        self.assertIn("3306", found[0]["message"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_sensitive_aggregate_across_environments(self):
        rules = (self._single_host_sensitive(200, 5432, "prod", 33)
                 + self._single_host_sensitive(200, 5432, "nonprod", 34))
        report = evaluate(export(rules))
        found = findings(report, "aggregate-exposure")
        self.assertEqual(len(found), 1)
        self.assertIn("nonprod", found[0]["message"])
        self.assertIn("prod", found[0]["message"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_sensitive_aggregate_below_threshold_and_union(self):
        below = evaluate(export(
            self._single_host_sensitive(100, 5432, "prod", 33)
            + self._single_host_sensitive(100, 3306, "prod", 34,
                                          priority_base=100)))
        self.assertNoRule(below, "aggregate-exposure")
        self.assertEqual(below["verdict"], "PASS_WITH_WARNINGS")
        # The same 200 hosts on both ports union to 200 addresses,
        # not 400: distinct-address union, not a rule count.
        same_hosts = evaluate(export(
            self._single_host_sensitive(200, 5432, "prod", 33)
            + self._single_host_sensitive(200, 3306, "prod", 33,
                                          priority_base=200)))
        self.assertNoRule(same_hosts, "aggregate-exposure")

    # N5: substance gaming.
    def test_substance_gaming_rejected(self):
        report = evaluate(export([rule(
            owner="a b", ticket_ref="123",
            justification="lorem ipsum dolor")]))
        for rule_id in ("owner-missing", "ticket-missing",
                        "justification-missing"):
            self.assertRule(report, rule_id)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(
            report["metrics"]["prod_allow_owner_coverage"], "0/1")
        self.assertEqual(
            report["metrics"]["prod_allow_ticket_coverage"], "0/1")
        for field, value in (("owner", "ab cd"), ("owner", "123"),
                             ("owner", "abc abc"),
                             ("ticket_ref", "12345"),
                             ("ticket_ref", "111111"),
                             ("ticket_ref", "abcdef"),
                             ("justification", "dolor sit amet"),
                             ("justification", "foo bar baz qux")):
            with self.subTest(field=field, value=value):
                self.assertFalse(guard.substantive_field(field, value))
        for field, value in (("owner", "netops"), ("owner", "Sam Lee"),
                             ("owner", "S. Lee"),
                             ("owner", "netops-lead"),
                             ("ticket_ref", "NET-100"),
                             ("ticket_ref", "INC0012345"),
                             ("ticket_ref", "123456"),
                             ("justification",
                              "documented business need")):
            with self.subTest(field=field, value=value):
                self.assertTrue(guard.substantive_field(field, value))

    def test_lorem_waiver_reason_rejected(self):
        self.assertTrue(
            guard.filler_reason("Lorem ipsum dolor sit amet"))
        report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(reason="Lorem ipsum dolor sit amet")]))
        self.assertRule(report, "invalid-waiver")
        self.assertEqual(report["verdict"], "FAIL")

    def test_unhashable_enum_cli_exit1_no_traceback(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as handle:
            json.dump(export([rule(direction=[])]), handle)
            path = handle.name
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "check", path,
             "--now", "2026-12-20T12:00:00+00:00"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("schema-validation", result.stdout)
        self.assertIn("Verdict: FAIL", result.stdout)

    def test_management_single_host_always_fails(self):
        report = evaluate(export([rule(
            source_cidrs=["45.33.10.7/32"],
            port_ranges=[{"from": 22, "to": 22}])]))
        self.assertEqual(
            findings(report, "sensitive-port-public")[0]["severity"],
            "warn")
        self.assertEqual(
            findings(report, "management-plane-public")[0]["severity"],
            "fail")
        self.assertEqual(report["verdict"], "FAIL")



class TestRound3Regressions(GuardTest):
    """Regression tests for the round-3 independent gate findings."""

    # Finding 1: exponential backtracking in person matching.
    def test_pathological_names_complete_fast(self):
        approver = "a " * 11
        requested = "a " * 9 + "b"
        start = time.monotonic()
        self.assertFalse(guard.persons_match(approver, requested))
        self.assertFalse(guard.persons_match(requested, approver))
        # Far beyond the waiver name cap, matching itself must stay
        # polynomial (defense in depth behind the schema cap).
        self.assertFalse(guard.persons_match("a " * 60,
                                             "a " * 59 + "b"))
        self.assertLess(time.monotonic() - start, 1.0)
        # Through the waiver path: distinct people, valid waiver.
        start = time.monotonic()
        report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(approver=approver.strip(),
                   requested_by=requested.strip())]))
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertNoRule(report, "invalid-waiver")

    def test_waiver_name_plausibility_cap(self):
        too_many_tokens = " ".join(f"Name{i}" for i in range(17))
        too_long = "A" * 201
        for over in (dict(approver=too_many_tokens),
                     dict(requested_by=too_many_tokens),
                     dict(approver=too_long),
                     dict(requested_by=too_long)):
            with self.subTest(over=list(over)):
                report = evaluate(export([rule(**OLD_UNUSED)],
                                         waivers=[waiver(**over)]))
                self.assertRule(report, "invalid-waiver")
                messages = [f["message"] for f in
                            findings(report, "invalid-waiver")]
                self.assertTrue(any("plausibility cap" in m
                                    for m in messages), messages)
        # At the cap (16 tokens) a name is still judged normally.
        at_cap = " ".join(chr(ord("A") + i) for i in range(16))
        report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(approver=at_cap)]))
        self.assertNoRule(report, "invalid-waiver")

    # Finding 4: 9-token initials + reorder self-approval bypass.
    def test_nine_token_initials_reorder_self_approval(self):
        approver = "Lee A B C D E F G H"
        requested = "Ann Beth Cara Dana Erin Fay Gia Hope Lee"
        self.assertTrue(guard.persons_match(approver, requested))
        self.assertTrue(guard.persons_match(requested, approver))
        report = evaluate(export([rule(**OLD_UNUSED)], waivers=[
            waiver(approver=approver, requested_by=requested)]))
        self.assertRule(report, "invalid-waiver")
        # Folding semantics preserved at every length.
        self.assertFalse(guard.persons_match("Ann Lee", "Anna Lee"))
        self.assertTrue(guard.persons_match("Sam Lee", "Lee"))
        self.assertTrue(guard.persons_match(
            "sam.lee@corp.example", "Sam Lee"))
        self.assertTrue(guard.persons_match("Dr Sam Lee", "Sam Lee Jr"))

    # Finding 2: masked leak through policy.attempted stringification.
    def test_masked_policy_canary_every_shape(self):
        canary = "CANARYSECRET123"
        shapes = [
            {"extra_sensitive_ports": [canary]},
            {"extra_allowed_egress_ports": [canary]},
            {"min_prefix_v4": [canary]},
            {"extra_sensitive_ports": [{canary: 1}]},
            {"extra_sensitive_ports": [[canary]]},
            {"dns_resolver_cidrs": [canary]},
            {"dns_resolver_cidrs": [canary + "/24"]},
            {"dns_resolver_cidrs": [[canary]]},
            {"unused_rule_days": canary},
            {"unused_rule_days": {canary: [canary]}},
            {"min_prefix_v6": {canary: 1}},
        ]
        for policy in shapes:
            with self.subTest(policy=list(policy)):
                report = evaluate(export(policy=policy))
                evaluator = report.pop("_evaluator")
                # Attempted rendering itself never carries the raw
                # string, masked or not.
                self.assertNotIn(
                    canary, json.dumps(report["policy"]["attempted"]))
                masked = guard.mask_report(report, evaluator.sensitive,
                                           evaluator.cidr_tokens)
                for text in (json.dumps(masked),
                             guard.render_text(masked, "fp"),
                             guard.render_markdown(masked, "fp")):
                    self.assertNotIn(canary, text)
        # External --policy list contents are validated strictly:
        # a canary there is a clean input error that never echoes it.
        with self.assertRaises(guard.InputError) as caught:
            evaluate(export(), policy={
                "extra_sensitive_ports": [canary]})
        self.assertNotIn(canary, str(caught.exception))
        # Legitimate attempted values are still shown verbatim.
        report = evaluate(export(policy={
            "extra_sensitive_ports": [8443],
            "dns_resolver_cidrs": ["8.8.8.8/32"],
            "unused_rule_days": 9999}))
        attempted = report["policy"]["attempted"]
        self.assertEqual(attempted["extra_sensitive_ports"], ["8443"])
        self.assertEqual(attempted["dns_resolver_cidrs"], ["8.8.8.8/32"])
        self.assertEqual(attempted["unused_rule_days"], "9999")

    def test_masked_policy_canary_cli(self):
        canary = "CANARYSECRET123"
        data = export(policy={"extra_sensitive_ports": [canary]})
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as handle:
            json.dump(data, handle)
            path = handle.name
        for fmt in ("json", "text", "md"):
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "check", path,
                 "--now", "2026-12-20T12:00:00+00:00",
                 "--format", fmt, "--masked"],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn(canary, result.stdout)
            self.assertNotIn(canary, result.stderr)

    # Finding 3: Decimal exponent amplification.
    def test_decimal_exponent_cap_and_bounded_rendering(self):
        for text in ("1e-999999", "1e999999", "-1e-999999",
                     "1e401", "1e-401"):
            with self.subTest(text=text):
                with self.assertRaises(guard.InputError):
                    guard._parse_float(text)
        self.assertEqual(guard._parse_float("1e-10"),
                         Decimal("1e-10"))
        self.assertEqual(guard.dec_str(Decimal("30.5")), "30.5")
        # Programmatic Decimals bypassing _parse_float still render
        # bounded, in dec_str and in fingerprint canonicalization.
        for value in (Decimal("1e-999999"), Decimal("1e999999")):
            self.assertLess(len(guard.dec_str(value)), 30)
            self.assertLess(len(guard.canonical_json([value])), 60)
        hundred = [Decimal("1e-999999")] * 100
        self.assertLess(len(guard.canonical_json(hundred)), 5000)
        parsed = json.loads(json.dumps(export()), parse_float=Decimal)
        parsed["policy"] = {"extra_sensitive_ports": hundred}
        self.assertEqual(len(guard.compute_fingerprint(parsed, None)),
                         64)

    def test_tiny_exponent_numbers_cli_exit2_bounded(self):
        for payload in (
                '{"generated_at": "2026-12-20T10:00:00+00:00",'
                ' "policy": {"unused_rule_days": 1e-999999},'
                ' "rules": []}',
                '{"generated_at": "2026-12-20T10:00:00+00:00",'
                ' "policy": {"extra_sensitive_ports": ['
                + ",".join(["1e-999999"] * 100)
                + ']}, "rules": []}'):
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False) as handle:
                handle.write(payload)
                path = handle.name
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "check", path,
                 "--now", "2026-12-20T12:00:00+00:00",
                 "--format", "json", "--masked"],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            self.assertLess(len(result.stdout) + len(result.stderr),
                            1000)

    # Finding 5: substance gaming, round 3 shapes.
    def test_substance_gaming_round3(self):
        for field, value in (("owner", "aaa"), ("owner", "foo"),
                             ("owner", "abc def"), ("owner", "abc"),
                             ("ticket_ref", "TEST1"),
                             ("ticket_ref", "TEST-123"),
                             ("ticket_ref", "DEMO42"),
                             ("justification", "aaaaaaaa bbbbbbbb"),
                             ("justification",
                              "loremx ipsumx dolorx sitx")):
            with self.subTest(field=field, value=value):
                self.assertFalse(guard.substantive_field(field, value))
        for field, value in (("owner", "netops"),
                             ("owner", "Sam Lee"),
                             ("owner", "S. Lee"),
                             ("owner", "Sam Stu"),
                             ("ticket_ref", "NET-100"),
                             ("ticket_ref", "ATTEST-1"),
                             ("justification",
                              "documented business need"),
                             ("justification",
                              "AAAA records for the ipv6 service")):
            with self.subTest(field=field, value=value):
                self.assertTrue(guard.substantive_field(field, value))
        self.assertTrue(guard.filler_reason(
            "loremx ipsumx dolorx sitx ametx"))
        report = evaluate(export([rule(
            owner="aaa", ticket_ref="TEST1",
            justification="loremx ipsumx dolorx sitx")]))
        for rule_id in ("owner-missing", "ticket-missing",
                        "justification-missing"):
            self.assertRule(report, rule_id)
        self.assertEqual(report["verdict"], "FAIL")


class TestHostileInputAndCli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True)

    def write_tmp(self, content, mode="w"):
        handle = tempfile.NamedTemporaryFile(mode, suffix=".json",
                                             delete=False)
        handle.write(content)
        handle.close()
        return handle.name

    def assert_exit2(self, path, *extra):
        result = self.run_cli("check", path, *extra)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("error:", result.stderr)
        return result

    def test_examples_exit_codes(self):
        healthy = self.run_cli("check", str(ROOT / "examples/healthy.json"),
                               "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(healthy.returncode, 0, healthy.stdout)
        self.assertIn("Verdict: PASS", healthy.stdout)
        breaking = self.run_cli(
            "check", str(ROOT / "examples/breaking.json"),
            "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(breaking.returncode, 1)
        self.assertIn("Verdict: FAIL", breaking.stdout)
        for rule_id in ("any-any-allow", "shadowed-deny",
                        "sensitive-port-public", "declared-summary-mismatch",
                        "policy-weakening", "invalid-waiver"):
            self.assertIn(rule_id, breaking.stdout)

    def test_json_and_md_formats(self):
        result = self.run_cli("check", str(ROOT / "examples/healthy.json"),
                              "--now", "2026-12-20T12:00:00+00:00",
                              "--format", "json")
        self.assertEqual(result.returncode, 0)
        parsed = json.loads(result.stdout)
        self.assertEqual(parsed["verdict"], "PASS")
        self.assertIn("fingerprint", parsed)
        md = self.run_cli("check", str(ROOT / "examples/breaking.json"),
                          "--now", "2026-12-20T12:00:00+00:00",
                          "--format", "md")
        self.assertEqual(md.returncode, 1)
        self.assertIn("# Firewall Rule Hygiene Guard", md.stdout)

    def test_masked_cli_leaks_nothing(self):
        result = self.run_cli("check", str(ROOT / "examples/breaking.json"),
                              "--now", "2026-12-20T12:00:00+00:00",
                              "--format", "json", "--masked")
        self.assertEqual(result.returncode, 1)
        for raw in ("ssh-public", "allow everything", "45.33.20.0/24",
                    "10.1.2.0/24", "NET-100",
                    "Maria Chen", "bogus_field"):
            self.assertNotIn(raw, result.stdout)
        self.assertIn("cidr-v4-prefix-", result.stdout)

    def test_explain(self):
        ok = self.run_cli("explain", "shadowed-deny")
        self.assertEqual(ok.returncode, 0)
        self.assertIn("integrity", ok.stdout)
        bad = self.run_cli("explain", "no-such-rule")
        self.assertEqual(bad.returncode, 2)
        self.assertNotIn("Traceback", bad.stderr)

    def test_fingerprint_cli(self):
        result = self.run_cli("fingerprint",
                              str(ROOT / "examples/healthy.json"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout.strip()), 64)

    def test_fingerprint_empty_object_exit2(self):
        path = self.write_tmp("{}")
        result = self.run_cli("fingerprint", path)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_hostile_files_exit2(self):
        cases = {
            "duplicate keys": '{"generated_at": "x", "generated_at": "y", "rules": []}',
            "nan": '{"generated_at": NaN, "rules": []}',
            "infinity": '{"generated_at": Infinity, "rules": []}',
            "huge float": '{"generated_at": 1e999, "rules": []}',
            "huge int": '{"generated_at": 12345678901234567890123, "rules": []}',
            "not json": "{oops",
            "top list": "[1, 2, 3]",
            "lone surrogate": '{"generated_at": "\\ud800", "rules": []}',
            "deep nesting": '{"a": ' + "[" * 150 + "]" * 150 + "}",
        }
        for name, content in cases.items():
            with self.subTest(case=name):
                self.assert_exit2(self.write_tmp(content))

    def test_invalid_utf8_and_oversize(self):
        self.assert_exit2(self.write_tmp(b"\xff\xfe{}", mode="wb"))
        big = self.write_tmp('{"generated_at": "' + "x" * (5 * 1024 * 1024)
                             + '", "rules": []}')
        self.assert_exit2(big)

    def test_missing_file_and_naive_now(self):
        self.assert_exit2("/nonexistent/export.json")
        path = self.write_tmp(json.dumps(export()))
        self.assert_exit2(path, "--now", "2026-12-20T12:00:00")
        self.assert_exit2(path, "--now", "not-a-time")

    def test_malformed_policy_file(self):
        path = self.write_tmp(json.dumps(export()))
        bad_json = self.write_tmp("{nope")
        self.assert_exit2(path, "--policy", bad_json)
        unknown = self.write_tmp(json.dumps({"secret_field_name": 1}))
        result = self.assert_exit2(path, "--policy", unknown)
        self.assertNotIn("secret_field_name", result.stderr)
        wrong_type = self.write_tmp(json.dumps({"unused_rule_days": "x"}))
        self.assert_exit2(path, "--policy", wrong_type)
        not_object = self.write_tmp("[1]")
        self.assert_exit2(path, "--policy", not_object)

    def test_policy_file_applies(self):
        path = self.write_tmp(json.dumps(export([rule(**OLD_UNUSED)])))
        policy = self.write_tmp(json.dumps({"unused_rule_days": 10000}))
        result = self.run_cli("check", path, "--policy", policy,
                              "--now", "2026-12-20T12:00:00+00:00")
        self.assertEqual(result.returncode, 1)
        self.assertIn("policy-weakening", result.stdout)

    def test_plausibility_caps(self):
        many = export([rule(id=f"r{i}", name=f"r{i}", priority=i)
                       for i in range(guard.MAX_RULES + 1)])
        with self.assertRaises(guard.InputError):
            evaluate(many)
        huge_hits = export([rule(hit_count=10 ** 16)])
        with self.assertRaises(guard.InputError):
            evaluate(huge_hits)
        many_cidrs = export([rule(
            source_cidrs=[f"10.{i}.0.0/16" for i in range(65)])])
        with self.assertRaises(guard.InputError):
            evaluate(many_cidrs)


if __name__ == "__main__":
    unittest.main()
