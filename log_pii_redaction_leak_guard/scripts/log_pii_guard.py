#!/usr/bin/env python3
"""Log PII Redaction Leak Guard.

Offline, read-only, stdlib-only gate over a normalized JSON export of
log/analytics events, a per-field redaction policy, and destination sinks.
Decides PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.

CRITICAL SAFETY INVARIANT: a detected value is never printed anywhere --
not in the report, not on stderr, not in error messages, masked or not.
Findings carry only detector type, field path, event id, count, and a
per-run salted hash fingerprint of the value (for dedup). Identifiers
that themselves match a detector are pseudonymized before printing.
Unknown field names and invalid enum values are never echoed either,
because an exporter-controlled string can itself be the leaked secret.
"""
import argparse
import base64
import binascii
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

VERSION = "1.1.1"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_EVENTS = 10000
MAX_SINKS = 1000
MAX_FIELD_POLICIES = 5000
MAX_WAIVERS = 1000
MAX_ALLOWLIST = 5000
MAX_STRING = 100000
MAX_MESSAGE = 20000
MAX_ID = 256
MAX_FIELDS_PER_EVENT = 500
MAX_NODES_PER_EVENT = 5000
MAX_ACCESS_CONTROLS = 100

SECRET_DETECTORS = {
    "aws-access-key", "generic-api-key", "jwt", "bearer-auth", "basic-auth",
    "private-key-pem", "url-credential", "connection-string",
    "credential-assignment", "sensitive-secret-value",
}
CRITICAL_DETECTORS = SECRET_DETECTORS | {"payment-card", "iban"}
PII_DETECTORS = {"email", "phone", "payment-card", "iban", "geo-coordinates",
                 "ssn", "public-ip", "sensitive-pii-value"}

RULES = {
    "schema-validation": "Strict schema: unknown fields, wrong types (booleans are not numbers), present-but-null outside the nullable list, duplicate ids, or cap violations. Fail-closed; offending values are never echoed.",
    "empty-export": "An export with no events (or no sinks / no field policies) proves nothing and never passes clean.",
    "stale-export": "generated_at is older than max_export_age_hours or further in the future than future_tolerance_minutes.",
    "secret-leak": "A secret-class value (API/cloud key, JWT, auth header, PEM private key, credential in URL/connection string/assignment) was found in a log message or field. Integrity-class, unwaivable, never allowlistable. The value is never printed.",
    "payment-card-leak": "A Luhn-valid payment card number with a sane issuer prefix was found in logs. Critical. The value is never printed.",
    "iban-leak": "A mod-97-valid IBAN for a known country code was found in logs. Critical. The value is never printed.",
    "pii-leak": "PII (email, phone, precise geo coordinates) was found in a log message or field value. The value is never printed.",
    "high-entropy-token": "A high-entropy token heuristic matched. Waivable and allowlistable because false positives exist; controls are documented in docs/protocol.md.",
    "undeclared-field": "An event carries a field path with no field policy (and no declared ancestor). Fail-closed by default; policy may downgrade to warning, never to silent allow.",
    "field-not-allowed-in-logs": "A field whose policy says allowed_in_logs=false appears in an event. Such fields must be dropped before logging.",
    "unredacted-sensitive-field": "A pii/secret field policy uses redaction method none (or truncate/mask for a secret). Sensitive fields must be dropped, salted/keyed-hashed, or tokenized (pii may also be masked within the visible-char cap).",
    "unsalted-hash": "Hash redaction of a pii/secret field without declared salted or keyed hashing. Unsalted hashes of low-entropy PII are reversible by dictionary attack.",
    "mask-too-visible": "Mask redaction keeps more visible characters than max_mask_visible_chars allows.",
    "dangling-sink-reference": "An event is routed to a sink id that is not declared in sinks[].",
    "third-party-pii-no-basis": "PII reaches a third-party sink with neither a declared DPA nor a consent/legal basis.",
    "pii-retention-too-long": "A sink receiving PII retains data longer than max_pii_retention_days.",
    "unencrypted-pii-sink": "A sink receiving PII does not declare encryption at rest.",
    "pii-sink-no-access-controls": "A sink receiving PII declares no access controls.",
    "sink-pii-declaration-mismatch": "A sink declares receives_pii=false but PII was observed routed to it. Integrity-class, unwaivable.",
    "declared-summary-mismatch": "declared_summary disagrees with values recomputed from the raw events. Integrity-class, unwaivable.",
    "sampling-mismatch": "Sampling counts do not reconcile (sampled_events != len(events), sampled > total, or sampling_rate inconsistent with sampled/total). Integrity-class, unwaivable.",
    "sampling-too-thin": "The sampled fraction is below min_sampling_fraction; absence of leaks in a sliver proves little, so the verdict cannot be a clean PASS.",
    "small-sample": "Fewer sampled events than small_sample_warn_below; leak absence is weak evidence.",
    "policy-weakening": "The supplied policy tried to weaken a hard floor; the value was clamped to the floor and the gate fails. Integrity-class, unwaivable.",
    "waiver-invalid": "A waiver is malformed, self-approved (Unicode-aware folding incl. initials), has a filler reason, exceeds the expiry cap, or targets an unwaivable rule.",
    "waiver-expired": "A waiver has expired and no longer suppresses its finding.",
    "allowlist-invalid": "An allowlist entry is malformed, carries a raw value instead of a sha256 hash, has a filler reason, or targets a secret-class detector (never suppressible).",
    "allowlist-expired": "An allowlist entry has expired and no longer suppresses its finding.",
    "missing-declared-summary": "No declared_summary was supplied, so the declared-vs-observed cross-check was skipped (counted in skipped checks).",
    "sink-region-unknown": "A third-party sink receiving PII declares no region.",
    "sensitive-field-misclassified": "A field whose name implies secret/PII sensitivity (password, token, ssn, email, ...) is classified below that sensitivity. Secret-implied names classified as anything but secret fail; PII-implied names classified public/internal fail when unredacted, otherwise warn.",
    "redaction-shape-mismatch": "A sensitively-named field declares hash/tokenize/mask/truncate/drop redaction but the observed value does not have that redaction shape (digest, token reference, masked form), so the raw value is treated as leaked.",
    "secret-to-third-party-sink": "A secret-class value was observed in an event routed to a third-party sink. Secrets must never leave the boundary, DPA or not.",
    "allowlist-suppressed": "One or more non-secret detector hits were suppressed by the hash allowlist. Suppression is audited and never yields a clean PASS.",
}

DEFAULT_POLICY = {
    "max_export_age_hours": 72,
    "future_tolerance_minutes": 60,
    "min_sampling_fraction": 0.05,
    "sampling_below_floor_action": "warn",
    "small_sample_warn_below": 30,
    "max_pii_retention_days": 90,
    "max_mask_visible_chars": 4,
    "max_geo_decimals": 2,
    "undeclared_field_action": "fail",
    "entropy_min_length": 20,
    "entropy_min_bits_per_char": 4.0,
    "waiver_max_days": 90,
    "declared_tolerance": 1e-6,
    "waivers": [],
    "allowlist": [],
}
# Hard floors/caps: (kind, bound). "max" = value may not exceed bound
# (lower is stricter); "min" = value may not go below bound.
HARD_LIMITS = {
    "max_export_age_hours": ("max", 720),
    "future_tolerance_minutes": ("max", 1440),
    "min_sampling_fraction": ("min", 0.01),
    "small_sample_warn_below": ("min", 10),
    "max_pii_retention_days": ("max", 365),
    "max_mask_visible_chars": ("max", 4),
    "max_geo_decimals": ("max", 3),
    "entropy_min_length": ("min", 16),
    "entropy_min_bits_per_char": ("min", 3.5),
    "waiver_max_days": ("max", 180),
    "declared_tolerance": ("max", 0.01),
}
POLICY_TYPES = {
    "max_export_age_hours": "number", "future_tolerance_minutes": "number",
    "min_sampling_fraction": "number", "sampling_below_floor_action": "enum:warn,fail",
    "small_sample_warn_below": "int", "max_pii_retention_days": "int",
    "max_mask_visible_chars": "int", "max_geo_decimals": "int",
    "undeclared_field_action": "enum:fail,warn",
    "entropy_min_length": "int", "entropy_min_bits_per_char": "number",
    "waiver_max_days": "int", "declared_tolerance": "number",
    "waivers": "list", "allowlist": "list",
}

CLASSIFICATIONS = {"public", "internal", "pii", "secret"}
REDACTION_METHODS = {"drop", "hash", "tokenize", "mask", "truncate", "none"}
SINK_KINDS = {"internal", "third_party"}
SUBJECT_TYPES = {"event", "sink", "field", "export"}
DETECTOR_NAMES = SECRET_DETECTORS | PII_DETECTORS | {"high-entropy-token"}
PLACEHOLDERS = {
    "[redacted]", "redacted", "***", "****", "xxxxx", "null", "none",
    "n/a", "na", "-", "changeme", "example", "placeholder", "todo",
    "your-password", "your_password", "password", "secret", "token",
    "${password}", "{{password}}", "<password>", "<redacted>",
    "true", "false", "yes", "no", "enabled", "disabled", "rotated",
    "expired", "missing", "present", "set", "unset", "required",
}
FILLER_WORDS = {
    "foo", "bar", "baz", "qux", "lorem", "ipsum", "test", "testing",
    "asdf", "xxx", "yyy", "tbd", "na", "ok", "fine", "approved",
    "waiver", "reason", "because", "needed", "please", "just",
}


class InputError(Exception):
    pass


# --------------------------------------------------------------------------
# Safe loading
# --------------------------------------------------------------------------
def _no_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise InputError("duplicate JSON key")
        obj[k] = v
    return obj


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise InputError("non-finite number")
    return value


def _parse_int(text):
    if len(text.lstrip("-")) > 19:
        raise InputError("integer magnitude beyond cap")
    return int(text)


def _reject_constant(_name):
    raise InputError("non-finite constant")


def load_json_bytes(raw, label):
    if len(raw) > MAX_FILE_BYTES:
        raise InputError(f"{label} exceeds {MAX_FILE_BYTES} byte cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{label} is not valid UTF-8")
    # Lone surrogates cannot appear in valid UTF-8 decoded text except via
    # \udXXX escapes; check after parse.
    try:
        obj = json.loads(
            text, object_pairs_hook=_no_dupes, parse_float=_parse_float,
            parse_int=_parse_int, parse_constant=_reject_constant)
    except InputError:
        raise
    except (ValueError, RecursionError):
        raise InputError(f"{label} is not valid JSON")
    _check_depth_and_strings(obj, label)
    return obj


