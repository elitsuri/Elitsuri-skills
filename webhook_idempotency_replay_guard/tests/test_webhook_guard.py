import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "webhook_guard.py"
T0 = "2026-01-01T10:00:00Z"


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ledger = str(self.dir / "ledger.json")
        subprocess.run([sys.executable, str(SCRIPT), "init", "--ledger",
                        self.ledger, "--now", T0],
                       capture_output=True, text=True, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, data, name="payload.json"):
        path = self.dir / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def run_cli(self, *args, env=None):
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, env=full_env)
        try:
            body = json.loads(proc.stdout)
        except json.JSONDecodeError:
            body = {"raw": proc.stdout}
        return proc.returncode, body

    def claim(self, payload_path, now=T0, **extra):
        args = ["claim", "--ledger", self.ledger, "--source", "billing",
                "--payload", payload_path, "--key-field", "id",
                "--now", now]
        for key, value in extra.items():
            args += [f"--{key.replace('_', '-')}", str(value)]
        return self.run_cli(*args)

    def ledger_data(self):
        return json.loads(Path(self.ledger).read_text(encoding="utf-8"))


class ClaimLifecycle(GuardCase):
    def test_first_claim_then_duplicate_done(self):
        p = self.payload({"id": "evt_1", "amount": 50})
        code, body = self.claim(p)
        self.assertEqual((code, body["decision"]), (0, "CLAIMED"))
        code, done = self.run_cli(
            "complete", "--ledger", self.ledger, "--entry-id",
            body["entry_id"], "--claim-token", body["claim_token"],
            "--now", T0)
        self.assertEqual((code, done["decision"]), (0, "COMPLETED"))
        code, dup = self.claim(p)
        self.assertEqual((code, dup["decision"]), (2, "DUPLICATE_DONE"))

    def test_duplicate_while_in_progress(self):
        p = self.payload({"id": "evt_2"})
        self.claim(p)
        code, body = self.claim(p, now="2026-01-01T10:01:00Z")
        self.assertEqual((code, body["decision"]), (2, "IN_PROGRESS"))

    def test_same_key_different_payload_conflicts(self):
        self.claim(self.payload({"id": "evt_3", "amount": 50}, "a.json"))
        code, body = self.claim(
            self.payload({"id": "evt_3", "amount": 999}, "b.json"))
        self.assertEqual((code, body["decision"]), (3, "CONFLICT"))

    def test_key_order_in_payload_does_not_change_hash(self):
        first = self.payload({"id": "evt_4", "a": 1, "b": 2}, "a.json")
        second = self.payload({"b": 2, "a": 1, "id": "evt_4"}, "b.json")
        self.claim(first)
        _, body = self.claim(second)
        self.assertEqual(body["decision"], "IN_PROGRESS")

    def test_expired_lease_takeover_fences_stale_worker(self):
        p = self.payload({"id": "evt_5"})
        _, first = self.claim(p, lease_seconds=60)
        code, second = self.claim(p, now="2026-01-01T10:02:00Z",
                                  lease_seconds=60)
        self.assertEqual((code, second["decision"]), (0, "RETRY_CLAIMED"))
        self.assertEqual(second["generation"], first["generation"] + 1)
        code, body = self.run_cli(
            "complete", "--ledger", self.ledger, "--entry-id",
            first["entry_id"], "--claim-token", first["claim_token"],
            "--now", "2026-01-01T10:02:30Z")
        self.assertEqual(code, 1)
        self.assertIn("fenced", body["error"])

    def test_fail_schedules_backoff_and_not_due(self):
        p = self.payload({"id": "evt_6"})
        _, claim = self.claim(p)
        code, failed = self.run_cli(
            "fail", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", claim["claim_token"],
            "--error", "downstream timeout", "--now", T0)
        self.assertEqual((code, failed["decision"]),
                         (0, "FAILED_RETRY_SCHEDULED"))
        self.assertGreaterEqual(failed["retry_in_seconds"], 60)
        code, body = self.claim(p, now="2026-01-01T10:00:30Z")
        self.assertEqual((code, body["decision"]), (2, "NOT_DUE"))
        code, body = self.claim(p, now="2026-01-01T11:00:00Z")
        self.assertEqual((code, body["decision"]), (0, "RETRY_CLAIMED"))

    def test_attempts_exhaust_to_dead_letter(self):
        p = self.payload({"id": "evt_7"})
        _, claim = self.claim(p, max_attempts=1)
        code, body = self.run_cli(
            "fail", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", claim["claim_token"],
            "--error", "boom", "--max-attempts", "1", "--now", T0)
        self.assertEqual((code, body["decision"]), (3, "DEAD"))
        code, body = self.claim(p, now="2026-01-02T10:00:00Z",
                                max_attempts=1)
        self.assertEqual((code, body["decision"]), (3, "DEAD"))

    def test_complete_requires_processing_status(self):
        p = self.payload({"id": "evt_8"})
        _, claim = self.claim(p)
        args = ("complete", "--ledger", self.ledger, "--entry-id",
                claim["entry_id"], "--claim-token", claim["claim_token"],
                "--now", T0)
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertEqual(self.run_cli(*args)[0], 1)

    def test_wrong_token_rejected(self):
        p = self.payload({"id": "evt_9"})
        _, claim = self.claim(p)
        code, _ = self.run_cli(
            "complete", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", "0" * 32, "--now", T0)
        self.assertEqual(code, 1)

    def test_ledger_stores_no_payload_or_raw_key(self):
        p = self.payload({"id": "evt_secret_key_123",
                          "customer": "someone@example.com",
                          "note": "private note text"})
        self.claim(p)
        raw = Path(self.ledger).read_text(encoding="utf-8")
        for forbidden in ("evt_secret_key_123", "someone@example.com",
                          "private note text"):
            self.assertNotIn(forbidden, raw)

    def test_error_text_is_sanitized(self):
        p = self.payload({"id": "evt_10"})
        _, claim = self.claim(p)
        self.run_cli(
            "fail", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", claim["claim_token"],
            "--error", "auth failed api_key=sk-abcdefgh12345678 "
                       "for user@example.com",
            "--now", T0)
        raw = Path(self.ledger).read_text(encoding="utf-8")
        self.assertNotIn("sk-abcdefgh12345678", raw)
        self.assertNotIn("user@example.com", raw)

    def test_source_namespaces_the_same_key(self):
        p = self.payload({"id": "evt_11"})
        self.claim(p)
        code, body = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "crm",
            "--payload", p, "--key-field", "id", "--now", T0)
        self.assertEqual((code, body["decision"]), (0, "CLAIMED"))

    def test_nested_key_field_and_int_key(self):
        p = self.payload({"data": {"object": {"id": 4242}}})
        code, body = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--key-field", "data.object.id", "--now", T0)
        self.assertEqual((code, body["decision"]), (0, "CLAIMED"))

    def test_missing_key_field_fails_closed(self):
        p = self.payload({"other": 1})
        code, body = self.claim(p)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger_data()["entries"], {})

    def test_two_key_sources_rejected(self):
        p = self.payload({"id": "evt_12"})
        code, _ = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--key", "x", "--key-field", "id",
            "--now", T0)
        self.assertEqual(code, 1)

    def test_content_key_requires_explicit_opt_in(self):
        p = self.payload({"amount": 10})
        code, _ = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--now", T0)
        self.assertEqual(code, 1)
        code, body = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--allow-content-key", "--now", T0)
        self.assertEqual((code, body["decision"]), (0, "CLAIMED"))
        self.assertEqual(body["key_origin"], "content")

    def test_invalid_source_rejected(self):
        p = self.payload({"id": "evt_13"})
        code, _ = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "bad source!",
            "--payload", p, "--key-field", "id", "--now", T0)
        self.assertEqual(code, 1)

    def test_corrupt_ledger_fails_closed_without_overwrite(self):
        Path(self.ledger).write_text("{not json", encoding="utf-8")
        p = self.payload({"id": "evt_14"})
        code, _ = self.claim(p)
        self.assertEqual(code, 1)
        self.assertEqual(Path(self.ledger).read_text(encoding="utf-8"),
                         "{not json")


