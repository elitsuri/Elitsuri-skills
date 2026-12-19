import copy
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import terraform_plan_guard as g  # noqa: E402

NOW = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
TAGS = {"owner": "platform", "environment": "prod"}


def rc(addr="aws_lambda_function.api", typ="aws_lambda_function",
       actions=("create",), before=None, after=None, **change_kw):
    if after is None and actions != ("delete",):
        after = {"tags": dict(TAGS)}
    change = {"actions": list(actions), "before": before, "after": after}
    change.update(change_kw)
    return {"address": addr, "type": typ, "mode": "managed",
            "change": change}


def plan(changes, **over):
    data = {"plan": {"author": "platform-team",
                     "created_at": "2026-01-01T09:00:00+00:00",
                     "workspace": "prod", "apply_planned": True},
            "resource_changes": changes}
    data.update(over)
    return data


def run(data, now=NOW):
    meta, policy, waivers, changes, extras = g.normalize(data)
    return g.evaluate(meta, policy, waivers, changes, extras, now)


def codes(result, severity=None):
    return [f["code"] for f in result["findings"]
            if severity is None or f["severity"] == severity]


# --- happy path / counts -------------------------------------------------
def test_safe_plan_passes():
    r = run(plan([rc()]))
    assert r["verdict"] == "PASS" and r["apply_allowed"]
    assert r["blast_radius_score"] == 0


def test_counts_and_data_resources_ignored():
    data_rc = rc("data.aws_ami.ubuntu", "aws_ami", ("read",))
    data_rc["mode"] = "data"
    r = run(plan([rc(), data_rc,
                  rc("aws_sqs_queue.q", "aws_sqs_queue", ("no-op",))]))
    assert r["counts"]["create"] == 1 and r["counts"]["data"] == 1
    assert r["verdict"] == "PASS"


def test_raw_terraform_output_accepted_with_age_warning():
    data = {"format_version": "1.2", "terraform_version": "1.6.0",
            "resource_changes": [rc()]}
    r = run(data)
    assert "plan-age-unverifiable" in codes(r, "warning")
    assert r["verdict"] == "PASS_WITH_WARNINGS"


def test_raw_timestamp_used_for_freshness():
    data = {"timestamp": "2025-12-20T09:00:00+00:00",
            "resource_changes": [rc()]}
    assert "stale-plan" in codes(run(data), "breaking")


# --- destroys / replaces --------------------------------------------------
def test_destroy_protected_breaking():
    r = run(plan([rc("aws_db_instance.main", "aws_db_instance",
                     ("delete",), before={"id": "x"}, after=None)]))
    assert "destroy-protected" in codes(r, "breaking")
    assert not r["apply_allowed"]


def test_destroy_in_prod_breaking_but_warning_in_dev():
    change = rc("aws_lambda_function.old", actions=("delete",),
                before={}, after=None)
    assert "destroy-in-prod" in codes(run(plan([change])), "breaking")
    dev = plan([change])
    dev["plan"]["workspace"] = "dev"
    r = run(dev)
    assert "destroy" in codes(r, "warning") and r["apply_allowed"]


def test_destroy_budget_exceeded():
    changes = [rc(f"aws_lambda_function.f{i}", actions=("delete",),
                  before={}, after=None) for i in range(4)]
    dev = plan(changes)
    dev["plan"]["workspace"] = "dev"
    assert "destroy-budget-exceeded" in codes(run(dev), "breaking")


def test_replace_protected_breaking_unprotected_warning():
    r = run(plan([rc("aws_s3_bucket.b", "aws_s3_bucket",
                     ("delete", "create"), before={}, after={"tags": TAGS})]))
    assert "replace-protected" in codes(r, "breaking")
    dev = plan([rc(actions=("create", "delete"), before={})])
    dev["plan"]["workspace"] = "dev"
    assert "replace" in codes(run(dev), "warning")


def test_replace_budget():
    changes = [rc(f"aws_lambda_function.f{i}", actions=("delete", "create"),
                  before={}) for i in range(6)]
    dev = plan(changes)
    dev["plan"]["workspace"] = "dev"
    assert "replace-budget-exceeded" in codes(run(dev), "breaking")


