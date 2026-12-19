#!/usr/bin/env python3
"""Webhook idempotency and replay guard.

A deterministic, offline ledger that decides whether a webhook delivery
may be processed, must be skipped as a duplicate, or must be blocked.
The ledger stores hashes and metadata only: never the raw payload,
never the raw idempotency key, and never any secret.

Exit codes (the gate contract for automations and agents):
    0  proceed / operation succeeded
    2  skip this delivery (duplicate, in progress, or retry not due)
    3  block and escalate (payload conflict, dead letter, bad signature)
    1  usage, validation, or I/O error (fail closed, nothing processed)
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

LEDGER_VERSION = 1
STATUSES = ("processing", "done", "failed", "dead")
SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SECRET_PATTERNS = [
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "bearer [redacted]"),
    (re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"), "basic [redacted]"),
    (re.compile(r"\b(sk|rk|pk)_(live|test)_[A-Za-z0-9]{8,}"), "[redacted]"),
    (re.compile(r"\bwhsec_[A-Za-z0-9]{8,}"), "[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[redacted]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[redacted]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "[redacted]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}"), "[redacted]"),
    (re.compile(r"\bAKIA[A-Z0-9]{16}\b"), "[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),
     "[redacted-jwt]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|"
                r"secret|token|password|passwd|authorization)\s*[:=]\s*\S+"),
     r"\1=[redacted]"),
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://[redacted]@"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
     "[redacted-email]"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}\b"),
     "[redacted-iban]"),
    (re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"),
     "[redacted-iban]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[redacted-id]"),
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[redacted-number]"),
    (re.compile(r"\+\d[\d -]{7,}\d"), "[redacted-phone]"),
    (re.compile(r"\b[0-9a-fA-F]{40,}\b"), "[redacted-hex]"),
]
EVENT_TYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class GuardError(Exception):
    """Validation or I/O failure. Always fail closed."""


# ---------------------------------------------------------------- time

def parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise GuardError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise GuardError("timestamp must carry a timezone offset")
    return parsed.astimezone(timezone.utc)


def fmt_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_now(value: str | None) -> datetime:
    if value:
        return parse_time(value)
    return datetime.now(timezone.utc).replace(microsecond=0)


# ---------------------------------------------------------------- hashing

def _normalize(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GuardError("payload contains a non-finite number")
        if value.is_integer() and abs(value) < 2**53:
            return int(value)
        return value
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {unicodedata.normalize("NFC", k): _normalize(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    return value


def canonical_json(payload) -> bytes:
    return json.dumps(
        _normalize(payload), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def entry_id_for(source: str, key: str, salt: str = "") -> str:
    material = f"{source}\x00{key}".encode("utf-8")
    if salt:
        return hmac.new(salt.encode("utf-8"), material,
                        hashlib.sha256).hexdigest()[:32]
    return sha256_hex(material)[:32]


def key_hash_for(key: str, salt: str = "") -> str:
    if salt:
        return hmac.new(salt.encode("utf-8"), key.encode("utf-8"),
                        hashlib.sha256).hexdigest()
    return sha256_hex(key.encode("utf-8"))


def extract_field(payload, dotted: str):
    current = payload
    for part in dotted.split("."):
        if not part:
            raise GuardError(f"invalid field path: {dotted!r}")
        if isinstance(current, dict):
            if part not in current:
                raise GuardError(f"field not found in payload: {dotted}")
            current = current[part]
        elif isinstance(current, list):
            if not part.isdigit() or int(part) >= len(current):
                raise GuardError(f"field not found in payload: {dotted}")
            current = current[int(part)]
        else:
            raise GuardError(f"field not found in payload: {dotted}")
    return current


def coerce_key(value) -> str:
    """Type-tagged key material: integer 123 and string "123" differ."""
    if isinstance(value, bool) or value is None:
        raise GuardError("idempotency key must be a non-empty string or integer")
    if isinstance(value, int):
        return f"int:{value}"
    if isinstance(value, str) and value.strip():
        if len(value) > 512:
            raise GuardError("idempotency key is longer than 512 characters")
        return f"str:{value}"
    raise GuardError("idempotency key must be a non-empty string or integer")


def sanitize_error(text: str) -> str:
    cleaned = " ".join(str(text).split())
    for pattern, replacement in SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:240]


# ---------------------------------------------------------------- ledger

def empty_ledger(now: datetime) -> dict:
    return {"version": LEDGER_VERSION, "created_at": fmt_time(now),
            "salt": secrets.token_hex(16), "entries": {}, "sequences": {},
            "stats": {"total_deliveries": 0, "stale_hits": 0,
                      "not_due_hits": 0, "dead_hits": 0}}


def validate_ledger(data, path: Path) -> dict:
    if not isinstance(data, dict) or data.get("version") != LEDGER_VERSION:
        raise GuardError(f"unsupported or corrupt ledger: {path}")
    entries = data.get("entries")
    if not isinstance(entries, dict):
        raise GuardError(f"corrupt ledger (entries missing): {path}")
    if "salt" in data and not isinstance(data["salt"], str):
        raise GuardError(f"corrupt ledger (salt): {path}")
    if "sequences" in data and not isinstance(data["sequences"], dict):
        raise GuardError(f"corrupt ledger (sequences): {path}")
    if "stats" in data:
        if not isinstance(data["stats"], dict) or any(
                not isinstance(v, int) or isinstance(v, bool) or v < 0
                for v in data["stats"].values()):
            raise GuardError(f"corrupt ledger (stats): {path}")
    if isinstance(data.get("sequences"), dict):
        for record in data["sequences"].values():
            if not isinstance(record, dict) or not isinstance(
                    record.get("highest_sequence"), int) or isinstance(
                    record.get("highest_sequence"), bool):
                raise GuardError(f"corrupt ledger (sequences): {path}")
    required = {"source", "key_hash", "payload_hash", "status", "attempts",
                "generation", "first_seen_at", "last_seen_at"}
    for eid, entry in entries.items():
        def bad(why):
            raise GuardError(f"corrupt ledger entry {eid} ({why}): {path}")
        if not isinstance(entry, dict) or not required.issubset(entry):
            bad("missing fields")
        if entry["status"] not in STATUSES:
            bad("status")
        if not isinstance(entry["source"], str) or \
                not SOURCE_RE.match(entry["source"]):
            bad("source")
        for field in ("key_hash", "payload_hash"):
            if not isinstance(entry[field], str) or \
                    not HEX64_RE.match(entry[field]):
                bad(field)
        # attempts may be 0 only after an audited dead-letter requeue.
        if not isinstance(entry["attempts"], int) or \
                isinstance(entry["attempts"], bool) or entry["attempts"] < 0:
            bad("attempts")
        if not isinstance(entry["generation"], int) or \
                isinstance(entry["generation"], bool) or entry["generation"] < 1:
            bad("generation")
        for field in ("duplicate_hits", "conflict_hits"):
            value = entry.get(field, 0)
            if not isinstance(value, int) or isinstance(value, bool) \
                    or value < 0:
                bad(field)
        event_type = entry.get("event_type")
        if event_type is not None and (not isinstance(event_type, str)
                                       or not EVENT_TYPE_RE.match(event_type)):
            bad("event_type")
        for field in ("first_seen_at", "last_seen_at"):
            try:
                parse_time(entry[field])
            except (GuardError, TypeError, AttributeError):
                bad(field)
        # Status-specific timestamps must exist and parse; a null lease
        # on a processing entry is corruption, not a state.
        needed = {"processing": "lease_expires_at",
                  "failed": "next_retry_at",
                  "done": "completed_at",
                  "dead": "dead_at"}[entry["status"]]
        try:
            parse_time(entry.get(needed))
        except (GuardError, TypeError, AttributeError):
            bad(needed)
        token_hash = entry.get("claim_token_hash")
        if entry["status"] == "processing":
            if not isinstance(token_hash, str) or \
                    not HEX64_RE.match(token_hash):
                bad("claim_token_hash")
    return data

class LedgerLock:
    """Exclusive advisory lock around read-modify-write, where available."""

    def __init__(self, ledger_path: Path):
        self.lock_path = ledger_path.with_suffix(ledger_path.suffix + ".lock")
        self.handle = None

    def __enter__(self):
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.lock_path, "a+")
        if fcntl is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        elif msvcrt is not None:  # pragma: no cover - Windows
            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_LOCK, 1)
        else:  # pragma: no cover - no locking primitive: fail closed
            self.handle.close()
            raise GuardError(
                "no file-locking primitive on this platform; refusing "
                "to run unlocked (double-claim risk)")
        return self

    def __exit__(self, *exc):
        if self.handle is not None:
            if fcntl is not None:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - Windows
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            self.handle.close()
        return False


def load_ledger(path: Path, now: datetime, create: bool) -> dict:
    if not path.exists():
        if create:
            return empty_ledger(now)
        raise GuardError(f"ledger not found: {path} (run init first)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GuardError(f"cannot read ledger {path}: {exc}") from exc
    return validate_ledger(data, path)


def save_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent),
                                    prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(ledger, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def new_claim(entry: dict, now: datetime, lease_seconds: int) -> str:
    token = secrets.token_hex(16)
    entry["status"] = "processing"
    entry["generation"] = int(entry.get("generation", 0)) + 1
    entry["claim_token_hash"] = sha256_hex(token.encode("utf-8"))
    entry["lease_expires_at"] = fmt_time(now + timedelta(seconds=lease_seconds))
    entry["next_retry_at"] = None
    entry["last_seen_at"] = fmt_time(now)
    return token


def backoff_seconds(attempt: int, entry_id: str, base: int, cap: int) -> int:
    """Exponential backoff with deterministic jitter (same input, same delay)."""
    if base < 1 or cap < base:
        raise GuardError("backoff requires 1 <= base <= cap")
    exponential = min(cap, base * (2 ** max(0, attempt - 1)))
    jitter = int(sha256_hex(f"{entry_id}:{attempt}".encode())[:8], 16) % (base + 1)
    return min(cap + base, exponential + jitter)


# ---------------------------------------------------------------- commands

def load_payload(path: str):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise GuardError(f"cannot read payload file: {exc}") from exc
    if len(raw) > 5 * 1024 * 1024:
        raise GuardError("payload larger than 5 MiB; refusing to hash it")
    def no_duplicates(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise GuardError(f"duplicate JSON key in payload: {k!r}")
            obj[k] = v
        return obj

    def no_constants(name):
        raise GuardError(f"non-standard JSON constant in payload: {name}")

    try:
        return json.loads(raw.decode("utf-8"),
                          object_pairs_hook=no_duplicates,
                          parse_constant=no_constants), raw
    except GuardError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GuardError(f"payload is not valid JSON: {exc}") from exc


def resolve_key(args, payload) -> tuple[str, str]:
    """Return (key, key_origin). Exactly one key source is required."""
    key_env = getattr(args, "key_env", None)
    chosen = [bool(args.key), bool(key_env), bool(args.key_field),
              bool(getattr(args, "allow_content_key", False))]
    if sum(chosen) != 1:
        raise GuardError(
            "provide exactly one of --key, --key-env, --key-field, or "
            "--allow-content-key (content keys collide for legitimately "
            "identical events; use them only when the provider sends no id)")
    if args.key:
        return coerce_key(args.key), "explicit"
    if key_env:
        if not ENV_NAME_RE.match(key_env):
            raise GuardError("--key-env must be an environment variable name")
        value = os.environ.get(key_env)
        if not value:
            raise GuardError(f"environment variable {key_env} is not set")
        return coerce_key(value), "explicit"
    if args.key_field:
        return coerce_key(extract_field(payload, args.key_field)), "field"
    return "str:" + sha256_hex(canonical_json(payload)), "content"


def check_range(name: str, value, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) \
            or not (low <= value <= high):
        raise GuardError(f"{name} must be between {low} and {high}")
    return value


def validate_event_type(value) -> str:
    if not isinstance(value, str) or not EVENT_TYPE_RE.match(value.strip()):
        raise GuardError(
            "event type must be 1-128 chars of [A-Za-z0-9._:/-] starting "
            "with a letter or digit; free text (emails, ids, secrets) "
            "never belongs in the ledger")
    return value.strip()


def resolve_claim_token(args) -> str:
    token = getattr(args, "claim_token", None)
    token_env = getattr(args, "claim_token_env", None)
    if bool(token) == bool(token_env):
        raise GuardError(
            "provide exactly one of --claim-token or --claim-token-env "
            "(env keeps the token out of process listings)")
    if token:
        return token
    if not ENV_NAME_RE.match(token_env):
        raise GuardError("--claim-token-env must be an env var name")
    value = os.environ.get(token_env)
    if not value:
        raise GuardError(f"environment variable {token_env} is not set")
    return value


def cmd_init(args) -> tuple[dict, int]:
    path = Path(args.ledger)
    now = resolve_now(args.now)
    if args.force and not args.yes:
        raise GuardError(
            "--force destroys all dedupe memory and reopens the "
            "duplicate window for every key; re-run with --yes to confirm")
    with LedgerLock(path):
        if path.exists() and not args.force:
            load_ledger(path, now, create=False)  # validate, keep as-is
            return {"decision": "ALREADY_INITIALIZED", "ledger": str(path)}, 0
        save_ledger(path, empty_ledger(now))
    return {"decision": "INITIALIZED", "ledger": str(path)}, 0

def cmd_fingerprint(args) -> tuple[dict, int]:
    payload, _ = load_payload(args.payload)
    key, origin = resolve_key(args, payload)
    result = {
        "payload_hash": sha256_hex(canonical_json(payload)),
        "key_hash": sha256_hex(key.encode("utf-8")),
        "key_origin": origin,
    }
    result["note"] = ("standalone fingerprint: ledger key hashes are "
                      "salted per ledger and will not match this value")
    if origin == "content":
        result["warning"] = ("content-derived key: two legitimately "
                             "identical events will look like duplicates")
    return result, 0


def cmd_claim(args) -> tuple[dict, int]:
    if not SOURCE_RE.match(args.source):
        raise GuardError("source must be 1-64 chars of [A-Za-z0-9._-]")
    check_range("--lease-seconds", args.lease_seconds, 5, 86400)
    check_range("--max-attempts", args.max_attempts, 1, 100)
    payload, _ = load_payload(args.payload)
    key, origin = resolve_key(args, payload)
    event_type = None
    if args.event_type and args.event_field:
        raise GuardError("provide only one of --event-type / --event-field")
    if args.event_type:
        event_type = validate_event_type(args.event_type)
    elif args.event_field:
        event_type = validate_event_type(
            extract_field(payload, args.event_field))

    # Optional ordering guard: an entity (invoice, order, subscription)
    # plus a monotonic sequence. A new event whose sequence is not
    # greater than the highest already claimed for that entity is stale.
    entity = sequence = None
    if bool(args.entity_field) != bool(args.sequence_field):
        raise GuardError(
            "--entity-field and --sequence-field must be given together")
    if args.entity_field:
        entity = coerce_key(extract_field(payload, args.entity_field))
        raw_sequence = extract_field(payload, args.sequence_field)
        if isinstance(raw_sequence, bool) or \
                not isinstance(raw_sequence, int):
            raise GuardError("sequence field must be an integer")
        sequence = raw_sequence

    payload_hash = sha256_hex(canonical_json(payload))
    now = resolve_now(args.now)
    path = Path(args.ledger)

    with LedgerLock(path):
        # Fail closed on a missing ledger: a typo'd path or unmounted
        # volume must not silently reset dedupe memory. --create is
        # the explicit opt-in for first use without init.
        ledger = load_ledger(path, now, create=args.create)
        salt = ledger.get("salt", "")
        stats = ledger.setdefault("stats", {"total_deliveries": 0,
                                            "stale_hits": 0,
                                            "not_due_hits": 0,
                                            "dead_hits": 0})
        stats["total_deliveries"] = int(stats.get("total_deliveries", 0)) + 1
        eid = entry_id_for(args.source, key, salt)
        entry = ledger["entries"].get(eid)
        base = {"entry_id": eid, "source": args.source,
                "event_type": event_type, "key_origin": origin}

        if entry is None:
            seq_key = None
            if entity is not None:
                seq_key = entry_id_for(args.source + ":entity", entity, salt)
                record = ledger.setdefault("sequences", {}).get(seq_key)
                if record is not None and \
                        sequence <= int(record["highest_sequence"]):
                    stats["stale_hits"] = int(stats.get("stale_hits", 0)) + 1
                    save_ledger(path, ledger)
                    return {**base, "decision": "STALE_SEQUENCE",
                            "detail": "a newer sequence for this entity "
                                      "was already claimed; do not apply "
                                      "this older event",
                            "sequence": sequence,
                            "highest_sequence": record["highest_sequence"]}, 2
            entry = {
                "source": args.source, "event_type": event_type,
                "key_hash": key_hash_for(key, salt),
                "payload_hash": payload_hash, "status": "processing",
                "attempts": 1, "generation": 0,
                "claim_token_hash": None, "lease_expires_at": None,
                "next_retry_at": None, "first_seen_at": fmt_time(now),
                "last_seen_at": fmt_time(now), "completed_at": None,
                "dead_at": None, "last_error": None,
                "duplicate_hits": 0, "conflict_hits": 0,
                "max_attempts": args.max_attempts,
                "sequence": sequence,
                "entity_hash": key_hash_for(entity, salt) if entity else None,
                "requeue_count": 0,
            }
            token = new_claim(entry, now, args.lease_seconds)
            ledger["entries"][eid] = entry
            if entity is not None:
                ledger["sequences"][seq_key] = {
                    "source": args.source,
                    "entity_hash": entry["entity_hash"],
                    "highest_sequence": sequence,
                    "last_entry_id": eid,
                    "updated_at": fmt_time(now),
                }
            save_ledger(path, ledger)
            return {**base, "decision": "CLAIMED", "attempt": 1,
                    "generation": entry["generation"], "claim_token": token,
                    "lease_expires_at": entry["lease_expires_at"]}, 0

        entry["last_seen_at"] = fmt_time(now)

        if entry["payload_hash"] != payload_hash:
            entry["conflict_hits"] = int(entry.get("conflict_hits", 0)) + 1
            save_ledger(path, ledger)
            return {**base, "decision": "CONFLICT",
                    "detail": "same idempotency key, different payload; "
                              "never process, escalate to a human",
                    "status": entry["status"]}, 3

        status = entry["status"]
        if status == "done":
            entry["duplicate_hits"] = int(entry.get("duplicate_hits", 0)) + 1
            save_ledger(path, ledger)
            return {**base, "decision": "DUPLICATE_DONE",
                    "completed_at": entry.get("completed_at")}, 2
        if status == "dead":
            stats["dead_hits"] = int(stats.get("dead_hits", 0)) + 1
            save_ledger(path, ledger)
            return {**base, "decision": "DEAD",
                    "detail": "attempts exhausted; manual review required",
                    "last_error": entry.get("last_error")}, 3
        if status == "processing":
            lease = parse_time(entry["lease_expires_at"])
            if now < lease:
                entry["duplicate_hits"] = int(entry.get("duplicate_hits", 0)) + 1
                save_ledger(path, ledger)
                return {**base, "decision": "IN_PROGRESS",
                        "lease_expires_at": entry["lease_expires_at"]}, 2
            # Expired lease: the previous worker is presumed dead. Taking
            # over bumps the generation, which fences the stale worker out.
        if status == "failed":
            due = parse_time(entry["next_retry_at"])
            if now < due:
                stats["not_due_hits"] = int(stats.get("not_due_hits", 0)) + 1
                save_ledger(path, ledger)
                return {**base, "decision": "NOT_DUE",
                        "next_retry_at": entry["next_retry_at"]}, 2

        if int(entry["attempts"]) >= args.max_attempts:
            entry["status"] = "dead"
            entry["dead_at"] = fmt_time(now)
            entry["claim_token_hash"] = None
            save_ledger(path, ledger)
            return {**base, "decision": "DEAD",
                    "detail": "max attempts reached before retry",
                    "attempts": entry["attempts"]}, 3

        entry["attempts"] = int(entry["attempts"]) + 1
        # Policy updates only on a real (re)claim, never on a duplicate
        # or conflict delivery.
        entry["max_attempts"] = args.max_attempts
        token = new_claim(entry, now, args.lease_seconds)
        save_ledger(path, ledger)
        result = {**base, "decision": "RETRY_CLAIMED",
                  "attempt": entry["attempts"],
                  "generation": entry["generation"], "claim_token": token,
                  "lease_expires_at": entry["lease_expires_at"]}
        if entry.get("sequence") is not None and entity is not None:
            record = ledger.get("sequences", {}).get(
                entry_id_for(args.source + ":entity", entity, salt))
            if record and int(record["highest_sequence"]) > entry["sequence"]:
                result["warning"] = (
                    "a newer sequence for this entity was claimed after "
                    "this event; applying this retry may regress state - "
                    "check ordering before the side effect")
        return result, 0

def _entry_for_token(args, ledger: dict) -> dict:
    entry = ledger["entries"].get(args.entry_id)
    if entry is None:
        raise GuardError(f"unknown entry_id: {args.entry_id}")
    if entry["status"] != "processing":
        raise GuardError(
            f"entry is {entry['status']}, not processing; "
            "only the current claim holder may finish it")
    expected = entry.get("claim_token_hash") or ""
    presented = sha256_hex(resolve_claim_token(args).encode("utf-8"))
    if not hmac.compare_digest(expected, presented):
        raise GuardError(
            "claim token mismatch: a newer claim has fenced this worker "
            "out, or the token is wrong. Do not retry the side effect.")
    return entry


def cmd_complete(args) -> tuple[dict, int]:
    now = resolve_now(args.now)
    path = Path(args.ledger)
    with LedgerLock(path):
        ledger = load_ledger(path, now, create=False)
        entry = _entry_for_token(args, ledger)
        lease_expired = now >= parse_time(entry["lease_expires_at"])
        entry["status"] = "done"
        entry["completed_at"] = fmt_time(now)
        entry["last_seen_at"] = fmt_time(now)
        entry["claim_token_hash"] = None
        entry["lease_expires_at"] = None
        save_ledger(path, ledger)
    return {"decision": "COMPLETED", "entry_id": args.entry_id,
            "attempts": entry["attempts"],
            "lease_had_expired": lease_expired}, 0


def cmd_fail(args) -> tuple[dict, int]:
    now = resolve_now(args.now)
    path = Path(args.ledger)
    with LedgerLock(path):
        ledger = load_ledger(path, now, create=False)
        entry = _entry_for_token(args, ledger)
        max_attempts = args.max_attempts if args.max_attempts is not None \
            else int(entry.get("max_attempts", 5))
        check_range("--max-attempts", max_attempts, 1, 100)
        check_range("--backoff-base", args.backoff_base, 1, 86400)
        check_range("--backoff-cap", args.backoff_cap, 1, 604800)
        if args.backoff_cap < args.backoff_base:
            raise GuardError("--backoff-cap must be >= --backoff-base")
        entry["last_error"] = sanitize_error(args.error)
        entry["last_seen_at"] = fmt_time(now)
        entry["claim_token_hash"] = None
        entry["lease_expires_at"] = None
        if int(entry["attempts"]) >= max_attempts:
            entry["status"] = "dead"
            entry["dead_at"] = fmt_time(now)
            entry["next_retry_at"] = None
            save_ledger(path, ledger)
            return {"decision": "DEAD", "entry_id": args.entry_id,
                    "attempts": entry["attempts"],
                    "last_error": entry["last_error"]}, 3
        delay = backoff_seconds(int(entry["attempts"]), args.entry_id,
                                args.backoff_base, args.backoff_cap)
        entry["status"] = "failed"
        entry["next_retry_at"] = fmt_time(now + timedelta(seconds=delay))
        save_ledger(path, ledger)
    return {"decision": "FAILED_RETRY_SCHEDULED", "entry_id": args.entry_id,
            "attempts": entry["attempts"], "retry_in_seconds": delay,
            "next_retry_at": entry["next_retry_at"],
            "last_error": entry["last_error"]}, 0


def cmd_sweep(args) -> tuple[dict, int]:
    if args.max_attempts is not None:
        check_range("--max-attempts", args.max_attempts, 1, 100)
    now = resolve_now(args.now)
    path = Path(args.ledger)
    swept, killed = [], []
    with LedgerLock(path):
        ledger = load_ledger(path, now, create=False)
        for eid, entry in ledger["entries"].items():
            if entry["status"] != "processing":
                continue
            if now < parse_time(entry["lease_expires_at"]):
                continue
            entry["claim_token_hash"] = None
            entry["lease_expires_at"] = None
            entry["last_seen_at"] = fmt_time(now)
            limit = args.max_attempts if args.max_attempts is not None \
                else int(entry.get("max_attempts", 5))
            if int(entry["attempts"]) >= limit:
                entry["status"] = "dead"
                entry["dead_at"] = fmt_time(now)
                killed.append(eid)
            else:
                entry["status"] = "failed"
                entry["next_retry_at"] = fmt_time(now)
                swept.append(eid)
        save_ledger(path, ledger)
    return {"decision": "SWEPT", "retryable": swept, "dead": killed,
            "retryable_count": len(swept), "dead_count": len(killed)}, 0


def cmd_verify_signature(args) -> tuple[dict, int]:
    if not ENV_NAME_RE.match(args.secret_env):
        raise GuardError("--secret-env must be an environment variable name")
    check_range("--tolerance-seconds", args.tolerance_seconds, 0, 3600)
    secret = os.environ.get(args.secret_env)
    if not secret:
        raise GuardError(
            f"environment variable {args.secret_env} is not set; "
            "the secret is read from the environment only, never argv")
    try:
        if args.secret_encoding == "hex":
            secret_bytes = bytes.fromhex(secret.strip())
        elif args.secret_encoding == "base64":
            secret_bytes = base64.b64decode(secret.strip(), validate=True)
        else:
            secret_bytes = secret.strip().encode("utf-8")
    except (ValueError, binascii.Error) as exc:
        raise GuardError(
            f"secret is not valid {args.secret_encoding}") from exc
    try:
        raw = Path(args.payload).read_bytes()
    except OSError as exc:
        raise GuardError(f"cannot read payload file: {exc}") from exc
    now = resolve_now(args.now)

    signed = raw
    if args.signed_format == "timestamp_dot_payload":
        if not args.timestamp:
            raise GuardError("--timestamp is required for this format")
        signed = args.timestamp.encode("utf-8") + b"." + raw
    if args.timestamp:
        try:
            stamp = int(args.timestamp)
        except ValueError as exc:
            raise GuardError("--timestamp must be epoch seconds") from exc
        if not (0 < stamp < 4102444800):
            raise GuardError("--timestamp is outside a sane epoch range")
        skew = abs(int(now.timestamp()) - stamp)
        if skew > args.tolerance_seconds:
            return {"decision": "SIGNATURE_REJECTED",
                    "reason": "timestamp outside tolerance (replay window)",
                    "skew_seconds": skew}, 3

    digest = hmac.new(secret_bytes, signed,
                      hashlib.sha256).digest()
    presented = args.signature.strip()
    if presented.lower().startswith("sha256="):
        presented = presented[7:]
    if args.signature_encoding == "hex":
        expected = digest.hex()
        ok = hmac.compare_digest(expected, presented.lower())
    else:
        expected = base64.b64encode(digest).decode("ascii")
        try:
            ok = hmac.compare_digest(
                base64.b64decode(expected), base64.b64decode(presented,
                                                            validate=True))
        except (binascii.Error, ValueError):
            ok = False
    if not ok:
        return {"decision": "SIGNATURE_REJECTED",
                "reason": "HMAC-SHA256 mismatch"}, 3
    result = {"decision": "SIGNATURE_OK"}
    if not args.timestamp:
        result["warning"] = (
            "no timestamp checked: a captured delivery can be replayed "
            "indefinitely at the signature layer; the claim ledger is "
            "the only replay defense. Use the provider timestamp "
            "header when one exists.")
    return result, 0


def wilson_interval(successes: int, total: int) -> tuple[float, float]:
    if total == 0:
        return (0.0, 0.0)
    z = 1.96
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def cmd_report(args) -> tuple[dict, int]:
    now = resolve_now(args.now)
    path = Path(args.ledger)
    ledger = load_ledger(path, now, create=False)
    entries = ledger["entries"]
    by_status = {status: 0 for status in STATUSES}
    by_source: dict[str, int] = {}
    duplicates = conflicts = retried = expired_leases = 0
    oldest_open = None
    for entry in entries.values():
        by_status[entry["status"]] += 1
        by_source[entry["source"]] = by_source.get(entry["source"], 0) + 1
        duplicates += int(entry.get("duplicate_hits", 0))
        conflicts += int(entry.get("conflict_hits", 0))
        if int(entry["attempts"]) > 1:
            retried += 1
        if entry["status"] == "processing":
            if now >= parse_time(entry["lease_expires_at"]):
                expired_leases += 1
        if entry["status"] in ("processing", "failed"):
            seen = entry["first_seen_at"]
            if oldest_open is None or seen < oldest_open:
                oldest_open = seen
    total = len(entries)
    terminal = by_status["done"] + by_status["dead"]
    low, high = wilson_interval(by_status["done"], terminal)
    warnings = []
    if by_status["dead"]:
        warnings.append(f"{by_status['dead']} dead-letter entr"
                        f"{'y' if by_status['dead'] == 1 else 'ies'} "
                        "need manual review")
    if conflicts:
        warnings.append(f"{conflicts} payload conflict hit(s): same key, "
                        "different payload")
    if expired_leases:
        warnings.append(f"{expired_leases} expired lease(s): run sweep")
    if 0 < terminal < 20:
        warnings.append("fewer than 20 terminal entries: the success "
                        "rate is indicative, not proof")
    stats = ledger.get("stats", {})
    total_deliveries = int(stats.get("total_deliveries", 0))
    report = {
        "generated_at": fmt_time(now), "total_entries": total,
        "total_deliveries": total_deliveries,
        "stale_hits": int(stats.get("stale_hits", 0)),
        "not_due_hits": int(stats.get("not_due_hits", 0)),
        "dead_hits": int(stats.get("dead_hits", 0)),
        "duplicate_rate": {
            "duplicate_hits": duplicates,
            "denominator": total_deliveries,
            "rate": round(duplicates / total_deliveries, 4)
            if total_deliveries else None,
        },
        "by_status": by_status, "by_source": by_source,
        "duplicate_hits": duplicates, "conflict_hits": conflicts,
        "entries_retried": retried, "expired_leases": expired_leases,
        "oldest_open_first_seen_at": oldest_open,
        "terminal_success": {
            "done": by_status["done"], "dead": by_status["dead"],
            "denominator": terminal,
            "rate": round(by_status["done"] / terminal, 4) if terminal else None,
            "wilson_95": [round(low, 4), round(high, 4)] if terminal else None,
        },
        "warnings": warnings,
    }
    if args.format == "markdown":
        lines = ["# Webhook guard report", "",
                 f"Generated: {report['generated_at']}",
                 f"Entries: {total} "
                 f"(done {by_status['done']}, dead {by_status['dead']}, "
                 f"processing {by_status['processing']}, "
                 f"failed {by_status['failed']})",
                 f"Deliveries seen: {total_deliveries}",
                 f"Duplicate hits skipped: {duplicates} "
                 f"of {total_deliveries} deliveries",
                 f"Payload conflicts blocked: {conflicts}",
                 f"Entries retried: {retried} of {total}"]
        ts = report["terminal_success"]
        if ts["denominator"]:
            lines.append(
                f"Terminal success: {ts['done']}/{ts['denominator']} "
                f"({ts['rate']:.1%}, Wilson 95% "
                f"{ts['wilson_95'][0]:.1%}-{ts['wilson_95'][1]:.1%})")
        else:
            lines.append("Terminal success: no terminal entries yet")
        lines += ["", "## Warnings"] + (
            [f"- {w}" for w in warnings] or ["- none"])
        return {"markdown": "\n".join(lines)}, 0
    return report, 0


def cmd_export_dead(args) -> tuple[dict, int]:
    now = resolve_now(args.now)
    ledger = load_ledger(Path(args.ledger), now, create=False)
    dead = [
        {"entry_id": eid, "source": e["source"],
         "event_type": e.get("event_type"), "attempts": e["attempts"],
         "first_seen_at": e["first_seen_at"], "dead_at": e.get("dead_at"),
         "last_error": e.get("last_error"),
         "duplicate_hits": e.get("duplicate_hits", 0),
         "conflict_hits": e.get("conflict_hits", 0)}
        for eid, e in sorted(ledger["entries"].items())
        if e["status"] == "dead"
    ]
    return {"dead_count": len(dead), "dead": dead,
            "note": "metadata only; payloads are never stored, so replay "
                    "from the provider dashboard, not from this export"}, 0


def cmd_prune_done(args) -> tuple[dict, int]:
    if not args.yes:
        raise GuardError(
            "pruning reopens the duplicate window for pruned keys; "
            "re-run with --yes only when retention exceeds the provider's "
            "maximum retry/replay horizon")
    check_range("--older-than-days", args.older_than_days, 1, 3650)
    now = resolve_now(args.now)
    cutoff = now - timedelta(days=args.older_than_days)
    path = Path(args.ledger)
    with LedgerLock(path):
        ledger = load_ledger(path, now, create=False)
        doomed = [eid for eid, e in ledger["entries"].items()
                  if e["status"] == "done" and e.get("completed_at")
                  and parse_time(e["completed_at"]) < cutoff]
        for eid in doomed:
            del ledger["entries"][eid]
        save_ledger(path, ledger)
    return {"decision": "PRUNED", "pruned_count": len(doomed),
            "cutoff": fmt_time(cutoff)}, 0


def cmd_list_due(args) -> tuple[dict, int]:
    now = resolve_now(args.now)
    ledger = load_ledger(Path(args.ledger), now, create=False)
    due = []
    for eid, e in sorted(ledger["entries"].items()):
        reason = None
        if e["status"] == "failed" and \
                now >= parse_time(e["next_retry_at"]):
            reason = "retry_due"
        elif e["status"] == "processing" and \
                now >= parse_time(e["lease_expires_at"]):
            reason = "lease_expired"
        if reason:
            due.append({"entry_id": eid, "source": e["source"],
                        "event_type": e.get("event_type"),
                        "attempts": e["attempts"], "reason": reason,
                        "last_error": e.get("last_error")})
    return {"due_count": len(due), "due": due,
            "note": "replay these from the provider dashboard (payloads "
                    "are never stored), or let provider retries claim "
                    "them; do not invent payloads"}, 0


def cmd_requeue_dead(args) -> tuple[dict, int]:
    if not args.yes:
        raise GuardError(
            "requeueing a dead letter reopens processing for that key; "
            "re-run with --yes and a --reason for the audit trail")
    now = resolve_now(args.now)
    path = Path(args.ledger)
    with LedgerLock(path):
        ledger = load_ledger(path, now, create=False)
        entry = ledger["entries"].get(args.entry_id)
        if entry is None:
            raise GuardError(f"unknown entry_id: {args.entry_id}")
        if entry["status"] != "dead":
            raise GuardError(
                f"entry is {entry['status']}, not dead; only dead "
                "letters can be requeued")
        entry["status"] = "failed"
        entry["attempts"] = 0
        entry["dead_at"] = None
        entry["next_retry_at"] = fmt_time(now)
        entry["requeue_count"] = int(entry.get("requeue_count", 0)) + 1
        entry["requeue_reason"] = sanitize_error(args.reason)
        entry["last_seen_at"] = fmt_time(now)
        save_ledger(path, ledger)
    return {"decision": "REQUEUED", "entry_id": args.entry_id,
            "requeue_count": entry["requeue_count"],
            "note": "the next delivery for this key may claim it; "
                    "replay from the provider dashboard"}, 0


# ---------------------------------------------------------------- CLI

def add_key_args(parser):
    parser.add_argument("--key", help="explicit idempotency key")
    parser.add_argument("--key-env",
                        help="env var holding the key (keeps it out of argv)")
    parser.add_argument("--key-field",
                        help="dotted path to the key inside the payload")
    parser.add_argument("--allow-content-key", action="store_true",
                        help="derive the key from payload content (last resort)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Webhook idempotency and replay guard (offline, "
                    "hashes only, fail closed).")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, ledger=True):
        if ledger:
            p.add_argument("--ledger", required=True)
        p.add_argument("--now", help="ISO-8601 clock override (testing)")

    p = sub.add_parser("init"); common(p)
    p.add_argument("--force", action="store_true",
                   help="replace an existing ledger (destroys dedupe memory)")
    p.add_argument("--yes", action="store_true",
                   help="confirm --force")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("fingerprint"); common(p, ledger=False)
    p.add_argument("--payload", required=True); add_key_args(p)
    p.set_defaults(func=cmd_fingerprint)

    p = sub.add_parser("claim"); common(p)
    p.add_argument("--source", required=True)
    p.add_argument("--payload", required=True)
    add_key_args(p)
    p.add_argument("--event-type")
    p.add_argument("--event-field")
    p.add_argument("--entity-field",
                   help="dotted path to the entity id for ordering")
    p.add_argument("--sequence-field",
                   help="dotted path to the integer sequence/version")
    p.add_argument("--create", action="store_true",
                   help="create the ledger if missing (default: fail "
                        "closed so a wrong path cannot reset dedupe)")
    p.add_argument("--lease-seconds", type=int, default=300)
    p.add_argument("--max-attempts", type=int, default=5)
    p.set_defaults(func=cmd_claim)

    p = sub.add_parser("complete"); common(p)
    p.add_argument("--entry-id", required=True)
    p.add_argument("--claim-token")
    p.add_argument("--claim-token-env",
                   help="env var holding the claim token")
    p.set_defaults(func=cmd_complete)

    p = sub.add_parser("fail"); common(p)
    p.add_argument("--entry-id", required=True)
    p.add_argument("--claim-token")
    p.add_argument("--claim-token-env",
                   help="env var holding the claim token")
    p.add_argument("--error", required=True)
    p.add_argument("--max-attempts", type=int, default=None,
                   help="override the policy stored at claim time")
    p.add_argument("--backoff-base", type=int, default=60)
    p.add_argument("--backoff-cap", type=int, default=3600)
    p.set_defaults(func=cmd_fail)

    p = sub.add_parser("sweep"); common(p)
    p.add_argument("--max-attempts", type=int, default=None,
                   help="override stored per-entry policy")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("verify-signature"); common(p, ledger=False)
    p.add_argument("--payload", required=True)
    p.add_argument("--signature", required=True)
    p.add_argument("--secret-env", required=True,
                   help="name of the env var holding the signing secret")
    p.add_argument("--signature-encoding", choices=("hex", "base64"),
                   default="hex")
    p.add_argument("--secret-encoding",
                   choices=("utf8", "hex", "base64"), default="utf8",
                   help="how the provider issued the secret")
    p.add_argument("--signed-format",
                   choices=("raw", "timestamp_dot_payload"), default="raw")
    p.add_argument("--timestamp", help="epoch seconds from the header")
    p.add_argument("--tolerance-seconds", type=int, default=300)
    p.set_defaults(func=cmd_verify_signature)

    p = sub.add_parser("report"); common(p)
    p.add_argument("--format", choices=("json", "markdown"), default="json")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("export-dead"); common(p)
    p.set_defaults(func=cmd_export_dead)

    p = sub.add_parser("list-due"); common(p)
    p.set_defaults(func=cmd_list_due)

    p = sub.add_parser("requeue-dead"); common(p)
    p.add_argument("--entry-id", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_requeue_dead)

    p = sub.add_parser("prune-done"); common(p)
    p.add_argument("--older-than-days", type=int, required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_prune_done)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result, code = args.func(args)
    except GuardError as exc:
        print(json.dumps({"decision": "ERROR", "error": str(exc)}))
        return 1
    except (OSError, OverflowError, ValueError) as exc:
        # Fail closed with the JSON contract intact: no tracebacks for
        # automation to choke on, and nothing was processed.
        print(json.dumps({"decision": "ERROR",
                          "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    if "markdown" in result:
        print(result["markdown"])
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