class SweepReportPrune(GuardCase):
    def test_sweep_moves_expired_lease_to_retryable(self):
        p = self.payload({"id": "evt_20"})
        self.claim(p, lease_seconds=60)
        code, body = self.run_cli(
            "sweep", "--ledger", self.ledger,
            "--now", "2026-01-01T10:05:00Z")
        self.assertEqual((code, body["retryable_count"]), (0, 1))
        code, body = self.claim(p, now="2026-01-01T10:05:00Z")
        self.assertEqual(body["decision"], "RETRY_CLAIMED")

    def test_sweep_kills_exhausted_expired_lease(self):
        p = self.payload({"id": "evt_21"})
        self.claim(p, lease_seconds=60, max_attempts=1)
        _, body = self.run_cli(
            "sweep", "--ledger", self.ledger, "--max-attempts", "1",
            "--now", "2026-01-01T10:05:00Z")
        self.assertEqual(body["dead_count"], 1)

    def test_report_counts_denominators_and_warnings(self):
        p = self.payload({"id": "evt_22"})
        _, claim = self.claim(p)
        self.run_cli("complete", "--ledger", self.ledger, "--entry-id",
                     claim["entry_id"], "--claim-token",
                     claim["claim_token"], "--now", T0)
        self.claim(p)  # duplicate hit
        code, report = self.run_cli(
            "report", "--ledger", self.ledger, "--now", T0)
        self.assertEqual(code, 0)
        self.assertEqual(report["total_entries"], 1)
        self.assertEqual(report["duplicate_hits"], 1)
        self.assertEqual(report["terminal_success"]["denominator"], 1)
        self.assertTrue(any("fewer than 20" in w
                            for w in report["warnings"]))

    def test_report_markdown(self):
        self.run_cli("init", "--ledger", self.ledger, "--now", T0)
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "report", "--ledger",
             self.ledger, "--format", "markdown", "--now", T0],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("# Webhook guard report", proc.stdout)

    def test_export_dead_is_metadata_only(self):
        p = self.payload({"id": "evt_23", "secret_note": "hide me"})
        _, claim = self.claim(p, max_attempts=1)
        self.run_cli("fail", "--ledger", self.ledger, "--entry-id",
                     claim["entry_id"], "--claim-token",
                     claim["claim_token"], "--error", "boom",
                     "--max-attempts", "1", "--now", T0)
        code, body = self.run_cli(
            "export-dead", "--ledger", self.ledger, "--now", T0)
        self.assertEqual((code, body["dead_count"]), (0, 1))
        self.assertNotIn("hide me", json.dumps(body))
        self.assertNotIn("evt_23", json.dumps(body))

    def test_prune_requires_yes_and_only_removes_old_done(self):
        p = self.payload({"id": "evt_24"})
        _, claim = self.claim(p)
        self.run_cli("complete", "--ledger", self.ledger, "--entry-id",
                     claim["entry_id"], "--claim-token",
                     claim["claim_token"], "--now", T0)
        code, _ = self.run_cli(
            "prune-done", "--ledger", self.ledger,
            "--older-than-days", "30", "--now", "2026-03-01T10:00:00Z")
        self.assertEqual(code, 1)
        code, body = self.run_cli(
            "prune-done", "--ledger", self.ledger,
            "--older-than-days", "30", "--yes",
            "--now", "2026-03-01T10:00:00Z")
        self.assertEqual((code, body["pruned_count"]), (0, 1))
        # After pruning the same delivery is claimable again: that is
        # exactly why retention must exceed the replay horizon.
        code, body = self.claim(p, now="2026-03-01T10:00:00Z")
        self.assertEqual(body["decision"], "CLAIMED")

    def test_init_is_idempotent_and_force_resets(self):
        code, body = self.run_cli("init", "--ledger", self.ledger,
                                  "--now", T0)
        self.assertEqual(body["decision"], "ALREADY_INITIALIZED")
        p = self.payload({"id": "evt_25"})
        self.claim(p)
        _, body = self.run_cli("init", "--ledger", self.ledger, "--now", T0)
        self.assertEqual(body["decision"], "ALREADY_INITIALIZED")
        self.assertEqual(len(self.ledger_data()["entries"]), 1)
        code, _ = self.run_cli("init", "--ledger", self.ledger,
                               "--force", "--now", T0)
        self.assertEqual(code, 1)  # --force without --yes refuses
        self.run_cli("init", "--ledger", self.ledger, "--force",
                     "--yes", "--now", T0)
        self.assertEqual(len(self.ledger_data()["entries"]), 0)