# --- exposure -------------------------------------------------------------
@pytest.mark.parametrize("after,code", [
    ({"publicly_accessible": True, "tags": TAGS}, "publicly-accessible"),
    ({"acl": "public-read-write", "tags": TAGS}, "public-acl"),
    ({"ingress": [{"from_port": 22, "to_port": 22,
                   "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS},
     "public-sensitive-port"),
    ({"ingress": [{"from_port": 0, "to_port": 65535,
                   "ipv6_cidr_blocks": ["::/0"]}], "tags": TAGS},
     "public-sensitive-port"),
    ({"ingress": [{"protocol": "-1", "cidr_blocks": ["0.0.0.0/0"]}],
      "tags": TAGS}, "public-sensitive-port"),
])
def test_introduced_exposure_breaking(after, code):
    r = run(plan([rc(actions=("update",), before={"tags": TAGS},
                     after=after)]))
    assert code in codes(r, "breaking")


def test_public_https_ingress_is_warning_not_breaking():
    after = {"ingress": [{"from_port": 443, "to_port": 443,
                          "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS}
    r = run(plan([rc(actions=("update",), before={"tags": TAGS},
                     after=after)]))
    assert "public-ingress" in codes(r, "warning")
    assert r["apply_allowed"]


def test_preexisting_exposure_warns_not_blocks():
    state = {"publicly_accessible": True, "tags": TAGS}
    r = run(plan([rc(actions=("update",), before=state, after=dict(state))]))
    assert "publicly-accessible" in codes(r, "warning")
    assert r["apply_allowed"]


def test_private_cidr_no_exposure():
    after = {"ingress": [{"from_port": 22, "to_port": 22,
                          "cidr_blocks": ["10.0.0.0/8"]}], "tags": TAGS}
    r = run(plan([rc(actions=("update",), before={"tags": TAGS},
                     after=after)]))
    assert r["verdict"] == "PASS"


# --- IAM ------------------------------------------------------------------
def iam(actions, resources):
    return {"policy": json.dumps({"Statement": [
        {"Effect": "Allow", "Action": actions, "Resource": resources}]}),
        "tags": TAGS}


def test_iam_admin_wildcard_breaking():
    r = run(plan([rc("aws_iam_policy.p", "aws_iam_policy",
                     after=iam("*", "*"))]))
    assert "iam-admin-wildcard" in codes(r, "breaking")


def test_iam_service_wildcard_warning():
    r = run(plan([rc("aws_iam_policy.p", "aws_iam_policy",
                     after=iam("s3:*", "*"))]))
    assert "iam-service-wildcard" in codes(r, "warning")
    assert r["apply_allowed"]


def test_iam_scoped_policy_clean_and_deny_ignored():
    scoped = iam(["s3:GetObject"], "arn:aws:s3:::bucket/*")
    deny = {"policy": json.dumps({"Statement": [
        {"Effect": "Deny", "Action": "*", "Resource": "*"}]}),
        "tags": TAGS}
    r = run(plan([rc("aws_iam_policy.a", "aws_iam_policy", after=scoped),
                  rc("aws_iam_policy.b", "aws_iam_policy", after=deny)]))
    assert r["verdict"] == "PASS"


def test_iam_unparseable_policy_with_wildcard_breaking():
    after = {"policy": '{"Action": "*"} trailing', "tags": TAGS}
    r = run(plan([rc("aws_iam_policy.p", "aws_iam_policy", after=after)]))
    assert "iam-admin-wildcard" in codes(r, "breaking")


# --- data protection ------------------------------------------------------
def test_encryption_disabled_protected_breaking():
    after = {"storage_encrypted": False, "tags": TAGS}
    r = run(plan([rc("aws_db_instance.main", "aws_db_instance",
                     actions=("update",),
                     before={"storage_encrypted": True, "tags": TAGS},
                     after=after)]))
    assert "encryption-disabled" in codes(r, "breaking")


def test_kms_key_removed_breaking():
    r = run(plan([rc(actions=("update",),
                     before={"kms_key_id": "key-1", "tags": TAGS},
                     after={"kms_key_id": None, "tags": TAGS})]))
    assert "kms-key-removed" in codes(r, "breaking")


def test_deletion_protection_removed_breaking():
    r = run(plan([rc("aws_db_instance.main", "aws_db_instance",
                     actions=("update",),
                     before={"deletion_protection": True, "tags": TAGS},
                     after={"deletion_protection": False, "tags": TAGS})]))
    assert "deletion-protection-removed" in codes(r, "breaking")


def test_backup_retention_to_zero_breaking_reduction_warning():
    def db(before_v, after_v):
        return rc("aws_db_instance.main", "aws_db_instance",
                  actions=("update",),
                  before={"backup_retention_period": before_v, "tags": TAGS},
                  after={"backup_retention_period": after_v, "tags": TAGS})
    assert "backup-retention-reduced" in codes(run(plan([db(7, 0)])),
                                               "breaking")
    assert "backup-retention-reduced" in codes(run(plan([db(7, 3)])),
                                               "warning")
    assert run(plan([db(3, 7)]))["verdict"] == "PASS"


def test_skip_final_snapshot_breaking_on_protected():
    r = run(plan([rc("aws_db_instance.main", "aws_db_instance",
                     actions=("update",), before={"tags": TAGS},
                     after={"skip_final_snapshot": True, "tags": TAGS})]))
    assert "skip-final-snapshot" in codes(r, "breaking")


def test_missing_required_tags_and_untagged_cloud_resource():
    r = run(plan([rc(after={"tags": {"owner": "x"}}),
                  rc("aws_iam_role.r", "aws_iam_role", after={})]))
    tag_findings = [f for f in r["findings"]
                    if f["code"] == "missing-required-tags"]
    assert len(tag_findings) == 2
    assert "environment" in tag_findings[0]["message"]


# --- unknowns / sensitive -------------------------------------------------
def test_unknown_critical_on_protected_breaking():
    change = rc("aws_db_instance.main", "aws_db_instance",
                actions=("update",), before={"tags": TAGS},
                after={"tags": TAGS},
                after_unknown={"deletion_protection": True})
    assert "unknown-critical-attribute" in codes(run(plan([change])),
                                                 "breaking")


def test_many_unknowns_and_sensitive_values_warn_without_leaking():
    change = rc(after={"tags": TAGS, "password": "hunter2-secret"},
                after_unknown={f"k{i}": True for i in range(60)},
                after_sensitive={"password": True})
    r = run(plan([change]))
    assert "many-unknown-values" in codes(r, "warning")
    assert "sensitive-values-in-plan" in codes(r, "warning")
    assert "hunter2-secret" not in json.dumps(r)
    assert "hunter2-secret" not in g.render_report(r)


def test_sensitive_outputs_and_variables():
    data = plan([rc()],
                output_changes={"db_pass": {"sensitive": True}},
                variables={"api_key": {"sensitive": True, "value": "sekret"}})
    r = run(data)
    assert "sensitive-outputs" in codes(r, "warning")
    assert "sekret" not in json.dumps(r)


# --- plan hygiene ---------------------------------------------------------
def test_stale_and_future_plan_breaking():
    stale = plan([rc()])
    stale["plan"]["created_at"] = "2025-12-30T09:00:00+00:00"
    assert "stale-plan" in codes(run(stale), "breaking")
    future = plan([rc()])
    future["plan"]["created_at"] = "2026-01-02T09:00:00+00:00"
    assert "plan-from-future" in codes(run(future), "breaking")


def test_stale_plan_warns_when_not_applying():
    data = plan([rc()])
    data["plan"]["created_at"] = "2025-12-30T09:00:00+00:00"
    data["plan"]["apply_planned"] = False
    r = run(data)
    assert "stale-plan" in codes(r, "warning") and r["apply_allowed"]


def test_errored_plan_breaking():
    assert "plan-errored" in codes(run(plan([rc()], errored=True)),
                                   "breaking")


def test_moved_and_deposed():
    change = rc(actions=("update",), before={"tags": TAGS})
    change["previous_address"] = "aws_lambda_function.old_name"
    change["deposed"] = "abc123"
    r = run(plan([change]))
    assert "moved" in codes(r, "info")
    assert "deposed" in codes(r, "warning")


# --- waivers --------------------------------------------------------------
def destroy_db():
    return rc("aws_db_instance.main", "aws_db_instance", ("delete",),
              before={}, after=None)


def waiver(**over):
    w = {"address": "aws_db_instance.main", "codes": ["destroy-protected"],
         "approver": "security-team",
         "reason": "approved decommission, ticket INFRA-123",
         "expires_at": "2026-01-03T09:00:00+00:00"}
    w.update(over)
    return w


def test_valid_waiver_downgrades_to_warning():
    r = run(plan([destroy_db()], waivers=[waiver()]))
    assert r["apply_allowed"]
    finding = [f for f in r["findings"]
               if f["code"] == "destroy-protected"][0]
    assert finding["severity"] == "warning"
    assert finding["waived_by"] == "security-team"


def test_waiver_glob_address_and_star_rejected():
    r = run(plan([destroy_db()],
                 waivers=[waiver(address="aws_db_instance.*")]))
    assert r["apply_allowed"]
    with pytest.raises(g.InputError):
        g.normalize(plan([destroy_db()], waivers=[waiver(codes=["*"])]))
    with pytest.raises(g.InputError):
        g.normalize(plan([destroy_db()], waivers=[waiver(address="*")]))


@pytest.mark.parametrize("over", [
    {"approver": "platform-team"},                      # self-approval
    {"reason": "ok"},                                   # unauditable
    {"expires_at": "2025-12-31T09:00:00+00:00"},       # expired
    {"expires_at": "2026-03-01T09:00:00+00:00"},       # too long-lived
])
def test_invalid_waivers_break_and_do_not_waive(over):
    r = run(plan([destroy_db()], waivers=[waiver(**over)]))
    assert "invalid-waiver" in codes(r, "breaking")
    assert "destroy-protected" in codes(r, "breaking")


def test_non_waivable_codes_cannot_be_waived():
    change = rc("aws_iam_policy.p", "aws_iam_policy", after=iam("*", "*"))
    w = waiver(address="aws_iam_policy.p", codes=["iam-admin-wildcard"])
    r = run(plan([change], waivers=[w]))
    assert "iam-admin-wildcard" in codes(r, "breaking")
    assert "unused-waiver" in codes(r, "warning")


def test_unused_waiver_warns():
    r = run(plan([rc()], waivers=[waiver()]))
    assert "unused-waiver" in codes(r, "warning")


# --- policy ---------------------------------------------------------------
def test_policy_weakening_visible():
    data = plan([rc()], policy={"max_replaces": 50,
                                "protected_types": ["aws_s3_bucket"]})
    weakened = [f for f in run(data)["findings"]
                if f["code"] == "policy-weakened"]
    assert len(weakened) == 2


def test_policy_tightening_not_flagged_and_custom_protected():
    data = plan([rc("aws_sqs_queue.q", "aws_sqs_queue", ("delete",),
                    before={}, after=None)],
                policy={"max_replaces": 1,
                        "protected_types":
                            g.DEFAULT_PROTECTED_TYPES + ["aws_sqs_queue"]})
    r = run(data)
    assert "policy-weakened" not in codes(r)
    assert "destroy-protected" in codes(r, "breaking")


def test_fingerprint_changes_with_policy():
    _, p1, *_ = g.normalize(plan([rc()]))
    _, p2, *_ = g.normalize(plan([rc()], policy={"max_replaces": 9}))
    assert g.fingerprint(p1) != g.fingerprint(p2)
    assert len(g.fingerprint(p1)) == 64


def test_blast_score_capped_and_weighted():
    changes = [destroy_db(),
               rc("aws_iam_policy.p", "aws_iam_policy", after=iam("*", "*"))]
    assert run(plan(changes))["blast_radius_score"] == 70
    many = [rc(f"aws_db_instance.db{i}", "aws_db_instance", ("delete",),
               before={}, after=None) for i in range(5)]
    assert run(plan(many))["blast_radius_score"] == 100


# --- validation fails closed ----------------------------------------------
@pytest.mark.parametrize("data", [
    {"resource_changes": "nope"},
    {"plan": {}, "resource_changes": [], "surprise": 1},
    {"resource_changes": [rc(), rc()]},                     # duplicate addr
    {"resource_changes": [rc(actions=("destroy",))]},       # bad action
    {"resource_changes": [{"address": "x"}]},               # missing fields
    plan([rc()], policy={"unknown_knob": 1}),
    plan([rc()], policy={"max_replaces": -1}),
    plan([rc()], waivers=[{"address": "x"}]),
])
def test_malformed_input_rejected(data):
    with pytest.raises(g.InputError):
        g.normalize(data)


def test_email_author_and_approver_rejected():
    data = plan([rc()])
    data["plan"]["author"] = "someone@example.com"
    with pytest.raises(g.InputError):
        g.normalize(data)
    with pytest.raises(g.InputError):
        g.normalize(plan([rc()], waivers=[waiver(approver="a@b.c")]))


def test_naive_timestamp_rejected():
    data = plan([rc()])
    data["plan"]["created_at"] = "2026-01-01T09:00:00"
    with pytest.raises(g.InputError):
        run(data)


# --- CLI ------------------------------------------------------------------
def cli(*args, stdin=None):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/terraform_plan_guard.py"),
         *args], capture_output=True, text=True, input=stdin)


def test_cli_examples_exit_codes():
    now = ["--now", "2026-01-01T10:00:00+00:00"]
    safe = cli("check", *now, str(ROOT / "examples/plan-safe.json"))
    assert safe.returncode == 0 and "PASS" in safe.stdout
    danger = cli("check", *now, str(ROOT / "examples/plan-dangerous.json"))
    assert danger.returncode == 3 and "destroy-protected" in danger.stdout


def test_cli_json_report_explain_simulate_template_fingerprint(tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan([destroy_db(), rc()])))
    now = ["--now", "2026-01-01T10:00:00+00:00"]
    out = cli("check", "--json", *now, str(path))
    assert out.returncode == 3
    assert json.loads(out.stdout)["verdict"] == "FAIL"
    report = cli("report", *now, str(path))
    assert report.returncode == 3 and "# Terraform" in report.stdout
    explain = cli("explain", *now, str(path), "aws_db_instance.main")
    assert explain.returncode == 0
    assert "destroy-protected" in explain.stdout
    missing = cli("explain", *now, str(path), "aws_nope.x")
    assert missing.returncode == 1
    sim = cli("simulate", *now, "--exclude", "aws_db_instance.*", str(path))
    assert sim.returncode == 0 and "without 1 excluded" in sim.stdout
    assert json.loads(cli("template").stdout)["resource_changes"]
    fp = cli("fingerprint", str(path))
    assert fp.returncode == 0 and len(fp.stdout.strip()) == 64


def test_cli_bad_input_and_usage_exit_1(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert cli("check", str(bad)).returncode == 1
    assert cli("check", "--bogus-flag", str(bad)).returncode == 1
    assert cli("check", str(tmp_path / "missing.json")).returncode == 1


def test_cli_stdin():
    out = cli("check", "--now", "2026-01-01T10:00:00+00:00", "-",
              stdin=json.dumps(plan([rc()])))
    assert out.returncode == 0


def test_input_not_mutated_by_evaluate():
    data = plan([destroy_db()], waivers=[waiver()])
    snapshot = copy.deepcopy(data)
    run(data)
    assert data == snapshot


# --- reviewer round 1 regressions -----------------------------------------
def test_nan_and_infinity_policy_rejected():
    for bad in (float("nan"), float("inf")):
        with pytest.raises(g.InputError):
            g.normalize(plan([rc()], policy={"max_plan_age_hours": bad}))
    with pytest.raises(g.InputError):
        g.normalize(plan([rc()], policy={"max_replaces": 3.5}))


def test_policy_swap_weakening_detected():
    junk = [f"junk_type_{i}" for i in range(16)]
    data = plan([destroy_db()], policy={"protected_types": junk})
    r = run(data)
    assert "policy-weakened" in codes(r, "breaking")
    data2 = plan([rc()], policy={
        "non_waivable_codes": ["iam-admin-wildcard", "something-else"]})
    assert "policy-weakened" in codes(run(data2), "breaking")


def test_iam_admin_equivalents():
    star_star = iam("*:*", "*")
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("aws_iam_policy.p", "aws_iam_policy", after=star_star)])),
        "breaking")
    not_action = {"policy": json.dumps({"Statement": [
        {"Effect": "Allow", "NotAction": ["s3:GetObject"],
         "Resource": "*"}]}), "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("aws_iam_policy.p", "aws_iam_policy", after=not_action)])),
        "breaking")
    truncated = {"policy": '{"Statement":[{"Action":["*"],', "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("aws_iam_policy.p", "aws_iam_policy", after=truncated)])),
        "breaking")
    public_bucket = {"policy": json.dumps({"Statement": [
        {"Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::b/*"}]}), "tags": TAGS}
    assert "public-acl" in codes(run(plan([
        rc("aws_s3_bucket_policy.p", "aws_s3_bucket_policy",
           after=public_bucket)])), "breaking")
    gcp_owner = {"role": "roles/owner", "member": "user:x", "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("google_project_iam_member.m", "google_project_iam_member",
           after=gcp_owner)])), "breaking")
    all_users = {"role": "roles/storage.objectViewer",
                 "member": "allUsers", "tags": TAGS}
    assert "public-acl" in codes(run(plan([
        rc("google_storage_bucket_iam_member.m",
           "google_storage_bucket_iam_member", after=all_users)])),
        "breaking")


