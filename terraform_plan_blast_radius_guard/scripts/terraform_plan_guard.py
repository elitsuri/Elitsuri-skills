#!/usr/bin/env python3
"""Terraform Plan Blast-Radius Guard.

Offline, read-only gate over `terraform show -json` plan output (raw, or
wrapped with plan metadata, policy and waivers). It never runs Terraform,
never touches state, never prints attribute values, and never writes files.
Exit codes: 0 PASS, 2 PASS_WITH_WARNINGS, 3 FAIL, 1 bad input / usage.
"""
import argparse
import fnmatch
import hashlib
import ipaddress
import json
import math
import re
import sys
from datetime import datetime, timezone

MAX_INPUT_BYTES = 50 * 1024 * 1024
SENSITIVE_PORTS = {22, 445, 1433, 1521, 2049, 2181, 2375, 2376, 2379,
                   3306, 3389, 5432, 5900, 5985, 5986, 6379, 6443, 8200,
                   9092, 9200, 10250, 11211, 27017}
DEFAULT_PROTECTED_TYPES = [
    "aws_db_instance", "aws_rds_cluster", "aws_dynamodb_table",
    "aws_s3_bucket", "aws_kms_key", "aws_eks_cluster",
    "aws_elasticache_cluster", "aws_redshift_cluster",
    "google_sql_database_instance", "google_container_cluster",
    "google_storage_bucket", "google_kms_crypto_key",
    "azurerm_sql_server", "azurerm_cosmosdb_account",
    "azurerm_storage_account", "kubernetes_namespace",
]
DEFAULT_POLICY = {
    "max_unprotected_destroys": 3,
    "max_replaces": 5,
    "max_plan_age_hours": 24,
    "max_waiver_days": 7,
    "max_unknown_values": 50,
    "required_tags": ["owner", "environment"],
    "prod_workspaces": ["prod", "production"],
    "protected_types": list(DEFAULT_PROTECTED_TYPES),
    "non_waivable_codes": ["iam-admin-wildcard", "public-sensitive-port"],
}
# Knobs where a larger value is weaker; lists where a shorter list is weaker.
WEAKENED_IF_LARGER = ["max_unprotected_destroys", "max_replaces",
                      "max_plan_age_hours", "max_waiver_days",
                      "max_unknown_values"]
WEAKENED_IF_SHORTER = ["required_tags", "prod_workspaces",
                       "protected_types", "non_waivable_codes"]
VALID_ACTIONS = {("no-op",), ("create",), ("read",), ("update",),
                 ("delete",), ("delete", "create"), ("create", "delete"),
                 ("forget",)}
WRAPPER_KEYS = {"plan", "policy", "waivers", "resource_changes",
                "output_changes", "variables", "format_version",
                "terraform_version", "timestamp", "errored"}
RAW_KEYS = WRAPPER_KEYS | {"planned_values", "prior_state", "configuration",
                           "relevant_attributes", "checks", "applyable",
                           "complete", "resource_drift"}
PLAN_KEYS = {"author", "created_at", "workspace", "apply_planned"}
ENCRYPTION_KEYS = {"encrypted", "storage_encrypted", "encryption_enabled",
                   "enable_encryption", "encrypted_at_rest",
                   "at_rest_encryption_enabled"}
CRITICAL_UNKNOWN_KEYS = ENCRYPTION_KEYS | {
    "deletion_protection", "publicly_accessible", "acl", "ingress",
    "policy", "backup_retention_period", "kms_key_id", "cidr_ipv4",
    "cidr_ipv6", "from_port", "to_port", "member", "members", "role",
    "authorized_networks", "public_access_cidrs", "endpoint_public_access",
    "policy_arn", "managed_policy_arns", "start_ip_address",
    "end_ip_address", "cidr_blocks", "cidr_block", "source_ranges",
    "security_rule", "source_address_prefix", "source_address_prefixes",
    "destination_port_range", "destination_port_ranges", "allow",
    "role_definition_id", "role_definition_name",
    "deletion_protection_enabled", "assume_role_policy",
    "backup_configuration", "allow_blob_public_access",
    "public_network_access_enabled"}


class InputError(Exception):
    pass


def parse_time(value, field):
    if not isinstance(value, str):
        raise InputError(f"{field} must be an ISO timestamp string")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise InputError(f"{field} is not a valid ISO timestamp")
    if dt.tzinfo is None:
        raise InputError(f"{field} must carry a timezone")
    return dt


