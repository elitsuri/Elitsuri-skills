#!/usr/bin/env python3
"""Secrets Rotation & Expiry Guard — offline, metadata-only gate.

Gates a normalized JSON export of a secrets inventory (rotation age,
expiry, ownership, scope/blast radius, storage class, usage staleness,
break-glass hygiene) and returns PASS / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS / FAIL.

METADATA ONLY: a secret *value* anywhere in the export is an unwaivable
integrity failure and is never printed, echoed, or included in any
report (masked or not). The tool is read-only, stdlib-only, and never
touches the network.

Exit codes: 0 = clean PASS only; 1 = FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 = input/usage error (never a traceback).
"""

import argparse
import base64
import hashlib
import json
import math
import re
import secrets as _secrets
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.2.1"
MAX_INPUT_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_SECRETS = 10000
MAX_SERVICES = 10000
MAX_CONSUMERS_PER_SECRET = 1000
MAX_SCOPES = 64
MAX_STRING = 512
MAX_INT = 10 ** 15

TIERS = ("low", "medium", "high", "critical")
TIER_RANK = {t: i for i, t in enumerate(TIERS)}
ENVIRONMENTS = ("prod", "staging", "dev", "test", "shared")
NONPROD_ENVS = ("staging", "dev", "test")
KINDS = ("api_key", "password", "token", "private_key", "certificate",
         "client_secret", "webhook_secret", "db_credential",
         "signing_key", "encryption_key", "ssh_key", "other")
EXPIRY_REQUIRED_KINDS = ("private_key", "certificate", "ssh_key",
                         "signing_key")
STATUSES = ("active", "disabled", "revoked")
PRINCIPALS = ("machine", "human", "mixed")
STORAGE_CLASSES = ("vault", "kms", "hsm", "secrets_manager", "env_file",
                   "repo", "chat", "spreadsheet", "wiki", "ticket",
                   "email", "other")
EXPOSED_STORAGE = ("repo", "chat", "email")          # integrity
WEAK_STORAGE = ("spreadsheet", "wiki", "ticket")     # error
ROTATION_MODES = ("auto", "manual", "none")
ACCESS_LEVELS = ("read", "write", "admin")
SCOPES = ("read", "write", "delete", "admin", "payment", "billing",
          "iam", "root", "deploy", "sign", "decrypt", "encrypt",
          "export", "impersonate", "webhook", "other")
PRIVILEGED_SCOPES = ("delete", "admin", "payment", "billing", "iam",
                     "root", "impersonate", "export")
HIGH_PRIVILEGE_SCOPES = ("admin", "root", "iam", "payment", "impersonate")

# rule -> (default severity, integrity/unwaivable, title, remediation)
RULES = {
    "secret-value-in-export": ("error", True, "Secret value present in export",
        "Remove the value from the export immediately, treat the secret as exposed, rotate it, and re-export metadata only."),
    "secret-value-pattern": ("error", True, "String matching a credential pattern in export",
        "Treat the matched secret as exposed: rotate it, purge the export, and re-export metadata only."),
    "schema-validation": ("error", False, "Schema validation failure",
        "Fix the exporter to emit the documented schema; unknown/mistyped data is never ignored."),
    "empty-export": ("error", False, "Empty secrets inventory",
        "Export the real inventory; an empty export proves nothing."),
    "stale-export": ("error", False, "Export is stale",
        "Re-export the inventory; decisions on old metadata are not evidence."),
    "future-export": ("error", False, "Export timestamp is in the future",
        "Fix exporter clock/timezone handling and re-export."),
    "small-inventory": ("warning", False, "Very small inventory",
        "Confirm the export covers the whole estate, not one corner of it."),
    "duplicate-secret-id": ("error", False, "Duplicate secret id",
        "Make secret ids unique in the exporter; duplicates hide records."),
    "duplicate-service-id": ("error", False, "Duplicate service id",
        "Make service ids unique in the exporter."),
    "dangling-consumer": ("error", False, "Consumer references unknown service",
        "Export every consuming service, or remove the stale consumer reference."),
    "duplicate-consumer": ("warning", False, "Same service listed twice as consumer",
        "Deduplicate consumer entries in the exporter."),
    "policy-hard-floor": ("error", False, "Policy attempts to weaken a hard floor",
        "Raise the policy back inside the hard bounds; the gate clamps and fails either way."),
    "policy-validation": ("error", False, "Policy validation failure",
        "Fix the policy shape; unknown or mistyped policy fields are never ignored."),
    "waiver-invalid": ("error", False, "Waiver is invalid",
        "Fix the waiver (scope, approver, reason, expiry) or remove it."),
    "waiver-expired": ("error", False, "Waiver has expired",
        "Remediate the finding or obtain a fresh, independently approved waiver."),
    "waiver-self-approval": ("error", False, "Waiver approver is the secret owner",
        "Obtain approval from someone other than the owner."),
    "waiver-unused": ("warning", False, "Waiver matches no finding",
        "Remove the stale waiver so the waiver list stays auditable."),
    "declared-summary-mismatch": ("error", True, "Declared summary disagrees with recomputation",
        "Fix the exporter aggregation; declared counts are cross-checked, never trusted."),
    "missing-declared-summary": ("warning", False, "No declared summary to cross-check",
        "Emit declared_summary so exporter aggregation is independently verified."),
    "reused-secret-value": ("error", True, "Same fingerprint_ref on distinct secrets (value reuse)",
        "Rotate every secret sharing the fingerprint to a unique value; reuse couples blast radii."),
    "shared-environment": ("error", False, "Secret shared across prod and non-prod",
        "Issue separate secrets per environment and revoke the shared one."),
    "owner-not-named": ("error", False, "Owner is not a named individual",
        "Assign a named individual owner accountable for rotation."),
    "rotation-interval-too-long": ("error", False, "Rotation interval exceeds policy maximum for tier",
        "Shorten the rotation interval to at most the policy maximum for the tier."),
    "rotation-overdue": ("error", False, "Rotation overdue",
        "Rotate now, revoke the old version after the overlap window, and record evidence."),
    "rotation-due-soon": ("warning", False, "Rotation due soon",
        "Schedule the rotation before the due date."),
    "never-rotated": ("warning", False, "Secret has never been rotated",
        "Perform the first rotation and record rotation evidence."),
    "declared-due-mismatch": ("error", True, "Declared next-rotation date disagrees with recomputation",
        "Fix the exporter due-date computation; the gate recomputes from last rotation + interval."),
    "missing-declared-due": ("warning", False, "No declared next-rotation date to cross-check",
        "Emit declared_next_rotation_due so exporter due-date computation is independently verified."),
    "secret-expired": ("error", False, "Secret has expired",
        "Renew/reissue immediately or revoke; expired credentials break or bypass controls."),
    "secret-expiring-soon": ("warning", False, "Secret expires soon",
        "Renew before expiry and update consumers."),
    "missing-expiry": ("warning", False, "No expiry set",
        "Set an expiry for the credential or document why it cannot expire."),
    "unused-secret": ("warning", False, "Secret unused beyond policy window (revoke candidate)",
        "Confirm no consumer needs it, then revoke; unused live credentials are pure risk."),
    "never-used-secret": ("warning", False, "Secret never used and older than grace period",
        "Revoke it, or document the pending consumer and a review date."),
    "missing-usage-evidence": ("warning", False, "Usage evidence missing (none, or gaps above the floor)",
        "Export last-used/use-count data so staleness can be judged."),
    "partial-usage-evidence": ("error", False, "Usage evidence coverage below the policy floor",
        "Export usage data for the whole inventory; a sliver proves nothing about the rest."),
    "missing-consumer-evidence": ("warning", False, "Consumer evidence missing (none, or gaps above the floor)",
        "Export consuming services so blast radius can be judged."),
    "partial-consumer-evidence": ("error", False, "Consumer evidence coverage below the policy floor",
        "Export consumers for the whole inventory."),
    "missing-fingerprint-evidence": ("warning", False, "Fingerprint evidence missing (none, or gaps above the floor)",
        "Export a one-way fingerprint reference so value reuse can be detected."),
    "partial-fingerprint-evidence": ("error", False, "Fingerprint evidence coverage below the policy floor",
        "Export fingerprint_ref for the whole inventory; reuse is otherwise invisible."),
    "too-many-consumers": ("error", False, "Consumer count exceeds policy maximum for tier",
        "Split the secret per consumer/service to shrink blast radius."),
    "privileged-scope": ("warning", False, "Privileged scope on a broadly consumed secret",
        "Narrow the scope or split consumers; privilege times breadth is blast radius."),
    "scope-tier-mismatch": ("error", False, "Privileged scope but low sensitivity tier",
        "Raise the sensitivity tier to match the scope, or narrow the scope."),
    "human-access-unprotected": ("error", False, "Human access without MFA/approval",
        "Require MFA and approval for human access, or remove human access."),
    "human-session-too-long": ("warning", False, "Human session lifetime exceeds policy",
        "Shorten human session lifetime for this tier."),
    "exposed-storage": ("error", True, "Secret stored in repo/chat/email",
        "Treat as exposed: rotate, purge the location (including history), move to a vault."),
    "weak-storage": ("error", False, "Secret stored in spreadsheet/wiki/ticket",
        "Move to a vault/secrets manager and rotate; the old location may have copies."),
    "env-file-storage": ("warning", False, "Secret stored in env file",
        "Move to a vault/secrets manager with access logging."),
    "not-encrypted-at-rest": ("error", False, "Not encrypted at rest",
        "Enable encryption at rest in the storage system."),
    "no-access-logging": ("error", False, "Access logging/audit disabled",
        "Enable access audit logging so use of the secret is attributable."),
    "rotation-not-automated": ("warning", False, "Rotation is manual or absent",
        "Automate rotation; manual rotation for critical prod secrets fails the gate."),
    "rotation-unverified": ("error", False, "Last rotation not verified",
        "Verify consumers use the new version and record the verification."),
    "old-version-still-active": ("error", False, "Old version still active beyond overlap window",
        "Revoke the old version now; overlap is a bounded migration window, not a second live secret."),
    "overlap-too-long": ("warning", False, "Overlap window exceeds policy maximum",
        "Shorten the overlap window for this tier."),
    "too-many-active-versions": ("error", False, "Too many simultaneously active versions",
        "Revoke superseded versions; at most the policy maximum may be live."),
    "version-inconsistency": ("warning", False, "Version metadata is inconsistent",
        "Reconcile active_version_count with rotation evidence in the exporter."),
    "break-glass-unsealed": ("error", False, "Break-glass secret not sealed",
        "Seal the break-glass secret so any access is evident."),
    "break-glass-no-alarm": ("error", False, "Break-glass access has no alarm",
        "Alarm on any break-glass access."),
    "break-glass-no-approval": ("error", False, "Break-glass access needs no approval",
        "Require approval (or dual control) for break-glass access."),
    "break-glass-untested": ("error", False, "Break-glass secret not tested within cadence",
        "Test the break-glass path and record the test date."),
    "timestamp-inconsistency": ("error", False, "Timestamps are mutually inconsistent",
        "Fix exporter timestamps; inconsistent times invalidate age math."),
    "revoked-still-referenced": ("error", False, "Revoked secret still has consumers",
        "Remove consumer references or reissue; consumers may be failing or using a copy."),
    "used-after-revocation": ("error", True, "Secret used after revocation",
        "Investigate immediately: a revoked value was used — find the copy and rotate dependents."),
    "disabled-with-consumers": ("warning", False, "Disabled secret still has consumers",
        "Re-enable deliberately or remove the consumers."),
    "kind-mismatch": ("warning", False, "Kind/principal combination is a smell",
        "Use a machine credential kind for machine principals (key/token, not password)."),
    "usage-inconsistency": ("warning", False, "Usage fields are inconsistent",
        "Reconcile last_used_at with use_count_30d in the exporter."),
    "principal-inconsistency": ("warning", False, "Principal fields are inconsistent",
        "Reconcile principal_type, human_access and consumer principal types."),
}
INTEGRITY_RULES = {r for r, v in RULES.items() if v[1]}
# Rules a waiver can never waive: every integrity rule, plus the
# export/policy/waiver machinery itself. Waiving staleness, emptiness,
# schema or hard-floor failures would let a waiver manufacture evidence
# the export does not contain, so attempts are rejected as invalid.
NON_WAIVABLE_RULES = INTEGRITY_RULES | {
    "schema-validation", "empty-export", "stale-export", "future-export",
    "policy-hard-floor", "policy-validation",
    "waiver-invalid", "waiver-expired", "waiver-self-approval",
    "waiver-unused",
}