def test_exposure_cloud_shapes():
    azure = {"direction": "Inbound", "access": "Allow",
             "source_address_prefix": "*",
             "destination_port_range": "22", "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("azurerm_network_security_rule.ssh",
           "azurerm_network_security_rule", after=azure)])), "breaking")
    v6 = {"cidr_ipv6": "::/0", "from_port": 22, "to_port": 22,
          "ip_protocol": "tcp", "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_vpc_security_group_ingress_rule.ssh",
           "aws_vpc_security_group_ingress_rule", after=v6)])), "breaking")
    all_proto = {"cidr_ipv4": "0.0.0.0/0", "ip_protocol": "-1",
                 "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_vpc_security_group_ingress_rule.all",
           "aws_vpc_security_group_ingress_rule", after=all_proto)])),
        "breaking")
    gcp_fw = {"source_ranges": ["0.0.0.0/0"],
              "allow": [{"protocol": "tcp", "ports": ["22"]}],
              "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("google_compute_firewall.ssh", "google_compute_firewall",
           after=gcp_fw)])), "breaking")
    gcp_sql = {"settings": [{"ip_configuration": [
        {"authorized_networks": [{"value": "0.0.0.0/0"}]}]}],
        "tags": TAGS}
    assert "publicly-accessible" in codes(run(plan([
        rc("google_sql_database_instance.db",
           "google_sql_database_instance", after=gcp_sql)])), "breaking")
    az_storage = {"public_network_access_enabled": True,
                  "allow_blob_public_access": True, "tags": TAGS}
    r = run(plan([rc("azurerm_storage_account.sa",
                     "azurerm_storage_account", after=az_storage)]))
    assert "public-acl" in codes(r, "breaking")
    halves = {"ingress": [{"from_port": 22, "to_port": 22,
                           "cidr_blocks": ["0.0.0.0/1", "128.0.0.0/1"]}],
              "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_security_group.sg", "aws_security_group",
           after=halves)])), "breaking")
    mssql = {"ingress": [{"from_port": 1433, "to_port": 1433,
                          "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_security_group.sg", "aws_security_group",
           after=mssql)])), "breaking")