class Signature(GuardCase):
    SECRET = "test-signing-secret"
    ENV = {"WEBHOOK_SECRET": SECRET}

    def sign(self, raw: bytes, timestamp=None):
        signed = raw if timestamp is None else \
            f"{timestamp}.".encode() + raw
        return hmac.new(self.SECRET.encode(), signed,
                        hashlib.sha256).hexdigest()

    def test_valid_hex_signature(self):
        raw = b'{"id":"evt_30"}'
        path = self.dir / "raw.json"
        path.write_bytes(raw)
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", "sha256=" + self.sign(raw),
            "--secret-env", "WEBHOOK_SECRET", "--now", T0, env=self.ENV)
        self.assertEqual((code, body["decision"]), (0, "SIGNATURE_OK"))

    def test_tampered_payload_rejected(self):
        raw = b'{"id":"evt_31","amount":1}'
        path = self.dir / "raw.json"
        path.write_bytes(b'{"id":"evt_31","amount":1000}')
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", self.sign(raw),
            "--secret-env", "WEBHOOK_SECRET", "--now", T0, env=self.ENV)
        self.assertEqual((code, body["decision"]),
                         (3, "SIGNATURE_REJECTED"))

    def test_old_timestamp_rejected_as_replay(self):
        raw = b'{"id":"evt_32"}'
        path = self.dir / "raw.json"
        path.write_bytes(raw)
        stamp = 1767225600  # 2026-01-01T08:00:00Z, two hours before T0
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", self.sign(raw, stamp),
            "--secret-env", "WEBHOOK_SECRET",
            "--signed-format", "timestamp_dot_payload",
            "--timestamp", str(stamp), "--now", T0, env=self.ENV)
        self.assertEqual((code, body["decision"]),
                         (3, "SIGNATURE_REJECTED"))
        self.assertIn("replay", body["reason"])

    def test_base64_signature(self):
        raw = b'{"id":"evt_33"}'
        path = self.dir / "raw.json"
        path.write_bytes(raw)
        digest = hmac.new(self.SECRET.encode(), raw,
                          hashlib.sha256).digest()
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", base64.b64encode(digest).decode(),
            "--signature-encoding", "base64",
            "--secret-env", "WEBHOOK_SECRET", "--now", T0, env=self.ENV)
        self.assertEqual((code, body["decision"]), (0, "SIGNATURE_OK"))

    def test_missing_secret_env_fails_closed(self):
        path = self.dir / "raw.json"
        path.write_bytes(b"{}")
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", "00", "--secret-env", "DEFINITELY_UNSET_VAR",
            "--now", T0)
        self.assertEqual(code, 1)
        self.assertIn("not set", body["error"])