def load_input(path):
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    else:
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_INPUT_BYTES + 1)
        except OSError as exc:
            raise InputError(f"cannot read input: {exc.strerror or exc}")
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError("input exceeds 50 MB cap")
    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise InputError(f"duplicate JSON key: {k}")
            obj[k] = v
        return obj
    try:
        def no_const(name):
            raise InputError(f"non-finite JSON constant: {name}")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=no_dupes,
                          parse_constant=no_const)
    except InputError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InputError(f"input is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise InputError("input must be a JSON object")
    return data


def normalize(data):
    """Return (plan_meta, policy, waivers, resource_changes, extras)."""
    unknown = set(data) - RAW_KEYS
    if unknown:
        raise InputError(f"unknown top-level keys: {sorted(unknown)}")
    if "resource_changes" not in data:
        raise InputError("resource_changes is required "
                         "(run: terraform show -json plan.tfplan)")
    changes = data["resource_changes"]
    if not isinstance(changes, list):
        raise InputError("resource_changes must be a list")
    plan = data.get("plan") or {}
    if not isinstance(plan, dict) or set(plan) - PLAN_KEYS:
        raise InputError(f"plan may only contain {sorted(PLAN_KEYS)}")
    meta = {
        "author": plan.get("author"),
        "workspace": plan.get("workspace", "default"),
        "apply_planned": plan.get("apply_planned", True),
        "created_at": plan.get("created_at") or data.get("timestamp"),
        "wrapped": "plan" in data,
    }
    if meta["author"] is not None and not isinstance(meta["author"], str):
        raise InputError("plan.author must be a string")
    if meta["author"] and "@" in meta["author"]:
        raise InputError("plan.author must be a team alias, not an email")
    if not isinstance(meta["workspace"], str) or not meta["workspace"]:
        raise InputError("plan.workspace must be a non-empty string")
    if not isinstance(meta["apply_planned"], bool):
        raise InputError("plan.apply_planned must be a boolean")
    policy = dict(DEFAULT_POLICY)
    raw_policy = data.get("policy") or {}
    if not isinstance(raw_policy, dict):
        raise InputError("policy must be an object")
    for key, value in raw_policy.items():
        if key not in DEFAULT_POLICY:
            raise InputError(f"unknown policy key: {key}")
        default = DEFAULT_POLICY[key]
        if isinstance(default, list):
            if not isinstance(value, list) or not all(
                    isinstance(v, str) and v for v in value):
                raise InputError(f"policy.{key} must be a list of strings")
            policy[key] = list(value)
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value < 0:
                raise InputError(f"policy.{key} must be a finite "
                                 "non-negative number")
            if key in ("max_unprotected_destroys", "max_replaces",
                       "max_unknown_values") and int(value) != value:
                raise InputError(f"policy.{key} must be an integer")
            policy[key] = value
    waivers = data.get("waivers") or []
    if not isinstance(waivers, list):
        raise InputError("waivers must be a list")
    for w in waivers:
        if not isinstance(w, dict) or set(w) - {
                "address", "codes", "approver", "reason", "expires_at"}:
            raise InputError("each waiver needs address/codes/approver/"
                             "reason/expires_at only")
        for field in ("address", "approver", "reason", "expires_at"):
            if not isinstance(w.get(field), str) or not w[field]:
                raise InputError(f"waiver.{field} must be a non-empty string")
        if "@" in w["approver"]:
            raise InputError("waiver.approver must be a team alias, not an email")
        if not isinstance(w.get("codes"), list) or not w["codes"] or not all(
                isinstance(c, str) and c for c in w["codes"]):
            raise InputError("waiver.codes must be a non-empty list of strings")
        if "*" in w["codes"]:
            raise InputError("waiver.codes must name explicit codes, not '*'")
        addr_pat = w["address"].strip()
        first_segment = addr_pat.split(".")[0].split("[")[0]
        if addr_pat != "plan" and ("." not in addr_pat or
                                   not first_segment.replace("_", "")
                                   .isalnum()):
            raise InputError("waiver.address must start with a literal "
                             "resource type and contain a dot, or be "
                             "'plan'")
        parse_time(w["expires_at"], "waiver.expires_at")
    seen = set()
    for rc in changes:
        validate_change(rc)
        key = (rc["address"], str(rc.get("deposed") or ""))
        if key in seen:
            raise InputError(f"duplicate resource address: {rc['address']}")
        seen.add(key)
    fv = data.get("format_version")
    if fv is not None and not (isinstance(fv, str) and
                               fv.split(".")[0] == "1"):
        raise InputError(f"unsupported format_version: {fv!r}")
    for flag in ("applyable", "complete", "errored"):
        if flag in data and not isinstance(data[flag], bool):
            raise InputError(f"{flag} must be a boolean")
    extras = {
        "errored": bool(data.get("errored")),
        "applyable": data.get("applyable", True),
        "complete": data.get("complete", True),
        "output_changes": data.get("output_changes") or {},
        "variables": data.get("variables") or {},
    }
    if not isinstance(extras["output_changes"], dict) or \
            not isinstance(extras["variables"], dict):
        raise InputError("output_changes/variables must be objects")
    return meta, policy, waivers, changes, extras


def validate_change(rc):
    if not isinstance(rc, dict):
        raise InputError("each resource_change must be an object")
    for field in ("address", "type", "change"):
        if field not in rc:
            raise InputError(f"resource_change missing {field}")
    if not isinstance(rc["address"], str) or not rc["address"]:
        raise InputError("resource_change.address must be a non-empty string")
    if not isinstance(rc["type"], str) or not rc["type"]:
        raise InputError("resource_change.type must be a non-empty string")
    if rc.get("mode", "managed") not in ("managed", "data"):
        raise InputError("resource_change.mode must be managed or data")
    change = rc["change"]
    if not isinstance(change, dict):
        raise InputError("resource_change.change must be an object")
    actions = change.get("actions")
    if not isinstance(actions, list) or tuple(actions) not in VALID_ACTIONS:
        raise InputError(f"invalid actions for {rc['address']}: {actions!r}")
    for field in ("before", "after"):
        if change.get(field) is not None and \
                not isinstance(change[field], dict):
            raise InputError(f"change.{field} must be an object or null")
    for field in ("after_unknown", "before_sensitive", "after_sensitive"):
        if field in change and change[field] is not None and \
                not isinstance(change[field], (dict, list, bool)):
            raise InputError(f"change.{field} has an unexpected shape")
    kind = action_kind(actions)
    if kind in ("create", "update", "replace") and \
            not isinstance(change.get("after"), dict):
        raise InputError(f"{rc['address']}: {kind} needs an after object")
    if rc.get("mode", "managed") == "data" and kind not in ("read", "no-op"):
        raise InputError(f"{rc['address']}: data resources cannot {kind}")


def action_kind(actions):
    t = tuple(actions)
    if t in (("delete", "create"), ("create", "delete")):
        return "replace"
    return t[0]


def walk(node, path=""):
    """Yield (key, value, path) for every dict entry, recursively."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value, f"{path}.{key}" if path else key
            yield from walk(value, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from walk(item, f"{path}[{i}]")


def count_true_leaves(node):
    if node is True:
        return 1
    if isinstance(node, dict):
        return sum(count_true_leaves(v) for v in node.values())
    if isinstance(node, list):
        return sum(count_true_leaves(v) for v in node)
    return 0


def true_leaf_keys(node, path=""):
    keys = set()
    if node is True:
        keys.add(path.rsplit(".", 1)[-1].split("[")[0])
    elif isinstance(node, dict):
        for k, v in node.items():
            keys |= true_leaf_keys(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            keys |= true_leaf_keys(v, f"{path}[{i}]")
    return keys


OPEN_CIDRS = {"0.0.0.0/0", "::/0"}
HALF_INTERNET = [{"0.0.0.0/1", "128.0.0.0/1"}, {"::/1", "8000::/1"}]
CIDR_KEYS = ("cidr_blocks", "cidr_block", "cidr_ipv4", "cidr_ipv6",
             "ipv6_cidr_blocks", "source_ranges", "allowed_cidrs",
             "public_access_cidrs", "source_address_prefix",
             "source_address_prefixes")
ADMIN_POLICY_ARNS = ("AdministratorAccess", "PowerUserAccess",
                     "IAMFullAccess")


def _cidrs_of(node):
    cidrs = []
    for k in CIDR_KEYS:
        v = node.get(k)
        cidrs += v if isinstance(v, list) else ([v] if v else [])
    return [c for c in cidrs if isinstance(c, str)]


def _covers_internet(cidrs):
    for version, full in ((4, "0.0.0.0/0"), (6, "::/0")):
        nets = []
        for c in cidrs:
            try:
                net = ipaddress.ip_network(c, strict=False)
            except ValueError:
                continue
            if net.version == version:
                nets.append(net)
        if nets and list(ipaddress.collapse_addresses(nets)) == \
                [ipaddress.ip_network(full)]:
            return True
    return bool(OPEN_CIDRS & set(cidrs))


def _is_open(cidrs):
    return bool(OPEN_CIDRS & set(cidrs)) or any(
        half <= set(cidrs) for half in HALF_INTERNET) or \
        "*" in cidrs or "Internet" in cidrs


def _port_spans(node):
    lo, hi = node.get("from_port"), node.get("to_port")
    if isinstance(lo, int) and isinstance(hi, int):
        return [(0, 65535) if lo == 0 and hi == 0 else (lo, hi)]
    for key in ("destination_port_range", "destination_port_ranges",
                "ports"):
        v = node.get(key)
        values = v if isinstance(v, list) else ([v] if v is not None else [])
        spans = []
        for item in values:
            if isinstance(item, int):
                spans.append((item, item))
            elif isinstance(item, str):
                if item == "*":
                    spans.append((0, 65535))
                elif "-" in item:
                    a, _, b = item.partition("-")
                    if a.isdigit() and b.isdigit():
                        spans.append((int(a), int(b)))
                elif item.isdigit():
                    spans.append((int(item), int(item)))
        if spans:
            return spans
    return []


def _port_span(node):
    spans = _port_spans(node)
    return spans[0] if spans else None


def scan_exposure(state, rtype=""):
    """Map exposure code -> scope signatures present in one state.

    Signatures make the pre-existing downgrade scope-aware: opening an
    additional sensitive port is a new signature, not covered by an
    older one.
    """
    found = {}

    def add(code, sig=""):
        found.setdefault(code, set()).add(sig)

    if not isinstance(state, dict):
        return found
    for key, value, _ in walk(state):
        lk = key.lower()
        if lk == "publicly_accessible" and value is True:
            add("publicly-accessible")
        elif lk == "acl" and isinstance(value, str) and \
                value in ("public-read", "public-read-write"):
            add("public-acl", value)
        elif lk == "block_public_acls" and value is False:
            add("public-acls-unblocked")
        elif lk == "associate_public_ip_address" and value is True:
            add("public-ip")
        elif lk == "allow_blob_public_access" and value is True:
            add("public-acl", "allow_blob_public_access")
        elif lk == "public_network_access_enabled" and value is True:
            add("public-network-access")
        elif lk in ("member", "members"):
            members = value if isinstance(value, list) else [value]
            for m in members:
                if m in ("allUsers", "allAuthenticatedUsers"):
                    add("public-acl", str(m))
        elif lk in ("role", "role_definition_name") and \
                isinstance(value, str) and value in (
                    "roles/owner", "roles/editor", "Owner", "Contributor",
                    "User Access Administrator"):
            add("iam-admin-wildcard", value)
        elif lk in CIDR_KEYS:
            cidrs = value if isinstance(value, list) else [value]
            if _is_open([c for c in cidrs if isinstance(c, str)]):
                add("open-cidr")
        elif lk == "authorized_networks" and isinstance(value, list):
            nets = [net.get("value") for net in value
                    if isinstance(net, dict)]
            if _covers_internet([n for n in nets if isinstance(n, str)]):
                add("publicly-accessible", "authorized_networks")
        elif lk in ("policy_arn", "managed_policy_arns"):
            arns = value if isinstance(value, list) else [value]
            for arn in arns:
                if isinstance(arn, str) and any(
                        arn.endswith("/" + name) or arn.endswith(":" + name)
                        for name in ADMIN_POLICY_ARNS):
                    add("iam-admin-wildcard", arn.rsplit("/", 1)[-1])
        elif lk == "uri" and isinstance(value, str) and \
                ("AllUsers" in value or "AuthenticatedUsers" in value):
            add("public-acl", "grantee-uri")
        elif lk == "endpoint_public_access" and value is True:
            add("public-network-access", "endpoint_public_access")
        elif lk == "role_definition_id" and isinstance(value, str):
            for guid, name in (
                    ("8e3af657-a8ff-443c-a75c-2fe8c4ea20b5", "Owner"),
                    ("b24988ac-6180-42a0-ab88-20f7382dd24c", "Contributor"),
                    ("18d7d88d-d35e-4fb5-a5c3-7773c20a72d9",
                     "User Access Administrator")):
                if guid in value.lower():
                    add("iam-admin-wildcard", name)
        elif lk in ("actions", "data_actions") and isinstance(value, list) \
                and any(isinstance(a, str) and (
                    a == "*" or a == "Microsoft.Authorization/*" or
                    a.endswith("/roleAssignments/write") or
                    a.endswith("/roleDefinitions/write"))
                    for a in value):
            add("iam-admin-wildcard", "azure-role-definition")
        elif lk == "principal" and value == "*":
            add("public-acl", "lambda-principal-star")
        elif lk == "authorization_type" and value == "NONE":
            add("public-acl", "function-url-none")

    def visit(node, direction="ingress"):
        if isinstance(node, dict):
            local_dir = direction
            if node.get("egress") is True:
                local_dir = "egress"
            dtype = str(node.get("type", "")).lower()
            if dtype in ("ingress", "egress"):
                local_dir = dtype
            az_dir = str(node.get("direction", "")).lower()
            if az_dir in ("inbound", "outbound"):
                local_dir = "ingress" if az_dir == "inbound" else "egress"
            access = str(node.get("access", "Allow")).lower()
            if str(node.get("rule_action", "")).lower() == "deny" or \
                    node.get("disabled") is True:
                access = "deny"
            if node.get("endpoint_public_access") is True and \
                    _is_open(_cidrs_of(node)):
                add("publicly-accessible", "eks-endpoint")
            if node.get("start_ip_address") == "0.0.0.0" and \
                    node.get("end_ip_address") == "255.255.255.255":
                add("publicly-accessible", "full-ip-range")
            cidrs_here = _cidrs_of(node)
            proto_here = str(node.get("protocol",
                                      node.get("ip_protocol", ""))).lower()
            spans_here = _port_spans(node)
            if proto_here in ("-1", "all", "*"):
                spans_here = [(0, 65535)]
            if cidrs_here and spans_here and local_dir == "ingress" \
                    and access != "deny":
                for span_here in spans_here:
                    ingress_entries.append((span_here, cidrs_here))
            if _is_open(cidrs_here) and access != "deny":
                if spans_here:
                    for lo, hi in spans_here:
                        sensitive = sorted(p for p in SENSITIVE_PORTS
                                           if lo <= p <= hi)
                        if local_dir == "egress":
                            add("public-egress", f"{lo}-{hi}")
                        elif sensitive:
                            for port in sensitive:
                                add("public-sensitive-port", str(port))
                        else:
                            add("public-ingress", f"{lo}-{hi}")
                elif local_dir == "ingress":
                    add("public-ingress", "unspecified-ports")
            for k, v in node.items():
                visit(v, "egress" if k.lower() == "egress" else
                      "ingress" if k.lower() == "ingress" else local_dir)
        elif isinstance(node, list):
            for v in node:
                visit(v, direction)
    ingress_entries = []
    visit(state, "egress" if "egress" in rtype else "ingress")
    # CIDR union across rules: several partial ranges can jointly cover
    # the whole internet for a sensitive port.
    for port in sorted(SENSITIVE_PORTS):
        nets = []
        for (lo, hi), cidrs in ingress_entries:
            if lo <= port <= hi:
                nets += cidrs
        if nets and _covers_internet(nets):
            add("public-sensitive-port", str(port))

    def visit_gcp(node):
        if isinstance(node, dict):
            if _is_open(_cidrs_of(node)) and isinstance(
                    node.get("allow"), list) and not node.get("deny") \
                    and node.get("disabled") is not True:
                for block in node["allow"]:
                    if isinstance(block, dict):
                        spans = _port_spans(block)
                        if str(block.get("protocol", "")).lower() in \
                                ("all", "tcp", "udp") and not spans:
                            spans = [(0, 65535)]
                        for lo, hi in spans:
                            sensitive = sorted(
                                p for p in SENSITIVE_PORTS if lo <= p <= hi)
                            if sensitive:
                                for port in sensitive:
                                    add("public-sensitive-port", str(port))
                            else:
                                add("public-ingress", f"{lo}-{hi}")
            for v in node.values():
                visit_gcp(v)
        elif isinstance(node, list):
            for v in node:
                visit_gcp(v)
    visit_gcp(state)
    return found


def collect_ingress(state, rtype=""):
    entries = []

    def visit(node, direction):
        if isinstance(node, dict):
            local = direction
            if node.get("egress") is True:
                local = "egress"
            dtype = str(node.get("type", "")).lower()
            if dtype in ("ingress", "egress"):
                local = dtype
            az = str(node.get("direction", "")).lower()
            if az in ("inbound", "outbound"):
                local = "ingress" if az == "inbound" else "egress"
            access = str(node.get("access", "Allow")).lower()
            if str(node.get("rule_action", "")).lower() == "deny" or \
                    node.get("disabled") is True:
                access = "deny"
            cidrs = _cidrs_of(node)
            proto = str(node.get("protocol",
                                 node.get("ip_protocol", ""))).lower()
            spans = _port_spans(node)
            if proto in ("-1", "all", "*"):
                spans = [(0, 65535)]
            if cidrs and spans and local == "ingress" and access != "deny":
                for span in spans:
                    entries.append((span, cidrs))
            if cidrs and isinstance(node.get("allow"), list) \
                    and not node.get("deny") \
                    and node.get("disabled") is not True:
                for block in node["allow"]:
                    if isinstance(block, dict):
                        bspans = _port_spans(block)
                        if str(block.get("protocol", "")).lower() in \
                                ("all", "tcp", "udp") and not bspans:
                            bspans = [(0, 65535)]
                        for span in bspans:
                            entries.append((span, cidrs))
            for k, v in node.items():
                visit(v, "egress" if k.lower() == "egress" else
                      "ingress" if k.lower() == "ingress" else local)
        elif isinstance(node, list):
            for v in node:
                visit(v, direction)
    visit(state, "egress" if "egress" in rtype else "ingress")
    return entries


def scan_iam(state):
    """Map IAM code -> signatures, from policy JSON strings anywhere."""
    found = {}

    def add(code, sig=""):
        found.setdefault(code, set()).add(sig)

    if not isinstance(state, dict):
        return found
    for key, value, _ in walk(state):
        if not isinstance(value, str):
            continue
        if "polic" not in key.lower() and '"Statement"' not in value:
            continue
        try:
            doc = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            if re.search(r'"(?:Action|NotAction)"\s*:\s*(\[\s*)?"\*"',
                         value) or re.search(
                             r'"Action"\s*:\s*"\*:\*"', value):
                add("iam-admin-wildcard", "unparseable")
            elif '"Principal"' in value and '"*"' in value:
                add("public-acl", "principal-star-unparseable")
            continue
        if not isinstance(doc, dict):
            continue
        statements = doc.get("Statement") or []
        if isinstance(statements, dict):
            statements = [statements]
        for stmt in statements:
            if not isinstance(stmt, dict) or \
                    str(stmt.get("Effect", "Allow")).lower() != "allow":
                continue
            principal = stmt.get("Principal")
            principals = []
            if isinstance(principal, str):
                principals = [principal]
            elif isinstance(principal, dict):
                for v in principal.values():
                    principals += v if isinstance(v, list) else [v]
            if "*" in principals:
                add("public-acl", "principal-star")
            if "NotAction" in stmt:
                add("iam-admin-wildcard", "notaction")
                continue
            actions = stmt.get("Action") or []
            actions = actions if isinstance(actions, list) else [actions]
            resources = stmt.get("Resource") or []
            resources = resources if isinstance(resources, list) else [resources]
            actions = [a for a in actions if isinstance(a, str)]
            if "*" in actions or "*:*" in actions:
                add("iam-admin-wildcard", "action-star")
            elif any(a.split(":")[0] in ("iam", "organizations", "account")
                     and a.endswith(":*") for a in actions) \
                    and "*" in resources:
                add("iam-admin-wildcard", "privilege-service-wildcard")
            elif any(a.endswith(":*") for a in actions) and "*" in resources:
                add("iam-service-wildcard",
                    ",".join(sorted(a for a in actions
                                    if a.endswith(":*"))))
            elif "*" in resources and any(
                    re.search(r":(Delete|Terminate|Put|Create|Update)",
                              a) for a in actions):
                add("iam-write-wildcard-resource")
    return found


def top_value(state, keys):
    if not isinstance(state, dict):
        return None, False
    for k in keys:
        if k in state:
            return state[k], True
    return None, False


class Finding:
    def __init__(self, severity, code, address, message, sigs=None):
        self.severity, self.code = severity, code
        self.address, self.message = address, message
        self.sigs = set(sigs or [])
        self.waived_by = None

    def as_dict(self):
        d = {"severity": self.severity, "code": self.code,
             "address": self.address, "message": self.message}
        if self.waived_by:
            d["waived_by"] = self.waived_by
        return d


def evaluate(meta, policy, waivers, changes, extras, now):
    findings = []
    protected = set(policy["protected_types"])
    workspace_norm = meta["workspace"].strip().lower()
    is_prod = workspace_norm in {
        w.strip().lower() for w in policy["prod_workspaces"]}
    if not is_prod and "prod" in workspace_norm:
        findings.append(Finding(
            "warning", "prod-like-workspace", None,
            f"Workspace '{meta['workspace']}' looks like production but "
            "is not in policy.prod_workspaces; destroys are not getting "
            "production treatment."))
    counts = {"create": 0, "update": 0, "delete": 0, "replace": 0,
              "no-op": 0, "read": 0, "data": 0, "forget": 0}
    destroys = replaces = unknown_total = sensitive_total = 0

    if extras.get("applyable") is False or extras.get("complete") is False:
        findings.append(Finding("breaking", "plan-not-applyable", None,
                                "Terraform marks this plan not applyable "
                                "or incomplete; never apply it."))
    if extras["errored"]:
        findings.append(Finding("breaking", "plan-errored", None,
                                "Terraform reported this plan as errored; "
                                "never apply an errored plan."))
    # Freshness: an old plan applied to moved state is a classic incident.
    if meta["created_at"]:
        created = parse_time(meta["created_at"], "plan.created_at")
        age_h = (now - created).total_seconds() / 3600
        if age_h < 0:
            findings.append(Finding("breaking", "plan-from-future", None,
                                    "Plan timestamp is in the future."))
        elif age_h > policy["max_plan_age_hours"]:
            sev = "breaking" if meta["apply_planned"] else "warning"
            findings.append(Finding(
                sev, "stale-plan", None,
                f"Plan is {age_h:.1f}h old (limit "
                f"{policy['max_plan_age_hours']}h); re-plan before applying."))
    elif meta["apply_planned"]:
        findings.append(Finding(
            "warning", "plan-age-unverifiable", None,
            "No plan timestamp; freshness cannot be verified. Wrap the "
            "export with plan.created_at to enforce the age limit."))

    for rc in changes:
        addr, rtype = rc["address"], rc["type"]
        change = rc["change"]
        kind = action_kind(change["actions"])
        if rc.get("mode", "managed") == "data":
            counts["data"] += 1
            continue
        counts[kind] += 1
        before, after = change.get("before"), change.get("after")
        addr_type = addr.split("[")[0].rsplit(".", 2)[-2] \
            if "." in addr else rtype
        if addr_type != rtype and not addr.startswith("data."):
            findings.append(Finding(
                "warning", "type-address-mismatch", addr,
                f"Address implies type {addr_type} but type field says "
                f"{rtype}; treating the stricter reading as protected."))
        is_protected = rtype in protected or addr_type in protected
        if rc.get("previous_address"):
            findings.append(Finding("info", "moved", addr,
                                    "Resource moved from a previous address; "
                                    "verify the move is intentional."))
        if rc.get("deposed"):
            findings.append(Finding("warning", "deposed", addr,
                                    "Deposed instance present; a previous "
                                    "replace left an object behind."))
        if kind == "delete":
            destroys += 1
            if is_protected:
                findings.append(Finding(
                    "breaking", "destroy-protected", addr,
                    f"Destroys protected type {rtype}."))
            elif is_prod:
                findings.append(Finding(
                    "breaking", "destroy-in-prod", addr,
                    f"Destroys {rtype} in a production workspace."))
            else:
                findings.append(Finding(
                    "warning", "destroy", addr, f"Destroys {rtype}."))
        if kind == "replace":
            replaces += 1
            sev = "breaking" if (is_protected or is_prod) else "warning"
            findings.append(Finding(
                sev, "replace-protected" if is_protected else "replace",
                addr, f"Replaces {rtype} (destroy + create); check for "
                      "data loss and downtime."))
        if kind == "forget":
            findings.append(Finding(
                "breaking" if (is_protected or is_prod) else "warning",
                "forget", addr,
                f"Removes {rtype} from state without destroying it; "
                "the real resource keeps running unmanaged."))
        if kind in ("create", "update", "replace") and isinstance(after, dict):
            check_state_changes(findings, addr, rtype, before, after,
                                is_protected, policy)
        if kind == "no-op" and isinstance(after, dict):
            for code in sorted(set(scan_exposure(after)) |
                               set(scan_iam(after))):
                findings.append(Finding(
                    "warning", code, addr,
                    f"Pre-existing {code.replace('-', ' ')} on unchanged "
                    f"{rtype}; visible debt, not blocking this plan."))
        unknown = count_true_leaves(change.get("after_unknown"))
        unknown_total += unknown
        if change.get("after_unknown") is True and \
                kind in ("create", "update", "replace"):
            findings.append(Finding(
                "breaking", "unknown-critical-attribute", addr,
                "Entire after-state is unknown until apply; the gate "
                "cannot verify anything about this resource."))
        elif unknown and kind in ("create", "update", "replace"):
            crit = true_leaf_keys(change.get("after_unknown")) & \
                CRITICAL_UNKNOWN_KEYS
            if crit:
                findings.append(Finding(
                    "breaking", "unknown-critical-attribute", addr,
                    "Unknown-after-apply critical attributes: "
                    f"{sorted(crit)}. The gate cannot verify them; "
                    "split the apply or pin the values."))
        sensitive_total += count_true_leaves(change.get("after_sensitive"))

    # Cross-resource CIDR union: split rules (one resource per rule is
    # the modern style) can jointly cover the internet per port.
    def plan_ingress(which):
        entries = []
        for rc in changes:
            if rc.get("mode", "managed") == "data":
                continue
            state = rc["change"].get(which)
            if isinstance(state, dict):
                entries += collect_ingress(state, rc["type"])
        return entries
    before_entries = plan_ingress("before")
    after_entries = plan_ingress("after")
    for port in sorted(SENSITIVE_PORTS):
        def nets_for(entries):
            nets = []
            for (lo, hi), cidrs in entries:
                if lo <= port <= hi:
                    nets += cidrs
            return nets
        if _covers_internet(nets_for(after_entries)) and \
                _covers_internet(nets_for(before_entries)):
            findings.append(Finding(
                "warning", "public-sensitive-port", None,
                f"Pre-existing public sensitive port ({port}) via "
                "CIDR ranges across multiple resources that jointly "
                "cover the internet; visible debt, not blocking.",
                sigs={str(port)}))
        elif _covers_internet(nets_for(after_entries)):
            already = any(f.code == "public-sensitive-port" and
                          f.severity == "breaking" and
                          str(port) in f.sigs for f in findings)
            if not already:
                findings.append(Finding(
                    "breaking", "public-sensitive-port", None,
                    f"Introduces public sensitive port ({port}) via "
                    "CIDR ranges across multiple resources that jointly "
                    "cover the internet."))
    unprotected_destroys = sum(
        1 for f in findings if f.code == "destroy")
    if unprotected_destroys > policy["max_unprotected_destroys"]:
        findings.append(Finding(
            "breaking", "destroy-budget-exceeded", None,
            f"{unprotected_destroys} unprotected destroys exceed the "
            f"budget of {policy['max_unprotected_destroys']}."))
    if replaces > policy["max_replaces"]:
        findings.append(Finding(
            "breaking", "replace-budget-exceeded", None,
            f"{replaces} replaces exceed the budget of "
            f"{policy['max_replaces']}."))
    if unknown_total > policy["max_unknown_values"]:
        findings.append(Finding(
            "warning", "many-unknown-values", None,
            f"{unknown_total} values are unknown until apply (limit "
            f"{policy['max_unknown_values']}); the reviewed plan is not "
            "the applied plan."))
    if sensitive_total:
        findings.append(Finding(
            "warning", "sensitive-values-in-plan", None,
            f"{sensitive_total} sensitive attribute(s) in this plan file; "
            "treat the file as a secret and never commit it."))
    sensitive_outputs = sum(
        1 for v in extras["output_changes"].values()
        if isinstance(v, dict) and v.get("sensitive"))
    if sensitive_outputs:
        findings.append(Finding(
            "warning", "sensitive-outputs", None,
            f"{sensitive_outputs} sensitive output(s) change in this plan."))
    sensitive_vars = sum(
        1 for v in extras["variables"].values()
        if isinstance(v, dict) and v.get("sensitive"))
    if sensitive_vars:
        findings.append(Finding(
            "info", "sensitive-variables", None,
            f"{sensitive_vars} sensitive variable(s) present (values "
            "never printed by this tool)."))

    weaken_sev = "breaking" if meta["apply_planned"] else "warning"
    for key in WEAKENED_IF_LARGER:
        if policy[key] > DEFAULT_POLICY[key]:
            findings.append(Finding(
                weaken_sev, "policy-weakened", None,
                f"policy.{key}={policy[key]} is weaker than the shipped "
                f"default {DEFAULT_POLICY[key]}."))
    for key in WEAKENED_IF_SHORTER:
        if set(DEFAULT_POLICY[key]) - set(policy[key]):
            findings.append(Finding(
                weaken_sev, "policy-weakened", None,
                f"policy.{key} drops shipped entries: "
                f"{sorted(set(DEFAULT_POLICY[key]) - set(policy[key]))}."))

    apply_waivers(findings, waivers, meta, policy, now)
    score = blast_score(findings)
    breaking = [f for f in findings if f.severity == "breaking"]
    warnings = [f for f in findings if f.severity == "warning"]
    verdict = "FAIL" if breaking else (
        "PASS_WITH_WARNINGS" if warnings else "PASS")
    return {
        "verdict": verdict,
        "apply_allowed": not breaking,
        "blast_radius_score": score,
        "workspace": meta["workspace"],
        "is_production_workspace": is_prod,
        "counts": counts,
        "destroys": destroys, "replaces": replaces,
        "unknown_values": unknown_total,
        "findings": [f.as_dict() for f in findings],
    }


def check_state_changes(findings, addr, rtype, before, after,
                        is_protected, policy):
    before = before if isinstance(before, dict) else {}
    # Exposure / IAM, scope-aware: a signature (port, ACL value, role)
    # not present in before is introduced/escalated; identical scope
    # already present is a warning so old debt stays visible.
    def merged(state):
        out = {}
        for src in (scan_exposure(state, rtype), scan_iam(state)):
            for code, sigs in src.items():
                out.setdefault(code, set()).update(sigs)
        return out
    after_map, before_map = merged(after), merged(before)
    for code in sorted(after_map):
        new_sigs = after_map[code] - before_map.get(code, set())
        if code in ("public-sensitive-port", "iam-admin-wildcard",
                    "publicly-accessible", "public-acl"):
            sev = "breaking" if new_sigs else "warning"
            if code == "iam-admin-wildcard" and (
                    "organizations_policy" in rtype or
                    "permission_boundary" in rtype):
                sev = "warning"  # SCPs/boundaries cap, not grant
        else:
            sev = "warning"
        detail = (" (" + ", ".join(sorted(new_sigs)) + ")"
                  if new_sigs and any(new_sigs) else "")
        findings.append(Finding(
            sev, code, addr,
            ("Introduces " if new_sigs else "Pre-existing ") +
            code.replace("-", " ") + detail + f" on {rtype}.",
            sigs=new_sigs))
    # Encryption switched off / nulled / dropped, at any nesting depth,
    # or absent on a protected type that should declare it.
    def nested_values(state, key):
        return [v for k, v, _ in walk(state) if k.lower() == key]
    for key in ENCRYPTION_KEYS:
        bvals = nested_values(before, key)
        avals = nested_values(after, key)
        if any(v is False for v in avals) and \
                not any(v is False for v in bvals):
            findings.append(Finding(
                "breaking" if is_protected else "warning",
                "encryption-disabled", addr,
                f"{key} is false on {rtype}."))
        elif any(v is True for v in bvals) and \
                not any(v is True for v in avals):
            findings.append(Finding(
                "breaking" if is_protected else "warning",
                "encryption-disabled", addr,
                f"{key} was true and is now null or absent on {rtype}."))
    if is_protected and not before and not any(
            nested_values(after, k) for k in ENCRYPTION_KEYS) and \
            rtype not in ("aws_kms_key", "google_kms_crypto_key",
                          "kubernetes_namespace", "aws_eks_cluster",
                          "google_container_cluster"):
        findings.append(Finding(
            "warning", "encryption-undeclared", addr,
            f"Protected type {rtype} declares no encryption setting; "
            "verify the provider default encrypts at rest."))
    bv, bhas = top_value(before, ["kms_key_id"])
    av, ahas = top_value(after, ["kms_key_id"])
    if bhas and bv and ahas and not av:
        findings.append(Finding("breaking", "kms-key-removed", addr,
                                "kms_key_id is being removed."))
    # Deletion protection removed / absent on protected types.
    bv, bhas = top_value(before, ["deletion_protection",
                                  "deletion_protection_enabled"])
    av, ahas = top_value(after, ["deletion_protection",
                                 "deletion_protection_enabled"])
    if bhas and bv is True and av is not True:
        findings.append(Finding(
            "breaking", "deletion-protection-removed", addr,
            "deletion_protection goes from true to false; a later plan "
            "can then destroy this resource."))
    elif is_protected and ahas and av is not True:
        findings.append(Finding(
            "warning", "deletion-protection-off", addr,
            f"Protected type {rtype} has deletion_protection off."))
    # Backup retention cut.
    bv, bhas = top_value(before, ["backup_retention_period"])
    av, ahas = top_value(after, ["backup_retention_period"])
    if bhas and isinstance(bv, (int, float)) and bv > 0 and \
            (not ahas or av is None or
             (isinstance(av, (int, float)) and av < bv)):
        findings.append(Finding(
            "breaking" if not av else "warning",
            "backup-retention-reduced", addr,
            "backup_retention_period is being reduced"
            + (" to zero or removed." if not av else ".")))
    bv, bhas = top_value(before, ["skip_final_snapshot"])
    av, ahas = top_value(after, ["skip_final_snapshot"])
    if ahas and av is True and (not bhas or bv is not True):
        findings.append(Finding(
            "breaking" if is_protected else "warning",
            "skip-final-snapshot", addr,
            "skip_final_snapshot becomes true; destroy would keep no "
            "final snapshot."))
    def nested_vals(state, keys):
        return [v for k, v, _ in walk(state) if k.lower() in keys]
    b_kms = nested_vals(before, {"kms_key_id"})
    a_kms = nested_vals(after, {"kms_key_id"})
    if any(b_kms) and not any(a_kms) and not any(
            f.code == "kms-key-removed" and f.address == addr
            for f in findings):
        findings.append(Finding("breaking", "kms-key-removed", addr,
                                "kms_key_id is being removed."))
    # PITR / SSE / backup / versioning nested enable flags.
    def nested_enabled(state, markers):
        out = []
        for key, value, path in walk(state):
            if (key.lower() == "enabled" or
                    key.lower() == "deletion_protection_enabled") and any(
                    m in path.lower() for m in markers):
                out.append(value)
        return out
    for markers, label in ((("point_in_time_recovery", "pitr"),
                            "point-in-time recovery"),
                           (("server_side_encryption", "sse"),
                            "server-side encryption"),
                           (("backup_configuration", "backup_config"),
                            "backups"),
                           (("versioning",), "bucket versioning"),
                           (("deletion_protection",),
                            "deletion protection")):
        if any(v is True for v in nested_enabled(before, markers)) and \
                not any(v is True for v in nested_enabled(after, markers)):
            findings.append(Finding(
                "breaking" if is_protected else "warning",
                "data-protection-disabled", addr,
                f"{label} was enabled and is now off or absent."))
    for key in ("point_in_time_recovery_enabled",):
        bvals = nested_vals(before, {key})
        avals = nested_vals(after, {key})
        if any(v is True for v in bvals) and \
                not any(v is True for v in avals):
            findings.append(Finding(
                "breaking" if is_protected else "warning",
                "data-protection-disabled", addr,
                "point-in-time recovery was enabled and is now off."))
    for key in ("retained_backups", "backup_retention_count"):
        bvals = [v for v in nested_vals(before, {key})
                 if isinstance(v, (int, float))]
        avals = [v for v in nested_vals(after, {key})
                 if isinstance(v, (int, float))]
        if bvals and (not avals or max(avals) < max(bvals)):
            findings.append(Finding(
                "breaking" if not avals or max(avals) == 0 else "warning",
                "backup-retention-reduced", addr,
                f"{key} is being reduced."))
    b_status = [str(v).lower() for v in nested_vals(before, {"status"})]
    a_status = [str(v).lower() for v in nested_vals(after, {"status"})]
    if "versioning" in rtype and "enabled" in b_status and \
            "enabled" not in a_status:
        findings.append(Finding(
            "breaking", "data-protection-disabled", addr,
            "Bucket versioning goes from Enabled to Suspended/absent."))
    b_mfa = [str(v).lower() for v in nested_vals(before, {"mfa_delete"})]
    a_mfa = [str(v).lower() for v in nested_vals(after, {"mfa_delete"})]
    if "enabled" in b_mfa and "enabled" not in a_mfa:
        findings.append(Finding(
            "breaking", "data-protection-disabled", addr,
            "MFA delete goes from Enabled to Disabled/absent."))
    # Required tags (tags/tags_all, or GCP labels).
    tags = None
    for key in ("tags_all", "tags", "labels"):
        if isinstance(after.get(key), dict):
            tags = after[key]
            break
    if policy["required_tags"]:
        if tags is not None:
            missing = [t for t in policy["required_tags"] if t not in tags]
            if missing:
                findings.append(Finding(
                    "warning", "missing-required-tags", addr,
                    f"Missing required tags: {missing}."))
        elif rtype.startswith(("aws_", "azurerm_", "google_")):
            findings.append(Finding(
                "warning", "missing-required-tags", addr,
                "No tag map at all; required tags "
                f"{policy['required_tags']} cannot be verified."))


def match_address(pattern, address):
    """Glob match where [0] / ["blue"] index syntax stays literal."""
    if pattern == address:
        return True
    escaped = pattern.replace("[", "[[]")
    return fnmatch.fnmatch(address, escaped)


def apply_waivers(findings, waivers, meta, policy, now):
    # Audit failures and the shipped non-waivable codes can never be
    # waived, whatever policy says.
    non_waivable = set(policy["non_waivable_codes"]) | {"invalid-waiver"}
    pre_existing = list(findings)
    for waiver in waivers:
        expires = parse_time(waiver["expires_at"], "waiver.expires_at")
        problems = []
        if not meta["author"]:
            problems.append("plan.author is required to audit waivers")
        elif re.sub(r"[\s\u200b-\u200f\ufeff]+", "",
                    waiver["approver"]).casefold() == \
                re.sub(r"[\s\u200b-\u200f\ufeff]+", "",
                       meta["author"]).casefold():
            problems.append("approver is the plan author")
        if len(waiver["reason"].strip()) < 10:
            problems.append("reason is too short to audit")
        if expires <= now:
            problems.append("waiver has expired")
        elif (expires - now).total_seconds() > \
                policy["max_waiver_days"] * 86400:
            problems.append("waiver lives longer than "
                            f"{policy['max_waiver_days']} days")
        if problems:
            findings.append(Finding(
                "breaking", "invalid-waiver", waiver["address"],
                "Invalid waiver: " + "; ".join(problems) + "."))
            continue
        used = False
        for f in pre_existing:
            if f.severity != "breaking":
                continue
            if f.code in non_waivable:
                continue
            if f.code not in waiver["codes"]:
                continue
            target = f.address if f.address is not None else "plan"
            if match_address(waiver["address"], target):
                f.severity = "warning"
                f.waived_by = waiver["approver"]
                f.message += (f" Waived by {waiver['approver']} until "
                              f"{waiver['expires_at']}.")
                used = True
        if not used:
            findings.append(Finding(
                "warning", "unused-waiver", waiver["address"],
                "Waiver matched no breaking finding; remove it so it "
                "cannot silently cover a future plan."))


SCORE_WEIGHTS = {
    "destroy-protected": 40, "destroy-in-prod": 25, "destroy": 10,
    "replace-protected": 25, "replace": 10,
    "public-sensitive-port": 30, "iam-admin-wildcard": 30,
    "publicly-accessible": 25, "public-acl": 25,
    "encryption-disabled": 20, "kms-key-removed": 20,
    "deletion-protection-removed": 15, "backup-retention-reduced": 15,
    "skip-final-snapshot": 15, "stale-plan": 20, "plan-errored": 20,
}


def blast_score(findings):
    score = warning_score = 0
    for f in findings:
        if f.waived_by:
            score += SCORE_WEIGHTS.get(f.code, 5) // 4
        elif f.severity == "breaking":
            score += SCORE_WEIGHTS.get(f.code, 10)
        elif f.severity == "warning":
            warning_score += min(5, SCORE_WEIGHTS.get(f.code, 4) // 2 + 1)
    return min(100, score + min(25, warning_score))


def fingerprint(policy):
    canon = {}
    for key, value in policy.items():
        if isinstance(value, list):
            canon[key] = sorted(set(value))
        elif isinstance(value, float) and value.is_integer():
            canon[key] = int(value)
        else:
            canon[key] = value
    canonical = json.dumps(canon, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def render_text(result):
    result = json.loads(re.sub(r"\x1b\[[0-9;]*m", "",
                               json.dumps(result)))
    lines = [
        f"Verdict: {result['verdict']}  "
        f"apply_allowed={result['apply_allowed']}  "
        f"blast_radius={result['blast_radius_score']}/100",
        f"Workspace: {_clean(result['workspace'])}"
        + (" (production)" if result["is_production_workspace"] else ""),
        "Counts: " + ", ".join(f"{k}={v}" for k, v in
                               result["counts"].items() if v),
    ]
    for sev in ("breaking", "warning", "info"):
        group = [f for f in result["findings"] if f["severity"] == sev]
        if group:
            lines.append(f"\n{sev.upper()} ({len(group)}):")
            for f in group:
                where = f" {_clean(f['address'])}" if f["address"] else ""
                lines.append(f"  [{f['code']}]{where} — "
                             f"{_clean(f['message'])}")
    return "\n".join(lines)


def _clean(text):
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(text))
    return re.sub(r"[`\r\n]+", " ", text)


def render_report(result):
    lines = ["# Terraform plan blast-radius report", "",
             f"- Verdict: **{result['verdict']}**",
             f"- Apply allowed: **{result['apply_allowed']}**",
             f"- Blast radius score: **{result['blast_radius_score']}/100**",
             f"- Workspace: `{_clean(result['workspace'])}`"
             + (" (production)" if result["is_production_workspace"] else ""),
             "- Counts: " + ", ".join(
                 f"{k}={v}" for k, v in result["counts"].items() if v),
             f"- Unknown-after-apply values: {result['unknown_values']}",
             "", "Attribute values are never printed by this tool.", ""]
    for sev in ("breaking", "warning", "info"):
        group = [f for f in result["findings"] if f["severity"] == sev]
        lines.append(f"## {sev.capitalize()} ({len(group)})")
        lines += [f"- `{f['code']}`"
                  + (f" `{_clean(f['address'])}`" if f["address"] else "")
                  + f" — {_clean(f['message'])}" for f in group] \
            or ["- none"]
        lines.append("")
    return "\n".join(lines)


TEMPLATE = {
    "plan": {"author": "platform-team",
             "created_at": "2026-01-01T09:00:00+00:00",
             "workspace": "prod", "apply_planned": True},
    "policy": {"max_unprotected_destroys": 3},
    "waivers": [],
    "resource_changes": [{
        "address": "aws_s3_bucket.assets", "type": "aws_s3_bucket",
        "mode": "managed",
        "change": {"actions": ["update"],
                   "before": {"acl": "private",
                              "tags": {"owner": "platform",
                                       "environment": "prod"}},
                   "after": {"acl": "private",
                             "tags": {"owner": "platform",
                                      "environment": "prod"}}}}],
}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(1)


def build_parser():
    p = Parser(prog="terraform_plan_guard.py")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("check", "report", "fingerprint"):
        sp = sub.add_parser(name)
        sp.add_argument("input")
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--now")
    sp = sub.add_parser("explain")
    sp.add_argument("input")
    sp.add_argument("address")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--now")
    sp = sub.add_parser("simulate")
    sp.add_argument("input")
    sp.add_argument("--exclude", action="append", default=[],
                    help="address glob to drop from the plan (what-if)")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--now")
    sub.add_parser("template")
    return p


def resolve_now(value):
    return parse_time(value, "--now") if value else datetime.now(timezone.utc)


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "template":
        template = json.loads(json.dumps(TEMPLATE))
        template["plan"]["created_at"] = datetime.now(
            timezone.utc).isoformat()
        print(json.dumps(template, indent=2))
        return 0
    try:
        data = load_input(args.input)
        meta, policy, waivers, changes, extras = normalize(data)
        now = resolve_now(getattr(args, "now", None))
        if args.command == "fingerprint":
            fp = fingerprint(policy)
            print(json.dumps({"fingerprint": fp}) if args.json else fp)
            return 0
        if args.command == "simulate":
            if not args.exclude:
                raise InputError("simulate needs at least one --exclude glob")
            kept = [rc for rc in changes if not any(
                match_address(pat, rc["address"]) for pat in args.exclude)]
            dropped = len(changes) - len(kept)
            result = evaluate(meta, policy, waivers, kept, extras, now)
            if args.json:
                print(json.dumps({"excluded": dropped, **result}, indent=2))
            else:
                print(f"Simulated plan without {dropped} excluded "
                      f"resource change(s); input not modified.")
                print(render_text(result))
            return exit_code(result)
        result = evaluate(meta, policy, waivers, changes, extras, now)
        if args.command == "explain":
            return explain(args.address, changes, result, args.json)
        if args.command == "report" and not getattr(args, "json", False):
            print(render_report(result))
        elif getattr(args, "json", False):
            print(json.dumps(result, indent=2))
        else:
            print(render_text(result))
        return exit_code(result)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except RecursionError:
        print("error: input nesting too deep", file=sys.stderr)
        return 1


def exit_code(result):
    return {"PASS": 0, "PASS_WITH_WARNINGS": 2, "FAIL": 3}[result["verdict"]]


def explain(address, changes, result, as_json=False):
    match = [rc for rc in changes if rc["address"] == address]
    if not match:
        print(f"error: no resource change at {address}", file=sys.stderr)
        return 1
    rc = match[0]
    change = rc["change"]
    before = change.get("before") if isinstance(
        change.get("before"), dict) else {}
    after = change.get("after") if isinstance(
        change.get("after"), dict) else {}
    changed_keys = sorted(
        k for k in set(before) | set(after) if before.get(k) != after.get(k))
    mine = [f for f in result["findings"] if f["address"] == address]
    if as_json:
        print(json.dumps({
            "address": address, "type": rc["type"],
            "actions": change["actions"],
            "changed_attributes": changed_keys,
            "unknown_values": count_true_leaves(
                change.get("after_unknown")),
            "findings": mine, "verdict": result["verdict"],
            "blast_radius_score": result["blast_radius_score"]},
            indent=2))
        return 0
    print(f"{address} ({rc['type']})")
    print(f"Actions: {' + '.join(change['actions'])}")
    print("Changed top-level attributes (names only, values never "
          f"printed): {changed_keys or 'none'}")
    print(f"Unknown-after-apply values: "
          f"{count_true_leaves(change.get('after_unknown'))}")
    if mine:
        for f in mine:
            print(f"  [{f['severity']}] [{f['code']}] {f['message']}")
    else:
        print("  No findings for this resource.")
    print(f"Overall verdict: {result['verdict']} "
          f"(blast radius {result['blast_radius_score']}/100)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
