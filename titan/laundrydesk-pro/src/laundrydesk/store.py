"""Atomic JSON storage for LaundryDesk Pro.

The whole shop database is one JSON document. Every mutation is
written to a temporary file in the same directory, fsynced, and then
atomically renamed over the live file (``os.replace``), so a crash or
power cut mid-write can never leave a half-written database. A
corrupt or structurally invalid file is refused with a clear error
instead of being silently replaced by an empty shop.

Concurrency: several processes may share one database file (the
dashboard serving while the CLI mutates, two CLI windows). Reads
reload the file when it changed on disk since this instance last saw
it, and every write transaction runs under a cross-process lock file
and reloads first, so a stale instance can never silently overwrite
another writer's records. Service mutations run inside a snapshot
transaction: if the body raises, the in-memory state is rolled back
and nothing is written.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext as _nullcontext

from .domain import DEFAULT_SETTINGS
from .errors import ValidationError

SCHEMA_VERSION = 1

COLLECTIONS = (
    "customers", "price_items", "orders", "garments", "machines",
    "loads", "inventory", "stock_moves", "staff", "shifts",
    "piece_work", "packages", "package_ledger", "loyalty_ledger",
    "payments", "refunds", "payouts", "invoices", "claims",
    "deliveries", "routes", "qc_records", "warnings",
)
# Collections added after schema v1 shipped; older database/backup
# files that lack them are read as empty instead of being refused.
_OPTIONAL_COLLECTIONS = ("payouts",)

# Named sequences and where their issued values live, so a counter
# that lags the records (e.g. a restore with reset counters) can
# never reissue a ticket, tag or invoice number.
_COUNTER_SOURCES = {
    "ticket": ("orders", "ticket_number", re.compile(r"^T-(\d+)$")),
    "tag": ("garments", "tag_code", re.compile(r"^LD-(\d+)$", re.I)),
    "invoice": ("invoices", "number", re.compile(r"^INV-(\d+)$", re.I)),
}


def empty_data():
    return {
        "schema_version": SCHEMA_VERSION,
        "settings": dict(DEFAULT_SETTINGS),
        "counters": {},
        **{name: [] for name in COLLECTIONS},
    }


def validate_structure(payload):
    """Structural validation of a database/backup payload.

    Checks shape and types only (semantic checks live in io_csv).
    Returns the payload unchanged apart from filling collections
    added by newer versions; raises ValidationError otherwise.
    """
    if not isinstance(payload, dict):
        raise ValidationError("database must be a JSON object", "STORE")
    allowed = {"schema_version", "settings", "counters", *COLLECTIONS}
    unknown = set(payload) - allowed
    if unknown:
        raise ValidationError(
            f"unknown top-level keys: {', '.join(sorted(unknown))}",
            "STORE")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"unsupported schema_version: "
            f"{payload.get('schema_version')!r}", "STORE")
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        raise ValidationError("settings must be an object", "STORE")
    for key, value in settings.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValidationError(
                "settings keys and values must be text", "STORE")
    counters = payload.get("counters", {})
    if not isinstance(counters, dict):
        raise ValidationError("counters must be an object", "STORE")
    for key, value in counters.items():
        if (not isinstance(key, str) or isinstance(value, bool)
                or not isinstance(value, int) or value < 0):
            raise ValidationError(
                f"counter {key!r} must be a non-negative integer",
                "STORE")
    for name in COLLECTIONS:
        rows = payload.get(name)
        if rows is None and name in _OPTIONAL_COLLECTIONS:
            payload[name] = []
            continue
        if not isinstance(rows, list):
            raise ValidationError(f"{name} must be a list", "STORE")
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError(
                    f"every {name} record must be an object", "STORE")
            row_id = row.get("id")
            if (isinstance(row_id, bool) or not isinstance(row_id, int)
                    or row_id < 1):
                raise ValidationError(
                    f"every {name} record needs a positive integer id",
                    "STORE")
            if row_id in seen:
                raise ValidationError(
                    f"duplicate id {row_id} in {name}", "STORE")
            seen.add(row_id)
            for key, value in row.items():
                if not isinstance(key, str):
                    raise ValidationError(
                        f"{name} field names must be text", "STORE")
                if isinstance(value, float):
                    raise ValidationError(
                        f"{name}.{key} must not be a float "
                        f"(money is integer cents, weight integer "
                        f"grams)", "STORE")
    return payload


def counter_floor(data, name):
    """Highest sequence value already issued in the records."""
    source = _COUNTER_SOURCES.get(name)
    if source is None:
        return 0
    collection, field, pattern = source
    highest = 0
    for row in data.get(collection, []):
        match = pattern.match(str(row.get(field, "")))
        if match:
            highest = max(highest, int(match.group(1)))
    return highest


class Store:
    """One JSON file (or ``:memory:`` for tests)."""

    def __init__(self, path="laundrydesk.json"):
        self.path = path
        self._lock = threading.RLock()
        self._depth = 0
        self._file_stamp = None
        if path in (":memory:", None):
            self.path = ":memory:"
            self.data = empty_data()
            return
        directory = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(directory):
            # A typo'd --db path must not silently create a fresh
            # empty database that looks like "all my data is gone".
            raise ValidationError(
                f"database directory does not exist: {directory}",
                "DB")
        if os.path.exists(path):
            self.data = self._load_file(path)
            self._file_stamp = self._stamp()
        else:
            with self._file_lock():
                if os.path.exists(path):
                    self.data = self._load_file(path)
                else:
                    self.data = empty_data()
                    self._save_locked()
                self._file_stamp = self._stamp()

    # -- file handling --------------------------------------------------
    def _stamp(self):
        try:
            stat = os.stat(self.path)
        except OSError:
            return None
        return (stat.st_ino, stat.st_mtime_ns, stat.st_size)

    @staticmethod
    def _load_file(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            raise ValidationError(
                f"cannot read database file: {exc}", "DB") from None
        if not text.strip():
            raise ValidationError(
                "database file is empty; refusing to overwrite it "
                "with a fresh shop (restore from a backup instead)",
                "DB")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                f"database file is corrupt JSON ({exc}); refusing "
                f"to overwrite it — restore from a backup", "DB"
            ) from None
        validate_structure(payload)
        # Fill any settings added by newer versions.
        merged = dict(DEFAULT_SETTINGS)
        merged.update(payload["settings"])
        payload["settings"] = merged
        payload.setdefault("counters", {})
        return payload

    def _reload_if_changed(self):
        """Pick up another writer's changes before reading/writing.

        Caller must hold ``self._lock`` and not be mid-transaction.
        """
        if self.path == ":memory:" or self._depth > 0:
            return
        stamp = self._stamp()
        if stamp is None:
            raise ValidationError(
                "database file has disappeared; refusing to recreate "
                "it silently", "DB")
        if stamp != self._file_stamp:
            self.data = self._load_file(self.path)
            self._file_stamp = self._stamp()

    @contextmanager
    def _file_lock(self):
        """Cross-process write lock via an O_EXCL lock file.

        Transactions are short (one JSON rewrite), so a lock older
        than 30 seconds is treated as abandoned by a crashed writer
        and broken; a live lock is waited on for up to ~10 seconds.
        """
        if self.path == ":memory:":
            yield
            return
        lock_path = os.path.abspath(self.path) + ".lock"
        token = f"{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
        deadline = time.monotonic() + 10
        fd = None
        while fd is None:
            try:
                fd = os.open(lock_path,
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    age = time.time() - os.stat(lock_path).st_mtime
                except OSError:
                    continue
                if age > 30:
                    try:
                        os.unlink(lock_path)
                    except OSError:
                        pass
                    continue
                if time.monotonic() > deadline:
                    raise ValidationError(
                        "database is locked by another LaundryDesk "
                        "process; try again in a moment", "DB"
                    ) from None
                time.sleep(0.02)
        try:
            os.write(fd, token.encode("ascii"))
            os.close(fd)
            fd = None
            yield
        finally:
            if fd is not None:
                os.close(fd)
            try:
                with open(lock_path, encoding="ascii") as handle:
                    owner = handle.read()
                if owner == token:
                    os.unlink(lock_path)
            except OSError:
                pass

    def _save_locked(self):
        if self.path == ":memory:":
            return
        directory = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(prefix=".laundrydesk-",
                                   suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False,
                          indent=1, sort_keys=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._file_stamp = self._stamp()

    def close(self):
        # Nothing to flush: every mutation already saved atomically.
        pass

    # -- transactions ---------------------------------------------------
    @contextmanager
    def transaction(self):
        """Snapshot transaction; nested calls join the outer one.

        The outer transaction holds the cross-process file lock and
        reloads first, so concurrent writers serialize instead of
        losing each other's updates.
        """
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            with self._file_lock():
                self._reload_if_changed()
                snapshot = copy.deepcopy(self.data)
                self._depth = 1
                try:
                    yield
                except BaseException:
                    self.data = snapshot
                    self._depth = 0
                    raise
                else:
                    self._depth = 0
                    try:
                        self._save_locked()
                    except BaseException:
                        self.data = snapshot
                        raise

    @contextmanager
    def _direct_write(self):
        """Lock+reload wrapper for mutations outside a transaction."""
        if self._depth > 0 or self.path == ":memory:":
            yield
            return
        with self._file_lock():
            self._reload_if_changed()
            yield
            self._save_locked()

    # -- record access --------------------------------------------------
    def _rows(self, collection):
        if collection not in COLLECTIONS:
            raise ValidationError(f"unknown collection: {collection}",
                                  "TABLE")
        return self.data[collection]

    def next_id(self, collection):
        self._rows(collection)
        counters = self.data.setdefault("counters", {})
        current = counters.get(collection, 0)
        # Never reuse an id, even after a restore with stale counters.
        highest = max((row["id"] for row in self.data[collection]),
                      default=0)
        new_id = max(current, highest) + 1
        counters[collection] = new_id
        return new_id

    def next_counter(self, name):
        counters = self.data.setdefault("counters", {})
        # Never reissue a ticket/tag/invoice number that already
        # exists in the records, even if the counter was reset.
        counters[name] = max(counters.get(name, 0),
                             counter_floor(self.data, name)) + 1
        return counters[name]

    def insert(self, collection, values):
        with self._lock, self._direct_write():
            row = dict(values)
            row["id"] = self.next_id(collection)
            self._rows(collection).append(row)
            return copy.deepcopy(row)

    def get(self, collection, row_id):
        with self._lock:
            self._reload_if_changed()
            for row in self._rows(collection):
                if row["id"] == row_id:
                    return copy.deepcopy(row)
            return None

    def find(self, collection, field, value):
        with self._lock:
            self._reload_if_changed()
            for row in self._rows(collection):
                if row.get(field) == value:
                    return copy.deepcopy(row)
            return None

    def find_all(self, collection, field, value):
        with self._lock:
            self._reload_if_changed()
            return [copy.deepcopy(row) for row in self._rows(collection)
                    if row.get(field) == value]

    def all(self, collection):
        with self._lock:
            self._reload_if_changed()
            return [copy.deepcopy(row)
                    for row in sorted(self._rows(collection),
                                      key=lambda r: r["id"])]

    def update(self, collection, row_id, values):
        with self._lock, self._direct_write():
            for row in self._rows(collection):
                if row["id"] == row_id:
                    for key, value in values.items():
                        if key != "id":
                            row[key] = value
                    return copy.deepcopy(row)
            return None

    def delete(self, collection, row_id):
        with self._lock, self._direct_write():
            rows = self._rows(collection)
            before = len(rows)
            rows[:] = [r for r in rows if r["id"] != row_id]
            return before - len(rows)

    def replace_all(self, payload):
        """Atomically replace the whole database (validated restore)."""
        validate_structure(payload)
        # Inside a transaction the file lock is already held.
        lock = self._file_lock() if self._depth == 0 else _nullcontext()
        with self._lock, lock:
            snapshot = self.data
            self.data = copy.deepcopy(payload)
            merged = dict(DEFAULT_SETTINGS)
            merged.update(self.data["settings"])
            self.data["settings"] = merged
            self.data.setdefault("counters", {})
            try:
                self._save_locked()
            except BaseException:
                self.data = snapshot
                raise

    # -- settings -------------------------------------------------------
    def settings(self):
        with self._lock:
            self._reload_if_changed()
            merged = dict(DEFAULT_SETTINGS)
            merged.update(self.data.get("settings", {}))
            return merged

    def set_setting(self, key, value):
        with self._lock, self._direct_write():
            self.data.setdefault("settings", {})[key] = value

    def is_empty(self):
        with self._lock:
            self._reload_if_changed()
            return all(not self.data[name] for name in COLLECTIONS)

    def snapshot(self):
        """Deep copy of the whole database, reloaded from disk first
        so a backup never serializes a stale in-memory view."""
        with self._lock:
            self._reload_if_changed()
            return copy.deepcopy(self.data)