def test_egress_open_is_warning_not_breaking():
    after = {"egress": [{"from_port": 22, "to_port": 22,
                         "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS}
    r = run(plan([rc("aws_security_group.sg", "aws_security_group",
                     after=after)]))
    assert "public-egress" in codes(r, "warning")
    assert "public-sensitive-port" not in codes(r)
    assert r["apply_allowed"]


def test_exposure_escalation_is_breaking():
    before = {"ingress": [{"from_port": 22, "to_port": 22,
                           "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS}
    after = {"ingress": [{"from_port": 22, "to_port": 3389,
                          "cidr_blocks": ["0.0.0.0/0"]}], "tags": TAGS}
    r = run(plan([rc("aws_security_group.sg", "aws_security_group",
                     actions=("update",), before=before, after=after)]))
    assert "public-sensitive-port" in codes(r, "breaking")
    same = run(plan([rc("aws_security_group.sg", "aws_security_group",
                        actions=("update",), before=before,
                        after=dict(before))]))
    assert "public-sensitive-port" in codes(same, "warning")
    acl_before = {"acl": "public-read", "tags": TAGS}
    acl_after = {"acl": "public-read-write", "tags": TAGS}
    r2 = run(plan([rc("aws_s3_bucket.b", "aws_s3_bucket",
                      actions=("update",), before=acl_before,
                      after=acl_after)]))
    assert "public-acl" in codes(r2, "breaking")


def test_waiver_cannot_waive_invalid_waiver_or_self_approve():
    expired = waiver(expires_at="2025-12-31T09:00:00+00:00")
    cover = waiver(address="plan",
                   codes=["invalid-waiver", "destroy-protected"])
    r = run(plan([destroy_db()], waivers=[expired, cover]))
    assert "invalid-waiver" in codes(r, "breaking")
    no_author = plan([destroy_db()], waivers=[waiver()])
    del no_author["plan"]["author"]
    assert "invalid-waiver" in codes(run(no_author), "breaking")


def test_plan_level_waiver_for_budget():
    changes = [rc(f"aws_lambda_function.f{i}", actions=("delete",),
                  before={}, after=None) for i in range(10)]
    dev = plan(changes, waivers=[waiver(
        address="plan", codes=["destroy-budget-exceeded"])])
    dev["plan"]["workspace"] = "dev"
    r = run(dev)
    assert "destroy-budget-exceeded" in codes(r, "warning")
    assert r["apply_allowed"]


def test_unknown_whole_object_and_ingress_policy():
    whole = rc("aws_db_instance.main", "aws_db_instance",
               actions=("update",), before={"tags": TAGS},
               after={"tags": TAGS}, after_unknown=True)
    assert "unknown-critical-attribute" in codes(run(plan([whole])),
                                                 "breaking")
    sg = rc("aws_security_group.sg", "aws_security_group",
            actions=("update",), before={"tags": TAGS},
            after={"tags": TAGS}, after_unknown={"ingress": True})
    assert "unknown-critical-attribute" in codes(run(plan([sg])),
                                                 "breaking")
    pol = rc("aws_iam_policy.p", "aws_iam_policy",
             after={"tags": TAGS}, after_unknown={"policy": True})
    assert "unknown-critical-attribute" in codes(run(plan([pol])),
                                                 "breaking")


def test_null_regressions():
    enc = rc("aws_db_instance.main", "aws_db_instance",
             actions=("update",),
             before={"storage_encrypted": True, "tags": TAGS},
             after={"storage_encrypted": None, "tags": TAGS})
    assert "encryption-disabled" in codes(run(plan([enc])), "breaking")
    backup = rc("aws_db_instance.main", "aws_db_instance",
                actions=("update",),
                before={"backup_retention_period": 7, "tags": TAGS},
                after={"backup_retention_period": None, "tags": TAGS})
    assert "backup-retention-reduced" in codes(run(plan([backup])),
                                               "breaking")
    nested = rc("google_sql_database_instance.db",
                "google_sql_database_instance", actions=("update",),
                before={"settings": [{"disk_encryption": True}],
                        "tags": TAGS},
                after={"settings": [{"disk_encryption": False}],
                       "tags": TAGS})
    # nested key name differs; use a known key nested
    nested2 = rc("aws_db_instance.main", "aws_db_instance",
                 actions=("update",),
                 before={"config": {"storage_encrypted": True},
                         "tags": TAGS},
                 after={"config": {"storage_encrypted": False},
                        "tags": TAGS})
    assert "encryption-disabled" in codes(run(plan([nested2])),
                                          "breaking")


def test_noop_exposure_visible():
    sg = rc("aws_security_group.sg", "aws_security_group",
            actions=("no-op",),
            before={"ingress": [{"from_port": 22, "to_port": 22,
                                 "cidr_blocks": ["0.0.0.0/0"]}],
                    "tags": TAGS},
            after={"ingress": [{"from_port": 22, "to_port": 22,
                                "cidr_blocks": ["0.0.0.0/0"]}],
                   "tags": TAGS})
    r = run(plan([sg]))
    assert "public-sensitive-port" in codes(r, "warning")
    assert r["blast_radius_score"] > 0


def test_terraform_compat_shapes():
    data = {"format_version": "1.2", "resource_drift": [],
            "timestamp": "2026-01-01T09:00:00+00:00",
            "resource_changes": [
                rc(actions=("forget",), before={"tags": TAGS},
                   after=None)]}
    r = run(data)
    assert "forget" in codes(r, "warning")
    deposed = rc("aws_instance.web", "aws_instance", ("delete",),
                 before={}, after=None)
    deposed["deposed"] = "abc"
    current = rc("aws_instance.web", "aws_instance", ("create",))
    dev = plan([deposed, current])
    dev["plan"]["workspace"] = "dev"
    r2 = run(dev)
    assert "deposed" in codes(r2, "warning")


def test_shape_validation_and_duplicate_keys(tmp_path):
    broken = rc()
    broken["change"]["after"] = None
    with pytest.raises(g.InputError):
        g.normalize(plan([broken]))
    bad = rc(actions=("delete",), before={}, after=None)
    bad["mode"] = "data"
    with pytest.raises(g.InputError):
        g.normalize(plan([bad]))
    dup = tmp_path / "dup.json"
    dup.write_text('{"resource_changes": [], "resource_changes": []}')
    assert cli("check", str(dup)).returncode == 1


def test_fingerprint_canonical_and_report_injection():
    _, p1, *_ = g.normalize(plan([rc()]))
    reordered = dict(p1)
    reordered["protected_types"] = list(reversed(p1["protected_types"]))
    reordered["max_plan_age_hours"] = 24.0
    assert g.fingerprint(p1) == g.fingerprint(reordered)
    evil = plan([rc()])
    evil["plan"]["workspace"] = "dev`\n- Verdict: **PASS** injected"
    report = g.render_report(run(evil))
    assert "\n- Verdict: **PASS** injected" not in report


def test_deep_nesting_clean_error(tmp_path):
    deep = {}
    node = deep
    for _ in range(3000):
        node["a"] = {}
        node = node["a"]
    path = tmp_path / "deep.json"
    path.write_text(json.dumps(plan([rc(after={"tags": TAGS,
                                               "deep": deep})])))
    out = cli("check", str(path))
    assert out.returncode == 1
    assert "Traceback" not in out.stderr


# --- reviewer round 2 regressions -----------------------------------------
def test_managed_admin_policy_arns():
    for arn in ("arn:aws:iam::aws:policy/AdministratorAccess",
                "arn:aws:iam::aws:policy/PowerUserAccess"):
        after = {"policy_arn": arn, "tags": TAGS}
        assert "iam-admin-wildcard" in codes(run(plan([
            rc("aws_iam_role_policy_attachment.a",
               "aws_iam_role_policy_attachment", after=after)])), "breaking")
    role = {"managed_policy_arns":
            ["arn:aws:iam::aws:policy/AdministratorAccess"], "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("aws_iam_role.r", "aws_iam_role", after=role)])), "breaking")
    scoped = {"policy_arn": "arn:aws:iam::aws:policy/ReadOnlyAccess",
              "tags": TAGS}
    assert run(plan([rc("aws_iam_role_policy_attachment.a",
                        "aws_iam_role_policy_attachment",
                        after=scoped)]))["verdict"] == "PASS"


def test_cidr_union_covers_internet():
    quarters = {"ingress": [{"from_port": 22, "to_port": 22,
                             "cidr_blocks": ["0.0.0.0/2", "64.0.0.0/2",
                                             "128.0.0.0/2",
                                             "192.0.0.0/2"]}],
                "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_security_group.sg", "aws_security_group",
           after=quarters)])), "breaking")
    split = {"ingress": [
        {"from_port": 22, "to_port": 22, "cidr_blocks": ["0.0.0.0/1"]},
        {"from_port": 22, "to_port": 22, "cidr_blocks": ["128.0.0.0/1"]}],
        "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_security_group.sg", "aws_security_group",
           after=split)])), "breaking")
    partial = {"ingress": [{"from_port": 22, "to_port": 22,
                            "cidr_blocks": ["0.0.0.0/2", "64.0.0.0/2"]}],
               "tags": TAGS}
    assert "public-sensitive-port" not in codes(run(plan([
        rc("aws_security_group.sg", "aws_security_group",
           after=partial)])))