# Keys that indicate a secret VALUE. Presence anywhere = integrity failure.
# Matching is normalized (see _normalize_key/is_value_key): case, `-`/`_`/`.`
# separators and camelCase are folded, so `secret-value`, `secretValue`,
# `apiKey`, `passwd` and friends are caught, not only the spellings below.
VALUE_KEYS = {
    "value", "secret_value", "plaintext", "plain_text",
    "password_value", "token_value", "api_key_value", "private_key_pem",
    "pem", "credential_value", "raw_secret", "secret", "password",
    "passwd", "pass_word", "passphrase", "pass_phrase", "pwd",
    "token", "api_key", "apikey", "private_key", "client_secret",
    "client_secret_value", "webhook_secret", "webhook_secret_value",
    "db_password", "connection_string", "dsn", "bearer_token",
    "access_token", "refresh_token", "auth_token", "authorization",
    "credential", "credentials", "signing_secret", "encryption_key_value",
    "secret_key", "access_key", "session_token", "id_token",
    "session_key", "encryption_key", "signing_key", "key_material",
    "raw_value", "account_key", "shared_access_key",
}
# Segment sequences that mark a compound key as value-like wherever they
# appear (e.g. `my_api_key`, `prod_password_hash` is NOT matched: a hash
# suffix is metadata, see is_value_key). Bare `secret` as a segment is
# deliberately absent: `secret_id`/`secrets` are schema metadata.
_VALUE_SEGMENTS = (
    ("api", "key"), ("private", "key"), ("client", "secret"),
    ("webhook", "secret"), ("access", "token"), ("refresh", "token"),
    ("bearer", "token"), ("auth", "token"), ("session", "token"),
    ("secret", "value"), ("secret", "key"), ("connection", "string"),
    ("session", "key"), ("encryption", "key"), ("signing", "key"),
    ("access", "key"), ("account", "key"), ("key", "material"),
    ("raw", "value"),
)
_VALUE_SEGMENT_WORDS = {"password", "passwd", "passphrase", "plaintext",
                        "credential", "credentials"}
# Suffixes that make a compound key metadata about a value, not the value.
_METADATA_SUFFIXES = ("id", "ref", "name", "hash", "fingerprint", "type",
                      "kind", "count", "at", "date", "version", "policy",
                      "required", "enabled", "expiry", "expires",
                      "rotation", "age", "strength",
                      # password_last_changed / *_updated / *_age_days are
                      # metadata about a value, not the value itself.
                      "changed", "updated", "days", "hours")

REDACTED = "[redacted-credential]"

# Credential-shaped strings. The matched text is never printed: every
# subject/message/source/error string is scrubbed through
# scrub_credentials() before it can reach a report. Each entry is
# (pattern, group-to-redact); group 0 redacts the whole match. Bearer /
# Basic tokens, JWTs, Azure connection strings and `password=`
# assignments need shape validation beyond a regex (prose
# false-positive control, header decoding, segment-order-independent
# expansion), so they live in the helpers below; Bearer/Basic/password
# redact only the token/value, keeping the scheme/label readable.
_CREDENTIAL_PATTERNS = (
    # PEM/OpenSSH/PGP private-key headers (PGP adds a BLOCK suffix).
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"), 0),
    # AWS access key ids: AKIA (long-lived) and ASIA (temporary/STS).
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), 0),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), 0),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{15,}"), 0),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), 0),
    # Stripe secret/restricted/webhook keys (pk_* publishable keys are
    # not secrets and are deliberately not matched).
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"), 0),
    (re.compile(r"\bwhsec_[A-Za-z0-9]{16,}\b"), 0),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), 0),
    # Slack incoming-webhook URL: the whole URL is the credential.
    (re.compile(r"(?:https?://)?hooks\.slack\.com/services/"
                r"[A-Za-z0-9_-]{3,}(?:/[A-Za-z0-9_-]+)*"), 0),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), 0),
    # npm / Hugging Face / DigitalOcean tokens: distinctive prefix
    # plus a long contiguous body (a prose word after the prefix is
    # broken by `_`/`-`/space long before 20 chars).
    (re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b"), 0),
    (re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"), 0),
    (re.compile(r"\bdop_v1_[A-Za-z0-9]{20,}\b"), 0),
    # PyPI tokens are long macaroons; require a digit and an
    # upper-case/underscore in the body so a hyphenated package or
    # registry name (`pypi-distribution-metadata`) stays prose.
    (re.compile(r"\bpypi-(?=[A-Za-z0-9_-]*\d)"
                r"(?=[A-Za-z0-9_-]*[A-Z_])[A-Za-z0-9_-]{20,}"), 0),
    # SendGrid API key: SG.<22>.<43> (a longer tail still contains
    # the key, so the last segment is 43-or-more).
    (re.compile(r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43,}"
                r"(?![A-Za-z0-9_-])"), 0),
    # Telegram bot token: <8-10 digit bot id>:AA<35-ish chars>. The
    # lookbehind (not \b) also catches the api.telegram.org/bot<token>
    # URL form, where a letter directly precedes the digits.
    (re.compile(r"(?<!\d)\d{8,10}:AA[A-Za-z0-9_-]{30,}"
                r"(?![A-Za-z0-9_-])"), 0),
    # Azure: a bare AccountKey=/SharedAccessKey= assignment (the
    # helper below expands this to the WHOLE connection string,
    # whatever order its segments are in — account name, endpoint
    # suffix and all — so topology does not leak either).
    (re.compile(r"(?i)\b(?:AccountKey|SharedAccessKey)\s*=\s*[^\s;]{4,}"), 0),
    # DSN/URL with user:password@ — redact the WHOLE DSN (scheme, host
    # and path included); leaving host/path visible leaks topology.
    (re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"
                r"[^\s\"'<>]+"), 0),
)
# JWT candidate: three base64url segments, header segment starting eyJ
# (base64url of `{"`). Segments may carry `=` padding, and the signature
# segment may be short or empty (alg=none tokens end in a bare dot).
# Candidates are confirmed by decoding the header and requiring a JSON
# object with an `alg` member, so random dotted identifiers are not
# flagged.
_JWT_CANDIDATE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{5,}={0,2}\.[A-Za-z0-9_-]*={0,2}\."
    r"(?:[A-Za-z0-9_-]+={0,2})?")
_BEARER_CANDIDATE = re.compile(
    r"(?i)\bBearer\s+([A-Za-z0-9._~+/=-]{8,})")
_BASIC_CANDIDATE = re.compile(
    r"(?i)\bBasic\s+([A-Za-z0-9+/]+={0,2})")
# Back-compat name (patterns only; JWT/Bearer/Basic live in the helpers).
VALUE_PATTERNS = tuple(p for p, _g in _CREDENTIAL_PATTERNS)