def _check_depth_and_strings(obj, label):
    stack = [(obj, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > 2000000:
            raise InputError(f"{label} has too many nodes")
        if depth > MAX_DEPTH:
            raise InputError(f"{label} nesting exceeds {MAX_DEPTH} levels")
        if isinstance(node, dict):
            for k, v in node.items():
                _check_string(k, label)
                stack.append((v, depth + 1))
        elif isinstance(node, list):
            for v in node:
                stack.append((v, depth + 1))
        elif isinstance(node, str):
            _check_string(node, label)
        elif isinstance(node, float):
            if not math.isfinite(node) or abs(node) > 1e15:
                raise InputError(f"{label} contains an out-of-range number")
        elif isinstance(node, int) and not isinstance(node, bool):
            # 19-digit cap (enforced at parse): a 16-19 digit integer may
            # be a payment card and must become a finding, not exit 2.
            if abs(node) >= 10 ** 19:
                raise InputError(f"{label} contains an out-of-range integer")


def _check_string(s, label):
    if len(s) > MAX_STRING:
        raise InputError(f"{label} contains a string beyond the length cap")
    for ch in s:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError(f"{label} contains a lone surrogate")


def load_file(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise InputError(f"cannot read {label} file")
    return load_json_bytes(raw, label)


def parse_time(value):
    """Return aware datetime or None. Never echoes the value."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


# --------------------------------------------------------------------------
# Detectors. Each returns list of (start, end, normalized_value).
# Normalized value is used ONLY for hashing (allowlist match + salted
# fingerprint); it is never printed.
# --------------------------------------------------------------------------
# All detector patterns use bounded quantifiers and cheap substring
# pre-checks in detect(): no pattern may backtrack quadratically on a
# hostile 100k-char string (regression-tested).
EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])([A-Za-z0-9._%+\-]{1,64}@"
    r"(?:[A-Za-z0-9\-]{1,63}\.){1,10}[A-Za-z]{2,24})"
    r"(?![A-Za-z0-9\-])")
PHONE_E164_RE = re.compile(r"(?<![\d+\w])(\+[1-9]\d{0,2}(?:[ .-]?\d){6,14})(?!\d)")
PHONE_00_RE = re.compile(
    r"(?<![\d+\w])(00[1-9]\d{0,2}(?:[ .-]?\d){6,14})(?!\d)")
PHONE_NANP_RE = re.compile(
    r"(?<![A-Za-z0-9(])(\(\d{3}\)[ .-]?\d{3}[ .-]\d{4}|\d{3}[ .-]\d{3}[ .-]\d{4})(?!\d)")
SSN_RE = re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{4})(?!\d)")
IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\d.])")
CARD_RE = re.compile(r"(?<![A-Za-z0-9\-])(\d(?:[ \-./\n]?\d){12,18})(?![\d\-])")
IBAN_RE = re.compile(
    r"(?i)(?<![A-Z0-9])([A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?)"
    r"(?![A-Z0-9])")
JWT_RE = re.compile(r"(?<![A-Za-z0-9_\-])(eyJ[A-Za-z0-9_\-]{8,4096}\.[A-Za-z0-9_\-]{4,4096}"
                    r"\.[A-Za-z0-9_\-]{8,4096})(?![A-Za-z0-9_\-])")
AWS_RE = re.compile(r"(?<![A-Z0-9])((?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16})(?![A-Z0-9])")
GENERIC_KEY_RES = [
    re.compile(r"(?<![A-Za-z0-9_\-])(sk-(?:live|prod|ant|proj)?-?[A-Za-z0-9_\-]{16,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])((?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(github_pat_[A-Za-z0-9_]{20,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(xox[baprs]-[A-Za-z0-9\-]{10,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(AIza[0-9A-Za-z_\-]{35})(?![0-9A-Za-z_\-])"),
    re.compile(r"(?<![A-Za-z0-9_\-])((?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(glpat-[A-Za-z0-9_\-]{16,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(whsec_[A-Za-z0-9]{16,512})"),
    re.compile(r"(?<![A-Za-z0-9_\-])(SG\.[A-Za-z0-9_\-]{16,64}\.[A-Za-z0-9_\-]{16,128})"),
    re.compile(r"(?<![A-Za-z0-9])(SK[0-9a-f]{32})(?![A-Za-z0-9])"),
    re.compile(r"(https://hooks\.slack\.com/services/[A-Za-z0-9/\-]{10,256})"),
    re.compile(r"(https://(?:discord|discordapp)\.com/api/webhooks/\d{5,32}/[A-Za-z0-9_\-]{20,256})"),
]
BEARER_RE = re.compile(
    r"(?i)\b(?:Bearer|Token|ApiKey|API-Key)[ \t]+([A-Za-z0-9._\-+/=]{10,4096})")
BASIC_RE = re.compile(r"(?i)\bBasic[ \t]+([A-Za-z0-9+/]{8,4096}={0,2})")
PEM_RE = re.compile(r"(?i)-----BEGIN (?:[A-Z ]{0,32} )?PRIVATE KEY-----")
URL_CRED_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9+.\-])[a-z][a-z0-9+.\-]{0,31}://"
    r"(?:[^\s/@:]{1,128})?:([^\s/@]{1,256})@")
URL_QUERY_RE = re.compile(
    r"(?i)[?&](?:password|passwd|pwd|token|access_token|api_key|apikey|"
    r"secret|auth|client_secret)=([^\s&#]{3,1024})")
CONN_RE = re.compile(
    r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|rediss?|amqp|"
    r"mssql|sqlserver|oracle|couchdb|elasticsearch)://"
    r"(?:[^\s/@:]{1,128})?:([^\s/@]{1,256})@")
ASSIGN_RE = re.compile(
    r"(?i)[\"']?\b(?:aws[_\- ]?secret[_\- ]?access[_\- ]?key|"
    r"password|passwd|pwd|passphrase|secret|api[_\-]?key|api[_\-]?secret|"
    r"access[_\-]?token|auth[_\-]?token|client[_\-]?secret|"
    r"secret[_\-]?key|private[_\-]?key|session[_\-]?id|session[_\-]?token)"
    r"[\"']?\s*[:=]\s*(?:[\"']([^\"']{4,512})[\"']|([^\s\"',;}\]]{4,512}))")
GEO_PAIR_RE = re.compile(
    r"(?<![\d.\-])(-?\d{1,2}\.\d{1,10})\s*[,;]\s*(-?\d{1,3}\.\d{1,10})(?![\d.])")
GEO_LABEL_RE = re.compile(
    r"(?i)[\"']?\b(?:lat|latitude)[\"']?\s*[:=]\s*[\"']?(-?\d{1,2}\.\d{1,10})"
    r"[^\d\-]{0,24}?[\"']?\b(?:lng|lon|longitude)[\"']?\s*[:=]\s*[\"']?"
    r"(-?\d{1,3}\.\d{1,10})")
GEO_LABEL_REV_RE = re.compile(
    r"(?i)[\"']?\b(?:lng|lon|longitude)[\"']?\s*[:=]\s*[\"']?(-?\d{1,3}\.\d{1,10})"
    r"[^\d\-]{0,24}?[\"']?\b(?:lat|latitude)[\"']?\s*[:=]\s*[\"']?"
    r"(-?\d{1,2}\.\d{1,10})")
GEO_SINGLE_RE = re.compile(
    r"(?i)[\"']?\b(lat|latitude|lng|lon|longitude)[\"']?\s*[:=]\s*[\"']?"
    r"(-?\d{1,3}\.\d{1,10})")
TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_\.\-]{16,}")
UUID_RE = re.compile(
    r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
IBAN_LENGTHS = {
    "DE": 22, "GB": 22, "FR": 27, "ES": 24, "IT": 27, "NL": 18, "BE": 16,
    "CH": 21, "AT": 20, "PL": 28, "SE": 24, "NO": 15, "DK": 18, "FI": 18,
    "IE": 22, "PT": 25, "CZ": 24, "HU": 28, "GR": 27, "IL": 23, "AE": 23,
    "SA": 24, "TR": 26, "LU": 20, "MC": 27, "SM": 27, "AD": 24, "MT": 31,
    "IS": 26, "EE": 20, "LV": 21, "LT": 20, "SK": 24, "SI": 19, "HR": 21,
    "RO": 24, "BG": 22, "CY": 28, "AL": 28, "ME": 22, "MK": 19, "RS": 22,
    "BA": 20, "MD": 24, "UA": 29, "GE": 22, "AZ": 28, "KZ": 20, "QA": 29,
    "KW": 30, "BH": 22, "JO": 30, "LB": 28, "EG": 29, "MA": 28, "TN": 24,
    "PK": 24, "MU": 30, "SC": 31, "CR": 22, "GT": 28, "DO": 28, "SV": 28,
    "BR": 29, "VG": 24, "FO": 18, "GI": 23, "GL": 18, "LI": 21,
}
JWT_ALGS = {"HS256", "HS384", "HS512", "RS256", "RS384", "RS512", "ES256",
            "ES384", "ES512", "PS256", "PS384", "PS512", "EdDSA", "none"}


def _luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _issuer_ok(digits):
    n = len(digits)
    if digits[0] == "4":
        return n in (13, 16, 19)
    if digits[:2] in ("34", "37"):
        return n == 15
    if digits[:2] in ("51", "52", "53", "54", "55"):
        return n == 16
    if digits[:4].isdigit() and 2221 <= int(digits[:4]) <= 2720:
        return n == 16
    if digits[:4] == "6011" or digits[:2] == "65" or \
            (digits[:3].isdigit() and 644 <= int(digits[:3]) <= 649):
        return n in (16, 19)
    if digits[:3].isdigit() and 300 <= int(digits[:3]) <= 305 or \
            digits[:2] in ("36", "38", "39"):
        return n in (14, 16)
    if digits[:2] == "35":
        return n in (16, 17, 18, 19)
    if digits[:2] == "62":
        return 16 <= n <= 19
    if digits[:2] in ("50", "56", "57", "58", "67"):
        return 12 <= n <= 19  # Maestro-ish
    return False


def _iban_ok(compact):
    if not (15 <= len(compact) <= 34):
        return False
    if IBAN_LENGTHS.get(compact[:2]) != len(compact):
        return False
    rearranged = compact[4:] + compact[:4]
    remainder = 0
    for ch in rearranged:
        if ch.isdigit():
            remainder = (remainder * 10 + (ord(ch) - 48)) % 97
        else:
            v = ord(ch) - 55
            remainder = (remainder * 100 + v) % 97
    return remainder == 1


def _b64url_json(segment):
    try:
        padded = segment + "=" * (-len(segment) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(raw) > 8192:
            return None
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _is_placeholder(value):
    v = value.strip().strip("'\"").lower()
    if v in PLACEHOLDERS:
        return True
    if set(v) <= {"*", "x", ".", "-"} and len(v) >= 3:
        return True
    if v.startswith(("${", "{{", "<")) and v.endswith(("}", ">")):
        return True
    return False


def _shannon(token):
    counts = Counter(token)
    n = len(token)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


STATUS_WORDS = {
    "expired", "rotated", "rotation-scheduled", "policy-violation",
    "missing", "present", "required", "enabled", "disabled", "invalid",
    "failed", "failure", "success", "successful", "revoked", "changed",
    "reset", "locked", "unlocked", "verified", "unverified", "configured",
    "not-configured", "not-set", "pending", "active", "inactive", "valid",
    "authentication", "authorization", "denied", "granted", "unknown",
    "none", "null", "true", "false", "yes", "no", "set", "unset",
}
RESERVED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}
GIT_HOSTS = {"github.com", "gitlab.com", "bitbucket.org", "ssh.dev.azure.com"}


def _is_reserved_domain(domain):
    d = domain.casefold()
    return d in RESERVED_EMAIL_DOMAINS or d.endswith(
        (".example.com", ".example.org", ".example.net", ".example",
         ".test", ".invalid", ".localhost")) or d == "localhost"


def _is_fictional_nanp(digits):
    """555-0100..555-0199 are reserved fictional numbers."""
    core = digits[1:] if len(digits) == 11 and digits[0] == "1" else digits
    return len(core) == 10 and core[3:6] == "555" and \
        100 <= int(core[6:]) <= 199


def _is_plain_phrase(value):
    """Plain English phrase: alpha words joined by hyphen/space only.
    'policy-violation' / 'rotation scheduled' are status text, not a
    credential. A digit or symbol breaks the phrase."""
    return bool(re.fullmatch(r"[A-Za-z]+(?:[ \-][A-Za-z]+)+", value))


def _credential_value_ok(value):
    v = value.strip().strip("'\"").strip("[]").rstrip(",;}]")
    if len(v) < 4 or _is_placeholder(v):
        return False
    if v.casefold() in STATUS_WORDS or _is_plain_phrase(v):
        return False
    return True


def _auth_token_ok(value):
    """Bearer/Token/ApiKey value must look token-like, not a plain
    English word or hyphenated phrase ('Bearer authentication failed')."""
    v = value.strip()
    if len(v) < 10 or _is_placeholder(v) or v.casefold() in STATUS_WORDS:
        return False
    if _is_plain_phrase(v):
        return False
    if v.isalpha() and len(v) < 40 and \
            (v.islower() or v.isupper() or v.istitle()):
        return False
    return any(c.isalnum() for c in v)


def _digest_shaped(value):
    """True if value looks like a hash digest (hex or base64 of a
    plausible digest length, bcrypt/argon2), not a raw token."""
    if not isinstance(value, str):
        return False
    v = value.strip()
    for prefix in ("sha256:", "sha512:", "sha1:", "md5:"):
        if v.casefold().startswith(prefix):
            v = v[len(prefix):]
            break
    if re.fullmatch(r"[0-9a-fA-F]+", v):
        return len(v) in (32, 40, 56, 64, 96, 128)
    if re.fullmatch(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}", v):
        return True
    if v.startswith("$argon2") and len(v) >= 40:
        return True
    if re.fullmatch(r"[A-Za-z0-9+/=_\-]+", v) and \
            len(v) in (24, 28, 40, 44, 64, 88):
        try:
            raw = base64.b64decode(
                v.replace("-", "+").replace("_", "/")
                + "=" * (-len(v) % 4), validate=False)
        except (binascii.Error, ValueError):
            return False
        return len(raw) in (16, 20, 28, 32, 48, 64)
    return False


def _mask_shaped(value, cap=4):
    if not isinstance(value, str):
        return False
    v = value.strip()
    mask_count = sum(v.count(c) for c in "*\u2022\u00b7")
    if mask_count < 3:
        return bool(re.fullmatch(r"[xX]{3,}[A-Za-z0-9]{0,4}", v))
    visible = sum(c.isalnum() for c in v)
    if visible <= cap + 2:
        return True
    # Masked email: local part masked, domain visible.
    if "@" in v and mask_count >= 3 and \
            any(c in v.split("@", 1)[0] for c in "*\u2022"):
        return True
    parts = re.split(r"[*\u2022\u00b7]+", v)
    return all(sum(c.isalnum() for c in part) <= 4 for part in parts)


def _tokenized_shaped(value):
    if not isinstance(value, str):
        return False
    v = value.strip()
    if UUID_RE.match(v) or _digest_shaped(v):
        return True
    if re.fullmatch(r"(?i)(?:tok|token|vault|ref|tkn)[\-_][A-Za-z0-9\-_]{6,}", v):
        return True
    if len(v) >= 24 and re.fullmatch(r"[A-Za-z0-9\-_.+/=]+", v):
        classes = sum([any(c.islower() for c in v),
                       any(c.isupper() for c in v),
                       any(c.isdigit() for c in v),
                       any(not c.isalnum() for c in v)])
        return classes >= 3 and _shannon(v) >= 3.5
    return False


# --- Sensitive field-name lexicon -------------------------------------
_SECRET_NAME_TOKENS = {
    "password", "passwd", "pwd", "passphrase", "secret", "secrets",
    "credential", "credentials", "cookie", "cookies", "bearer", "jwt",
    "otp", "cvv", "cvc", "apikey", "privatekey", "signingkey",
    "encryptionkey", "accesskey", "secretkey", "clientsecret",
    "refreshtoken", "accesstoken", "authtoken", "sessionid",
    "sessionkey", "sessiontoken", "authcode", "otpcode", "pincode",
    "securitycode",
}
_SECRET_NAME_PAIRS = {
    ("api", "key"), ("api", "secret"), ("private", "key"),
    ("secret", "key"), ("access", "key"), ("signing", "key"),
    ("encryption", "key"), ("client", "secret"), ("refresh", "token"),
    ("access", "token"), ("auth", "token"), ("session", "id"),
    ("session", "key"), ("session", "token"), ("pin", "code"),
    ("security", "code"), ("auth", "code"), ("otp", "code"),
    ("aws", "secret"),
}
_PII_NAME_TOKENS = {
    "email", "phone", "mobile", "telephone", "msisdn", "ssn", "iban",
    "passport", "username", "dob", "address", "cardnumber",
    "creditcard", "accountnumber", "phonenumber", "emailaddress",
    "fullname", "firstname", "lastname", "socialsecurity", "taxid",
    "birthdate", "dateofbirth", "driverslicense",
}
_PII_NAME_PAIRS = {
    ("credit", "card"), ("card", "number"), ("account", "number"),
    ("phone", "number"), ("email", "address"), ("e", "mail"),
    ("full", "name"),
    ("first", "name"), ("last", "name"), ("date", "of"),
    ("social", "security"), ("tax", "id"), ("driver", "license"),
    ("home", "address"), ("street", "address"),
}
_METADATA_SUFFIXES = {
    "count", "total", "usage", "limit", "remaining", "type", "status",
    "expiry", "expires", "expired", "valid", "present", "required",
    "enabled", "duration", "length", "size",
}


_NAME_TOKEN_CACHE = {}
_IMPLIED_CACHE = {}


def _name_tokens(name):
    if not isinstance(name, str):
        return []
    if name in _NAME_TOKEN_CACHE:
        return _NAME_TOKEN_CACHE[name]
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    tokens = [t.casefold() for t in re.split(r"[^A-Za-z0-9]+", text) if t]
    if len(_NAME_TOKEN_CACHE) > 5000:
        _NAME_TOKEN_CACHE.clear()
    _NAME_TOKEN_CACHE[name] = tokens
    return tokens


def implied_sensitivity(field_name):
    """'secret' / 'pii' / None implied by a field leaf name."""
    if isinstance(field_name, str) and field_name in _IMPLIED_CACHE:
        return _IMPLIED_CACHE[field_name]
    result = _implied_sensitivity_uncached(field_name)
    if isinstance(field_name, str):
        if len(_IMPLIED_CACHE) > 5000:
            _IMPLIED_CACHE.clear()
        _IMPLIED_CACHE[field_name] = result
    return result


def _implied_sensitivity_uncached(field_name):
    tokens = _name_tokens(field_name)
    if not tokens:
        return None
    token_set = set(tokens)
    pairs = set(zip(tokens, tokens[1:]))
    metadata = bool(token_set & _METADATA_SUFFIXES)
    if token_set & _SECRET_NAME_TOKENS or pairs & _SECRET_NAME_PAIRS:
        return "secret"
    if not metadata and ("token" in token_set or "session" in token_set):
        return "secret"
    if token_set & _PII_NAME_TOKENS or pairs & _PII_NAME_PAIRS:
        return "pii"
    return None


def _public_ipv4(value):
    parts = value.split(".")
    try:
        octets = [int(x) for x in parts]
    except ValueError:
        return False
    if len(octets) != 4 or any(o > 255 for o in octets):
        return False
    if any(len(x) > 1 and x.startswith("0") for x in parts):
        return False
    a, b = octets[0], octets[1]
    if a in (0, 10, 127) or a >= 224:
        return False
    if a == 172 and 16 <= b <= 31:
        return False
    if a == 192 and b in (168, 0, 2):
        return False
    if a == 169 and b == 254:
        return False
    if a == 100 and 64 <= b <= 127:
        return False
    if (a, b) in ((198, 51), (203, 0), (198, 18), (198, 19)):
        return False
    return True


def detect(text, policy, field_name=""):
    """Return list of dicts {detector, start, end, normalized}.

    `normalized` is for hashing only and must never be printed.
    Overlapping matches resolve by priority: secret > card/iban >
    email/phone/geo/ssn/ip > entropy. Every pattern is bounded and
    gated by a substring pre-check, so hostile strings scan in
    linear-ish time.
    """
    if not text or _is_placeholder(text):
        return []
    found = []  # (priority, detector, start, end, normalized)

    def add(priority, detector, start, end, normalized):
        if normalized and not _is_placeholder(normalized):
            found.append((priority, detector, start, end, normalized))

    lower = text.casefold()
    has_digit = any(c.isdigit() for c in text)

    if "private key" in lower:
        for m in PEM_RE.finditer(text):
            add(0, "private-key-pem", m.start(), m.end(), m.group(0))
    if "://" in text:
        for m in CONN_RE.finditer(text):
            add(0, "connection-string", m.start(), m.end(), m.group(1))
        for m in URL_CRED_RE.finditer(text):
            add(1, "url-credential", m.start(), m.end(), m.group(1))
    if "?" in text and "=" in text:
        for m in URL_QUERY_RE.finditer(text):
            if _credential_value_ok(m.group(1)):
                add(0, "url-credential", m.start(), m.end(), m.group(1))
    if any(p in text for p in ("AKIA", "ASIA", "ABIA", "ACCA")):
        for m in AWS_RE.finditer(text):
            add(0, "aws-access-key", m.start(), m.end(), m.group(1))
    generic_hints = ("sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
                     "github_pat_", "xox", "AIza", "_live_", "_test_",
                     "glpat-", "whsec_", "SG.", "SK", "hooks.slack.com",
                     "discord")
    if any(h in text or h in lower for h in generic_hints):
        for rx in GENERIC_KEY_RES:
            for m in rx.finditer(text):
                add(0, "generic-api-key", m.start(1), m.end(1), m.group(1))
    if "eyJ" in text:
        for m in JWT_RE.finditer(text):
            parts = m.group(1).split(".")
            header = _b64url_json(parts[0])
            if header is None or header.get("alg") not in JWT_ALGS:
                continue
            if _b64url_json(parts[1]) is None:
                continue
            add(0, "jwt", m.start(1), m.end(1), m.group(1))
    if any(w in lower for w in ("bearer", "token", "apikey", "api-key")):
        for m in BEARER_RE.finditer(text):
            if _auth_token_ok(m.group(1)):
                add(0, "bearer-auth", m.start(), m.end(), m.group(1))
    if "basic" in lower:
        for m in BASIC_RE.finditer(text):
            token = m.group(1)
            if not _auth_token_ok(token):
                continue
            try:
                decoded = base64.b64decode(
                    token + "=" * (-len(token) % 4), validate=False)
                if b":" in decoded and all(32 <= b < 127 for b in decoded):
                    add(0, "basic-auth", m.start(), m.end(), token)
            except (binascii.Error, ValueError):
                pass
    if any(w in lower for w in ("password", "passwd", "pwd", "secret",
                                 "api", "access", "auth", "client",
                                 "private", "session", "passphrase")):
        for m in ASSIGN_RE.finditer(text):
            value = m.group(1) if m.group(1) is not None else m.group(2)
            if value and _credential_value_ok(value):
                add(1, "credential-assignment", m.start(), m.end(), value)
    if has_digit:
        for m in IBAN_RE.finditer(text):
            compact = m.group(1).replace(" ", "").upper()
            if _iban_ok(compact):
                add(2, "iban", m.start(1), m.end(1), compact)
        for m in CARD_RE.finditer(text):
            digits = re.sub(r"[ \-./\n]", "", m.group(1))
            if 13 <= len(digits) <= 19 and _issuer_ok(digits) \
                    and _luhn(digits) and len(set(digits)) > 1:
                add(2, "payment-card", m.start(1), m.end(1), digits)
        for m in SSN_RE.finditer(text):
            area, group, serial = (int(m.group(1)), int(m.group(2)),
                                   int(m.group(3)))
            if 1 <= area <= 899 and area != 666 and group >= 1 \
                    and serial >= 1:
                add(3, "ssn", m.start(), m.end(),
                    f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
        for m in IPV4_RE.finditer(text):
            if _public_ipv4(m.group(1)):
                add(3, "public-ip", m.start(1), m.end(1), m.group(1))
    if "@" in text:
        for m in EMAIL_RE.finditer(text):
            value = m.group(1)
            local, _, domain = value.partition("@")
            if ".." in value or local.startswith(".") \
                    or local.endswith("."):
                continue
            if domain.startswith((".", "-")) or domain.endswith("-"):
                continue
            if _is_reserved_domain(domain):
                continue
            if local.casefold() == "git" \
                    and domain.casefold() in GIT_HOSTS:
                continue
            # scp-like git@host:path is an SSH remote, not an email.
            tail = text[m.end():m.end() + 2]
            if len(tail) == 2 and tail[0] == ":" \
                    and (tail[1].isalnum() or tail[1] in "_/~"):
                continue
            add(3, "email", m.start(1), m.end(1), value.lower())
    if has_digit:
        for m in PHONE_E164_RE.finditer(text):
            digits = re.sub(r"\D", "", m.group(1))
            if 7 <= len(digits) <= 15 and digits[0] != "0" \
                    and not _is_fictional_nanp(digits):
                add(3, "phone", m.start(1), m.end(1), "+" + digits)
        for m in PHONE_00_RE.finditer(text):
            digits = re.sub(r"\D", "", m.group(1))[2:]
            if 7 <= len(digits) <= 15 and digits[0] != "0" \
                    and not _is_fictional_nanp(digits):
                add(3, "phone", m.start(1), m.end(1), "+" + digits)
        for m in PHONE_NANP_RE.finditer(text):
            digits = re.sub(r"\D", "", m.group(1))
            if len(digits) == 10 and digits[0] in "23456789" \
                    and digits[3] in "23456789" \
                    and not _is_fictional_nanp(digits):
                add(3, "phone", m.start(1), m.end(1), digits)
    max_dec = policy["max_geo_decimals"]
    if has_digit and "." in text:
        geo_hits = []
        for rx, swap in ((GEO_PAIR_RE, False), (GEO_LABEL_RE, False),
                         (GEO_LABEL_REV_RE, True)):
            for m in rx.finditer(text):
                lat_s, lng_s = (m.group(2), m.group(1)) if swap \
                    else (m.group(1), m.group(2))
                geo_hits.append((m.start(), m.end(), lat_s, lng_s))
        if any(w in lower for w in ("lat", "lng", "lon")):
            for m in GEO_SINGLE_RE.finditer(text):
                label, value_s = m.group(1).casefold(), m.group(2)
                if label in ("lat", "latitude"):
                    geo_hits.append((m.start(), m.end(), value_s, None))
                else:
                    geo_hits.append((m.start(), m.end(), None, value_s))
        for start, end, lat_s, lng_s in geo_hits:
            try:
                lat = float(lat_s) if lat_s is not None else None
                lng = float(lng_s) if lng_s is not None else None
            except ValueError:
                continue
            if lat is not None and not (-90 <= lat <= 90):
                continue
            if lng is not None and not (-180 <= lng <= 180):
                continue
            if lat == 0 and lng == 0:
                continue
            decimals = [len(v.split(".")[1])
                        for v in (lat_s, lng_s) if v is not None]
            if decimals and max(decimals) > max_dec:
                add(3, "geo-coordinates", start, end,
                    f"{lat_s},{lng_s}")
    # High-entropy heuristic with false-positive controls.
    sensitive_name = implied_sensitivity(field_name) is not None or \
        bool(set(_name_tokens(field_name))
             & {"token", "secret", "key", "auth", "session", "credential"})
    min_len = policy["entropy_min_length"]
    min_bits = policy["entropy_min_bits_per_char"]
    if sensitive_name:
        # Lower bar in sensitively-named fields: 2-class tokens count.
        min_len = min(min_len, 16)
        min_bits = min(min_bits, 3.0)
    for m in TOKEN_RE.finditer(text):
        token = m.group(0).strip(".-_")
        if len(token) < min_len or UUID_RE.match(token):
            continue
        if _is_placeholder(token):
            continue
        classes = sum([
            any(c.islower() for c in token), any(c.isupper() for c in token),
            any(c.isdigit() for c in token),
            any(not c.isalnum() for c in token)])
        pure_hex = bool(re.fullmatch(r"[0-9a-fA-F]+", token))
        if pure_hex:
            # Git SHAs / hashes are common in logs: only flag long hex
            # in a sensitively-named field.
            if not (sensitive_name and len(token) >= 32):
                continue
        elif classes < (2 if sensitive_name else 3):
            continue
        if len(set(token)) < 8:
            continue
        if not sensitive_name and _entropy_fp_shape(token):
            continue
        if _shannon(token) < min_bits:
            continue
        start = text.find(token, m.start())
        add(4, "high-entropy-token", start, start + len(token), token)

    found.sort(key=lambda item: (item[0], item[2], -(item[3] - item[2])))
    accepted, spans = [], []
    for _prio, detector, start, end, normalized in found:
        if any(start < e and s < end for s, e in spans):
            continue
        spans.append((start, end))
        accepted.append({"detector": detector, "start": start, "end": end,
                         "normalized": normalized})
    accepted.sort(key=lambda d: d["start"])
    return accepted


def _entropy_fp_shape(token):
    """Kubernetes pod names and dated file paths are not secrets."""
    if re.fullmatch(
            r"[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)+-[a-z0-9]{5,10}"
            r"(?:-[a-z0-9]{5})?", token):
        return True
    segments = [seg for seg in re.split(r"[-_./]+", token) if seg]
    if len(segments) >= 3 and all(
            (seg.isalpha() and len(seg) >= 2) or seg.isdigit()
            or (len(seg) <= 6 and seg.isalnum()) for seg in segments):
        return True
    return False


def value_fingerprint(salt, normalized):
    return hashlib.sha256(salt + b"\x00" + normalized.encode("utf-8")
                          ).hexdigest()[:16]


def allowlist_hash(normalized):
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Findings
# --------------------------------------------------------------------------
class Finding:
    __slots__ = ("rule", "severity", "status", "subject_type", "subject_id",
                 "field_path", "detector", "count", "fingerprints",
                 "message", "integrity", "waived", "rank")

    def __init__(self, rule, severity, status, subject_type, subject_id,
                 message, field_path=None, detector=None, count=1,
                 fingerprints=None, integrity=False, rank=50):
        self.rule = rule
        self.severity = severity
        self.status = status  # "fail" | "warn"
        self.subject_type = subject_type
        self.subject_id = subject_id
        self.field_path = field_path
        self.detector = detector
        self.count = count
        self.fingerprints = fingerprints or []
        self.message = message
        self.integrity = integrity
        self.waived = False
        self.rank = rank

    @property
    def waivable(self):
        return not self.integrity and self.rule not in (
            "waiver-invalid", "allowlist-invalid", "schema-validation",
            "empty-export", "policy-weakening",
            "sensitive-field-misclassified", "secret-to-third-party-sink")

    def to_dict(self):
        return {
            "rule": self.rule, "severity": self.severity,
            "status": self.status, "subject_type": self.subject_type,
            "subject_id": self.subject_id, "field_path": self.field_path,
            "detector": self.detector, "count": self.count,
            "value_fingerprints": list(self.fingerprints),
            "integrity": self.integrity, "waivable": self.waivable,
            "waived": self.waived, "message": self.message,
        }


_SAFE_ID_CACHE = {}


def safe_id(value, policy):
    """Pseudonymize an identifier that itself matches a detector (or
    carries control characters), so printing it cannot leak or inject
    report lines. Deterministic within the value only."""
    if not isinstance(value, str):
        return "?"
    key = (value, policy.get("entropy_min_length"),
           policy.get("entropy_min_bits_per_char"),
           policy.get("max_geo_decimals"))
    if key in _SAFE_ID_CACHE:
        return _SAFE_ID_CACHE[key]
    if any(ord(c) < 32 or ord(c) == 127 for c in value) \
            or detect(value, policy):
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        shown = f"id-{digest}"
    else:
        shown = value
    if len(_SAFE_ID_CACHE) > 20000:
        _SAFE_ID_CACHE.clear()
    _SAFE_ID_CACHE[key] = shown
    return shown


# --------------------------------------------------------------------------
# Policy merge + hard floors
# --------------------------------------------------------------------------
def validate_policy_obj(obj, label, findings):
    """Return dict of known, well-typed policy entries (may be partial)."""
    out = {}
    if obj is None:
        return out
    if not isinstance(obj, dict):
        findings.append(Finding(
            "schema-validation", "high", "fail", "export", "export",
            f"{label} policy must be an object", rank=40))
        return out
    for key, value in obj.items():
        if key not in POLICY_TYPES:
            # Never echo the unknown name: it is exporter-controlled.
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"{label} policy contains an unknown field", rank=40))
            continue
        kind = POLICY_TYPES[key]
        ok = True
        if value is None:
            ok = False
        elif kind == "int":
            ok = isinstance(value, int) and not isinstance(value, bool) \
                and abs(value) <= 10 ** 9
        elif kind == "number":
            ok = (isinstance(value, (int, float))
                  and not isinstance(value, bool)
                  and math.isfinite(float(value)) and abs(float(value)) <= 1e9)
        elif kind == "list":
            ok = isinstance(value, list)
        elif kind.startswith("enum:"):
            ok = value in kind[5:].split(",")
        if not ok:
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"{label} policy field {key} has an invalid type or value",
                rank=40))
            continue
        out[key] = value
    return out


def merge_policy(embedded, external, findings):
    """external overrides embedded overrides defaults. Returns
    (effective, attempted) where attempted is pre-clamp merged."""
    attempted = dict(DEFAULT_POLICY)
    attempted.update(validate_policy_obj(embedded, "embedded", findings))
    attempted.update(validate_policy_obj(external, "external", findings))
    effective = dict(attempted)
    for key, (kind, bound) in HARD_LIMITS.items():
        value = effective[key]
        weakened = (kind == "max" and value > bound) or \
            (kind == "min" and value < bound)
        if weakened:
            findings.append(Finding(
                "policy-weakening", "high", "fail", "export", "export",
                f"policy {key} attempted to weaken a hard floor and was "
                f"clamped to {bound}", integrity=True, rank=35))
            effective[key] = bound
    # Sanity ranges that are schema errors, not weakening.
    ranges = {
        "min_sampling_fraction": (0, 1), "max_geo_decimals": (0, 10),
        "max_mask_visible_chars": (0, 64), "max_pii_retention_days": (0, 36500),
        "entropy_min_length": (8, 256), "entropy_min_bits_per_char": (0, 8),
        "waiver_max_days": (1, 3650), "small_sample_warn_below": (0, 100000),
    }
    for key, (lo, hi) in ranges.items():
        if not (lo <= effective[key] <= hi):
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"policy field {key} is out of range", rank=40))
            effective[key] = DEFAULT_POLICY[key]
    return effective, attempted


# --------------------------------------------------------------------------
# Schema validation helpers. Messages never echo exporter values or
# unknown field names; context is a structural path like events[3].
# --------------------------------------------------------------------------
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def check_obj(obj, spec, ctx, findings):
    """spec: {field: (kind, required, nullable)} kind in
    str/int/number/bool/list/dict/any. Returns True if obj is a dict."""
    if not isinstance(obj, dict):
        findings.append(Finding("schema-validation", "high", "fail",
                                "export", "export",
                                f"{ctx} must be an object", rank=40))
        return False
    for key in obj:
        if key not in spec:
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"{ctx} contains an unknown field", rank=40))
    for field, (kind, required, nullable) in spec.items():
        if field not in obj:
            if required:
                findings.append(Finding(
                    "schema-validation", "high", "fail", "export", "export",
                    f"{ctx} is missing required field {field}", rank=40))
            continue
        value = obj[field]
        if value is None:
            if not nullable:
                findings.append(Finding(
                    "schema-validation", "high", "fail", "export", "export",
                    f"{ctx}.{field} must not be null", rank=40))
            continue
        ok = {"str": isinstance(value, str), "int": _is_int(value),
              "number": _is_num(value), "bool": isinstance(value, bool),
              "list": isinstance(value, list),
              "dict": isinstance(value, dict), "any": True}[kind]
        if not ok:
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"{ctx}.{field} has the wrong type", rank=40))
    return True


def _valid_id(value):
    return isinstance(value, str) and 1 <= len(value) <= MAX_ID


EVENT_SPEC = {
    "id": ("str", True, False), "timestamp": ("str", True, False),
    "sink_id": ("str", True, False), "message": ("str", True, False),
    "fields": ("dict", True, False),
}
SINK_SPEC = {
    "id": ("str", True, False), "kind": ("str", True, False),
    "retention_days": ("int", True, False),
    "region": ("str", True, True),
    "encryption_at_rest": ("bool", True, False),
    "access_controls": ("list", True, False),
    "dpa_declared": ("bool", True, False),
    "consent_basis": ("str", True, True),
    "receives_pii": ("bool", True, False),
}
FIELD_POLICY_SPEC = {
    "field": ("str", True, False),
    "classification": ("str", True, False),
    "allowed_in_logs": ("bool", True, False),
    "redaction_method": ("str", True, False),
    "hash_salted": ("bool", False, True),
    "hash_keyed": ("bool", False, True),
    "mask_visible_chars": ("int", False, True),
    "truncate_visible_chars": ("int", False, True),
}
SAMPLING_SPEC = {
    "sampling_rate": ("number", True, False),
    "total_events_in_window": ("int", True, False),
    "sampled_events": ("int", True, False),
}
DECLARED_SPEC = {
    "total_leaks": ("int", False, False),
    "secret_leaks": ("int", False, False),
    "pii_leaks": ("int", False, False),
    "events_with_leaks": ("int", False, False),
    "redaction_coverage": ("number", False, False),
}
EXPORT_SPEC = {
    "generated_at": ("str", True, False),
    "origin": ("str", False, True),
    "sampling": ("dict", True, False),
    "events": ("list", True, False),
    "sinks": ("list", True, False),
    "field_policies": ("list", True, False),
    "declared_summary": ("dict", False, True),
    "policy": ("dict", False, False),
}
WAIVER_SPEC = {
    "rule": ("str", True, False), "subject_type": ("str", True, False),
    "subject_id": ("str", True, False), "requester": ("str", True, False),
    "approver": ("str", True, False), "reason": ("str", True, False),
    "expires_at": ("str", True, False),
}
ALLOWLIST_SPEC = {
    "value_sha256": ("str", True, False), "detector": ("str", True, False),
    "reason": ("str", True, False), "approver": ("str", True, False),
    "expires_at": ("str", True, False),
}


# --------------------------------------------------------------------------
# People / reasons (waivers + allowlist)
# --------------------------------------------------------------------------
_HOMOGLYPHS = {
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0445": "x", "\u0443": "y", "\u0456": "i",
    "\u0458": "j", "\u0455": "s", "\u04bb": "h", "\u043c": "m",
    "\u0442": "t", "\u0432": "b", "\u043a": "k", "\u043d": "h",
    "\u03b1": "a", "\u03bf": "o", "\u03b5": "e", "\u03b9": "i",
    "\u03ba": "k", "\u03bd": "v", "\u03c1": "p", "\u03c4": "t",
    "\u03c7": "x", "\u03c5": "u",
}
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "md", "phd", "esq", "dds"}
_NAME_PREFIXES = {"mr", "mrs", "ms", "miss", "dr", "prof"}


def _fold_person(name):
    if not isinstance(name, str):
        return []
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold()
    text = "".join(_HOMOGLYPHS.get(c, c) for c in text)
    text = re.sub(r"[^\w\s\-]", " ", text, flags=re.UNICODE)
    tokens = [t for t in re.split(r"[\s\-]+", text) if t]
    while tokens and tokens[-1] in _NAME_SUFFIXES:
        tokens.pop()
    while tokens and tokens[0] in _NAME_PREFIXES:
        tokens.pop(0)
    return tokens


def _token_matches(short, long_):
    """Initial or bounded 2-char nickname prefix matches a full token.
    'Ann' vs 'Anna' (both >=3) are distinct people."""
    if short == long_:
        return True
    if len(short) == 1 and long_.startswith(short):
        return True
    if len(short) == 2 and len(long_) > 2 and long_.startswith(short):
        return True
    return False


def same_person(a, b):
    """Conservative identity folding for waiver self-approval:
    order-insensitive token sets ('Smith, Alice'), suffix stripping
    ('Alice Smith Jr'), single-token subset ('Bob' vs 'Bob Jones'),
    concatenated initial+surname ('asmith'), surname-initial form
    ('Alice S.'), first-initial form ('A. Smith'), bounded nickname
    prefixes ('Al Smith'), accents and common homoglyphs."""
    ta, tb = _fold_person(a), _fold_person(b)
    if not ta or not tb:
        return True  # empty identity cannot approve
    if sorted(ta) == sorted(tb):
        return True
    if set(ta) <= set(tb) or set(tb) <= set(ta):
        return True
    # Concatenated forms: alicesmith / asmith / smith a / alices.
    for tokens, other in ((ta, tb), (tb, ta)):
        if len(tokens) == 1 and len(other) >= 2:
            joined = "".join(other)
            candidates = {
                joined, other[0][0] + other[-1], other[-1] + other[0][0],
                other[0] + other[-1][0], other[-1][0] + other[0],
                "".join(t[0] for t in other) + other[-1],
            }
            if tokens[0] in candidates:
                return True
    # Every token of the shorter name matches a distinct token of the
    # longer (exact, initial, or bounded nickname prefix).
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    used = [False] * len(long_)
    for token in short:
        for i, candidate in enumerate(long_):
            if not used[i] and _token_matches(token, candidate) \
                    or (not used[i] and _token_matches(candidate, token)):
                used[i] = True
                break
        else:
            return False
    return True


def substantive_reason(reason, min_chars=40, min_words=8):
    if not isinstance(reason, str) or len(reason.strip()) < min_chars:
        return False
    words = re.findall(r"[^\W\d_]+", reason.casefold(), flags=re.UNICODE)
    if len(words) < min_words or len(set(words)) < min_words - 2:
        return False
    meaningful = [w for w in words if w not in FILLER_WORDS and len(w) > 2]
    return len(meaningful) >= min_words - 2


def validate_waivers(raw, policy, now, findings):
    valid = []
    if not isinstance(raw, list):
        return valid
    if len(raw) > MAX_WAIVERS:
        findings.append(Finding("schema-validation", "high", "fail",
                                "export", "export",
                                "waivers exceed the count cap", rank=40))
        raw = raw[:MAX_WAIVERS]
    for i, waiver in enumerate(raw):
        ctx = f"waivers[{i}]"
        before = len(findings)
        if not check_obj(waiver, WAIVER_SPEC, ctx, findings):
            continue
        problems = []
        if waiver.get("rule") not in RULES:
            problems.append("unknown rule")
        if waiver.get("subject_type") not in SUBJECT_TYPES:
            problems.append("unknown subject_type")
        if not _valid_id(waiver.get("subject_id")):
            problems.append("invalid subject_id")
        if same_person(waiver.get("requester"), waiver.get("approver")):
            problems.append("approver is the requester")
        if not substantive_reason(waiver.get("reason")):
            problems.append("reason is not substantive")
        expires = parse_time(waiver.get("expires_at"))
        if expires is None:
            problems.append("expires_at is not a timezone-aware timestamp")
        elif expires > now + timedelta(days=policy["waiver_max_days"]):
            problems.append("expiry exceeds waiver_max_days cap")
        if len(findings) > before:
            problems.append("schema errors")
        if problems:
            findings.append(Finding(
                "waiver-invalid", "high", "fail", "export", "export",
                f"{ctx} is invalid: " + "; ".join(sorted(set(problems))),
                rank=38))
            continue
        if expires <= now:
            findings.append(Finding(
                "waiver-expired", "medium", "warn",
                waiver["subject_type"],
                safe_id(waiver["subject_id"], policy),
                f"waiver for rule {waiver['rule']} has expired", rank=60))
            continue
        valid.append(waiver)
    return valid


def validate_allowlist(raw, policy, now, findings):
    valid = []
    if not isinstance(raw, list):
        return valid
    if len(raw) > MAX_ALLOWLIST:
        findings.append(Finding("schema-validation", "high", "fail",
                                "export", "export",
                                "allowlist exceeds the count cap", rank=40))
        raw = raw[:MAX_ALLOWLIST]
    for i, entry in enumerate(raw):
        ctx = f"allowlist[{i}]"
        before = len(findings)
        if not check_obj(entry, ALLOWLIST_SPEC, ctx, findings):
            continue
        problems = []
        digest = entry.get("value_sha256")
        if not (isinstance(digest, str)
                and re.fullmatch(r"[0-9a-f]{64}", digest)):
            problems.append("value_sha256 must be a lowercase sha256 hex "
                            "digest of the value, never the raw value")
        detector = entry.get("detector")
        if detector not in DETECTOR_NAMES:
            problems.append("unknown detector")
        elif detector in SECRET_DETECTORS:
            problems.append("secret-class detectors can never be allowlisted")
        if not substantive_reason(entry.get("reason"), 30, 6):
            problems.append("reason is not substantive")
        if not _fold_person(entry.get("approver")):
            problems.append("approver is empty")
        expires = parse_time(entry.get("expires_at"))
        if expires is None:
            problems.append("expires_at is not a timezone-aware timestamp")
        elif expires > now + timedelta(days=policy["waiver_max_days"]):
            problems.append("expiry exceeds the expiry cap")
        if len(findings) > before:
            problems.append("schema errors")
        if problems:
            findings.append(Finding(
                "allowlist-invalid", "high", "fail", "export", "export",
                f"{ctx} is invalid: " + "; ".join(sorted(set(problems))),
                rank=38))
            continue
        if expires <= now:
            findings.append(Finding(
                "allowlist-expired", "medium", "warn", "export", "export",
                f"allowlist entry for detector {detector} has expired",
                rank=60))
            continue
        valid.append(entry)
    return valid


# --------------------------------------------------------------------------
# Field walking
# --------------------------------------------------------------------------
def walk_fields(fields, prefix=""):
    """Yield (path, value) for every leaf; dicts/lists recurse.
    List indices collapse to [] so policies declare paths like tags[]."""
    if isinstance(fields, dict):
        if not fields and prefix:
            yield prefix, fields
        for key in sorted(fields, key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from walk_fields(fields[key], path)
    elif isinstance(fields, list):
        if not fields and prefix:
            yield prefix, fields
        for item in fields:
            yield from walk_fields(item, prefix + "[]")
    else:
        yield prefix, fields


def declared_for(path, policies):
    """Exact policy, or nearest declared ancestor (incl. [] containers)."""
    candidate = path
    while candidate:
        if candidate in policies:
            return policies[candidate]
        if candidate.endswith("[]"):
            candidate = candidate[:-2]
            continue
        if "." not in candidate:
            break
        candidate = candidate.rsplit(".", 1)[0]
    return None


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
DETECTOR_RULE = {}
for _d in SECRET_DETECTORS:
    DETECTOR_RULE[_d] = ("secret-leak", "critical", True, 0, "fail")
DETECTOR_RULE["payment-card"] = ("payment-card-leak", "critical", False, 1,
                                 "fail")
DETECTOR_RULE["iban"] = ("iban-leak", "critical", False, 1, "fail")
for _d in ("email", "phone", "geo-coordinates", "ssn",
           "sensitive-pii-value"):
    DETECTOR_RULE[_d] = ("pii-leak", "high", False, 2, "fail")
DETECTOR_RULE["public-ip"] = ("pii-leak", "medium", False, 2, "warn")
DETECTOR_RULE["high-entropy-token"] = ("high-entropy-token", "high",
                                       False, 3, "fail")


def evaluate(export, external_policy, now, salt=None):
    findings = []
    skipped = []
    salt = salt if salt is not None else os.urandom(16)
    if not isinstance(export, dict):
        findings.append(Finding("schema-validation", "high", "fail",
                                "export", "export",
                                "export must be a JSON object", rank=40))
        export = {}
    check_obj(export, EXPORT_SPEC, "export", findings)
    embedded = export.get("policy") if isinstance(export.get("policy"), dict) \
        else None
    if "policy" in export and not isinstance(export.get("policy"), dict):
        embedded = export.get("policy")  # validate_policy_obj flags it
    policy, attempted = merge_policy(embedded, external_policy, findings)

    # Freshness
    generated = parse_time(export.get("generated_at"))
    if generated is None:
        findings.append(Finding(
            "schema-validation", "high", "fail", "export", "export",
            "generated_at must be a timezone-aware ISO-8601 timestamp",
            rank=40))
    else:
        age_hours = (now - generated).total_seconds() / 3600
        if age_hours > policy["max_export_age_hours"]:
            findings.append(Finding(
                "stale-export", "high", "fail", "export", "export",
                f"export is {age_hours:.1f}h old, beyond "
                f"max_export_age_hours={policy['max_export_age_hours']}",
                rank=30))
        if -age_hours * 60 > policy["future_tolerance_minutes"]:
            findings.append(Finding(
                "stale-export", "high", "fail", "export", "export",
                "export generated_at is further in the future than "
                "future_tolerance_minutes allows", rank=30))

    events = export.get("events") if isinstance(export.get("events"), list) else []
    sinks_raw = export.get("sinks") if isinstance(export.get("sinks"), list) else []
    fps_raw = export.get("field_policies") \
        if isinstance(export.get("field_policies"), list) else []
    for name, seq, cap in (("events", events, MAX_EVENTS),
                           ("sinks", sinks_raw, MAX_SINKS),
                           ("field_policies", fps_raw, MAX_FIELD_POLICIES)):
        if len(seq) > cap:
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"{name} exceeds the count cap of {cap}", rank=40))
    events, sinks_raw, fps_raw = (events[:MAX_EVENTS], sinks_raw[:MAX_SINKS],
                                  fps_raw[:MAX_FIELD_POLICIES])
    if not events or not sinks_raw or not fps_raw:
        missing = [n for n, s in (("events", events), ("sinks", sinks_raw),
                                  ("field_policies", fps_raw)) if not s]
        findings.append(Finding(
            "empty-export", "high", "fail", "export", "export",
            "empty export section(s): " + ", ".join(missing)
            + "; empty proves nothing", rank=30))

    # Metadata/identifier strings to scan once the allowlist is known:
    # origin, generated_at, sink fields, field-policy fields, and every
    # object key anywhere in the export (unknown keys included).
    metadata_to_scan = []
    if isinstance(export.get("origin"), str):
        metadata_to_scan.append(("export", "export", "origin",
                                 export["origin"], "", 1))
    if isinstance(export.get("generated_at"), str):
        metadata_to_scan.append(("export", "export", "generated_at",
                                 export["generated_at"], "", 1))
    _key_counts = Counter()
    _stack = [export]
    _nodes = 0
    while _stack and _nodes < 500000:
        _node = _stack.pop()
        _nodes += 1
        if isinstance(_node, dict):
            for _k, _v in _node.items():
                if isinstance(_k, str):
                    _key_counts[_k] += 1
                _stack.append(_v)
        elif isinstance(_node, list):
            _stack.extend(_node)
    for _key, _count in _key_counts.items():
        metadata_to_scan.append(("export", "export", "object key",
                                 _key, "", _count))

    # Sinks
    sinks = {}
    for i, sink in enumerate(sinks_raw):
        if not check_obj(sink, SINK_SPEC, f"sinks[{i}]", findings):
            continue
        sid = sink.get("id")
        if not _valid_id(sid):
            findings.append(Finding("schema-validation", "high", "fail",
                                    "export", "export",
                                    f"sinks[{i}].id is invalid", rank=40))
            continue
        if sid in sinks:
            findings.append(Finding(
                "schema-validation", "high", "fail", "sink",
                safe_id(sid, policy), "duplicate sink id", rank=40))
            continue
        if sink.get("kind") not in SINK_KINDS:
            findings.append(Finding(
                "schema-validation", "high", "fail", "sink",
                safe_id(sid, policy), "sink kind is invalid", rank=40))
        retention = sink.get("retention_days")
        if _is_int(retention) and not (0 <= retention <= 36500):
            findings.append(Finding(
                "schema-validation", "high", "fail", "sink",
                safe_id(sid, policy),
                "retention_days is out of range", rank=40))
        controls = sink.get("access_controls")
        if isinstance(controls, list):
            if len(controls) > MAX_ACCESS_CONTROLS or \
                    not all(isinstance(c, str) and c for c in controls):
                findings.append(Finding(
                    "schema-validation", "high", "fail", "sink",
                    safe_id(sid, policy),
                    "access_controls must be non-empty strings", rank=40))
        sinks[sid] = sink
        for _label in ("id", "kind", "region", "consent_basis"):
            if isinstance(sink.get(_label), str):
                metadata_to_scan.append(
                    ("sink", sid, _label, sink[_label], "", 1))
        if isinstance(controls, list):
            for _control in controls:
                if isinstance(_control, str):
                    metadata_to_scan.append(
                        ("sink", sid, "access_controls", _control, "", 1))

    # Field policies
    field_policies = {}
    for i, fp in enumerate(fps_raw):
        if not check_obj(fp, FIELD_POLICY_SPEC, f"field_policies[{i}]",
                         findings):
            continue
        field = fp.get("field")
        if not _valid_id(field):
            findings.append(Finding(
                "schema-validation", "high", "fail", "export", "export",
                f"field_policies[{i}].field is invalid", rank=40))
            continue
        if field in field_policies:
            findings.append(Finding(
                "schema-validation", "high", "fail", "field",
                safe_id(field, policy),
                "duplicate field policy", rank=40))
            continue
        field_policies[field] = fp
        for _label in ("field", "classification", "redaction_method"):
            if isinstance(fp.get(_label), str):
                metadata_to_scan.append(
                    ("field", field, _label, fp[_label], "", 1))
        shown = safe_id(field, policy)
        classification, method = fp.get("classification"), \
            fp.get("redaction_method")
        if classification not in CLASSIFICATIONS:
            findings.append(Finding(
                "schema-validation", "high", "fail", "field", shown,
                "classification is invalid", rank=40))
            continue
        if method not in REDACTION_METHODS:
            findings.append(Finding(
                "schema-validation", "high", "fail", "field", shown,
                "redaction_method is invalid", rank=40))
            continue
        leaf = field.rsplit(".", 1)[-1].replace("[]", "")
        implied = implied_sensitivity(leaf)
        if implied == "secret" and classification != "secret":
            findings.append(Finding(
                "sensitive-field-misclassified", "critical", "fail",
                "field", shown,
                "field name implies secret sensitivity but classification "
                f"is {classification}", rank=4))
        elif implied == "pii" and classification in ("public", "internal"):
            status = "fail" if method == "none" else "warn"
            findings.append(Finding(
                "sensitive-field-misclassified", "high", status,
                "field", shown,
                "field name implies PII sensitivity but classification "
                f"is {classification}", rank=4))
        if method == "truncate":
            visible = fp.get("truncate_visible_chars")
            if not _is_int(visible):
                visible = fp.get("mask_visible_chars")
            if _is_int(visible) and \
                    visible > policy["max_mask_visible_chars"]:
                findings.append(Finding(
                    "mask-too-visible", "high", "fail", "field", shown,
                    f"truncate keeps {visible} visible chars, beyond "
                    f"max_mask_visible_chars="
                    f"{policy['max_mask_visible_chars']}", rank=5))
        sensitive = classification in ("pii", "secret")
        if sensitive and method == "none":
            findings.append(Finding(
                "unredacted-sensitive-field", "critical", "fail", "field",
                shown, f"{classification} field has redaction method none",
                rank=4))
        if classification == "secret" and method in ("truncate", "mask"):
            findings.append(Finding(
                "unredacted-sensitive-field", "critical", "fail", "field",
                shown, "secret field must be dropped, salted/keyed-hashed, "
                       "or tokenized; truncate/mask still leaks", rank=4))
        if method == "hash" and sensitive and not (
                fp.get("hash_salted") is True or fp.get("hash_keyed") is True):
            findings.append(Finding(
                "unsalted-hash", "high", "fail", "field", shown,
                "hash redaction of a sensitive field must declare "
                "hash_salted or hash_keyed", rank=5))
        if method == "mask":
            visible = fp.get("mask_visible_chars")
            if not _is_int(visible):
                findings.append(Finding(
                    "mask-too-visible", "high", "fail", "field", shown,
                    "mask redaction must declare mask_visible_chars",
                    rank=5))
            elif visible > policy["max_mask_visible_chars"] or visible < 0:
                findings.append(Finding(
                    "mask-too-visible", "high", "fail", "field", shown,
                    f"mask keeps {visible} visible chars, beyond "
                    f"max_mask_visible_chars="
                    f"{policy['max_mask_visible_chars']}", rank=5))
        if fp.get("allowed_in_logs") is False and method != "drop":
            findings.append(Finding(
                "unredacted-sensitive-field", "high", "fail", "field",
                shown, "allowed_in_logs=false requires redaction method "
                       "drop", rank=4))

    waivers = validate_waivers(policy.get("waivers"), policy, now, findings)
    allowlist = validate_allowlist(policy.get("allowlist"), policy, now,
                                   findings)
    allow_index = {(e["detector"], e["value_sha256"]) for e in allowlist}

    # Events: schema, detectors, field policy, routing
    seen_event_ids = set()
    leak_groups = {}  # (rule,event,path,detector) -> Finding
    leaks_by_detector = Counter()
    events_with_leaks = set()
    secret_leaks = pii_leaks = total_leaks = suppressed = 0
    strings_scanned = fields_scanned = metadata_strings_scanned = 0
    sink_observed_pii = defaultdict(bool)
    sink_observed_secret = defaultdict(bool)
    shape_groups = {}
    sink_event_counts = Counter()
    undeclared = Counter()
    not_allowed = Counter()

    def record_leak(subject_type, subject_id, path, hit, count=1):
        """Record one detector hit. Returns True if recorded (not
        allowlist-suppressed). The value is never printed."""
        nonlocal secret_leaks, pii_leaks, total_leaks, suppressed
        detector = hit["detector"]
        if detector not in SECRET_DETECTORS and \
                (detector, allowlist_hash(hit["normalized"])) in allow_index:
            suppressed += count
            return False
        rule, severity, integrity, rank, status = DETECTOR_RULE[detector]
        total_leaks += count
        leaks_by_detector[detector] += count
        if detector in SECRET_DETECTORS:
            secret_leaks += count
        if detector in PII_DETECTORS:
            pii_leaks += count
        if subject_type == "event":
            events_with_leaks.add(subject_id)
        key = (rule, subject_type, subject_id, path, detector)
        fp = value_fingerprint(salt, hit["normalized"])
        if key in leak_groups:
            group = leak_groups[key]
            group.count += count
            if fp not in group.fingerprints and len(group.fingerprints) < 20:
                group.fingerprints.append(fp)
        else:
            shown_subject = safe_id(subject_id, policy)
            shown_path = safe_id(path, policy) if path else None
            if subject_type == "event" and path == "message":
                where = f"message of event {shown_subject}"
            elif subject_type == "event":
                where = f"field {shown_path} of event {shown_subject}"
            else:
                where = f"{shown_path} of {subject_type} {shown_subject}"
            group = Finding(
                rule, severity, status, subject_type, shown_subject,
                f"{detector} detected in {where} (value withheld)",
                field_path=shown_path, detector=detector, count=count,
                fingerprints=[fp], integrity=integrity, rank=rank)
            leak_groups[key] = group
            findings.append(group)
        return True

    def record_shape_mismatch(event_id, path, implied, method):
        key = (event_id, path)
        if key in shape_groups:
            shape_groups[key].count += 1
            return
        shown_path = safe_id(path, policy)
        group = Finding(
            "redaction-shape-mismatch",
            "critical" if implied == "secret" else "high", "fail",
            "event", safe_id(event_id, policy),
            f"{implied}-implied field {shown_path} declares {method} "
            f"redaction but the observed value does not have that "
            f"redaction shape (value withheld)",
            field_path=shown_path, rank=4)
        shape_groups[key] = group
        findings.append(group)

    # Scan metadata/identifier surfaces (origin, generated_at, sink
    # fields, field-policy fields, every object key).
    for _stype, _sid, _label, _value, _fname, _count in metadata_to_scan:
        if not _value:
            continue
        metadata_strings_scanned += _count
        for _hit in detect(_value, policy, _fname):
            record_leak(_stype, _sid, _label, _hit, count=_count)

    for i, event in enumerate(events):
        if not check_obj(event, EVENT_SPEC, f"events[{i}]", findings):
            continue
        event_id = event.get("id")
        if not _valid_id(event_id):
            findings.append(Finding("schema-validation", "high", "fail",
                                    "export", "export",
                                    f"events[{i}].id is invalid", rank=40))
            continue
        if event_id in seen_event_ids:
            findings.append(Finding(
                "schema-validation", "high", "fail", "event",
                safe_id(event_id, policy), "duplicate event id", rank=40))
            continue
        seen_event_ids.add(event_id)
        event_has_pii = False
        event_has_secret = False

        def note_hit(hit):
            nonlocal event_has_pii, event_has_secret
            if hit["detector"] in PII_DETECTORS:
                event_has_pii = True
            if hit["detector"] in SECRET_DETECTORS:
                event_has_secret = True
                event_has_pii = True

        # Identifier surfaces: event id, sink reference, timestamp.
        for _label in ("id", "sink_id", "timestamp"):
            _value = event.get(_label)
            if isinstance(_value, str) and _value:
                metadata_strings_scanned += 1
                for _hit in detect(_value, policy, _label):
                    note_hit(_hit)
                    record_leak("event", event_id, _label, _hit)
        if parse_time(event.get("timestamp")) is None:
            findings.append(Finding(
                "schema-validation", "high", "fail", "event",
                safe_id(event_id, policy),
                "timestamp must be timezone-aware ISO-8601", rank=40))
        sink_id = event.get("sink_id")
        sink = sinks.get(sink_id) if isinstance(sink_id, str) else None
        if sink is None:
            findings.append(Finding(
                "dangling-sink-reference", "high", "fail", "event",
                safe_id(event_id, policy),
                "event is routed to an undeclared sink", rank=6))
        else:
            sink_event_counts[sink_id] += 1
        fields = event.get("fields") if isinstance(event.get("fields"), dict) \
            else {}
        if len(fields) > MAX_FIELDS_PER_EVENT:
            findings.append(Finding(
                "schema-validation", "high", "fail", "event",
                safe_id(event_id, policy),
                "event fields exceed the count cap", rank=40))
        message = event.get("message")
        if isinstance(message, str):
            if len(message) > MAX_MESSAGE:
                findings.append(Finding(
                    "schema-validation", "high", "fail", "event",
                    safe_id(event_id, policy),
                    "message exceeds the length cap", rank=40))
            strings_scanned += 1
            for hit in detect(message, policy, "message"):
                note_hit(hit)
                record_leak("event", event_id, "message", hit)
        nodes = 0
        leaves = list(walk_fields(fields))
        geo_by_parent = defaultdict(dict)
        for path, value in leaves:
            nodes += 1
            if nodes > MAX_NODES_PER_EVENT:
                findings.append(Finding(
                    "schema-validation", "high", "fail", "event",
                    safe_id(event_id, policy),
                    "event field tree exceeds the node cap", rank=40))
                break
            fields_scanned += 1
            fp = declared_for(path, field_policies)
            if fp is None:
                undeclared[path] += 1
            else:
                if fp.get("allowed_in_logs") is False:
                    not_allowed[(event_id, path)] += 1
                if fp.get("classification") in ("pii", "secret"):
                    event_has_pii = True
            leaf_name = path.rsplit(".", 1)[-1].replace("[]", "")
            implied = implied_sensitivity(leaf_name)
            method = fp.get("redaction_method") if fp else None
            if implied:
                event_has_pii = True
            # Geo siblings: numeric or string-numeric lat/lng, any order.
            if leaf_name.casefold() in ("lat", "latitude", "lng", "lon",
                                        "longitude"):
                parent = path.rsplit(".", 1)[0] if "." in path else ""
                coord = "lat" if leaf_name.casefold() in ("lat", "latitude") \
                    else "lng"
                if _is_num(value):
                    text = repr(float(value))
                    decimals = len(text.split(".")[1].rstrip("0")) \
                        if "." in text else 0
                    geo_by_parent[parent][coord] = (float(value), decimals,
                                                    path)
                elif isinstance(value, str) and re.fullmatch(
                        r"-?\d{1,3}\.\d+", value.strip()):
                    geo_by_parent[parent][coord] = (
                        float(value), len(value.strip().split(".")[1]), path)
            recorded = []
            if isinstance(value, str):
                strings_scanned += 1
                for hit in detect(value, policy, leaf_name):
                    if hit["detector"] == "high-entropy-token" and (
                            (method == "hash" and (_digest_shaped(value)
                                                   or implied is None))
                            or (method == "tokenize"
                                and (_tokenized_shaped(value)
                                     or implied is None))):
                        continue
                    note_hit(hit)
                    if record_leak("event", event_id, path, hit):
                        recorded.append(hit)
                if implied and value.strip() \
                        and not _is_placeholder(value) \
                        and not _mask_shaped(
                            value, policy["max_mask_visible_chars"]):
                    if method == "hash":
                        shape_ok = _digest_shaped(value)
                    elif method == "tokenize":
                        shape_ok = _tokenized_shaped(value)
                    elif method == "mask":
                        shape_ok = _mask_shaped(
                            value, policy["max_mask_visible_chars"])
                    elif method == "truncate":
                        visible = None
                        if fp is not None:
                            visible = fp.get("truncate_visible_chars")
                            if not _is_int(visible):
                                visible = fp.get("mask_visible_chars")
                        if not _is_int(visible):
                            visible = policy["max_mask_visible_chars"]
                        shape_ok = len(value.strip().rstrip(".\u2026")) \
                            <= visible
                    else:
                        shape_ok = False
                    relevant = SECRET_DETECTORS if implied == "secret" \
                        else (PII_DETECTORS | SECRET_DETECTORS)
                    already = any(
                        h["detector"] in relevant
                        and h["detector"] != "high-entropy-token"
                        for h in recorded)
                    if method in ("hash", "tokenize", "mask", "truncate",
                                  "drop"):
                        if not shape_ok:
                            record_shape_mismatch(event_id, path, implied,
                                                  method)
                            if not already:
                                hit = {"detector":
                                       "sensitive-secret-value"
                                       if implied == "secret"
                                       else "sensitive-pii-value",
                                       "normalized": value.strip()}
                                note_hit(hit)
                                record_leak("event", event_id, path, hit)
                    elif len(value.strip()) >= 3 and not already:
                        hit = {"detector": "sensitive-secret-value"
                               if implied == "secret"
                               else "sensitive-pii-value",
                               "normalized": value.strip()}
                        note_hit(hit)
                        record_leak("event", event_id, path, hit)
            elif _is_num(value):
                if _is_int(value):
                    digits = str(abs(value))
                    if 13 <= len(digits) <= 19 and _issuer_ok(digits) \
                            and _luhn(digits) and len(set(digits)) > 1:
                        hit = {"detector": "payment-card",
                               "normalized": digits}
                        note_hit(hit)
                        if record_leak("event", event_id, path, hit):
                            recorded.append(hit)
                    phone_named = bool(
                        set(_name_tokens(leaf_name))
                        & {"phone", "mobile", "telephone", "msisdn"})
                    if phone_named and 7 <= len(digits) <= 15 \
                            and digits[0] != "0" and not recorded:
                        hit = {"detector": "phone",
                               "normalized": "+" + digits
                               if len(digits) > 10 else digits}
                        note_hit(hit)
                        if record_leak("event", event_id, path, hit):
                            recorded.append(hit)
                if implied and value != 0:
                    relevant = SECRET_DETECTORS if implied == "secret" \
                        else (PII_DETECTORS | SECRET_DETECTORS)
                    already = any(h["detector"] in relevant
                                  for h in recorded)
                    if method in ("hash", "tokenize", "mask", "truncate",
                                  "drop"):
                        record_shape_mismatch(event_id, path, implied,
                                              method)
                    if not already:
                        hit = {"detector": "sensitive-secret-value"
                               if implied == "secret"
                               else "sensitive-pii-value",
                               "normalized": str(value)}
                        note_hit(hit)
                        record_leak("event", event_id, path, hit)
        for parent, coords in geo_by_parent.items():
            lat = coords.get("lat")
            lng = coords.get("lng")
            precise = False
            shown_path = None
            if lat is not None and -90 <= lat[0] <= 90 \
                    and lat[1] > policy["max_geo_decimals"]:
                precise, shown_path = True, lat[2]
            if lng is not None and -180 <= lng[0] <= 180 \
                    and lng[1] > policy["max_geo_decimals"]:
                precise = True
                shown_path = shown_path or lng[2]
            if lat is not None and lng is not None \
                    and lat[0] == 0 and lng[0] == 0:
                precise = False
            if precise:
                event_has_pii = True
                record_leak("event", event_id, shown_path,
                            {"detector": "geo-coordinates",
                             "normalized": f"{lat[0] if lat else ''},"
                                           f"{lng[0] if lng else ''}"})
        if sink is not None and event_has_pii:
            sink_observed_pii[sink_id] = True
        if sink is not None and event_has_secret:
            sink_observed_secret[sink_id] = True

    for path, count in sorted(undeclared.items()):
        status = "fail" if policy["undeclared_field_action"] == "fail" \
            else "warn"
        findings.append(Finding(
            "undeclared-field", "high" if status == "fail" else "medium",
            status, "field", safe_id(path, policy),
            f"field appears in {count} event(s) with no field policy",
            field_path=safe_id(path, policy), count=count, rank=7))
    for (event_id, path), count in sorted(not_allowed.items()):
        findings.append(Finding(
            "field-not-allowed-in-logs", "critical", "fail", "event",
            safe_id(event_id, policy),
            f"field {safe_id(path, policy)} is not allowed in logs but "
            f"appears in this event", field_path=safe_id(path, policy),
            count=count, rank=2))


    # Sink rules
    sinks_receiving_pii = 0
    for sid, sink in sinks.items():
        shown = safe_id(sid, policy)
        observed = sink_observed_pii.get(sid, False)
        observed_secret = sink_observed_secret.get(sid, False)
        declared_pii = sink.get("receives_pii") is True
        if (observed or observed_secret) \
                and sink.get("receives_pii") is False:
            findings.append(Finding(
                "sink-pii-declaration-mismatch", "critical", "fail", "sink",
                shown, "sink declares receives_pii=false but PII/secret "
                       "content was observed routed to it",
                integrity=True, rank=2))
        if observed_secret and sink.get("kind") == "third_party":
            findings.append(Finding(
                "secret-to-third-party-sink", "critical", "fail", "sink",
                shown, "secret-class content was observed in events "
                       "routed to a third-party sink", rank=0))
        if not (observed or declared_pii or observed_secret):
            continue
        sinks_receiving_pii += 1
        if sink.get("kind") == "third_party":
            basis = sink.get("consent_basis")
            basis_ok = isinstance(basis, str) \
                and len(basis.strip()) >= 8 \
                and any(c.isalpha() for c in basis) \
                and basis.strip().casefold() not in STATUS_WORDS
            if sink.get("dpa_declared") is not True and not basis_ok:
                findings.append(Finding(
                    "third-party-pii-no-basis", "critical", "fail", "sink",
                    shown, "PII reaches a third-party sink with no declared "
                           "DPA or substantive consent/legal basis",
                    rank=2))
            if not sink.get("region"):
                findings.append(Finding(
                    "sink-region-unknown", "medium", "warn", "sink", shown,
                    "third-party sink receiving PII declares no region",
                    rank=20))
        retention = sink.get("retention_days")
        if _is_int(retention) and retention > policy["max_pii_retention_days"]:
            findings.append(Finding(
                "pii-retention-too-long", "high", "fail", "sink", shown,
                f"sink receiving PII retains {retention} days, beyond "
                f"max_pii_retention_days={policy['max_pii_retention_days']}",
                rank=8))
        if sink.get("encryption_at_rest") is not True:
            findings.append(Finding(
                "unencrypted-pii-sink", "high", "fail", "sink", shown,
                "sink receiving PII does not declare encryption at rest",
                rank=8))
        controls = sink.get("access_controls")
        if isinstance(controls, list):
            substantive = [c for c in controls if isinstance(c, str)
                           and len(c.strip()) >= 3
                           and any(ch.isalpha() for ch in c)]
            if not substantive:
                findings.append(Finding(
                    "pii-sink-no-access-controls", "high", "fail", "sink",
                    shown, "sink receiving PII declares no substantive "
                           "access controls", rank=9))

    # Sampling honesty
    sampling = export.get("sampling") if isinstance(
        export.get("sampling"), dict) else {}
    if sampling:
        check_obj(sampling, SAMPLING_SPEC, "sampling", findings)
    rate = sampling.get("sampling_rate")
    total_window = sampling.get("total_events_in_window")
    sampled = sampling.get("sampled_events")
    sampling_fraction = None
    if _is_int(total_window) and _is_int(sampled) and _is_num(rate):
        if total_window < 0 or sampled < 0 or not (0 < rate <= 1):
            findings.append(Finding(
                "sampling-mismatch", "high", "fail", "export", "export",
                "sampling values are out of range", integrity=True, rank=10))
        else:
            if sampled != len(seen_event_ids) and sampled != len(events):
                findings.append(Finding(
                    "sampling-mismatch", "high", "fail", "export", "export",
                    f"sampled_events={sampled} does not reconcile with "
                    f"{len(events)} exported events", integrity=True,
                    rank=10))
            if sampled > total_window:
                findings.append(Finding(
                    "sampling-mismatch", "high", "fail", "export", "export",
                    "sampled_events exceeds total_events_in_window",
                    integrity=True, rank=10))
            elif total_window > 0:
                sampling_fraction = sampled / total_window
                if abs(float(rate) - sampling_fraction) > max(
                        0.001, 0.02 * sampling_fraction):
                    findings.append(Finding(
                        "sampling-mismatch", "high", "fail", "export",
                        "export",
                        "sampling_rate is inconsistent with "
                        "sampled/total", integrity=True, rank=10))
                if sampling_fraction < policy["min_sampling_fraction"]:
                    status = policy["sampling_below_floor_action"]
                    findings.append(Finding(
                        "sampling-too-thin",
                        "high" if status == "fail" else "medium", status,
                        "export", "export",
                        f"sampled {sampled}/{total_window} events "
                        f"({sampling_fraction:.4f}), below "
                        f"min_sampling_fraction="
                        f"{policy['min_sampling_fraction']}; absence of "
                        f"leaks in a sliver proves little", rank=11))
            elif total_window == 0 and sampled > 0:
                findings.append(Finding(
                    "sampling-mismatch", "high", "fail", "export", "export",
                    "total_events_in_window is zero but events were sampled",
                    integrity=True, rank=10))
    if 0 < len(events) < policy["small_sample_warn_below"]:
        findings.append(Finding(
            "small-sample", "medium", "warn", "export", "export",
            f"only {len(events)} sampled events, below "
            f"small_sample_warn_below={policy['small_sample_warn_below']}",
            rank=21))

    # Declared-vs-observed
    sensitive_fields = [fp for fp in field_policies.values()
                        if fp.get("classification") in ("pii", "secret")]
    covered = [fp for fp in sensitive_fields
               if fp.get("redaction_method") not in (None, "none")]
    coverage = (len(covered) / len(sensitive_fields)
                if sensitive_fields else None)
    if coverage is None:
        skipped.append("redaction-coverage (no pii/secret field policies)")
    declared = export.get("declared_summary")
    if declared is None:
        skipped.append("declared-summary cross-check (not supplied)")
        findings.append(Finding(
            "missing-declared-summary", "low", "warn", "export", "export",
            "no declared_summary supplied; declared-vs-observed "
            "cross-check skipped", rank=30))
    elif isinstance(declared, dict):
        check_obj(declared, DECLARED_SPEC, "declared_summary", findings)
        _missing = [k for k in DECLARED_SPEC if k not in declared]
        if _missing:
            skipped.append("declared-summary cross-check for missing "
                           "fields (partial summary)")
            findings.append(Finding(
                "missing-declared-summary", "low", "warn", "export",
                "export",
                f"declared_summary is partial "
                f"({len(DECLARED_SPEC) - len(_missing)}/"
                f"{len(DECLARED_SPEC)} fields); cross-check skipped for "
                f"missing fields", rank=30))
        recomputed = {"total_leaks": total_leaks,
                      "secret_leaks": secret_leaks,
                      "pii_leaks": pii_leaks,
                      "events_with_leaks": len(events_with_leaks)}
        for key, actual in recomputed.items():
            if key in declared and _is_int(declared[key]) and \
                    declared[key] != actual:
                findings.append(Finding(
                    "declared-summary-mismatch", "critical", "fail",
                    "export", "export",
                    f"declared {key}={declared[key]} but recomputed "
                    f"{actual} from raw events", integrity=True, rank=1))
        if "redaction_coverage" in declared and \
                _is_num(declared["redaction_coverage"]):
            if coverage is None or abs(
                    float(declared["redaction_coverage"]) - coverage) > \
                    policy["declared_tolerance"]:
                findings.append(Finding(
                    "declared-summary-mismatch", "critical", "fail",
                    "export", "export",
                    "declared redaction_coverage disagrees with "
                    "recomputation from field policies", integrity=True,
                    rank=1))
    else:
        findings.append(Finding(
            "schema-validation", "high", "fail", "export", "export",
            "declared_summary must be an object or null", rank=40))
    if not any(s.get("kind") == "third_party" for s in sinks.values()):
        skipped.append("third-party sink basis check (no third-party sinks)")
    if not allowlist:
        skipped.append("allowlist suppression (no valid entries)")

    if suppressed:
        findings.append(Finding(
            "allowlist-suppressed", "medium", "warn", "export", "export",
            f"{suppressed} detector hit(s) suppressed by the hash "
            f"allowlist; suppression is audited and never a clean PASS",
            rank=22))

    # Waivers
    waived_count = 0
    for waiver in waivers:
        matched = [f for f in findings
                   if f.status == "fail" and not f.waived
                   and f.rule == waiver["rule"]
                   and f.subject_type == waiver["subject_type"]
                   and f.subject_id == safe_id(waiver["subject_id"], policy)]
        for finding in matched:
            if finding.waivable:
                finding.waived = True
                waived_count += 1
            else:
                findings.append(Finding(
                    "waiver-invalid", "high", "fail",
                    waiver["subject_type"],
                    safe_id(waiver["subject_id"], policy),
                    f"waiver targets unwaivable rule {waiver['rule']}",
                    rank=38))

    active_fails = [f for f in findings if f.status == "fail" and not f.waived]
    warnings = [f for f in findings if f.status == "warn"]
    if active_fails:
        verdict = "FAIL"
    elif waived_count:
        verdict = "PASS_WITH_WAIVERS"
    elif warnings:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"

    findings_sorted = sorted(
        findings, key=lambda f: (f.rank, f.rule, f.subject_type,
                                 str(f.subject_id), str(f.field_path)))
    remediation = []
    seen_actions = set()
    action_for = [
        (0, "Rotate/revoke every leaked secret immediately and purge it "
            "from log storage; treat as compromised."),
        (1, "Purge payment-card/IBAN values from logs and sinks; notify "
            "the payment/privacy owner."),
        (2, "Stop PII flowing to third-party sinks without a DPA/consent "
            "basis, or redact before export."),
        (3, "Investigate high-entropy tokens; allowlist only proven "
            "false positives by hash."),
        (4, "Fix field redaction policies: sensitive fields must drop, "
            "salted/keyed-hash, or tokenize."),
        (5, "Declare salted/keyed hashing and cap mask visibility."),
        (6, "Declare every sink events route to; drop unknown routes."),
        (7, "Declare a field policy for every logged field (fail-closed)."),
        (8, "Shorten PII retention and enable encryption at rest on "
            "PII sinks."),
        (9, "Add access controls to PII sinks."),
        (10, "Fix the exporter so sampling counts reconcile."),
        (11, "Increase the sampling fraction before claiming leak-free."),
        (20, "Declare sink regions for third-party PII processing."),
        (21, "Sample more events before claiming leak-free."),
        (30, "Regenerate a fresh export with a declared summary."),
        (35, "Remove policy weakening; hard floors are not negotiable."),
        (38, "Fix or remove invalid waivers/allowlist entries."),
        (40, "Fix export schema errors at the exporter."),
    ]
    for finding in findings_sorted:
        if finding.waived or finding.status != "fail":
            continue
        for rank, action in action_for:
            if finding.rank == rank and action not in seen_actions:
                seen_actions.add(action)
                remediation.append(action)

    metrics = {
        "events_scanned": len(seen_event_ids),
        "events_exported": len(events),
        "total_events_in_window": total_window if _is_int(total_window)
        else None,
        "sampling_fraction": sampling_fraction,
        "sampling_fraction_display": (
            f"{sampled}/{total_window}" if _is_int(sampled)
            and _is_int(total_window) else None),
        "strings_scanned": strings_scanned,
        "metadata_strings_scanned": metadata_strings_scanned,
        "fields_scanned": fields_scanned,
        "total_leaks": total_leaks,
        "secret_leaks": secret_leaks,
        "pii_leaks": pii_leaks,
        "leaks_by_detector": dict(sorted(leaks_by_detector.items())),
        "events_with_leaks": len(events_with_leaks),
        "events_with_leaks_display":
            f"{len(events_with_leaks)}/{len(seen_event_ids)}",
        "allowlist_suppressed": suppressed,
        "redaction_coverage": coverage,
        "redaction_coverage_display":
            f"{len(covered)}/{len(sensitive_fields)}",
        "sinks_total": len(sinks),
        "sinks_receiving_pii": sinks_receiving_pii,
        "sinks_receiving_pii_display":
            f"{sinks_receiving_pii}/{len(sinks)}",
        "field_policies_total": len(field_policies),
        "undeclared_fields": len(undeclared),
        "waived_findings": waived_count,
        "active_failures": len(active_fails),
        "warnings": len(warnings),
    }
    report = {
        "tool": "log-pii-redaction-leak-guard",
        "version": VERSION,
        "verdict": verdict,
        # generated_at is echoed only when it is a valid timestamp;
        # origin only through safe_id. An exporter string that matches
        # a detector is pseudonymized here and flagged as a leak above.
        "generated_at": export.get("generated_at")
        if generated is not None else None,
        "origin": safe_id(export["origin"], policy)
        if isinstance(export.get("origin"), str) else None,
        "metrics": metrics,
        "findings": [f.to_dict() for f in findings_sorted],
        "skipped_checks": skipped,
        "remediation": remediation,
        "effective_policy": {k: policy[k] for k in sorted(policy)
                             if k not in ("waivers", "allowlist")},
        "waivers_applied": waived_count,
        "fingerprint": fingerprint(export, attempted, policy),
    }
    return report


# --------------------------------------------------------------------------
# Fingerprint + masking
# --------------------------------------------------------------------------
ENTITY_LIST_KEYS = {"events", "sinks", "field_policies", "waivers",
                    "allowlist"}


def _canonical(obj, key=None):
    if isinstance(obj, dict):
        return {k: _canonical(obj[k], k) for k in sorted(obj)}
    if isinstance(obj, list):
        items = [_canonical(v) for v in obj]
        # Order-insensitive only for known entity lists (events, sinks,
        # field policies, waivers, allowlist). A nested list-of-dicts
        # inside field values keeps its order: reordering it changes
        # the fingerprint.
        if key in ENTITY_LIST_KEYS and items and \
                all(isinstance(v, dict) for v in items):
            items.sort(key=lambda v: json.dumps(v, sort_keys=True,
                                                ensure_ascii=False))
        return items
    if isinstance(obj, float) and obj == int(obj) and abs(obj) < 1e15:
        return int(obj)
    return obj


def fingerprint(export, attempted_policy, effective_policy):
    payload = {
        "export": _canonical(export),
        "attempted_policy": _canonical(attempted_policy),
        "effective_policy": _canonical(effective_policy),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


STRUCTURAL_KEYS = {
    "verdict", "rule", "severity", "status", "subject_type", "detector",
    "tool", "version", "integrity", "waivable", "waived",
}


def mask_report(report, export, salt=None):
    """Pseudonymize exporter identifiers in a copy of the report.
    Structural keys/values are never rewritten, even if an id equals a
    structural word. Fingerprint becomes salted so candidates cannot
    be confirmed against it."""
    salt = salt if salt is not None else os.urandom(16)
    identifiers = set()
    if isinstance(export, dict):
        for event in export.get("events") or []:
            if isinstance(event, dict) and isinstance(event.get("id"), str):
                identifiers.add(event["id"])
                if isinstance(event.get("sink_id"), str):
                    identifiers.add(event["sink_id"])
        for sink in export.get("sinks") or []:
            if isinstance(sink, dict) and isinstance(sink.get("id"), str):
                identifiers.add(sink["id"])
        for fp in export.get("field_policies") or []:
            if isinstance(fp, dict) and isinstance(fp.get("field"), str):
                identifiers.add(fp["field"])
        if isinstance(export.get("origin"), str):
            identifiers.add(export["origin"])
        if isinstance(export.get("generated_at"), str):
            identifiers.add(export["generated_at"])
    # Also every subject_id / field_path present in findings.
    for finding in report.get("findings", []):
        for key in ("subject_id", "field_path"):
            if isinstance(finding.get(key), str):
                identifiers.add(finding[key])
    identifiers.discard("")
    mapping = {}
    for ident in identifiers:
        digest = hashlib.sha256(
            salt + b"\x00" + ident.encode("utf-8")).hexdigest()[:12]
        mapping[ident] = f"masked-{digest}"
    # Longest first so dotted ids win over their segments.
    ordered = sorted(mapping, key=len, reverse=True)

    def scrub(value, key=None):
        if isinstance(value, dict):
            return {k: scrub(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v, key) for v in value]
        if isinstance(value, str):
            if key in STRUCTURAL_KEYS:
                return value
            if value in mapping:
                return mapping[value]
            out = value
            for ident in ordered:
                if ident in out:
                    out = out.replace(ident, mapping[ident])
                escaped = ident.encode("unicode_escape").decode("ascii")
                if escaped != ident and escaped in out:
                    out = out.replace(escaped, mapping[ident])
            return out
        return value

    masked = scrub(json.loads(json.dumps(report)))
    masked["fingerprint"] = hashlib.sha256(
        salt + b"\x00" + report["fingerprint"].encode("ascii")
    ).hexdigest()
    masked["masked"] = True
    if masked.get("origin") is not None:
        original = export.get("origin") if isinstance(export, dict) \
            else None
        masked["origin"] = mapping.get(original, "masked")
    return masked


# --------------------------------------------------------------------------
# Template (self-consistent: passes check clean)
# --------------------------------------------------------------------------
def template_export(now=None):
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    events = []
    for i in range(40):
        events.append({
            "id": f"evt-{i:04d}",
            "timestamp": stamp,
            "sink_id": "app-logs",
            "message": "request completed",
            "fields": {
                "service": "checkout-api",
                "level": "info",
                "status_code": 200,
                "duration_ms": 42,
                "user_id_hash": hashlib.sha256(
                    f"template-user-{i}".encode()).hexdigest(),
            },
        })
    return {
        "generated_at": stamp,
        "origin": "log-exporter",
        "sampling": {"sampling_rate": 1.0,
                     "total_events_in_window": 40, "sampled_events": 40},
        "events": events,
        "sinks": [{
            "id": "app-logs", "kind": "internal", "retention_days": 30,
            "region": "eu-west-1", "encryption_at_rest": True,
            "access_controls": ["iam-role:log-readers", "mfa-required"],
            "dpa_declared": False, "consent_basis": None,
            "receives_pii": True,
        }],
        "field_policies": [
            {"field": "service", "classification": "public",
             "allowed_in_logs": True, "redaction_method": "none"},
            {"field": "level", "classification": "public",
             "allowed_in_logs": True, "redaction_method": "none"},
            {"field": "status_code", "classification": "internal",
             "allowed_in_logs": True, "redaction_method": "none"},
            {"field": "duration_ms", "classification": "internal",
             "allowed_in_logs": True, "redaction_method": "none"},
            {"field": "user_id_hash", "classification": "pii",
             "allowed_in_logs": True, "redaction_method": "hash",
             "hash_salted": True, "hash_keyed": False,
             "mask_visible_chars": None},
        ],
        "declared_summary": {"total_leaks": 0, "secret_leaks": 0,
                             "pii_leaks": 0, "events_with_leaks": 0,
                             "redaction_coverage": 1.0},
        "policy": {"waivers": [], "allowlist": []},
    }


def template_policy():
    policy = {k: v for k, v in DEFAULT_POLICY.items()}
    return policy


# --------------------------------------------------------------------------
# Rendering + CLI
# --------------------------------------------------------------------------
def render_text(report):
    lines = [f"verdict: {report['verdict']}",
             f"fingerprint: {report['fingerprint']}"]
    m = report["metrics"]
    lines.append(
        f"events scanned: {m['events_scanned']} "
        f"(sampling {m['sampling_fraction_display']}), "
        f"strings scanned: {m['strings_scanned']}, "
        f"leaks: {m['total_leaks']} "
        f"(secret {m['secret_leaks']}, pii {m['pii_leaks']}), "
        f"events with leaks: {m['events_with_leaks_display']}, "
        f"redaction coverage: {m['redaction_coverage_display']}, "
        f"sinks receiving pii: {m['sinks_receiving_pii_display']}, "
        f"allowlist suppressed: {m['allowlist_suppressed']}, "
        f"waived: {m['waived_findings']}")
    if report["findings"]:
        lines.append("findings:")
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["status"].upper()
            loc = f["subject_type"] + ":" + str(f["subject_id"])
            if f["field_path"]:
                loc += " field:" + str(f["field_path"])
            fps = (" fps:" + ",".join(f["value_fingerprints"])
                   if f["value_fingerprints"] else "")
            lines.append(f"  [{tag}] {f['rule']} ({f['severity']}) {loc} "
                         f"x{f['count']}{fps} - {f['message']}")
    else:
        lines.append("findings: none")
    if report["skipped_checks"]:
        lines.append("skipped checks: " + "; ".join(report["skipped_checks"]))
    if report["remediation"]:
        lines.append("remediation (prioritized):")
        for idx, action in enumerate(report["remediation"], 1):
            lines.append(f"  {idx}. {action}")
    return "\n".join(lines) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Never echo the offending argument: it may itself be a secret.
        self.print_usage(sys.stderr)
        print("error: invalid arguments", file=sys.stderr)
        raise SystemExit(2)


def build_parser():
    parser = _Parser(
        prog="log_pii_guard.py",
        description="Offline gate: PII/secrets leaking into logs/analytics.")
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    check = sub.add_parser("check", help="gate an export (default)")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--now", help="ISO-8601 with UTC offset")
    check.add_argument("--format", choices=("text", "json"), default="text")
    check.add_argument("--masked", action="store_true",
                       help="pseudonymize identifiers for sharing")
    fp = sub.add_parser("fingerprint", help="canonical fingerprint")
    fp.add_argument("export")
    fp.add_argument("--policy")
    fp.add_argument("--masked", action="store_true")
    sub.add_parser("template", help="print a self-consistent export template")
    sub.add_parser("policy-template", help="print the default policy")
    explain = sub.add_parser("explain", help="explain a rule")
    explain.add_argument("rule")
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Default command: bare path means check.
    if argv and argv[0] not in ("check", "fingerprint", "template",
                                "policy-template", "explain",
                                "-h", "--help"):
        argv = ["check"] + argv
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        if args.command == "template":
            print(json.dumps(template_export(), indent=2))
            return 0
        if args.command == "policy-template":
            print(json.dumps(template_policy(), indent=2))
            return 0
        if args.command == "explain":
            text = RULES.get(args.rule)
            if text is None:
                print("unknown rule; known rules: "
                      + ", ".join(sorted(RULES)), file=sys.stderr)
                return 2
            print(f"{args.rule}: {text}")
            return 0
        export = load_file(args.export, "export")
        external = load_file(args.policy, "policy") if args.policy else None
        if external is not None and not isinstance(external, dict):
            raise InputError("policy must be a JSON object")
        if args.command == "fingerprint":
            findings = []
            check_obj(export, EXPORT_SPEC, "export", findings)
            embedded = export.get("policy") if isinstance(export, dict) \
                else None
            policy, attempted = merge_policy(embedded, external, findings)
            if any(f.rule == "schema-validation" for f in findings):
                raise InputError(
                    "export does not match the export schema; "
                    "fingerprint refused")
            value = fingerprint(export, attempted, policy)
            if args.masked:
                value = hashlib.sha256(
                    os.urandom(16) + b"\x00" + value.encode("ascii")
                ).hexdigest()
            print(value)
            return 0
        now = datetime.now(timezone.utc)
        if args.now:
            parsed = parse_time(args.now)
            if parsed is None:
                raise InputError("--now must be timezone-aware ISO-8601")
            now = parsed
        report = evaluate(export, external, now)
        if args.masked:
            report = mask_report(report, export)
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(render_text(report))
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