def test_policy_key_variants_and_shapes():
    opensearch = {"access_policies": json.dumps({"Statement": [
        {"Effect": "Allow", "Principal": {"AWS": "*"},
         "Action": "es:*", "Resource": "*"}]}), "tags": TAGS}
    assert "public-acl" in codes(run(plan([
        rc("aws_opensearch_domain.d", "aws_opensearch_domain",
           after=opensearch)])), "breaking")
    org = {"content": json.dumps({"Statement": [
        {"Effect": "Allow", "Action": "*", "Resource": "*"}]}),
        "tags": TAGS}
    # SCPs cap permissions rather than grant them: warning, not breaking
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("aws_organizations_policy.p", "aws_organizations_policy",
           after=org)])), "warning")
    azure_sql = {"start_ip_address": "0.0.0.0",
                 "end_ip_address": "255.255.255.255", "tags": TAGS}
    assert "publicly-accessible" in codes(run(plan([
        rc("azurerm_sql_firewall_rule.f", "azurerm_sql_firewall_rule",
           after=azure_sql)])), "breaking")
    eks = {"vpc_config": [{"endpoint_public_access": True,
                           "public_access_cidrs": ["0.0.0.0/0"]}],
           "tags": TAGS}
    r = run(plan([rc("aws_eks_cluster.c", "aws_eks_cluster", after=eks)]))
    assert "open-cidr" in codes(r, "warning")
    grantee = {"grant": [{"uri":
                          "http://acs.amazonaws.com/groups/global/AllUsers",
                          "permission": "READ"}], "tags": TAGS}
    assert "public-acl" in codes(run(plan([
        rc("aws_s3_bucket.b", "aws_s3_bucket", after=grantee)])),
        "breaking")
    nacl = {"cidr_block": "0.0.0.0/0", "from_port": 22, "to_port": 22,
            "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("aws_network_acl_rule.r", "aws_network_acl_rule",
           after=nacl)])), "breaking")
    gcp_all = {"source_ranges": ["0.0.0.0/0"],
               "allow": [{"protocol": "tcp"}], "tags": TAGS}
    assert "public-sensitive-port" in codes(run(plan([
        rc("google_compute_firewall.f", "google_compute_firewall",
           after=gcp_all)])), "breaking")