def _jwt_header_ok(candidate):
    header = candidate.split(".", 1)[0].rstrip("=")
    try:
        padded = header + "=" * (-len(header) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(decoded.decode("utf-8"))
    except Exception:
        return False
    return isinstance(parsed, dict) and "alg" in parsed


def _bearer_token_is_credential(token):
    """Bearer <token> shape test. Prose control: "Bearer authentication
    is required" (one lowercase dictionary word) is not a credential.
    A token is credential-shaped when it is >=16 chars with a digit or
    token punctuation, OR alpha-only with length + case mix (>=16 chars
    with at least two upper- and two lower-case letters, so a single
    capitalized word stays prose), OR alpha-only and >=32 chars in any
    case (no prose word after Bearer is that long)."""
    if len(token) >= 16 and any(ch.isdigit() or ch in "._~+/=-"
                                for ch in token):
        return True
    if token.isalpha():
        if len(token) >= 32:
            return True
        upper = sum(ch.isupper() for ch in token)
        lower = sum(ch.islower() for ch in token)
        return len(token) >= 16 and upper >= 2 and lower >= 2
    return False


def _basic_token_is_credential(token):
    """Basic <base64> shape test. Prose control: "Basic authentication
    is required" is not flagged. A token is credential-shaped when it
    base64-decodes to printable `user:password` text, or when it is
    >=16 chars of base64 alphabet with a digit, `+`/`/`/`=`, or a
    strong case mix (a single capitalized/lowercase word stays prose)."""
    if len(token) >= 8:
        try:
            padded = token + "=" * (-len(token) % 4)
            decoded = base64.b64decode(padded.encode("ascii"),
                                        validate=True)
        except Exception:
            decoded = b""
        if decoded and all(32 <= b < 127 for b in decoded):
            user, sep, password = decoded.partition(b":")
            if sep and user and password:
                return True
    if len(token) >= 16:
        upper = sum(ch.isupper() for ch in token)
        lower = sum(ch.islower() for ch in token)
        return (any(ch.isdigit() or ch in "+/=" for ch in token)
                or (upper >= 2 and lower >= 2))
    return False


_AZURE_KEY_ASSIGN = re.compile(
    r"(?i)\b(?:AccountKey|SharedAccessKey)\s*=\s*[^\s;]{4,}")


def _expand_azure_connection_string(text, start, end):
    """Expand an AccountKey=/SharedAccessKey= assignment span to the
    whole semicolon-delimited connection string, whatever order its
    segments are in, so AccountName/EndpointSuffix topology does not
    leak either. Expansion only crosses a `;` into a neighbouring
    `key=value` segment, so surrounding prose is left intact."""
    while start >= 2 and text[start - 1] == ";":
        seg_start = start - 1
        while seg_start > 0 and text[seg_start - 1] not in "; \t\r\n\"'<>":
            seg_start -= 1
        if "=" not in text[seg_start:start - 1]:
            break
        start = seg_start
    while end < len(text) and text[end] == ";":
        seg_end = end + 1
        while seg_end < len(text) and text[seg_end] not in "; \t\r\n\"'<>":
            seg_end += 1
        if "=" not in text[end + 1:seg_end]:
            break
        end = seg_end
    return start, end


def _credential_spans(text):
    """(start, end) spans of credential-shaped substrings in text."""
    spans = []
    for pattern, group in _CREDENTIAL_PATTERNS:
        for match in pattern.finditer(text):
            spans.append(match.span(group))
    for match in _AZURE_KEY_ASSIGN.finditer(text):
        spans.append(_expand_azure_connection_string(
            text, match.start(), match.end()))
    for match in _JWT_CANDIDATE.finditer(text):
        if _jwt_header_ok(match.group(0)):
            spans.append(match.span())
    for match in _BEARER_CANDIDATE.finditer(text):
        if _bearer_token_is_credential(match.group(1)):
            spans.append(match.span(1))
    for match in _BASIC_CANDIDATE.finditer(text):
        if _basic_token_is_credential(match.group(1)):
            spans.append(match.span(1))
    # Merge overlaps so scrubbing replaces each region once.
    spans.sort()
    merged = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def contains_credential(text):
    return isinstance(text, str) and bool(_credential_spans(text))


def scrub_credentials(text):
    """Replace every credential-shaped substring with a constant
    placeholder. Applied to subjects, messages, source_system, waiver
    records and error strings in every format, masked or not — an id or
    provenance string that IS a credential must never be printed."""
    if not isinstance(text, str) or not text:
        return text
    spans = _credential_spans(text)
    if not spans:
        return text
    out, pos = [], 0
    for start, end in spans:
        out.append(text[pos:start])
        out.append(REDACTED)
        pos = end
    out.append(text[pos:])
    return "".join(out)


def scrub_value(node):
    """Deep-scrub strings in a report fragment (dict keys included:
    a credential used as a key must not survive either)."""
    if isinstance(node, str):
        return scrub_credentials(node)
    if isinstance(node, dict):
        return {scrub_credentials(k) if isinstance(k, str) else k:
                scrub_value(v) for k, v in node.items()}
    if isinstance(node, list):
        return [scrub_value(v) for v in node]
    return node


def _normalize_key(key):
    """Fold a JSON key for value-like matching: camelCase split,
    separators to `_`, casefold. `secret-value`/`secretValue` ->
    `secret_value`; `apiKey` -> `api_key`."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").casefold()
    return re.sub(r"_+", "_", text)


def is_value_key(key):
    """True if a JSON key name indicates a secret value. Known schema/
    policy keys are never value-like (`secret_id`, `fingerprint_ref`,
    `kind: password` is a value, not a key). Compound keys ending in a
    metadata suffix (`api_key_id`, `password_hash`) are metadata."""
    if not isinstance(key, str) or key in _KNOWN_SCHEMA_KEYS:
        return False
    norm = _normalize_key(key)
    if not norm:
        return False
    if norm in VALUE_KEYS or norm.replace("_", "") in {
            k.replace("_", "") for k in VALUE_KEYS}:
        return True
    segments = norm.split("_")
    if segments[-1] in _METADATA_SUFFIXES and len(segments) > 1:
        return False
    if any(seg in _VALUE_SEGMENT_WORDS for seg in segments):
        return True
    for seq in _VALUE_SEGMENTS:
        n = len(seq)
        if any(tuple(segments[i:i + n]) == seq
               for i in range(len(segments) - n + 1)):
            return True
    # `<anything>_value` where the stem smells like a credential.
    if segments[-1] == "value" and any(
            seg in {"secret", "password", "token", "key", "credential",
                    "passwd"} for seg in segments[:-1]):
        return True
    return False

PLACEHOLDER_OWNERS = {
    "", "tbd", "unknown", "n/a", "na", "none", "null", "admin",
    "administrator", "owner", "team", "security", "devops", "platform",
    "system", "service", "group", "shared", "unassigned", "root",
    "support", "engineering", "it", "ops", "sre", "oncall", "on-call",
}
TEAM_WORDS = {"team", "group", "dept", "department", "squad", "tribe",
              "guild", "chapter", "unit", "division"}
FILLER_REASONS = {
    "ok", "approved", "n/a", "na", "none", "needed", "required",
    "business need", "temporary", "temp", "later", "todo", "fix later",
    "accepted risk", "risk accepted", "as discussed", "per request",
    "see ticket", "will fix", "in progress", "known issue",
}

TOP_FIELDS = {"generated_at", "source_system", "services", "secrets",
              "declared_summary", "policy"}
SERVICE_FIELDS = {"service_id", "environment"}
SECRET_FIELDS = {
    "secret_id", "fingerprint_ref", "kind", "sensitivity", "environment",
    "status", "owner", "created_at", "last_rotated_at",
    "rotation_interval_days", "declared_next_rotation_due", "expires_at",
    "revoked_at", "usage", "consumers", "scopes", "principal_type",
    "human_access", "storage_class", "encrypted_at_rest",
    "access_logging", "rotation_mode", "rotation_evidence",
    "active_version_count", "break_glass",
}
CONSUMER_FIELDS = {"service_id", "access_level", "principal_type"}
USAGE_FIELDS = {"last_used_at", "use_count_30d"}
HUMAN_ACCESS_FIELDS = {"mfa_enabled", "approval_required",
                       "max_session_hours"}
ROTATION_EVIDENCE_FIELDS = {"verified", "old_version_revoked",
                            "overlap_window_days"}
BREAK_GLASS_FIELDS = {"sealed", "alarm_enabled", "approval_required",
                      "last_tested_at"}
DECLARED_FIELDS = {"total_secrets", "active_secrets", "overdue_count",
                   "expired_count", "by_tier", "by_environment"}
WAIVER_FIELDS = {"rule", "secret_id", "approver", "reason",
                 "approved_at", "expires_at"}
# Only these fields may be present-but-null.
NULLABLE = {
    "fingerprint_ref", "last_rotated_at", "declared_next_rotation_due",
    "expires_at", "revoked_at", "usage", "human_access",
    "rotation_evidence", "break_glass", "declared_summary",
    "last_used_at", "last_tested_at", "secret_id",  # secret_id: waiver scope
}

# Policy: tier dicts and scalars, each with hard bounds the export/policy
# cannot weaken past. (default, hard_min, hard_max)
TIER_POLICY = {
    "max_rotation_days": {"low": (365, 1, 730), "medium": (180, 1, 365),
                          "high": (90, 1, 180), "critical": (30, 1, 90)},
    "expiry_warn_days": {"low": (7, 1, 365), "medium": (14, 3, 365),
                         "high": (30, 7, 365), "critical": (30, 14, 365)},
    "unused_revoke_days": {"low": (180, 1, 730), "medium": (90, 1, 365),
                           "high": (60, 1, 180), "critical": (30, 1, 90)},
    "max_consumers": {"low": (25, 1, 100), "medium": (10, 1, 25),
                      "high": (5, 1, 10), "critical": (3, 1, 5)},
    "max_overlap_days": {"low": (30, 0, 90), "medium": (14, 0, 30),
                         "high": (7, 0, 14), "critical": (3, 0, 7)},
    "max_human_session_hours": {"low": (24, 1, 72), "medium": (12, 1, 48),
                                "high": (8, 1, 24), "critical": (4, 1, 8)},
}
SCALAR_POLICY = {
    "due_soon_warn_days": (14, 3, 90),
    "never_used_grace_days": (30, 0, 90),
    "max_active_versions": (2, 1, 2),
    "break_glass_test_interval_days": (90, 7, 180),
    "max_export_age_hours": (72, 1, 168),
    "future_tolerance_minutes": (5, 0, 60),
    "min_usage_evidence_rate": (0.9, 0.5, 1.0),
    "min_consumer_evidence_rate": (0.9, 0.5, 1.0),
    "min_fingerprint_evidence_rate": (0.9, 0.5, 1.0),
    "waiver_max_days": (90, 1, 90),
    "small_inventory_warn_below": (2, 2, 50),
}
POLICY_FIELDS = set(TIER_POLICY) | set(SCALAR_POLICY) | {"waivers"}
# Every legitimate key in the export/policy schema; never value-like,
# however credential-adjacent the name (`secret_id`, `secrets`, ...).
_KNOWN_SCHEMA_KEYS = (
    TOP_FIELDS | SERVICE_FIELDS | SECRET_FIELDS | CONSUMER_FIELDS
    | USAGE_FIELDS | HUMAN_ACCESS_FIELDS | ROTATION_EVIDENCE_FIELDS
    | BREAK_GLASS_FIELDS | DECLARED_FIELDS | WAIVER_FIELDS
    | POLICY_FIELDS | set(TIERS) | set(ENVIRONMENTS))


class InputError(Exception):
    """Clean input/usage error -> exit 2, never a traceback."""


# --------------------------------------------------------------------------
# Input loading (hostile-input safe)
# --------------------------------------------------------------------------

def _reject_constant(name):
    raise InputError(f"non-finite JSON constant {name} is not allowed")


def _parse_int(text):
    if len(text.lstrip("-")) > 19:
        raise InputError("integer magnitude beyond plausibility cap")
    return int(text)


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value) or abs(value) > MAX_INT:
        raise InputError("number magnitude beyond plausibility cap")
    return value


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError("duplicate JSON object key")
        obj[key] = value
    return obj


def load_json_bytes(raw, what="export"):
    if len(raw) > MAX_INPUT_BYTES:
        raise InputError(f"{what} exceeds 5 MB input cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{what} is not valid UTF-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_keys,
                          parse_constant=_reject_constant,
                          parse_int=_parse_int, parse_float=_parse_float)
    except InputError:
        raise
    except RecursionError:
        raise InputError(f"{what} nesting exceeds {MAX_DEPTH} levels")
    except (json.JSONDecodeError, ValueError) as exc:
        raise InputError(f"{what} is not valid JSON: {exc.msg if hasattr(exc, 'msg') else 'parse error'}")
    _check_depth_and_surrogates(data, what)
    return data


def _check_depth_and_surrogates(data, what):
    stack = [(data, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise InputError(f"{what} nesting exceeds {MAX_DEPTH} levels")
        if isinstance(node, dict):
            for key, value in node.items():
                _check_surrogates(key, what)
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            stack.extend((v, depth + 1) for v in node)
        elif isinstance(node, str):
            _check_surrogates(node, what)


def _check_surrogates(text, what):
    for ch in text:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError(f"{what} contains a lone surrogate")


def load_json_file(path, what="export"):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read {what} file: {exc.strerror or 'io error'}")
    return load_json_bytes(raw, what)


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def parse_ts(value):
    """Parse ISO-8601 datetime with offset, or date. Returns
    (datetime_utc, was_date_only) or (None, False). Naive -> (None, False)
    with sentinel 'naive' via second element 'naive'."""
    if not isinstance(value, str) or not value.strip():
        return None, False
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            dt = datetime.strptime(text, "%Y-%m-%d").replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None, False
        return dt, True
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None, False
    if dt.tzinfo is None:
        return None, "naive"
    return dt.astimezone(timezone.utc), False


def parse_now_arg(text):
    if text is None:
        return datetime.now(timezone.utc)
    dt, was_date = parse_ts(text)
    if dt is None or was_date is True:
        raise InputError("--now must be an ISO-8601 datetime with UTC offset")
    return dt


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


_HOMOGLYPHS = {}
for _src, _dst in (("аеорсхуАВЕКМНОРСТХ", "aeopcxyABEKMHOPCTX"),
                   ("αειορτυχΑΒΕΗΙΚΜΝΟΡΤΧΖ", "aeioppyxABEHIKMNOPTXZ"),
                   ("іјѕһІЈЅҺ", "ijshIJSH")):
    for _a, _b in zip(_src, _dst):
        _HOMOGLYPHS[_a] = _b
_NICKNAMES = {"bob": "robert", "rob": "robert", "bill": "william",
              "will": "william", "jim": "james", "jimmy": "james",
              "joe": "joseph", "mike": "michael", "mick": "michael",
              "dave": "david", "steve": "steven", "chris": "christopher",
              "tom": "thomas", "dan": "daniel", "sam": "samuel",
              "ben": "benjamin", "alex": "alexander", "nick": "nicholas",
              "kate": "katherine", "liz": "elizabeth", "beth": "elizabeth"}


def fold_person(name):
    """Unicode-aware person-name folding: accents, case, homoglyphs,
    punctuation, 'Surname, First' order, nicknames."""
    if not isinstance(name, str):
        return []
    text = "".join(_HOMOGLYPHS.get(ch, ch) for ch in name)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    if "," in text:  # "Smith, John" -> "john smith"
        parts = [p.strip() for p in text.split(",", 1)]
        if len(parts) == 2 and all(parts):
            text = parts[1] + " " + parts[0]
    tokens = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
    return [_NICKNAMES.get(t, t) for t in tokens]


def same_person(a, b):
    """True if two names plausibly denote the same person, including
    initial forms ('J. Smith' vs 'John Smith'). 'Ann' != 'Anna' and
    'Chris' != 'Christopher' as *surnames/first names* unless nickname
    folding maps them; initials only match a full token's first letter."""
    ta, tb = fold_person(a), fold_person(b)
    if not ta or not tb:
        return False
    if ta == tb or sorted(ta) == sorted(tb):
        return True
    if len(ta) == len(tb):
        ok = True
        for x, y in zip(ta, tb):
            if x == y:
                continue
            if len(x) == 1 and y.startswith(x):
                continue
            if len(y) == 1 and x.startswith(y):
                continue
            ok = False
            break
        if ok:
            return True
    # "J Smith" vs "John A Smith": same surname + first initial.
    if ta[-1] == tb[-1] and len(ta[-1]) > 1 and ta[0][0] == tb[0][0]:
        if len(ta[0]) == 1 or len(tb[0]) == 1:
            return True
    return False


def owner_is_named(owner):
    """A named individual: >=2 tokens, no placeholder/team words,
    not an email address or a bare handle."""
    if not isinstance(owner, str) or "@" in owner:
        return False
    if any(ch.isdigit() for ch in owner):
        return False  # "Dana123 Levi" is a handle, not a named individual
    tokens = fold_person(owner)
    if len(tokens) < 2:
        return False
    joined = " ".join(tokens)
    if joined in PLACEHOLDER_OWNERS:
        return False
    if any(t in PLACEHOLDER_OWNERS or t in TEAM_WORDS for t in tokens):
        return False
    if all(len(t) == 1 for t in tokens):
        return False
    return True


def reason_is_substantive(reason):
    if not isinstance(reason, str):
        return False
    text = " ".join(reason.split())
    if len(text) < 40:
        return False
    if text.casefold().rstrip(".") in FILLER_REASONS:
        return False
    words = re.findall(r"[^\W_]+", text.casefold())
    if len(words) < 6 or len(set(words)) < 5:
        return False
    return True


# --------------------------------------------------------------------------
# Findings collector
# --------------------------------------------------------------------------

class Gate:
    def __init__(self, now, masked=False):
        self.now = now
        self.masked = masked
        self.findings = []
        self.sensitive = set()       # strings to pseudonymize when masked
        self.skipped = {}            # check -> {eligible, evaluated, reason}
        self.waivers_applied = []
        self.waivers_rejected = []

    def add(self, rule, subject=None, message="", severity=None,
            tier=None, details=None):
        default_sev, integrity, title, _action = RULES[rule]
        # Never-printed promise, enforced centrally: a subject, message
        # or detail that itself contains a credential-shaped string
        # (e.g. a secret_id that IS an AWS key) is redacted here, so no
        # renderer or format can leak it.
        self.findings.append({
            "rule": rule,
            "severity": severity or default_sev,
            "integrity": integrity,
            "subject": scrub_credentials(subject)
                       if isinstance(subject, str) else subject,
            "tier": tier,
            "title": title,
            "message": scrub_credentials(message or title),
            "details": scrub_value(details or {}),
            "waived": False,
        })

    def schema(self, message, subject=None):
        self.add("schema-validation", subject=subject, message=message)

    def skip(self, check, eligible, evaluated, reason):
        entry = self.skipped.setdefault(
            check, {"check": check, "eligible": 0, "evaluated": 0,
                    "reason": reason})
        entry["eligible"] += eligible
        entry["evaluated"] += evaluated

    def register_sensitive(self, value):
        if isinstance(value, str) and value:
            self.sensitive.add(value)


# --------------------------------------------------------------------------
# Policy resolution with hard floors
# --------------------------------------------------------------------------

def default_policy():
    pol = {}
    for field, tiers in TIER_POLICY.items():
        pol[field] = {t: tiers[t][0] for t in TIERS}
    for field, (default, _lo, _hi) in SCALAR_POLICY.items():
        pol[field] = default
    pol["waivers"] = []
    return pol


def resolve_policy(gate, embedded, override):
    """Merge defaults <- embedded <- --policy file (per-field; tier dicts
    merge per tier; waivers replace wholesale when present). Returns
    (effective, attempted_raw_merged, source_label). Hard bounds clamp
    and FAIL via policy-hard-floor."""
    source = "defaults"
    merged = {}
    if isinstance(embedded, dict) and embedded:
        merged.update(embedded)
        source = "embedded"
    if isinstance(override, dict):
        for key, value in override.items():
            if key in TIER_POLICY and isinstance(value, dict) \
                    and isinstance(merged.get(key), dict):
                combined = dict(merged[key])
                combined.update(value)
                merged[key] = combined
            else:
                merged[key] = value
        source = "policy-file" if source == "defaults" else "policy-file+embedded"

    effective = default_policy()
    for key in merged:
        if key not in POLICY_FIELDS and not is_value_key(key) \
                and not contains_credential(key):
            # Credential/value-like policy keys are integrity findings
            # from the value scan, not waivable policy-validation.
            gate.register_sensitive(key)
            shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
            gate.add("policy-validation",
                     message=f"Policy contains {shown}; unknown policy fields are rejected.")
    for field, tiers in TIER_POLICY.items():
        raw = merged.get(field)
        if raw is None:
            continue
        if not isinstance(raw, dict):
            gate.add("policy-validation",
                     message=f"Policy {field} must be an object keyed by tier.")
            continue
        for tier_key in raw:
            if tier_key not in TIERS and not is_value_key(tier_key) \
                    and not contains_credential(tier_key):
                gate.register_sensitive(tier_key)
                shown = "an unknown tier" if gate.masked else f"unknown tier {tier_key!r}"
                gate.add("policy-validation",
                         message=f"Policy {field} contains {shown}.")
        for tier in TIERS:
            if tier not in raw:
                continue
            value = raw[tier]
            _default, lo, hi = tiers[tier]
            if not is_number(value) or not math.isfinite(value) \
                    or abs(value) > MAX_INT:
                gate.add("policy-validation",
                         message=f"Policy {field}.{tier} must be a finite number.")
                continue
            if value < lo or value > hi:
                gate.add("policy-hard-floor",
                         message=(f"Policy {field}.{tier}={value} is outside hard "
                                  f"bounds [{lo}, {hi}]; clamped to "
                                  f"{min(max(value, lo), hi)}."))
                value = min(max(value, lo), hi)
            effective[field][tier] = value
    for field, (default, lo, hi) in SCALAR_POLICY.items():
        if field not in merged:
            continue
        value = merged[field]
        if not is_number(value) or not math.isfinite(value) \
                or abs(value) > MAX_INT:
            gate.add("policy-validation",
                     message=f"Policy {field} must be a finite number.")
            continue
        if value < lo or value > hi:
            gate.add("policy-hard-floor",
                     message=(f"Policy {field}={value} is outside hard bounds "
                              f"[{lo}, {hi}]; clamped to {min(max(value, lo), hi)}."))
            value = min(max(value, lo), hi)
        effective[field] = value
    waivers = merged.get("waivers", [])
    if not isinstance(waivers, list):
        gate.add("policy-validation", message="Policy waivers must be a list.")
        waivers = []
    effective["waivers"] = waivers
    return effective, merged, source


# --------------------------------------------------------------------------
# Schema validation helpers
# --------------------------------------------------------------------------

def check_unknown(gate, obj, allowed, where, subject=None):
    for key in obj:
        if is_value_key(key) or contains_credential(key):
            continue  # unwaivable integrity via scan_for_values, never
            # a waivable schema finding, and the key is never printed
        if key not in allowed:
            gate.register_sensitive(key)
            shown = "an unknown field" if gate.masked else f"unknown field {key!r}"
            gate.schema(f"{where} contains {shown}.", subject=subject)


def scan_for_values(gate, node, path="export", subject=None):
    """Reject secret values anywhere: value-like keys (normalized
    matching), credential-shaped key NAMES, and credential-shaped
    strings (incl. JWTs and Bearer tokens). Nothing matched is ever
    recorded or printed; paths use a redacted segment for such keys."""
    if isinstance(node, dict):
        for key, value in node.items():
            if contains_credential(key):
                gate.add("secret-value-pattern", subject=subject,
                         message=(f"Credential-shaped field name at {path} — "
                                  "treated as exposed; the name is not shown."))
                scan_for_values(gate, value, f"{path}.{REDACTED}", subject)
                continue
            if is_value_key(key):
                gate.add("secret-value-in-export", subject=subject,
                         message=(f"Value-like field at {path} — exports must "
                                  "contain metadata only; the value is not shown."))
                continue  # do not descend into / record the value
            scan_for_values(gate, value, f"{path}.{key}", subject)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            scan_for_values(gate, value, f"{path}[{i}]", subject)
    elif isinstance(node, str):
        if contains_credential(node):
            gate.add("secret-value-pattern", subject=subject,
                     message=(f"Credential-shaped string at {path} — "
                              "treated as exposed; the string is not shown."))


def req_string(gate, obj, field, where, subject=None, max_len=MAX_STRING):
    value = obj.get(field)
    if not isinstance(value, str) or not value.strip():
        gate.schema(f"{where}.{field} must be a non-empty string.", subject)
        return None
    if len(value) > max_len:
        gate.schema(f"{where}.{field} exceeds {max_len} characters.", subject)
        return None
    return value


def req_enum(gate, obj, field, allowed, where, subject=None):
    value = obj.get(field)
    if value not in allowed:
        gate.schema(f"{where}.{field} must be one of {', '.join(allowed)}.",
                    subject)
        return None
    return value


def req_bool(gate, obj, field, where, subject=None):
    value = obj.get(field)
    if not isinstance(value, bool):
        gate.schema(f"{where}.{field} must be a boolean.", subject)
        return None
    return value


def req_int(gate, obj, field, where, lo, hi, subject=None):
    value = obj.get(field)
    if not is_int(value) or value < lo or value > hi:
        gate.schema(f"{where}.{field} must be an integer in [{lo}, {hi}].",
                    subject)
        return None
    return value


def opt_ts(gate, obj, field, where, subject=None, allow_date=False):
    """Nullable timestamp field. Returns datetime or None; schema finding
    on malformed/naive values."""
    value = obj.get(field)
    if value is None:
        return None
    dt, was_date = parse_ts(value)
    if dt is None:
        gate.schema(f"{where}.{field} must be an ISO-8601 datetime with "
                    "UTC offset" + (" or a date." if allow_date else "."),
                    subject)
        return None
    if was_date and not allow_date:
        gate.schema(f"{where}.{field} must be a datetime with UTC offset, "
                    "not a bare date.", subject)
        return None
    return dt


def req_ts(gate, obj, field, where, subject=None):
    if obj.get(field) is None:
        gate.schema(f"{where}.{field} is required (present-but-null or missing).",
                    subject)
        return None
    return opt_ts(gate, obj, field, where, subject)


def check_present_null(gate, obj, allowed, where, subject=None):
    for field in allowed:
        if field in obj and obj[field] is None and field not in NULLABLE:
            gate.schema(f"{where}.{field} is present-but-null; only named "
                        "nullable scalars may be null.", subject)
        if field not in obj and field not in NULLABLE:
            gate.schema(f"{where}.{field} is missing.", subject)


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def evaluate(export, policy_override=None, now=None, masked=False):
    if now is None:
        now = datetime.now(timezone.utc)
    gate = Gate(now, masked=masked)
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    generated_raw = export.get("generated_at")
    generated_at, gen_was_date = parse_ts(generated_raw)
    if generated_at is None or gen_was_date:
        raise InputError("export generated_at must be an ISO-8601 datetime "
                         "with UTC offset")
    if policy_override is not None and not isinstance(policy_override, dict):
        raise InputError("policy file must contain a JSON object")

    # Value scan FIRST, over everything: a credential in a waiver
    # reason, a key name, an id or source_system is exposure, and the
    # integrity finding must exist before any waivable schema/policy
    # finding about the same key. The --policy file is scanned too.
    scan_for_values(gate, {k: v for k, v in export.items() if k != "secrets"})
    raw_secrets = export.get("secrets")
    if isinstance(raw_secrets, list):
        for entry in raw_secrets:
            subj = entry.get("secret_id") if isinstance(entry, dict) else None
            if not isinstance(subj, str):
                subj = None
            scan_for_values(gate, entry, "secrets[]", subject=subj)
    if policy_override is not None:
        scan_for_values(gate, policy_override, "policy")

    check_unknown(gate, export, TOP_FIELDS, "export")
    check_present_null(gate, export,
                       TOP_FIELDS - {"declared_summary", "policy"}, "export")
    source_system = export.get("source_system")
    if not isinstance(source_system, str) or not source_system.strip() \
            or len(source_system) > MAX_STRING:
        gate.schema("export.source_system must be a non-empty string.")
        source_system = None
    else:
        gate.register_sensitive(source_system)

    embedded_policy = export.get("policy")
    if embedded_policy is not None and not isinstance(embedded_policy, dict):
        gate.schema("export.policy must be an object.")
        embedded_policy = None
    policy, attempted_policy, policy_source = resolve_policy(
        gate, embedded_policy, policy_override)

    # Freshness.
    future_tol = timedelta(minutes=policy["future_tolerance_minutes"])
    if generated_at > now + future_tol:
        gate.add("future-export",
                 message=f"generated_at is {(generated_at - now).total_seconds() / 3600:.1f}h ahead of evaluation time.")
    age_hours = (now - generated_at).total_seconds() / 3600
    if age_hours > policy["max_export_age_hours"]:
        gate.add("stale-export",
                 message=f"Export is {age_hours:.1f}h old; policy allows at most {policy['max_export_age_hours']}h.")


    # Services.
    services = {}
    raw_services = export.get("services")
    if not isinstance(raw_services, list):
        gate.schema("export.services must be a list.")
        raw_services = []
    if len(raw_services) > MAX_SERVICES:
        gate.schema(f"export.services exceeds cap of {MAX_SERVICES}.")
        raw_services = raw_services[:MAX_SERVICES]
    for entry in raw_services:
        if not isinstance(entry, dict):
            gate.schema("export.services[] entries must be objects.")
            continue
        check_unknown(gate, entry, SERVICE_FIELDS, "services[]")
        check_present_null(gate, entry, SERVICE_FIELDS, "services[]")
        sid = req_string(gate, entry, "service_id", "services[]")
        env = req_enum(gate, entry, "environment", ENVIRONMENTS, "services[]")
        if sid is None:
            continue
        gate.register_sensitive(sid)
        if sid in services:
            gate.add("duplicate-service-id", subject=sid,
                     message=f"Service id {sid!r} appears more than once; first copy kept.")
            continue
        services[sid] = {"service_id": sid, "environment": env}

    # Secrets: schema-normalize.
    if not isinstance(raw_secrets, list):
        gate.schema("export.secrets must be a list.")
        raw_secrets = []
    if len(raw_secrets) > MAX_SECRETS:
        gate.schema(f"export.secrets exceeds cap of {MAX_SECRETS}.")
        raw_secrets = raw_secrets[:MAX_SECRETS]
    records = []
    seen_ids = set()
    for entry in raw_secrets:
        if not isinstance(entry, dict):
            gate.schema("export.secrets[] entries must be objects.")
            continue
        sid = entry.get("secret_id") if isinstance(entry.get("secret_id"), str) else None
        check_unknown(gate, entry, SECRET_FIELDS, "secrets[]", subject=sid)
        check_present_null(gate, entry, SECRET_FIELDS, "secrets[]", subject=sid)
        rec = {"raw": entry}
        rec["secret_id"] = req_string(gate, entry, "secret_id", "secrets[]")
        subj = rec["secret_id"]
        if subj is not None:
            gate.register_sensitive(subj)
            if subj in seen_ids:
                gate.add("duplicate-secret-id", subject=subj,
                         message=f"Secret id {subj!r} appears more than once; first copy kept.")
                continue
            seen_ids.add(subj)
        fp = entry.get("fingerprint_ref")
        if fp is not None:
            if not isinstance(fp, str) or not re.fullmatch(
                    r"sha256:[0-9a-fA-F]{16,128}", fp):
                gate.schema("secrets[].fingerprint_ref must be null or "
                            "'sha256:<hex>' (a one-way reference, never the value).",
                            subj)
                fp = None
            else:
                gate.register_sensitive(fp)
        rec["fingerprint_ref"] = fp
        rec["kind"] = req_enum(gate, entry, "kind", KINDS, "secrets[]", subj)
        rec["sensitivity"] = req_enum(gate, entry, "sensitivity", TIERS,
                                      "secrets[]", subj)
        rec["environment"] = req_enum(gate, entry, "environment",
                                      ENVIRONMENTS, "secrets[]", subj)
        rec["status"] = req_enum(gate, entry, "status", STATUSES,
                                 "secrets[]", subj)
        rec["owner"] = req_string(gate, entry, "owner", "secrets[]", subj)
        if rec["owner"]:
            gate.register_sensitive(rec["owner"])
        rec["created_at"] = req_ts(gate, entry, "created_at", "secrets[]", subj)
        rec["last_rotated_at"] = opt_ts(gate, entry, "last_rotated_at",
                                        "secrets[]", subj)
        rec["rotation_interval_days"] = req_int(
            gate, entry, "rotation_interval_days", "secrets[]", 1, 3650, subj)
        rec["declared_due_raw"] = entry.get("declared_next_rotation_due")
        rec["declared_due"] = opt_ts(gate, entry,
                                     "declared_next_rotation_due",
                                     "secrets[]", subj, allow_date=True)
        rec["expires_at"] = opt_ts(gate, entry, "expires_at", "secrets[]",
                                   subj, allow_date=True)
        rec["expires_was_date"] = isinstance(entry.get("expires_at"), str) \
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                             entry["expires_at"].strip() or "") is not None
        rec["revoked_at"] = opt_ts(gate, entry, "revoked_at", "secrets[]", subj)
        rec["principal_type"] = req_enum(gate, entry, "principal_type",
                                         PRINCIPALS, "secrets[]", subj)
        rec["storage_class"] = req_enum(gate, entry, "storage_class",
                                        STORAGE_CLASSES, "secrets[]", subj)
        rec["encrypted_at_rest"] = req_bool(gate, entry, "encrypted_at_rest",
                                            "secrets[]", subj)
        rec["access_logging"] = req_bool(gate, entry, "access_logging",
                                         "secrets[]", subj)
        rec["rotation_mode"] = req_enum(gate, entry, "rotation_mode",
                                        ROTATION_MODES, "secrets[]", subj)
        rec["active_version_count"] = req_int(
            gate, entry, "active_version_count", "secrets[]", 0, 100, subj)

        # usage (nullable object = no usage evidence)
        rec["usage"] = None
        usage = entry.get("usage")
        if usage is not None:
            if not isinstance(usage, dict):
                gate.schema("secrets[].usage must be an object or null.", subj)
            else:
                check_unknown(gate, usage, USAGE_FIELDS, "usage", subj)
                check_present_null(gate, usage, USAGE_FIELDS, "usage", subj)
                rec["usage"] = {
                    "last_used_at": opt_ts(gate, usage, "last_used_at",
                                           "usage", subj),
                    "use_count_30d": req_int(gate, usage, "use_count_30d",
                                             "usage", 0, 10 ** 9, subj),
                }
        # consumers
        rec["consumers"] = []
        consumers = entry.get("consumers")
        if not isinstance(consumers, list):
            gate.schema("secrets[].consumers must be a list.", subj)
            consumers = []
        if len(consumers) > MAX_CONSUMERS_PER_SECRET:
            gate.schema(f"secrets[].consumers exceeds cap of "
                        f"{MAX_CONSUMERS_PER_SECRET}.", subj)
            consumers = consumers[:MAX_CONSUMERS_PER_SECRET]
        seen_consumers = set()
        for consumer in consumers:
            if not isinstance(consumer, dict):
                gate.schema("consumers[] entries must be objects.", subj)
                continue
            check_unknown(gate, consumer, CONSUMER_FIELDS, "consumers[]", subj)
            check_present_null(gate, consumer, CONSUMER_FIELDS,
                               "consumers[]", subj)
            csid = req_string(gate, consumer, "service_id", "consumers[]", subj)
            access = req_enum(gate, consumer, "access_level", ACCESS_LEVELS,
                              "consumers[]", subj)
            cprincipal = req_enum(gate, consumer, "principal_type",
                                  ("machine", "human"), "consumers[]", subj)
            if csid is None:
                continue
            gate.register_sensitive(csid)
            if csid in seen_consumers:
                gate.add("duplicate-consumer", subject=subj,
                         tier=rec["sensitivity"],
                         message=f"Service {csid!r} listed twice as consumer.")
                continue
            seen_consumers.add(csid)
            rec["consumers"].append({"service_id": csid,
                                     "access_level": access,
                                     "principal_type": cprincipal})
        # scopes
        rec["scopes"] = []
        scopes = entry.get("scopes")
        if not isinstance(scopes, list):
            gate.schema("secrets[].scopes must be a list.", subj)
        else:
            if len(scopes) > MAX_SCOPES:
                gate.schema(f"secrets[].scopes exceeds cap of {MAX_SCOPES}.", subj)
                scopes = scopes[:MAX_SCOPES]
            for scope in scopes:
                if scope not in SCOPES:
                    gate.schema(f"secrets[].scopes entries must be one of "
                                f"{', '.join(SCOPES)}.", subj)
                elif scope in rec["scopes"]:
                    gate.schema("secrets[].scopes contains a duplicate.", subj)
                else:
                    rec["scopes"].append(scope)
        # human_access (nullable object)
        rec["human_access"] = None
        ha = entry.get("human_access")
        if ha is not None:
            if not isinstance(ha, dict):
                gate.schema("secrets[].human_access must be an object or null.", subj)
            else:
                check_unknown(gate, ha, HUMAN_ACCESS_FIELDS, "human_access", subj)
                check_present_null(gate, ha, HUMAN_ACCESS_FIELDS,
                                   "human_access", subj)
                hours = ha.get("max_session_hours")
                if not is_number(hours) or not (0 < hours <= 24 * 30):
                    gate.schema("human_access.max_session_hours must be a "
                                "number in (0, 720].", subj)
                    hours = None
                rec["human_access"] = {
                    "mfa_enabled": req_bool(gate, ha, "mfa_enabled",
                                            "human_access", subj),
                    "approval_required": req_bool(gate, ha, "approval_required",
                                                  "human_access", subj),
                    "max_session_hours": hours,
                }
        # rotation_evidence (nullable object)
        rec["rotation_evidence"] = None
        rev = entry.get("rotation_evidence")
        if rev is not None:
            if not isinstance(rev, dict):
                gate.schema("secrets[].rotation_evidence must be an object or null.", subj)
            else:
                check_unknown(gate, rev, ROTATION_EVIDENCE_FIELDS,
                              "rotation_evidence", subj)
                check_present_null(gate, rev, ROTATION_EVIDENCE_FIELDS,
                                   "rotation_evidence", subj)
                rec["rotation_evidence"] = {
                    "verified": req_bool(gate, rev, "verified",
                                         "rotation_evidence", subj),
                    "old_version_revoked": req_bool(
                        gate, rev, "old_version_revoked",
                        "rotation_evidence", subj),
                    "overlap_window_days": req_int(
                        gate, rev, "overlap_window_days",
                        "rotation_evidence", 0, 3650, subj),
                }
        # break_glass (nullable object; non-null = break-glass secret)
        rec["break_glass"] = None
        bg = entry.get("break_glass")
        if bg is not None:
            if not isinstance(bg, dict):
                gate.schema("secrets[].break_glass must be an object or null.", subj)
            else:
                check_unknown(gate, bg, BREAK_GLASS_FIELDS, "break_glass", subj)
                check_present_null(gate, bg, BREAK_GLASS_FIELDS,
                                   "break_glass", subj)
                rec["break_glass"] = {
                    "sealed": req_bool(gate, bg, "sealed", "break_glass", subj),
                    "alarm_enabled": req_bool(gate, bg, "alarm_enabled",
                                              "break_glass", subj),
                    "approval_required": req_bool(gate, bg, "approval_required",
                                                  "break_glass", subj),
                    "last_tested_at": opt_ts(gate, bg, "last_tested_at",
                                             "break_glass", subj),
                }
        records.append(rec)

    if not records:
        gate.add("empty-export",
                 message="Inventory contains no secrets; empty proves nothing.")
    elif len(records) < policy["small_inventory_warn_below"]:
        gate.add("small-inventory",
                 message=f"Inventory has {len(records)} secret(s), below the "
                         f"small-inventory threshold {policy['small_inventory_warn_below']}.")

    metrics = _check_secrets(gate, records, services, policy, now)
    _check_cross(gate, records, export, policy, now, metrics)
    _apply_waivers(gate, records, policy, now)

    fingerprint = compute_fingerprint(export, policy, attempted_policy)
    report = _build_report(gate, export, generated_at, now, policy,
                           policy_source, metrics, fingerprint)
    if masked:
        report = mask_report(report, gate.sensitive)
    return report