class Fingerprint(GuardCase):
    def test_fingerprint_hides_key_and_payload(self):
        p = self.payload({"id": "evt_40", "note": "private"})
        code, body = self.run_cli(
            "fingerprint", "--payload", p, "--key-field", "id")
        self.assertEqual(code, 0)
        self.assertNotIn("evt_40", json.dumps(body))
        self.assertNotIn("private", json.dumps(body))

    def test_naive_timestamp_rejected(self):
        p = self.payload({"id": "evt_41"})
        code, _ = self.claim(p, now="2026-01-01T10:00:00")
        self.assertEqual(code, 1)


class Hardening(GuardCase):
    def test_claim_missing_ledger_fails_closed(self):
        p = self.payload({"id": "evt_50"})
        missing = str(self.dir / "nope" / "ledger.json")
        code, body = self.run_cli(
            "claim", "--ledger", missing, "--source", "billing",
            "--payload", p, "--key-field", "id", "--now", T0)
        self.assertEqual((code, body["decision"]), (1, "ERROR"))
        code, body = self.run_cli(
            "claim", "--ledger", missing, "--source", "billing",
            "--payload", p, "--key-field", "id", "--create", "--now", T0)
        self.assertEqual((code, body["decision"]), (0, "CLAIMED"))

    def test_stale_sequence_blocked_newer_claimed(self):
        def deliver(eid, seq):
            p = self.payload(
                {"id": eid, "invoice": "inv_1", "seq": seq}, f"{eid}.json")
            return self.run_cli(
                "claim", "--ledger", self.ledger, "--source", "billing",
                "--payload", p, "--key-field", "id",
                "--entity-field", "invoice", "--sequence-field", "seq",
                "--now", T0)
        self.assertEqual(deliver("evt_a", 2)[1]["decision"], "CLAIMED")
        code, body = deliver("evt_b", 1)
        self.assertEqual((code, body["decision"]), (2, "STALE_SEQUENCE"))
        self.assertEqual(deliver("evt_c", 3)[1]["decision"], "CLAIMED")
        # A different entity has its own sequence space.
        p = self.payload({"id": "evt_d", "invoice": "inv_2", "seq": 1},
                         "d.json")
        code, body = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--key-field", "id",
            "--entity-field", "invoice", "--sequence-field", "seq",
            "--now", T0)
        self.assertEqual(body["decision"], "CLAIMED")

    def test_event_type_free_text_rejected(self):
        p = self.payload({"id": "evt_51"})
        code, _ = self.run_cli(
            "claim", "--ledger", self.ledger, "--source", "billing",
            "--payload", p, "--key-field", "id",
            "--event-type", "customer someone@example.com paid",
            "--now", T0)
        self.assertEqual(code, 1)
        self.assertEqual(self.ledger_data()["entries"], {})

    def test_sanitize_covers_common_secret_shapes(self):
        p = self.payload({"id": "evt_52"})
        _, claim = self.claim(p)
        secret = ("ghp_" + "A" * 30 + " whsec_" + "B" * 20 +
                  " xoxb-" + "1" * 10 + " AKIA" + "C" * 16)
        self.run_cli(
            "fail", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", claim["claim_token"],
            "--error", f"failed {secret} card 4242 4242 4242 4242",
            "--now", T0)
        raw = Path(self.ledger).read_text(encoding="utf-8")
        for fragment in ("ghp_", "whsec_", "xoxb-", "AKIA", "4242"):
            self.assertNotIn(fragment, raw)

    def test_corrupt_entry_shape_is_json_error_not_traceback(self):
        data = self.ledger_data()
        p = self.payload({"id": "evt_53"})
        _, claim = self.claim(p)
        data = self.ledger_data()
        entry = next(iter(data["entries"].values()))
        entry["lease_expires_at"] = None
        Path(self.ledger).write_text(json.dumps(data), encoding="utf-8")
        code, body = self.claim(p)
        self.assertEqual((code, body["decision"]), (1, "ERROR"))

    def test_numeric_bounds_enforced(self):
        p = self.payload({"id": "evt_54"})
        code, _ = self.claim(p, lease_seconds=999999999)
        self.assertEqual(code, 1)
        code, _ = self.run_cli(
            "sweep", "--ledger", self.ledger, "--max-attempts", "0",
            "--now", T0)
        self.assertEqual(code, 1)

    def test_stored_max_attempts_policy_used_by_fail(self):
        p = self.payload({"id": "evt_55"})
        _, claim = self.claim(p, max_attempts=1)
        code, body = self.run_cli(
            "fail", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token", claim["claim_token"],
            "--error", "boom", "--now", T0)  # no --max-attempts here
        self.assertEqual((code, body["decision"]), (3, "DEAD"))

    def test_list_due_and_requeue_dead(self):
        p = self.payload({"id": "evt_56"})
        _, claim = self.claim(p, max_attempts=1)
        self.run_cli("fail", "--ledger", self.ledger, "--entry-id",
                     claim["entry_id"], "--claim-token",
                     claim["claim_token"], "--error", "boom", "--now", T0)
        code, _ = self.run_cli(
            "requeue-dead", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--reason", "fixed downstream",
            "--now", T0)
        self.assertEqual(code, 1)  # needs --yes
        code, body = self.run_cli(
            "requeue-dead", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--reason", "fixed downstream",
            "--yes", "--now", T0)
        self.assertEqual((code, body["decision"]), (0, "REQUEUED"))
        code, body = self.run_cli(
            "list-due", "--ledger", self.ledger, "--now", T0)
        self.assertEqual(body["due_count"], 1)
        code, body = self.claim(p, now=T0)
        self.assertEqual(body["decision"], "RETRY_CLAIMED")

    def test_report_total_deliveries_denominator(self):
        p = self.payload({"id": "evt_57"})
        _, claim = self.claim(p)
        self.run_cli("complete", "--ledger", self.ledger, "--entry-id",
                     claim["entry_id"], "--claim-token",
                     claim["claim_token"], "--now", T0)
        self.claim(p)
        self.claim(p)
        _, report = self.run_cli("report", "--ledger", self.ledger,
                                 "--now", T0)
        self.assertEqual(report["total_deliveries"], 3)
        self.assertEqual(report["duplicate_rate"]["denominator"], 3)
        self.assertEqual(report["duplicate_rate"]["duplicate_hits"], 2)

    def test_strict_json_duplicate_keys_and_nan_rejected(self):
        dup = self.dir / "dup.json"
        dup.write_text('{"id": "evt_58", "amount": 1, "amount": 2}',
                       encoding="utf-8")
        code, _ = self.claim(str(dup))
        self.assertEqual(code, 1)
        nan = self.dir / "nan.json"
        nan.write_text('{"id": "evt_59", "amount": NaN}', encoding="utf-8")
        code, _ = self.claim(str(nan))
        self.assertEqual(code, 1)

    def test_int_and_float_amounts_hash_the_same(self):
        first = self.payload({"id": "evt_60", "amount": 100}, "a.json")
        second = self.payload({"id": "evt_60", "amount": 100.0}, "b.json")
        self.claim(first)
        _, body = self.claim(second)
        self.assertEqual(body["decision"], "IN_PROGRESS")

    def test_int_key_and_string_key_are_distinct(self):
        int_p = self.payload({"id": 123}, "int.json")
        str_p = self.payload({"id": "123"}, "str.json")
        self.assertEqual(self.claim(int_p)[1]["decision"], "CLAIMED")
        self.assertEqual(self.claim(str_p)[1]["decision"], "CLAIMED")

    def test_concurrent_claims_exactly_one_wins(self):
        p = self.payload({"id": "evt_61"})
        procs = [subprocess.Popen(
            [sys.executable, str(SCRIPT), "claim", "--ledger",
             self.ledger, "--source", "billing", "--payload", p,
             "--key-field", "id", "--now", T0],
            stdout=subprocess.PIPE, text=True) for _ in range(12)]
        decisions = []
        for proc in procs:
            out, _ = proc.communicate()
            decisions.append(json.loads(out)["decision"])
        self.assertEqual(decisions.count("CLAIMED"), 1)
        self.assertEqual(decisions.count("IN_PROGRESS"), 11)

    def test_timestamped_signature_success_and_raw_warning(self):
        raw = b'{"id":"evt_62"}'
        path = self.dir / "raw.json"
        path.write_bytes(raw)
        stamp = 1767261600  # 2026-01-01T10:00:00Z
        signed = f"{stamp}.".encode() + raw
        sig = hmac.new(b"test-signing-secret", signed,
                       hashlib.sha256).hexdigest()
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", sig, "--secret-env", "WEBHOOK_SECRET",
            "--signed-format", "timestamp_dot_payload",
            "--timestamp", str(stamp), "--now", T0,
            env={"WEBHOOK_SECRET": "test-signing-secret"})
        self.assertEqual((code, body["decision"]), (0, "SIGNATURE_OK"))
        self.assertNotIn("warning", body)
        sig_raw = hmac.new(b"test-signing-secret", raw,
                           hashlib.sha256).hexdigest()
        code, body = self.run_cli(
            "verify-signature", "--payload", str(path),
            "--signature", sig_raw, "--secret-env", "WEBHOOK_SECRET",
            "--now", T0, env={"WEBHOOK_SECRET": "test-signing-secret"})
        self.assertEqual(body["decision"], "SIGNATURE_OK")
        self.assertIn("replayed", body["warning"])

    def test_claim_token_via_env(self):
        p = self.payload({"id": "evt_63"})
        _, claim = self.claim(p)
        code, body = self.run_cli(
            "complete", "--ledger", self.ledger, "--entry-id",
            claim["entry_id"], "--claim-token-env", "CLAIM_TOKEN",
            "--now", T0, env={"CLAIM_TOKEN": claim["claim_token"]})
        self.assertEqual((code, body["decision"]), (0, "COMPLETED"))


if __name__ == "__main__":
    unittest.main()