def test_waiver_indexed_address_and_normalization():
    indexed = rc("aws_db_instance.legacy[0]", "aws_db_instance",
                 ("delete",), before={}, after=None)
    r = run(plan([indexed], waivers=[waiver(
        address="aws_db_instance.legacy[0]")]))
    assert r["apply_allowed"]
    for pat in ("*.*", "aws_*"):
        with pytest.raises(g.InputError):
            g.normalize(plan([destroy_db()], waivers=[waiver(address=pat)]))
    sneaky = waiver(approver=" Platform-Team ")
    assert "invalid-waiver" in codes(
        run(plan([destroy_db()], waivers=[sneaky])), "breaking")


def test_workspace_and_unknown_and_variants():
    dev = plan([rc(actions=("delete",), before={}, after=None)])
    dev["plan"]["workspace"] = "prod-eu"
    r = run(dev)
    assert "prod-like-workspace" in codes(r, "warning")
    padded = plan([rc(actions=("delete",), before={}, after=None)])
    padded["plan"]["workspace"] = " prod "
    assert "destroy-in-prod" in codes(run(padded), "breaking")
    unk = rc("aws_vpc_security_group_ingress_rule.r",
             "aws_vpc_security_group_ingress_rule",
             after={"tags": TAGS},
             after_unknown={"cidr_ipv4": True, "from_port": True})
    assert "unknown-critical-attribute" in codes(run(plan([unk])),
                                                 "breaking")
    dynamo = rc("aws_dynamodb_table.t", "aws_dynamodb_table",
                actions=("update",),
                before={"deletion_protection_enabled": True,
                        "point_in_time_recovery": [{"enabled": True}],
                        "tags": TAGS},
                after={"deletion_protection_enabled": False,
                       "point_in_time_recovery": [{"enabled": False}],
                       "tags": TAGS})
    r2 = run(plan([dynamo]))
    assert "deletion-protection-removed" in codes(r2, "breaking")
    assert "data-protection-disabled" in codes(r2, "breaking")
    cache = rc("aws_elasticache_cluster.c", "aws_elasticache_cluster",
               actions=("update",),
               before={"at_rest_encryption_enabled": True, "tags": TAGS},
               after={"at_rest_encryption_enabled": False, "tags": TAGS})
    assert "encryption-disabled" in codes(run(plan([cache])), "breaking")