def _days(delta):
    return delta.total_seconds() / 86400


def _check_secrets(gate, records, services, policy, now):
    m = {
        "total_secrets": len(records),
        "active_secrets": 0, "disabled_secrets": 0, "revoked_secrets": 0,
        "by_tier": {t: 0 for t in TIERS},
        "by_environment": {e: 0 for e in ENVIRONMENTS},
        "overdue_count": 0, "expired_count": 0, "due_soon_count": 0,
        "expiring_soon_count": 0, "never_rotated_count": 0,
        "unused_count": 0, "break_glass_count": 0,
        "max_consumers_observed": 0,
        "usage_evidence": [0, 0], "consumer_evidence": [0, 0],
        "fingerprint_evidence": [0, 0],
    }
    future_tol = timedelta(minutes=policy["future_tolerance_minutes"])
    for rec in records:
        subj = rec["secret_id"]
        tier = rec["sensitivity"]
        env = rec["environment"]
        status = rec["status"]
        if tier in m["by_tier"]:
            m["by_tier"][tier] += 1
        if env in m["by_environment"]:
            m["by_environment"][env] += 1
        if status == "active":
            m["active_secrets"] += 1
        elif status == "disabled":
            m["disabled_secrets"] += 1
        elif status == "revoked":
            m["revoked_secrets"] += 1
        active = status == "active"
        high = tier in ("high", "critical")
        critical = tier == "critical"
        prod = env == "prod"
        rec["_overdue_days"] = 0.0
        rec["_expired"] = False
        rec["_overdue"] = False

        def add(rule, message, severity=None, details=None):
            gate.add(rule, subject=subj, tier=tier, message=message,
                     severity=severity, details=details)

        # --- owner ---
        if rec["owner"] is not None and not owner_is_named(rec["owner"]):
            if high:
                add("owner-not-named",
                    f"Owner {rec['owner']!r} is not a named individual; "
                    f"{tier} secrets require an accountable person.")
            elif active:
                add("owner-not-named",
                    f"Owner {rec['owner']!r} is not a named individual.",
                    severity="warning")

        # --- timestamp consistency ---
        created, rotated = rec["created_at"], rec["last_rotated_at"]
        if created and created > now + future_tol:
            add("timestamp-inconsistency", "created_at is in the future.")
        if created and rotated and rotated < created:
            add("timestamp-inconsistency",
                "last_rotated_at precedes created_at.")
        if rotated and rotated > now + future_tol:
            add("timestamp-inconsistency", "last_rotated_at is in the future.")
        if created and rec["expires_at"] and rec["expires_at"] < created:
            add("timestamp-inconsistency", "expires_at precedes created_at.")
        if status == "revoked":
            if rec["revoked_at"] is None:
                gate.schema("secrets[].revoked_at is required when status is "
                            "revoked.", subj)
            elif created and rec["revoked_at"] < created:
                add("timestamp-inconsistency", "revoked_at precedes created_at.")
            if rec["consumers"]:
                add("revoked-still-referenced",
                    f"Revoked secret still lists {len(rec['consumers'])} consumer(s).")
            if rec["active_version_count"] not in (None, 0):
                add("version-inconsistency",
                    "Revoked secret reports active versions.")
        elif rec["revoked_at"] is not None:
            add("timestamp-inconsistency",
                f"revoked_at is set but status is {status}.")
        if status == "disabled" and rec["consumers"]:
            add("disabled-with-consumers",
                f"Disabled secret still lists {len(rec['consumers'])} consumer(s).")

        # --- declared due presence (absent/null is never silent) ---
        if active:
            if rec["declared_due_raw"] is None:
                add("missing-declared-due",
                    "declared_next_rotation_due is absent/null; exporter "
                    "due-date computation is not cross-checked.",
                    severity="warning")
                gate.skip("declared-due", 1, 0,
                          "declared_next_rotation_due absent/null")
            elif rec["declared_due"] is not None:
                gate.skip("declared-due", 1, 1, "declared due present")
            else:
                gate.skip("declared-due", 1, 0,
                          "declared_next_rotation_due malformed")

        # --- rotation age / overdue (active only for verdict math) ---
        interval = rec["rotation_interval_days"]
        if tier and interval is not None:
            cap = policy["max_rotation_days"][tier]
            if interval > cap and active:
                add("rotation-interval-too-long",
                    f"Rotation interval {interval}d exceeds policy maximum "
                    f"{cap}d for {tier}.",
                    details={"interval_days": interval, "policy_max_days": cap})
        base = rotated or created
        due = None
        if base is not None and interval is not None:
            due = base + timedelta(days=interval)
            rec["_due"] = due
            if rec["declared_due"] is not None:
                declared = rec["declared_due"]
                # Date-only declared values compare by calendar date (UTC).
                if isinstance(rec["declared_due_raw"], str) and re.fullmatch(
                        r"\d{4}-\d{2}-\d{2}", rec["declared_due_raw"].strip()):
                    mismatch = declared.date() != due.date()
                else:
                    mismatch = abs((declared - due).total_seconds()) > 86400
                if mismatch:
                    add("declared-due-mismatch",
                        f"Declared next rotation {declared.date()} != recomputed "
                        f"{due.date()} (base + {interval}d interval).")
            if active:
                if rotated is None:
                    m["never_rotated_count"] += 1
                    age = _days(now - created) if created else 0
                    add("never-rotated",
                        f"Never rotated; age {age:.0f}d since creation.",
                        severity="error" if (high and now > due) else "warning",
                        details={"age_days": round(age, 1)})
                if now > due:
                    overdue = _days(now - due)
                    rec["_overdue"] = True
                    rec["_overdue_days"] = overdue
                    m["overdue_count"] += 1
                    add("rotation-overdue",
                        f"Rotation overdue by {overdue:.1f}d (due {due.date()}, "
                        f"interval {interval}d, tier {tier}).",
                        details={"overdue_days": round(overdue, 1),
                                 "due": due.date().isoformat()})
                elif _days(due - now) <= policy["due_soon_warn_days"]:
                    m["due_soon_count"] += 1
                    add("rotation-due-soon",
                        f"Rotation due in {_days(due - now):.1f}d ({due.date()}).",
                        details={"days_until_due": round(_days(due - now), 1)})
        else:
            gate.skip("rotation-age", 1, 0,
                      "missing created_at/last_rotated_at or interval")

        # --- expiry ---
        expires = rec["expires_at"]
        if expires is not None and rec["expires_was_date"]:
            expires = expires + timedelta(days=1)  # date = end of that day UTC
        if active and expires is not None:
            if expires <= now:
                rec["_expired"] = True
                m["expired_count"] += 1
                sev = "error"
                add("secret-expired",
                    f"Expired {abs(_days(now - expires)):.1f}d ago "
                    f"(expiry {rec['expires_at'].date()}); tier {tier}, env {env}.",
                    severity=sev,
                    details={"expired_days_ago": round(_days(now - expires), 1)})
                if prod and high:
                    # Integrity-level: re-tag by marking via dedicated flag.
                    gate.findings[-1]["integrity"] = True
            elif _days(expires - now) <= policy["expiry_warn_days"][tier or "low"]:
                m["expiring_soon_count"] += 1
                add("secret-expiring-soon",
                    f"Expires in {_days(expires - now):.1f}d (expiry {rec['expires_at'].date()}); "
                    f"warn window {policy['expiry_warn_days'][tier or 'low']}d for {tier}.",
                    severity="error" if critical and prod else "warning",
                    details={"days_until_expiry": round(_days(expires - now), 1)})
        elif active and expires is None:
            if rec["kind"] in EXPIRY_REQUIRED_KINDS:
                add("missing-expiry",
                    f"Kind {rec['kind']} must carry an expiry date.",
                    severity="error" if high else "warning")
            elif high and prod:
                add("missing-expiry",
                    f"{tier} prod secret has no expiry; non-expiring "
                    "credentials need an explicit decision.")

        # --- usage staleness ---
        eligible_usage = active and rec["break_glass"] is None
        if eligible_usage:
            m["usage_evidence"][1] += 1
            if rec["usage"] is not None:
                m["usage_evidence"][0] += 1
        usage = rec["usage"]
        last_used = usage["last_used_at"] if usage else None
        if usage is not None:
            if last_used and created and last_used < created:
                add("timestamp-inconsistency", "last_used_at precedes created_at.")
            if last_used and last_used > now + future_tol:
                add("timestamp-inconsistency", "last_used_at is in the future.")
            if status == "revoked" and last_used and rec["revoked_at"] \
                    and last_used > rec["revoked_at"] + future_tol:
                add("used-after-revocation",
                    "last_used_at is after revoked_at.")
            count = usage["use_count_30d"]
            if count is not None:
                if count > 0 and last_used is None:
                    add("usage-inconsistency",
                        "use_count_30d > 0 but last_used_at is null.")
                if count == 0 and last_used is not None \
                        and _days(now - last_used) <= 30:
                    add("usage-inconsistency",
                        "use_count_30d is 0 but last_used_at is within 30d.")
            if active and rec["break_glass"] is None and tier:
                if last_used is None and count == 0:
                    age = _days(now - created) if created else 0
                    if age > policy["never_used_grace_days"]:
                        m["unused_count"] += 1
                        add("never-used-secret",
                            f"Never used; age {age:.0f}d exceeds grace "
                            f"{policy['never_used_grace_days']}d.",
                            severity="error" if high and prod else "warning",
                            details={"age_days": round(age, 1)})
                elif last_used is not None:
                    idle = _days(now - last_used)
                    limit = policy["unused_revoke_days"][tier]
                    if idle > limit:
                        m["unused_count"] += 1
                        add("unused-secret",
                            f"Unused for {idle:.0f}d; revoke-candidate window "
                            f"is {limit}d for {tier}.",
                            severity="error" if high and prod else "warning",
                            details={"idle_days": round(idle, 1)})
        elif eligible_usage:
            gate.skip("usage-staleness", 1, 0, "usage evidence absent")

        # --- consumers / blast radius ---
        consumers = rec["consumers"]
        m["max_consumers_observed"] = max(m["max_consumers_observed"],
                                          len(consumers))
        eligible_consumer = active and rec["break_glass"] is None
        if eligible_consumer:
            m["consumer_evidence"][1] += 1
            if consumers:
                m["consumer_evidence"][0] += 1
            else:
                gate.skip("consumer-blast-radius", 1, 0,
                          "no consumers exported")
        consumer_envs = set()
        for consumer in consumers:
            svc = services.get(consumer["service_id"])
            if svc is None:
                add("dangling-consumer",
                    f"Consumer service {consumer['service_id']!r} is not in "
                    "the exported services list.")
            elif svc["environment"]:
                consumer_envs.add(svc["environment"])
            if consumer["principal_type"] == "human" \
                    and rec["principal_type"] == "machine":
                add("principal-inconsistency",
                    "Human consumer listed but principal_type is machine.")
        if active and env == "shared":
            add("shared-environment",
                "Environment is 'shared'; prod and non-prod must not share a secret.",
                severity="error" if high else "warning")
        if active and prod and consumer_envs & set(NONPROD_ENVS):
            add("shared-environment",
                f"Prod secret consumed by non-prod service(s): "
                f"{', '.join(sorted(consumer_envs & set(NONPROD_ENVS)))}.")
        if active and env in NONPROD_ENVS and "prod" in consumer_envs:
            add("shared-environment",
                f"{env} secret consumed by a prod service; prod must not "
                "depend on a non-prod credential.")
        if active and tier and len(consumers) > policy["max_consumers"][tier]:
            add("too-many-consumers",
                f"{len(consumers)} consumers exceeds policy maximum "
                f"{policy['max_consumers'][tier]} for {tier}.",
                details={"consumers": len(consumers)})
        admin_consumers = [c for c in consumers
                           if c["access_level"] == "admin"]
        if active and critical and len(admin_consumers) > 1:
            add("privileged-scope",
                f"{len(admin_consumers)} consumers hold admin access to a "
                "critical secret.", severity="error")

        # --- scopes ---
        privileged = [s for s in rec["scopes"] if s in PRIVILEGED_SCOPES]
        if active and privileged:
            if tier == "low":
                add("scope-tier-mismatch",
                    f"Privileged scope(s) {', '.join(privileged)} on a low-tier secret.")
            elif tier == "medium" and any(
                    s in HIGH_PRIVILEGE_SCOPES for s in privileged):
                add("scope-tier-mismatch",
                    f"High-privilege scope(s) {', '.join(privileged)} on a "
                    "medium-tier secret.", severity="warning")
            if len(consumers) > 1 and any(
                    s in HIGH_PRIVILEGE_SCOPES for s in privileged):
                add("privileged-scope",
                    f"High-privilege scope(s) {', '.join(privileged)} shared "
                    f"across {len(consumers)} consumers.",
                    severity="error" if prod and high else "warning")

        # --- fingerprint evidence ---
        # Same denominator as usage/consumer evidence: active,
        # non-break-glass secrets. Break-glass secrets are exempt from
        # all three evidence denominators (reuse is still checked
        # whenever a fingerprint_ref is present).
        if active and rec["break_glass"] is None:
            m["fingerprint_evidence"][1] += 1
            if rec["fingerprint_ref"]:
                m["fingerprint_evidence"][0] += 1
            else:
                gate.skip("value-reuse", 1, 0, "fingerprint_ref absent")

        # --- human access ---
        principal = rec["principal_type"]
        ha = rec["human_access"]
        if principal in ("human", "mixed"):
            if ha is None:
                if active:
                    add("human-access-unprotected",
                        "Human principal but no human_access controls exported.",
                        severity="error" if high else "warning")
            else:
                if ha["mfa_enabled"] is False and active:
                    add("human-access-unprotected",
                        "Human access without MFA.",
                        severity="error" if high or prod else "warning")
                if ha["approval_required"] is False and active and high:
                    add("human-access-unprotected",
                        "Human access to a high/critical secret without approval.",
                        severity="error" if critical else "warning")
                if tier and ha["max_session_hours"] is not None and \
                        ha["max_session_hours"] > policy["max_human_session_hours"][tier]:
                    add("human-session-too-long",
                        f"Human session up to {ha['max_session_hours']}h exceeds "
                        f"policy {policy['max_human_session_hours'][tier]}h for {tier}.")
        elif principal == "machine" and ha is not None:
            add("principal-inconsistency",
                "human_access present but principal_type is machine.")
        if rec["kind"] == "password" and principal == "machine" and active:
            add("kind-mismatch",
                "Machine principal authenticates with a password kind; "
                "prefer a key/token credential.")

        # --- storage / encryption / logging ---
        if active or status == "disabled":
            storage = rec["storage_class"]
            if storage in EXPOSED_STORAGE:
                add("exposed-storage",
                    f"Stored in {storage}; treat the value as exposed.")
            elif storage in WEAK_STORAGE:
                add("weak-storage", f"Stored in {storage}.")
            elif storage == "env_file":
                add("env-file-storage", "Stored in an env file.",
                    severity="error" if high and prod else "warning")
            elif storage == "other":
                add("weak-storage", "Stored in an unclassified location ('other').",
                    severity="warning")
            if rec["encrypted_at_rest"] is False:
                add("not-encrypted-at-rest", "Not encrypted at rest.",
                    severity="error" if prod or high else "warning")
            if rec["access_logging"] is False:
                add("no-access-logging", "Access logging/audit disabled.",
                    severity="error" if high and prod else "warning")

        # --- rotation mode & evidence ---
        if active:
            mode = rec["rotation_mode"]
            if mode == "none":
                add("rotation-not-automated", "Rotation mode is 'none'.",
                    severity="error" if high else "warning")
            elif mode == "manual":
                if critical and prod:
                    add("rotation-not-automated",
                        "Manual rotation for a critical prod secret.",
                        severity="error")
                elif high and prod:
                    add("rotation-not-automated",
                        "Manual rotation for a high prod secret.")
        rev = rec["rotation_evidence"]
        if rotated is not None and rev is None:
            if active:
                add("rotation-unverified",
                    "Rotated but no rotation_evidence exported.",
                    severity="error" if high else "warning")
        if rotated is None and rev is not None:
            add("version-inconsistency",
                "rotation_evidence present but last_rotated_at is null.")
        if rev is not None and rotated is not None:
            if rev["verified"] is False and active:
                add("rotation-unverified",
                    "Last rotation is not verified.",
                    severity="error" if high else "warning")
            overlap = rev["overlap_window_days"]
            if tier and overlap is not None and \
                    overlap > policy["max_overlap_days"][tier]:
                add("overlap-too-long",
                    f"Overlap window {overlap}d exceeds policy maximum "
                    f"{policy['max_overlap_days'][tier]}d for {tier}.",
                    severity="error" if high and prod else "warning")
            if rev["old_version_revoked"] is False and active and overlap is not None:
                deadline = rotated + timedelta(days=overlap)
                if now > deadline:
                    add("old-version-still-active",
                        f"Old version still active {_days(now - deadline):.1f}d "
                        f"beyond the {overlap}d overlap window.",
                        details={"days_beyond_overlap": round(_days(now - deadline), 1)})
                else:
                    add("old-version-still-active",
                        f"Old version still active inside the {overlap}d "
                        "overlap window; revoke by the deadline.",
                        severity="warning")
            if rev["old_version_revoked"] is True and \
                    (rec["active_version_count"] or 0) > 1 and active:
                add("version-inconsistency",
                    "Old version marked revoked but multiple versions are active.")
        avc = rec["active_version_count"]
        if active and avc is not None:
            if avc == 0:
                add("version-inconsistency",
                    "Active secret reports zero active versions.")
            elif avc > policy["max_active_versions"]:
                add("too-many-active-versions",
                    f"{avc} active versions exceeds policy maximum "
                    f"{policy['max_active_versions']}.")

        # --- break-glass ---
        bg = rec["break_glass"]
        if bg is not None:
            m["break_glass_count"] += 1
            if active:
                if bg["sealed"] is False:
                    add("break-glass-unsealed", "Break-glass secret is not sealed.")
                if bg["alarm_enabled"] is False:
                    add("break-glass-no-alarm",
                        "Break-glass access raises no alarm.")
                if bg["approval_required"] is False:
                    add("break-glass-no-approval",
                        "Break-glass access requires no approval.")
                tested = bg["last_tested_at"]
                if tested is None:
                    add("break-glass-untested",
                        "Break-glass secret has never been tested.")
                elif tested > now + future_tol:
                    add("timestamp-inconsistency",
                        "break_glass.last_tested_at is in the future.")
                elif _days(now - tested) > policy["break_glass_test_interval_days"]:
                    add("break-glass-untested",
                        f"Break-glass last tested {_days(now - tested):.0f}d ago; "
                        f"cadence is {policy['break_glass_test_interval_days']}d.",
                        details={"days_since_test": round(_days(now - tested), 1)})
                if consumers:
                    add("principal-inconsistency",
                        "Break-glass secret has standing consumers; it should "
                        "be used only in emergencies.", severity="warning")
    return m


def _evidence_gate(gate, label, pair, floor, missing_rule, partial_rule):
    have, eligible = pair
    if eligible == 0:
        gate.skip(label, 0, 0, "no eligible secrets")
        return None
    rate = have / eligible
    if have == 0:
        # Deleting ALL evidence must never be better than deleting most
        # of it: zero coverage is an error (FAIL), at least as severe
        # as below-floor partial coverage, for every inventory.
        gate.add(missing_rule, severity="error",
                 message=f"No {label} evidence for any of {eligible} eligible "
                         f"secret(s) (0/{eligible}, 0%); zero coverage fails "
                         f"like below-floor coverage, never passes with "
                         "warnings. The check is skipped, not passed.")
        gate.skip(label, eligible, 0, "evidence absent for all eligible")
    elif rate < floor:
        gate.add(partial_rule,
                 message=f"{label} evidence covers only {have}/{eligible} "
                         f"({rate:.0%}), below the {floor:.0%} floor; the "
                         f"uncovered {eligible - have} secret(s) are "
                         "unjudged, so coverage this thin fails.")
    elif have < eligible:
        gate.add(missing_rule, severity="warning",
                 message=f"{label} evidence missing for {eligible - have}/"
                         f"{eligible} eligible secret(s) "
                         f"({have}/{eligible}, {rate:.0%}, at/above the "
                         f"{floor:.0%} floor).")
    return rate