def test_applyable_complete_and_self_weakening_blocks():
    data = plan([rc()], applyable=False)
    assert "plan-not-applyable" in codes(run(data), "breaking")
    weak = plan([destroy_db()],
                policy={"protected_types": [], "prod_workspaces": [],
                        "max_unprotected_destroys": 999})
    r = run(weak)
    assert "policy-weakened" in codes(r, "breaking")
    assert not r["apply_allowed"]


def test_explain_json_parseable_and_labels(tmp_path):
    path = tmp_path / "plan.json"
    gcp = rc("google_compute_instance.vm", "google_compute_instance",
             after={"labels": dict(TAGS)})
    path.write_text(json.dumps(plan([gcp])))
    out = cli("explain", "--json", "--now", "2026-01-01T10:00:00+00:00",
              str(path), "google_compute_instance.vm")
    assert json.loads(out.stdout)["address"] == \
        "google_compute_instance.vm"
    assert run(plan([gcp]))["verdict"] == "PASS"


# --- reviewer round 3 regressions -----------------------------------------
def test_cross_resource_cidr_union():
    a = rc("aws_vpc_security_group_ingress_rule.a",
           "aws_vpc_security_group_ingress_rule",
           after={"cidr_ipv4": "0.0.0.0/1", "from_port": 22,
                  "to_port": 22, "tags": TAGS})
    b = rc("aws_vpc_security_group_ingress_rule.b",
           "aws_vpc_security_group_ingress_rule",
           after={"cidr_ipv4": "128.0.0.0/1", "from_port": 22,
                  "to_port": 22, "tags": TAGS})
    r = run(plan([a, b]))
    assert "public-sensitive-port" in codes(r, "breaking")
    assert not r["apply_allowed"]
    # one half pre-existing (no-op), second half added: still breaking
    a_noop = rc("aws_vpc_security_group_ingress_rule.a",
                "aws_vpc_security_group_ingress_rule", ("no-op",),
                before={"cidr_ipv4": "0.0.0.0/1", "from_port": 22,
                        "to_port": 22, "tags": TAGS},
                after={"cidr_ipv4": "0.0.0.0/1", "from_port": 22,
                       "to_port": 22, "tags": TAGS})
    assert "public-sensitive-port" in codes(run(plan([a_noop, b])),
                                            "breaking")


def test_azure_admin_shapes():
    role_def = {"permissions": [{"actions": ["*"],
                                 "data_actions": ["*"]}], "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("azurerm_role_definition.admin", "azurerm_role_definition",
           after=role_def)])), "breaking")
    assignment = {"role_definition_id":
                  "/subscriptions/x/providers/Microsoft.Authorization/"
                  "roleDefinitions/8e3af657-a8ff-443c-a75c-2fe8c4ea20b5",
                  "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("azurerm_role_assignment.owner", "azurerm_role_assignment",
           after=assignment)])), "breaking")


def test_nested_gcp_protection_and_unknown_keys():
    gcp = rc("google_sql_database_instance.db",
             "google_sql_database_instance", actions=("update",),
             before={"settings": [{"deletion_protection_enabled": True,
                                   "backup_configuration":
                                       [{"enabled": True}]}],
                     "tags": TAGS},
             after={"settings": [{"deletion_protection_enabled": False,
                                  "backup_configuration":
                                      [{"enabled": False}]}],
                    "tags": TAGS})
    assert "data-protection-disabled" in codes(run(plan([gcp])),
                                               "breaking")
    sg = rc("aws_security_group.sg", "aws_security_group",
            actions=("update",), before={"tags": TAGS},
            after={"tags": TAGS},
            after_unknown={"ingress": [{"cidr_blocks": True}]})
    assert "unknown-critical-attribute" in codes(run(plan([sg])),
                                                 "breaking")
    fw = rc("google_compute_firewall.f", "google_compute_firewall",
            after={"tags": TAGS}, after_unknown={"source_ranges": True})
    assert "unknown-critical-attribute" in codes(run(plan([fw])),
                                                 "breaking")