def _check_cross(gate, records, export, policy, now, metrics):
    # Evidence coverage gates.
    metrics["usage_evidence_rate"] = _evidence_gate(
        gate, "usage", metrics["usage_evidence"],
        policy["min_usage_evidence_rate"],
        "missing-usage-evidence", "partial-usage-evidence")
    metrics["consumer_evidence_rate"] = _evidence_gate(
        gate, "consumer", metrics["consumer_evidence"],
        policy["min_consumer_evidence_rate"],
        "missing-consumer-evidence", "partial-consumer-evidence")
    metrics["fingerprint_evidence_rate"] = _evidence_gate(
        gate, "fingerprint", metrics["fingerprint_evidence"],
        policy["min_fingerprint_evidence_rate"],
        "missing-fingerprint-evidence", "partial-fingerprint-evidence")

    # Value reuse via fingerprint_ref; shared prod/nonprod fingerprint.
    by_fp = defaultdict(list)
    for rec in records:
        if rec["fingerprint_ref"]:
            by_fp[rec["fingerprint_ref"].casefold()].append(rec)
    for fp, group in by_fp.items():
        if len(group) < 2:
            continue
        ids = [r["secret_id"] for r in group]
        envs = {r["environment"] for r in group}
        any_active = any(r["status"] == "active" for r in group)
        for rec in group:
            others = [i for i in ids if i != rec["secret_id"]]
            gate.add("reused-secret-value", subject=rec["secret_id"],
                     tier=rec["sensitivity"],
                     severity="error" if any_active else "warning",
                     message=(f"fingerprint_ref shared with {', '.join(repr(o) for o in others)}; "
                              "the same value is reused across distinct secrets."))
            if "prod" in envs and envs & set(NONPROD_ENVS):
                gate.add("shared-environment", subject=rec["secret_id"],
                         tier=rec["sensitivity"],
                         message="Same fingerprint_ref appears in prod and "
                                 "non-prod; environments share one value.")

    # Prefix-related fingerprints: truncating one copy (or padding the
    # other) must not evade reuse detection. If one normalized hex ref
    # (>=16 chars by schema) is a strict prefix of another distinct
    # secret's ref, the values are treated as reused. Exact matches are
    # handled above and not double-reported. Case is normalized.
    hex_of = {}
    by_hex = defaultdict(list)
    for rec in records:
        if rec["fingerprint_ref"]:
            hexpart = rec["fingerprint_ref"].split(":", 1)[-1].casefold()
            hex_of[id(rec)] = hexpart
            by_hex[hexpart].append(rec)
    prefix_pairs = set()  # (id(shorter_rec), id(longer_rec), overlap)
    for rec in records:
        longer = hex_of.get(id(rec))
        if not longer:
            continue
        for cut in range(16, len(longer)):
            for shorter_rec in by_hex.get(longer[:cut], ()):
                if shorter_rec is not rec:
                    prefix_pairs.add((id(shorter_rec), id(rec), cut))
    rec_by_id = {id(r): r for r in records}
    reported_prefix = defaultdict(list)  # id(rec) -> [(other, overlap)]
    for short_id, long_id, overlap in prefix_pairs:
        reported_prefix[short_id].append((rec_by_id[long_id], overlap))
        reported_prefix[long_id].append((rec_by_id[short_id], overlap))
    for rec_id, others in reported_prefix.items():
        rec = rec_by_id[rec_id]
        # Dedupe other-records, keeping the longest overlap.
        best = {}
        for other, overlap in others:
            if other["secret_id"] == rec["secret_id"]:
                continue
            best[other["secret_id"]] = max(
                overlap, best.get(other["secret_id"], 0))
        if not best:
            continue
        any_active = rec["status"] == "active" or any(
            o["status"] == "active" for o, _ov in others)
        gate.add("reused-secret-value", subject=rec["secret_id"],
                 tier=rec["sensitivity"],
                 severity="error" if any_active else "warning",
                 message=("fingerprint_ref is a prefix of / prefixed by "
                          f"{', '.join(repr(o) for o in sorted(best))} "
                          f"(overlap {max(best.values())} hex chars); "
                          "truncated or padded fingerprint refs still "
                          "indicate the same reused value."),
                 details={"fingerprint_prefix_overlap": max(best.values())})
        envs = {rec["environment"]} | {o["environment"] for o, _ov in others}
        if "prod" in envs and envs & set(NONPROD_ENVS):
            gate.add("shared-environment", subject=rec["secret_id"],
                     tier=rec["sensitivity"],
                     message="Prefix-related fingerprint_ref appears in prod "
                             "and non-prod; environments share one value.")

    # Declared summary cross-check (never trusted).
    declared = export.get("declared_summary")
    if declared is None:
        if records:
            gate.add("missing-declared-summary",
                     message="No declared_summary; exporter aggregation is "
                             "not cross-checked.")
            gate.skip("declared-summary", 1, 0, "declared_summary absent")
        return
    if not isinstance(declared, dict):
        gate.schema("export.declared_summary must be an object or null.")
        return
    check_unknown(gate, declared, DECLARED_FIELDS, "declared_summary")
    recomputed = {
        "total_secrets": metrics["total_secrets"],
        "active_secrets": metrics["active_secrets"],
        "overdue_count": metrics["overdue_count"],
        "expired_count": metrics["expired_count"],
    }
    for field, expected in recomputed.items():
        if field not in declared:
            continue
        value = declared[field]
        if not is_int(value) or value < 0 or value > MAX_SECRETS:
            gate.schema(f"declared_summary.{field} must be a non-negative integer.")
        elif value != expected:
            gate.add("declared-summary-mismatch",
                     message=f"declared_summary.{field}={value} but recomputed "
                             f"value is {expected}.")
    for field, expected_map, allowed in (
            ("by_tier", metrics["by_tier"], TIERS),
            ("by_environment", metrics["by_environment"], ENVIRONMENTS)):
        if field not in declared:
            continue
        sub = declared[field]
        if not isinstance(sub, dict):
            gate.schema(f"declared_summary.{field} must be an object.")
            continue
        for key in sub:
            if key not in allowed and not is_value_key(key) \
                    and not contains_credential(key):
                gate.register_sensitive(key)
                shown = "an unknown key" if gate.masked else f"unknown key {key!r}"
                gate.schema(f"declared_summary.{field} contains {shown}.")
        for key in allowed:
            if key not in sub:
                continue
            value = sub[key]
            if not is_int(value) or value < 0 or value > MAX_SECRETS:
                gate.schema(f"declared_summary.{field}.{key} must be a "
                            "non-negative integer.")
            elif value != expected_map[key]:
                gate.add("declared-summary-mismatch",
                         message=f"declared_summary.{field}.{key}={value} but "
                                 f"recomputed value is {expected_map[key]}.")


# --------------------------------------------------------------------------
# Waivers
# --------------------------------------------------------------------------

def _apply_waivers(gate, records, policy, now):
    waivers = policy.get("waivers") or []
    owners = {r["secret_id"]: r["owner"] for r in records}
    seen = set()
    for waiver in waivers:
        if not isinstance(waiver, dict):
            gate.add("waiver-invalid", message="Waiver entries must be objects.")
            gate.waivers_rejected.append({"reason": "not an object"})
            continue
        check_unknown(gate, waiver, WAIVER_FIELDS, "waivers[]",
                      subject=waiver.get("secret_id")
                      if isinstance(waiver.get("secret_id"), str) else None)
        check_present_null(gate, waiver, WAIVER_FIELDS, "waivers[]")
        rule = waiver.get("rule")
        secret_id = waiver.get("secret_id")
        approver = waiver.get("approver")
        reason = waiver.get("reason")
        if isinstance(approver, str):
            gate.register_sensitive(approver)
        if isinstance(secret_id, str):
            gate.register_sensitive(secret_id)
        approved_at, _ = parse_ts(waiver.get("approved_at"))
        expires_at, _ = parse_ts(waiver.get("expires_at"))
        problems = []
        if not isinstance(rule, str) or rule not in RULES:
            problems.append("unknown rule")
        elif rule in NON_WAIVABLE_RULES:
            kind = "integrity" if rule in INTEGRITY_RULES else "non-waivable"
            problems.append(f"rule {rule} is {kind} and cannot be waived")
        if secret_id is not None and not isinstance(secret_id, str):
            problems.append("secret_id must be a string or null")
        if isinstance(secret_id, str) and secret_id not in owners:
            problems.append("secret_id does not exist in the inventory")
        if not isinstance(approver, str) or not owner_is_named(approver):
            problems.append("approver must be a named individual")
        if not reason_is_substantive(reason):
            problems.append("reason must be substantive (>=40 chars, >=6 words, not filler)")
        if approved_at is None or expires_at is None:
            problems.append("approved_at/expires_at must be datetimes with offset")
        else:
            if expires_at <= approved_at:
                problems.append("expires_at must be after approved_at")
            elif _days(expires_at - approved_at) > policy["waiver_max_days"]:
                problems.append(
                    f"waiver duration exceeds {policy['waiver_max_days']}d cap")
            if approved_at > now + timedelta(minutes=policy["future_tolerance_minutes"]):
                problems.append("approved_at is in the future")
        key = (rule, secret_id)
        if key in seen:
            problems.append("duplicate waiver for rule+secret")
        seen.add(key)
        if problems:
            gate.add("waiver-invalid", subject=secret_id if isinstance(secret_id, str) else None,
                     message=f"Waiver for rule {rule!r} rejected: {'; '.join(problems)}.")
            gate.waivers_rejected.append({"rule": rule, "secret_id": secret_id,
                                          "problems": problems})
            continue
        # Self-approval: approver vs owner of the scoped secret (or any
        # owner, for a global waiver).
        scoped_owners = [owners[secret_id]] if secret_id else \
            [o for o in owners.values() if o]
        if any(same_person(approver, owner) for owner in scoped_owners):
            gate.add("waiver-self-approval", subject=secret_id,
                     message=f"Waiver approver {approver!r} is the secret owner; "
                             "independent approval is required.")
            gate.waivers_rejected.append({"rule": rule, "secret_id": secret_id,
                                          "problems": ["self-approval"]})
            continue
        if expires_at <= now:
            gate.add("waiver-expired", subject=secret_id,
                     message=f"Waiver for rule {rule!r} expired {expires_at.date()}.")
            gate.waivers_rejected.append({"rule": rule, "secret_id": secret_id,
                                          "problems": ["expired"]})
            continue
        matched = [f for f in gate.findings
                   if f["rule"] == rule and not f["waived"]
                   and (secret_id is None or f["subject"] == secret_id
                        or f["subject"] == scrub_credentials(secret_id))]
        waivable = [f for f in matched
                    if not f["integrity"] and rule not in NON_WAIVABLE_RULES]
        if matched and not waivable:
            gate.add("waiver-invalid", subject=secret_id,
                     message=f"Waiver for rule {rule!r} targets an integrity/"
                             "non-waivable finding, which cannot be waived.")
            gate.waivers_rejected.append({"rule": rule, "secret_id": secret_id,
                                          "problems": ["integrity finding"]})
            continue
        if not matched:
            gate.add("waiver-unused", subject=secret_id,
                     message=f"Waiver for rule {rule!r} matches no finding.")
            continue
        for finding in waivable:
            finding["waived"] = True
        gate.waivers_applied.append({
            "rule": rule, "secret_id": secret_id, "approver": approver,
            "expires_at": expires_at.date().isoformat(),
            "findings_waived": len(waivable)})