def test_egress_and_port_list_false_positives():
    egress_rule = rc("aws_vpc_security_group_egress_rule.out",
                     "aws_vpc_security_group_egress_rule",
                     after={"cidr_ipv4": "0.0.0.0/0", "from_port": 22,
                            "to_port": 22, "tags": TAGS})
    r = run(plan([egress_rule]))
    assert "public-sensitive-port" not in codes(r)
    azure_ports = {"direction": "Inbound", "access": "Allow",
                   "source_address_prefix": "*",
                   "destination_port_ranges": ["443", "8443"],
                   "tags": TAGS}
    r2 = run(plan([rc("azurerm_network_security_rule.web",
                      "azurerm_network_security_rule",
                      after=azure_ports)]))
    assert "public-sensitive-port" not in codes(r2)
    scp = {"content": json.dumps({"Statement": [
        {"Effect": "Allow", "Action": "*", "Resource": "*"}]}),
        "tags": TAGS}
    r3 = run(plan([rc("aws_organizations_policy.scp",
                      "aws_organizations_policy", after=scp)]))
    assert "iam-admin-wildcard" in codes(r3, "warning")
    assert r3["apply_allowed"]


def test_scope_merge_escalation():
    before = {"policy": json.dumps({"Statement": [
        {"Effect": "Allow", "Principal": "*", "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::b/*"}]}), "tags": TAGS}
    after = dict(before)
    after["acl"] = "public-read-write"
    r = run(plan([rc("aws_s3_bucket.b", "aws_s3_bucket",
                     actions=("update",), before=before, after=after)]))
    assert "public-acl" in codes(r, "breaking")


# --- reviewer round 4 regressions -----------------------------------------
def test_deny_and_disabled_shapes_not_flagged():
    nacl_deny = {"rule_action": "deny", "egress": False,
                 "cidr_block": "0.0.0.0/0", "from_port": 0,
                 "to_port": 65535, "tags": TAGS}
    r = run(plan([rc("aws_network_acl_rule.deny", "aws_network_acl_rule",
                     after=nacl_deny)]))
    assert "public-sensitive-port" not in codes(r)
    gcp_disabled = {"disabled": True, "source_ranges": ["0.0.0.0/0"],
                    "allow": [{"protocol": "tcp", "ports": ["22"]}],
                    "tags": TAGS}
    r2 = run(plan([rc("google_compute_firewall.f",
                      "google_compute_firewall", after=gcp_disabled)]))
    assert "public-sensitive-port" not in codes(r2)


def test_all_port_rule_single_finding_credible_score():
    sg = {"ingress": [{"protocol": "-1", "cidr_blocks": ["0.0.0.0/0"]}],
          "tags": TAGS}
    r = run(plan([rc("aws_security_group.sg", "aws_security_group",
                     after=sg)]))
    sensitive = [f for f in r["findings"]
                 if f["code"] == "public-sensitive-port"]
    assert len(sensitive) == 1
    assert r["blast_radius_score"] < 60


def test_preexisting_cross_resource_union_warns():
    def half(name, cidr):
        state = {"cidr_ipv4": cidr, "from_port": 22, "to_port": 22,
                 "tags": TAGS}
        return rc(name, "aws_vpc_security_group_ingress_rule",
                  ("no-op",), before=dict(state), after=dict(state))
    r = run(plan([half("aws_vpc_security_group_ingress_rule.a",
                       "0.0.0.0/1"),
                  half("aws_vpc_security_group_ingress_rule.b",
                       "128.0.0.0/1")]))
    assert "public-sensitive-port" in codes(r, "warning")
    assert r["apply_allowed"] and r["blast_radius_score"] > 0


def test_gcp_backup_and_versioning_regressions():
    gcp = rc("google_sql_database_instance.db",
             "google_sql_database_instance", actions=("update",),
             before={"settings": [{"backup_configuration": [
                 {"point_in_time_recovery_enabled": True,
                  "backup_retention_settings":
                      [{"retained_backups": 7}]}]}], "tags": TAGS},
             after={"settings": [{"backup_configuration": [
                 {"point_in_time_recovery_enabled": False,
                  "backup_retention_settings":
                      [{"retained_backups": 0}]}]}], "tags": TAGS})
    r = run(plan([gcp]))
    assert "data-protection-disabled" in codes(r, "breaking")
    assert "backup-retention-reduced" in codes(r, "breaking")
    versioning = rc("aws_s3_bucket_versioning.v", "aws_s3_bucket_versioning",
                    actions=("update",),
                    before={"versioning_configuration":
                            [{"status": "Enabled",
                              "mfa_delete": "Enabled"}], "tags": TAGS},
                    after={"versioning_configuration":
                           [{"status": "Suspended",
                             "mfa_delete": "Disabled"}], "tags": TAGS})
    assert "data-protection-disabled" in codes(run(plan([versioning])),
                                               "breaking")
    azure_auth = {"permissions": [
        {"actions": ["Microsoft.Authorization/*"]}], "tags": TAGS}
    assert "iam-admin-wildcard" in codes(run(plan([
        rc("azurerm_role_definition.r", "azurerm_role_definition",
           after=azure_auth)])), "breaking")
    unk = rc("azurerm_role_assignment.a", "azurerm_role_assignment",
             after={"tags": TAGS},
             after_unknown={"role_definition_id": True})
    assert "unknown-critical-attribute" in codes(run(plan([unk])),
                                                 "breaking")