# --------------------------------------------------------------------------
# Fingerprint (canonical, order-insensitive) and masking
# --------------------------------------------------------------------------

def _canon(node):
    """Canonical form: dict keys sorted; lists order-insensitive (this
    domain has no ranked lists); int/float/bool distinguished."""
    if isinstance(node, dict):
        return {k: _canon(node[k]) for k in sorted(node)}
    if isinstance(node, list):
        items = [_canon(v) for v in node]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True,
                                                      ensure_ascii=False))
    if isinstance(node, bool):
        return {"$bool": node}
    if isinstance(node, int):
        return {"$int": node}
    if isinstance(node, float):
        return {"$float": repr(node)}
    return node


def compute_fingerprint(export, effective_policy, attempted_policy):
    """Hash of the export (minus embedded policy, replaced by effective +
    attempted policy so weakening attempts change the fingerprint).
    Waiver order does not matter. Contains no secret values in output —
    it is a one-way hash — but an export that contained a value still
    fails the gate on its own finding."""
    body = {k: v for k, v in export.items() if k != "policy"}
    payload = {"export": _canon(body),
               "effective_policy": _canon(effective_policy),
               "attempted_policy": _canon(attempted_policy)}
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


_STRUCTURAL_WORDS = set(RULES) | set(TIERS) | set(ENVIRONMENTS) | set(KINDS) \
    | set(STATUSES) | {"error", "warning", "PASS", "FAIL",
                       "PASS_WITH_WARNINGS", "PASS_WITH_WAIVERS", "prod"}


def mask_report(report, sensitive):
    """Pseudonymize ids/owners/services/fingerprint_refs/approvers/origin
    and unknown field names, including dotted and escaped forms, without
    corrupting structural keys. Salt is per-report random, so pseudonyms
    cannot be confirmed against candidate values."""
    salt = _secrets.token_hex(16)

    def pseudo(value):
        digest = hashlib.sha256(
            (salt + "\x00" + value).encode("utf-8")).hexdigest()[:12]
        return f"masked-{digest}"

    tokens = sorted((s for s in sensitive if s), key=len, reverse=True)
    mapping = {t: pseudo(t) for t in tokens}

    def mask_string(text):
        if text in mapping:
            return mapping[text]
        out = text
        for token in tokens:
            replacement = mapping[token]
            if token in _STRUCTURAL_WORDS or len(token) < 3:
                # Only the quoted form, so structural vocabulary in prose
                # (e.g. the word prod) is not corrupted.
                out = out.replace(f"'{token}'", f"'{replacement}'")
                out = out.replace(f'"{token}"', f'"{replacement}"')
                continue
            out = out.replace(token, replacement)
            escaped = token.encode("unicode_escape").decode("ascii")
            if escaped != token:
                out = out.replace(escaped, replacement)
            json_escaped = json.dumps(token, ensure_ascii=True)[1:-1]
            if json_escaped != token:
                out = out.replace(json_escaped, replacement)
        return out

    def walk(node):
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}  # keys structural
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            return mask_string(node)
        return node

    masked = walk(report)
    if isinstance(masked.get("fingerprint"), str):
        masked["fingerprint"] = "masked-" + hashlib.sha256(
            (salt + masked["fingerprint"]).encode()).hexdigest()[:16]
    masked["masked"] = True
    return masked


# --------------------------------------------------------------------------
# Report assembly / rendering
# --------------------------------------------------------------------------

def _build_report(gate, export, generated_at, now, policy, policy_source,
                  metrics, fingerprint):
    findings = gate.findings
    unwaived_errors = [f for f in findings
                       if f["severity"] == "error" and not f["waived"]]
    unwaived_warnings = [f for f in findings
                         if f["severity"] == "warning" and not f["waived"]]
    waived = [f for f in findings if f["waived"]]
    if unwaived_errors:
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif unwaived_warnings:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"

    rule_order = {rule: i for i, rule in enumerate(RULES)}

    ordered = sorted(findings, key=lambda f: (
        0 if not f["waived"] else 1,
        0 if f["integrity"] else 1,
        0 if f["severity"] == "error" else 1,
        -TIER_RANK.get(f["tier"], -1),
        -(f["details"].get("overdue_days", 0) or 0),
        -(f["details"].get("expired_days_ago", 0) or 0),
        rule_order.get(f["rule"], 999),
        f["subject"] or ""))
    remediation = []
    for f in ordered:
        if f["waived"]:
            continue
        remediation.append({
            "rule": f["rule"], "subject": f["subject"], "tier": f["tier"],
            "severity": f["severity"], "integrity": f["integrity"],
            "action": RULES[f["rule"]][3],
            "message": f["message"]})

    skipped = [dict(v, skipped=v["eligible"] - v["evaluated"])
               for v in gate.skipped.values() if v["eligible"] > v["evaluated"]]
    summary = dict(metrics)
    summary.update({
        "findings_total": len(findings),
        "errors": len([f for f in findings if f["severity"] == "error"]),
        "warnings": len([f for f in findings if f["severity"] == "warning"]),
        "integrity_findings": len([f for f in findings if f["integrity"]]),
        "waived_findings": len(waived),
        "unwaived_errors": len(unwaived_errors),
        "unwaived_warnings": len(unwaived_warnings),
        "overdue_rate": (f"{metrics['overdue_count']}/{metrics['active_secrets']}"
                         if metrics["active_secrets"] else "0/0"),
        "expired_rate": (f"{metrics['expired_count']}/{metrics['active_secrets']}"
                         if metrics["active_secrets"] else "0/0"),
    })
    # Defense in depth: scrub the whole report (source_system, waiver
    # records, remediation, ...) so no credential-shaped string can
    # reach any renderer, masked or not.
    return scrub_value({
        "tool": "secrets-rotation-expiry-guard",
        "version": VERSION,
        "verdict": verdict,
        "generated_at": generated_at.isoformat(),
        "evaluated_at": now.isoformat(),
        "source_system": export.get("source_system"),
        "policy_source": policy_source,
        "fingerprint": fingerprint,
        "masked": False,
        "summary": summary,
        "findings": ordered,
        "remediation": remediation,
        "waivers_applied": gate.waivers_applied,
        "waivers_rejected": gate.waivers_rejected,
        "skipped_checks": skipped,
        "effective_policy": {k: v for k, v in policy.items()
                             if k != "waivers"},
    })


def render_text(report):
    lines = []
    lines.append(f"verdict: {report['verdict']}")
    lines.append(f"fingerprint: {report['fingerprint']}")
    lines.append(f"policy_source: {report['policy_source']}  "
                 f"generated_at: {report['generated_at']}  "
                 f"evaluated_at: {report['evaluated_at']}")
    s = report["summary"]
    lines.append(
        f"secrets: {s['total_secrets']} total, {s['active_secrets']} active, "
        f"{s['revoked_secrets']} revoked, {s['disabled_secrets']} disabled; "
        f"overdue {s['overdue_rate']}, expired {s['expired_rate']}, "
        f"never-rotated {s['never_rotated_count']}, unused {s['unused_count']}, "
        f"break-glass {s['break_glass_count']}")
    for label in ("usage", "consumer", "fingerprint"):
        rate = s.get(f"{label}_evidence_rate")
        have, eligible = s[f"{label}_evidence"]
        lines.append(f"{label} evidence: {have}/{eligible}"
                     + (f" ({rate:.0%})" if rate is not None else ""))
    lines.append(f"findings: {s['findings_total']} "
                 f"({s['errors']} errors, {s['warnings']} warnings, "
                 f"{s['integrity_findings']} integrity, "
                 f"{s['waived_findings']} waived)")
    if report["findings"]:
        lines.append("")
        lines.append("findings (priority order):")
        for f in report["findings"]:
            tags = f["severity"] + (", integrity" if f["integrity"] else "") \
                + (", waived" if f["waived"] else "")
            subject = f" [{f['subject']}]" if f["subject"] else ""
            lines.append(f"- ({tags}) {f['rule']}{subject}: {f['message']}")
    if report["skipped_checks"]:
        lines.append("")
        lines.append("skipped checks (missing evidence never passes clean):")
        for entry in report["skipped_checks"]:
            lines.append(f"- {entry['check']}: {entry['skipped']}/"
                         f"{entry['eligible']} skipped — {entry['reason']}")
    if report["remediation"]:
        lines.append("")
        lines.append("remediation plan (overdue critical first):")
        for i, item in enumerate(report["remediation"], 1):
            subject = f" [{item['subject']}]" if item["subject"] else ""
            lines.append(f"{i}. {item['rule']}{subject}: {item['action']}")
    if report["waivers_applied"]:
        lines.append("")
        lines.append("waivers applied:")
        for w in report["waivers_applied"]:
            lines.append(f"- {w['rule']} [{w['secret_id']}] approved by "
                         f"{w['approver']}, expires {w['expires_at']}, "
                         f"{w['findings_waived']} finding(s) waived")
    return "\n".join(lines) + "\n"


def render_md(report):
    text = render_text(report)
    return "# Secrets Rotation & Expiry Guard\n\n```\n" + text + "```\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="secrets_guard.py",
        description="Offline metadata-only secrets rotation/expiry gate.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="gate an export")
    check.add_argument("export")
    check.add_argument("--policy", help="policy JSON file (pin thresholds/waivers)")
    check.add_argument("--now", help="ISO-8601 with UTC offset (default: now)")
    check.add_argument("--format", choices=("text", "json", "md"),
                       default="text")
    check.add_argument("--masked", action="store_true",
                       help="pseudonymize ids/owners/services for sharing")
    fp = sub.add_parser("fingerprint", help="print the canonical fingerprint")
    fp.add_argument("export")
    fp.add_argument("--policy")
    fp.add_argument("--masked", action="store_true")
    ex = sub.add_parser("explain", help="explain a rule")
    ex.add_argument("rule")
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            if args.rule not in RULES:
                print(f"unknown rule {scrub_credentials(args.rule)!r}; "
                      "known rules: " + ", ".join(sorted(RULES)),
                      file=sys.stderr)
                return 2
            severity, integrity, title, action = RULES[args.rule]
            print(f"{args.rule}: {title}")
            print(f"default severity: {severity}; "
                  f"integrity: {integrity}; "
                  f"unwaivable: {args.rule in NON_WAIVABLE_RULES}")
            print(f"remediation: {action}")
            return 0
        export = load_json_file(args.export, "export")
        policy_override = None
        if args.policy:
            policy_override = load_json_file(args.policy, "policy")
            if not isinstance(policy_override, dict):
                raise InputError("policy file must contain a JSON object")
        if args.command == "fingerprint":
            gate = Gate(datetime.now(timezone.utc), masked=args.masked)
            embedded = export.get("policy") if isinstance(export, dict) else None
            if not isinstance(export, dict):
                raise InputError("export must be a JSON object")
            if embedded is not None and not isinstance(embedded, dict):
                embedded = None
            effective, attempted, _src = resolve_policy(
                gate, embedded, policy_override)
            fp_value = compute_fingerprint(export, effective, attempted)
            if args.masked:
                fp_value = "masked-" + hashlib.sha256(
                    (_secrets.token_hex(16) + fp_value).encode()).hexdigest()[:16]
            print(fp_value)
            return 0
        now = parse_now_arg(args.now)
        report = evaluate(export, policy_override=policy_override, now=now,
                          masked=args.masked)
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif args.format == "md":
            print(render_md(report), end="")
        else:
            print(render_text(report), end="")
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"input error: {scrub_credentials(str(exc))}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
