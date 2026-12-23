#!/usr/bin/env python3
"""Coverage & Mutation Quality Gate.

Offline, read-only, stdlib-only gate over a normalized JSON export of a
test run (per-file coverage counts, diff coverage, mutation results,
exclusions, test outcomes). Recomputes every metric from raw counts,
cross-checks declared aggregates, and decides
PASS / PASS_WITH_WARNINGS / PASS_WITH_WAIVERS / FAIL.

Exit codes: 0 clean PASS only; 1 FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 input/usage error. Never writes files, never
touches the network, never prints a traceback for bad input.
"""
import argparse
import hashlib
import json
import math
import re
import secrets
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

VERSION = "1.2.1"
# 25 MB: realistic monorepo exports exceed 5 MB; entity caps below plus
# linear-time masking/fingerprinting bound the work (see protocol).
MAX_BYTES = 25 * 1024 * 1024
MAX_DEPTH = 100
MAX_FILES = 10000
MAX_MUTANTS = 100000
MAX_TESTS = 100000
MAX_EXCLUDED = 10000
MAX_DIFF = 10000
MAX_LINES_PER_FILE = 10_000_000
MAX_COUNT = 10_000_000
MAX_DURATION_MS = 86_400_000
MAX_STRING = 10000
# Token-important labelling: at/above this many non-generated executable
# lines, critical+high files holding under this share of executable
# lines are a token presence, not meaningful criticality labelling
# (warning only; zero important files is no-important-files). 5%, not
# 2%: the dilution repro that motivated this rule sits at 2.36%.
TOKEN_IMPORTANT_MIN_LINES = 1000
TOKEN_IMPORTANT_MAX_SHARE = 0.05
ZERO_WIDTH_CHARS = "\u200b\u200c\u200d\ufeff"

CRITICALITIES = ("critical", "high", "normal", "low")
MUTANT_STATUSES = ("killed", "survived", "timeout", "no_coverage",
                   "compile_error", "runtime_error", "ignored")
TEST_STATUSES = ("passed", "failed", "skipped", "xfail", "xpass")
EXCLUSION_CATEGORIES = ("generated", "vendor", "test_fixture",
                        "migration", "legacy", "other")

TOP_FIELDS = {"schema_version", "generated_at", "environment", "origin",
              "files", "diff", "mutants", "excluded_files", "tests",
              "declared_metrics", "baseline", "policy"}
FILE_FIELDS = {"path", "criticality", "generated", "generated_evidence",
               "generated_justification", "executable_lines",
               "covered_lines", "branches_total", "branches_covered",
               "functions_total", "functions_covered"}
DIFF_FIELDS = {"changed_files_total", "files"}
DIFF_FILE_FIELDS = {"path", "changed_executable_lines",
                    "changed_covered_lines"}
MUTANT_FIELDS = {"id", "path", "operator", "status", "justification",
                 "line", "column"}
EXCLUDED_FIELDS = {"path", "executable_lines", "criticality",
                   "reason_category", "justification", "generated_evidence"}
TEST_FIELDS = {"id", "status", "duration_ms", "flaky", "rerun_count",
               "assertions"}
DECLARED_FIELDS = {"line_coverage", "branch_coverage", "function_coverage",
                   "diff_coverage", "mutation_score", "effective_mutation_score",
                   "tests_total", "tests_passed", "tests_failed",
                   "tests_skipped"}
BASELINE_FIELDS = {"label", "files", "line_coverage", "mutation_score"}
BASELINE_FILE_FIELDS = {"path", "line_coverage", "criticality"}

# policy key -> (default, hard bound, direction) direction "min": value may
# not go below bound; "max": value may not go above bound.
POLICY_SPEC = {
    "min_line_coverage": (0.80, 0.50, "min"),
    "min_branch_coverage": (0.70, 0.40, "min"),
    "min_function_coverage": (0.80, 0.50, "min"),
    "min_diff_coverage": (0.80, 0.50, "min"),
    "min_mutation_score": (0.70, 0.40, "min"),
    "min_effective_mutation_score": (0.60, 0.30, "min"),
    "critical_min_line_coverage": (0.90, 0.70, "min"),
    "high_min_line_coverage": (0.85, 0.60, "min"),
    "normal_min_line_coverage": (0.75, 0.40, "min"),
    "low_min_line_coverage": (0.50, 0.20, "min"),
    "max_excluded_share": (0.20, 0.50, "max"),
    "max_generated_share": (0.30, 0.60, "max"),
    "max_no_coverage_share": (0.20, 0.50, "max"),
    "max_ignored_share": (0.05, 0.20, "max"),
    "max_mutant_error_share": (0.10, 0.30, "max"),
    "max_timeout_share": (0.10, 0.30, "max"),
    "max_skipped_share": (0.10, 0.30, "max"),
    "max_flaky_rate": (0.05, 0.20, "max"),
    "max_zero_assertion_share": (0.10, 0.40, "max"),
    "max_total_duration_ms": (3_600_000, 86_400_000, "max"),
    "min_branch_evidence_rate": (0.90, 0.50, "min"),
    "min_function_evidence_rate": (0.90, 0.50, "min"),
    "min_diff_evidence_rate": (0.90, 0.50, "min"),
    "min_mutation_file_coverage": (0.50, 0.20, "min"),
    "declared_tolerance": (0.005, 0.05, "max"),
    "max_regression_drop": (0.02, 0.10, "max"),
    "max_file_regression_drop": (0.10, 0.30, "max"),
    "max_age_hours": (72, 720, "max"),
    "max_waiver_days": (90, 365, "max"),
    "min_mutants_for_score": (20, 5, "min"),
    "min_tests": (10, 1, "min"),
    "max_unmeasured_share": (0.35, 0.60, "max"),
    "max_xfail_share": (0.10, 0.30, "max"),
    "min_assertion_evidence_rate": (0.90, 0.50, "min"),
    "min_rerun_evidence_rate": (0.90, 0.50, "min"),
    "max_non_killed_share": (0.40, 0.65, "max"),
    "max_inconclusive_mutant_share": (0.25, 0.50, "max"),
    "min_mutation_line_coverage": (0.50, 0.20, "min"),
    "min_important_mutation_coverage": (0.80, 0.40, "min"),
    "max_reruns_per_test": (5, 50, "max"),
    "min_baseline_paired_rate": (0.60, 0.30, "min"),
}
WAIVER_FIELDS = {"rule", "subject", "requester", "approver", "reason",
                 "expires_at"}

INTEGRITY_RULES = {
    "schema-validation", "plausibility-cap", "duplicate-file",
    "duplicate-id", "dangling-reference", "declared-metric-mismatch",
    "empty-export", "policy-weakening", "invalid-waiver",
    "covered-exceeds-executable", "stale-export", "future-export",
    "diff-inconsistency", "duplicate-mutant",
}

RULE_DESCRIPTIONS = {
    "schema-validation": "Unknown fields, wrong types, present-but-null "
        "non-nullable values, or invalid enum values. Unwaivable.",
    "plausibility-cap": "Counts beyond plausibility caps (hostile "
        "magnitudes, entity floods). Unwaivable.",
    "duplicate-file": "Same normalized file path exported twice. Unwaivable.",
    "duplicate-id": "Duplicate mutant/test id. Unwaivable.",
    "dangling-reference": "Mutant/diff entry referencing a file not in "
        "the export. Unwaivable.",
    "covered-exceeds-executable": "Covered counts above executable/total "
        "counts, or negative counts. Unwaivable.",
    "declared-metric-mismatch": "Declared aggregate disagrees with "
        "recomputation beyond tolerance. Unwaivable integrity failure.",
    "empty-export": "No files, no executable lines, or no tests. Unwaivable.",
    "policy-weakening": "Policy attempted to weaken a threshold past its "
        "hard floor/cap; the hard bound was applied. Unwaivable.",
    "invalid-waiver": "Waiver malformed, self-approved, filler reason, "
        "expired, over-long, or targeting an integrity rule. Unwaivable.",
    "stale-export": "Export older than max_age_hours. Unwaivable.",
    "future-export": "generated_at is in the future beyond clock skew. "
        "Unwaivable.",
    "line-coverage": "Micro line coverage below floor.",
    "branch-coverage": "Micro branch coverage below floor.",
    "function-coverage": "Micro function coverage below floor.",
    "criticality-coverage": "Per-criticality micro line coverage below "
        "its floor.",
    "file-coverage": "An individual critical/high file below its floor "
        "(normal/low files warn).",
    "diff-coverage": "Weighted diff coverage below floor.",
    "missing-diff-evidence": "No diff section: diff coverage unchecked; "
        "never a clean PASS.",
    "partial-diff-evidence": "Diff entries cover too small a share of "
        "changed files.",
    "mutation-score": "Mutation score killed/(killed+survived+timeout) "
        "below floor. Timeouts are not kills.",
    "effective-mutation-score": "Effective score including no_coverage "
        "in the denominator below floor.",
    "no-coverage-share": "no_coverage mutants above the share cap.",
    "survived-critical-mutant": "Survived mutant(s) in a critical file.",
    "inconclusive-critical-mutant": "Timeout/compile-error/runtime-error "
        "mutant(s) in a critical file: inconclusive, never a kill, "
        "warned per file like no_coverage in critical files.",
    "ignored-mutant": "Ignored mutants unjustified or above share cap.",
    "mutant-error-share": "Compile/runtime-error mutants above share cap.",
    "timeout-share": "Timeout mutants above share cap.",
    "missing-mutation-evidence": "No mutants: mutation quality unchecked; "
        "never a clean PASS.",
    "partial-mutation-evidence": "Mutants touch too small a share of "
        "eligible files.",
    "small-mutation-sample": "Too few scored mutants for a stable score.",
    "low-operator-score": "An operator with enough mutants scores far "
        "below the mutation floor.",
    "exclusion-share": "Excluded executable lines above share cap.",
    "excluded-critical-file": "A critical file was excluded from coverage.",
    "exclusion-justification": "Exclusion justification filler/vague, or "
        "generated exclusion without evidence.",
    "generated-share": "Generated-flagged executable lines above share cap.",
    "failed-tests": "Failed tests present.",
    "xpass-tests": "Unexpected passes (xpass) present.",
    "skipped-share": "Skipped tests above share cap.",
    "flaky-rate": "Flaky/rerun tests above rate cap.",
    "duration-budget": "Total test duration above budget.",
    "zero-assertion-share": "Tests with zero assertions above share cap.",
    "missing-branch-evidence": "Branch coverage not measured anywhere.",
    "partial-branch-evidence": "Branch counts on too few files.",
    "missing-function-evidence": "Function coverage not measured anywhere.",
    "partial-function-evidence": "Function counts on too few files.",
    "missing-declared-metrics": "No declared_metrics to cross-check.",
    "partial-declared-metrics": "Only some declared metrics present.",
    "missing-baseline-evidence": "No baseline section: regression and "
        "criticality-downgrade checks unchecked; never a clean PASS.",
    "baseline-regression": "Overall coverage/mutation dropped vs baseline "
        "beyond tolerance.",
    "file-regression": "A paired file's line coverage dropped sharply.",
    "baseline-file-set": "Baseline and candidate file sets differ a lot; "
        "paired comparison is thin.",
    "small-test-suite": "Fewer tests than min_tests.",
    "zero-executable-files": "Files with zero executable lines (excluded "
        "from denominators, counted).",
    "generated-evidence": "generated:true file without generated_evidence "
        "and a substantive generated_justification.",
    "generated-critical-file": "A critical file flagged generated, hiding "
        "it from coverage denominators.",
    "unmeasured-share": "Combined generated+excluded executable share of "
        "the total executable universe above cap.",
    "embedded-policy-waivers": "Waivers came from the embedded (exporter-"
        "controlled) policy instead of a pinned --policy file.",
    "xfail-share": "Expected-failure (xfail) tests above share cap.",
    "missing-assertion-evidence": "Assertion counts measured on no "
        "non-skipped test; unchecked, never a clean PASS.",
    "partial-assertion-evidence": "Assertion counts on too small a share "
        "of non-skipped tests.",
    "missing-flaky-evidence": "rerun_count measured on no non-skipped "
        "test; flaky/rerun evidence unchecked, never a clean PASS.",
    "partial-flaky-evidence": "rerun_count measured on too small a "
        "share of non-skipped tests.",
    "non-killed-share": "Combined non-killed mutant share (survived + "
        "timeout + no_coverage + ignored + errors) above cap.",
    "inconclusive-mutant-share": "Combined inconclusive mutant share "
        "(timeout + no_coverage + ignored + errors) above cap.",
    "ineligible-mutants": "Mutants on generated/zero-executable/unknown "
        "files, excluded from scoring; material volume fails.",
    "duplicate-mutant": "Two mutants at the same file+operator+line"
        "(+column). Unwaivable.",
    "mutant-density": "Implausibly many mutants per file or per "
        "file+operator; identical mutants cannot dilute survivors.",
    "diff-inconsistency": "Changed lines exceed the file's executable/"
        "covered lines. Unwaivable.",
    "diff-ineligible-entries": "Diff entries on generated/zero-executable/"
        "unknown files, excluded from diff coverage.",
    "implausible-branch-evidence": "Branch total implausibly low for the "
        "file's executable lines (e.g. 1 branch on 1000 lines).",
    "implausible-function-evidence": "Function total implausibly low for "
        "the file's executable lines.",
    "criticality-downgrade": "Baseline critical/high file downgraded, "
        "generated, excluded, or deleted in the candidate.",
    "no-important-files": "Large codebase with no critical/high files; "
        "criticality labelling is probably not meaningful.",
    "token-important-share": "Large codebase (>=1000 non-generated "
        "executable lines) where critical+high files hold a token "
        "share (<5%) of executable lines; criticality labelling is "
        "probably not meaningful and dilution can hide weak files.",
    "missing-duration-evidence": "Nearly all test durations are zero; "
        "duration evidence is not credible.",
}

FILLER_PHRASES = {
    "n/a", "na", "none", "todo", "tbd", "ok", "fine", "legacy", "old code",
    "not needed", "not important", "skip", "ignore", "excluded", "generated",
    "vendor", "third party", "see ticket", "as discussed", "temporary",
    "will fix later", "low priority", "no time", "trust me", "approved",
    "standard", "normal", "misc", "other", "reason", "justification",
    "lorem ipsum", "test", "testing", "asdf", "xxx", "placeholder",
}

HOMOGLYPHS = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "к": "k", "м": "m", "н": "h", "т": "t", "в": "b", "і": "i", "ј": "j",
    "ѕ": "s", "ԁ": "d", "ɡ": "g", "ο": "o", "α": "a", "е": "e", "ν": "v",
    "ρ": "p", "τ": "t", "χ": "x", "κ": "k", "μ": "u", "ı": "i", "ℓ": "l",
    "０": "0", "１": "1",
}


class InputError(Exception):
    pass


def _fmt_dt(dt):
    return (f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T"
            f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}Z")


def normalize_path(p):
    # NFC first so composed/decomposed spellings collide; resolve "." and
    # ".." lexically (src/../src/util.py == src/util.py) while keeping
    # leading ".." segments that would escape the root.
    # zero-width/format chars never distinguish two paths
    # (src/util\u200b.py is src/util.py for duplicate detection)
    for ch in ZERO_WIDTH_CHARS:
        p = p.replace(ch, "")
    p = unicodedata.normalize("NFC", p.strip()).replace("\\", "/")
    parts = []
    for seg in p.split("/"):
        seg = unicodedata.normalize("NFC", seg.strip())
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            else:
                parts.append(seg)
            continue
        parts.append(seg)
    return "/".join(parts).casefold()


TITLES = {"dr", "mr", "mrs", "ms", "miss", "prof", "professor", "sir",
          "madam", "rev", "hon", "phd", "md", "esq", "jr", "sr", "ii",
          "iii", "iv"}

# Diminutive -> canonical given name, for self-approval detection only.
# Fail-closed by design: a false match merely invalidates a waiver.
# Deliberately NOT mapped: ann/anna, chris/christopher (distinct people
# in the test corpus; prefix matching would over-merge).
NICKNAMES = {}
for _canon, _forms in {
        "robert": "bob bobby rob robbie",
        "william": "bill billy will willie",
        "elizabeth": "liz beth betty eliza lisa",
        "michael": "mike mick mickey",
        "james": "jim jimmy jamie",
        "joseph": "joe joey",
        "thomas": "tom tommy",
        "richard": "dick rick ricky rich",
        "stephen": "steve steven",
        "david": "dave davey",
        "daniel": "dan danny",
        "samuel": "sam sammy",
        "benjamin": "ben benny benji",
        "alexander": "alex al",
        "katherine": "kate katie kat cathy kathy catherine kathryn",
        "susan": "sue suzy susie",
        "margaret": "peggy maggie meg marge",
        "john": "jack johnny jon",
        "henry": "hank harry",
        "edward": "ed eddie ned ted teddy",
        "charles": "chuck charlie chas",
        "lawrence": "larry law",
        "gerald": "jerry gerry",
        "ronald": "ron ronnie",
        "donald": "don donnie",
        "kenneth": "ken kenny",
        "gregory": "greg",
        "jeffrey": "jeff",
        "joshua": "josh",
        "zachary": "zach zack",
        "nicholas": "nick nicky",
        "andrew": "andy drew",
        "anthony": "tony ant",
        "christopher": "topher",
        "jonathan": "jonny",
        "matthew": "matt matty",
        "patricia": "pat patty tricia",
        "jennifer": "jen jenny",
        "jessica": "jess jessie",
        "deborah": "deb debbie",
        "rebecca": "becky becca",
        "victoria": "vicky tori",
        "abigail": "abby gail",
        "frederick": "fred freddie",
        "albert": "bert albie",
        "walter": "walt wally",
        "arthur": "art artie",
        "eugene": "gene",
        "russell": "russ rusty",
        "francis": "frank fran",
        "theodore": "theo",
        "isabella": "bella izzy",
        "olivia": "liv livvy",
        "sophia": "sophie",
        "gabriel": "gabe",
        "nathaniel": "nathan nate",
        "zachariah": "zach zack",
}.items():
    NICKNAMES[_canon] = _canon
    for _f in _forms.split():
        NICKNAMES.setdefault(_f, _canon)


def fold_identity(name):
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    s = "".join(HOMOGLYPHS.get(c, c) for c in s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return [t for t in s.split() if t]


def _identity_tokens(name):
    toks = [t for t in fold_identity(name) if t not in TITLES]
    return [NICKNAMES.get(t, t) for t in toks]


def _token_compatible(u, v):
    return u == v or (len(u) == 1 and v.startswith(u)) or \
        (len(v) == 1 and u.startswith(v))


def persons_match(a, b):
    ta, tb = _identity_tokens(a), _identity_tokens(b)
    if not ta or not tb:
        return False
    if ta == tb or sorted(ta) == sorted(tb):
        return True
    # Subset / initial matching: every token of the shorter name must
    # match a distinct token of the longer (equal after nickname
    # canonicalization, or an initial of it), with at least one full
    # token match. Covers "Emma Blair" vs "Emma Jane Blair",
    # "Dr Emma Blair", "Bob Smith" vs "Robert Smith", "E Blair" vs
    # "Emma Jane Blair". A single-token name never subset-matches.
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) < 2:
        return False
    used = [False] * len(big)
    full = 0
    # exact matches first, then initials
    order = sorted(range(len(small)),
                   key=lambda i: 0 if len(small[i]) > 1 else 1)
    for i in order:
        u = small[i]
        hit = None
        for j, v in enumerate(big):
            if not used[j] and u == v:
                hit = j
                break
        if hit is None:
            for j, v in enumerate(big):
                if not used[j] and _token_compatible(u, v):
                    hit = j
                    break
        if hit is None:
            return False
        used[hit] = True
        if len(u) > 1 and u == big[hit]:
            full += 1
    return full >= 1


def substantive(text, min_chars=20, min_words=4):
    if not isinstance(text, str):
        return False
    t = " ".join(text.strip().casefold().split())
    if len(t) < min_chars:
        return False
    if t in FILLER_PHRASES:
        return False
    words = re.findall(r"[^\W\d_]+", t, flags=re.UNICODE)
    if len(words) < min_words or len(set(words)) < min_words:
        return False
    if any(t == p or t.startswith(p + " ") and len(t) < min_chars + 10
           for p in FILLER_PHRASES):
        return False
    # repeated-token padding
    if words and Counter(words).most_common(1)[0][1] / len(words) > 0.5:
        return False
    return True


def parse_time(value, what):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{what} must be an ISO-8601 timestamp string")
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except (ValueError, OverflowError):
        raise InputError(f"{what} is not a valid ISO-8601 timestamp")
    if dt.tzinfo is None:
        raise InputError(f"{what} must be timezone-aware")
    try:
        return dt.astimezone(timezone.utc)
    except (OverflowError, ValueError, OSError):
        # e.g. 9999-12-31T23:00:00-12:00 overflows past datetime.max
        raise InputError(f"{what} is outside the representable range")


def _reject_constant(x):
    raise InputError("non-finite JSON number is not allowed")


def _parse_float(s):
    try:
        v = float(s)
    except (ValueError, OverflowError):
        raise InputError("invalid JSON number")
    if not math.isfinite(v):
        raise InputError("non-finite JSON number is not allowed")
    return v


def _parse_int(s):
    if len(s.lstrip("-")) > 18:
        raise InputError("integer magnitude beyond plausibility cap")
    return int(s)


def load_json_bytes(raw, what):
    if len(raw) > MAX_BYTES:
        raise InputError(f"{what} exceeds 25 MB limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"{what} is not valid UTF-8")

    def no_dupes(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise InputError(f"duplicate JSON key in {what}")
            obj[k] = v
        return obj

    try:
        data = json.loads(text, object_pairs_hook=no_dupes,
                          parse_constant=_reject_constant,
                          parse_float=_parse_float, parse_int=_parse_int)
    except InputError:
        raise
    except (ValueError, RecursionError):
        raise InputError(f"{what} is not valid JSON")
    # depth + lone surrogates, iterative
    stack = [(data, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise InputError(f"{what} nesting exceeds {MAX_DEPTH} levels")
        if isinstance(node, dict):
            for k, v in node.items():
                _check_string(k, what)
                stack.append((v, depth + 1))
        elif isinstance(node, list):
            stack.extend((v, depth + 1) for v in node)
        elif isinstance(node, str):
            _check_string(node, what)
        elif isinstance(node, float) and not math.isfinite(node):
            raise InputError("non-finite JSON number is not allowed")
    return data


def _check_string(s, what):
    if len(s) > MAX_STRING:
        raise InputError(f"string in {what} exceeds length cap")
    for c in s:
        if 0xD800 <= ord(c) <= 0xDFFF:
            raise InputError(f"lone surrogate in {what}")


def read_input(path, what):
    if path == "-":
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    else:
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_BYTES + 1)
        except OSError as exc:
            raise InputError(f"cannot read {what}: {exc.strerror or 'error'}")
    return load_json_bytes(raw, what)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v))


class Gate:
    def __init__(self, export, policy_file_data, now):
        self.export = export
        self.policy_file_data = policy_file_data
        self.now = now
        self.findings = []
        self.checks_run = 0
        self.skipped = Counter()
        self.sensitive = {}  # value -> kind
        self.policy = {}
        self.attempted_policy = {}
        self.policy_source = "default"
        self.waivers = []
        self.metrics = {}
        self.breakdowns = {}
        self.counts = {}

    def check(self, n=1):
        self.checks_run += n

    def skip(self, reason):
        self.skipped[reason] += 1

    def add(self, rule, severity, subject, message):
        self.findings.append({"rule": rule, "severity": severity,
                              "subject": subject, "message": message,
                              "waived": False})

    def fail(self, rule, subject, message):
        self.add(rule, "failure", subject, message)

    def warn(self, rule, subject, message):
        self.add(rule, "warning", subject, message)

    def mark_sensitive(self, value, kind):
        if isinstance(value, str) and value:
            self.sensitive.setdefault(value, kind)

    # ---------- schema helpers ----------
    def unknown_fields(self, obj, allowed, subject):
        for key in obj:
            if key not in allowed:
                self.mark_sensitive(key, "field")
                self.check()
                self.fail("schema-validation", subject,
                          f"unknown field {key!r} in {subject}")

    def req_int(self, obj, field, subject, cap=MAX_COUNT, nullable=False):
        """Return int or None; record findings for bad values."""
        self.check()
        if field not in obj:
            if nullable:
                return None
            self.fail("schema-validation", subject,
                      f"missing required field {field!r} in {subject}")
            return None
        v = obj[field]
        if v is None:
            if nullable:
                return None
            self.fail("schema-validation", subject,
                      f"field {field!r} in {subject} must not be null")
            return None
        if not is_int(v):
            self.fail("schema-validation", subject,
                      f"field {field!r} in {subject} must be an integer")
            return None
        if v < 0:
            self.fail("covered-exceeds-executable", subject,
                      f"field {field!r} in {subject} is negative ({v})")
            return None
        if v > cap:
            self.fail("plausibility-cap", subject,
                      f"field {field!r} in {subject} exceeds cap {cap}")
            return None
        return v

    def req_str(self, obj, field, subject, nullable=False):
        self.check()
        if field not in obj:
            if nullable:
                return None
            self.fail("schema-validation", subject,
                      f"missing required field {field!r} in {subject}")
            return None
        v = obj[field]
        if v is None and nullable:
            return None
        if not isinstance(v, str) or not v.strip():
            self.fail("schema-validation", subject,
                      f"field {field!r} in {subject} must be a non-empty string")
            return None
        return v

    def opt_bool(self, obj, field, subject, default=False):
        self.check()
        if field not in obj:
            return default
        v = obj[field]
        if not isinstance(v, bool):
            self.fail("schema-validation", subject,
                      f"field {field!r} in {subject} must be a boolean")
            return default
        return v

    def opt_ratio(self, obj, field, subject):
        self.check()
        if field not in obj or obj[field] is None:
            return None
        v = obj[field]
        if not is_num(v) or not (0 <= v <= 1):
            self.fail("schema-validation", subject,
                      f"field {field!r} in {subject} must be a number in [0,1]")
            return None
        return float(v)

    # ---------- policy ----------
    def resolve_policy(self):
        """Merge embedded policy under --policy file values.

        Semantics (documented in docs/protocol.md):
        - Past a hard floor/cap: clamped + unwaivable policy-weakening
          failure, whatever the source.
        - Weaker than the default but inside the hard bound:
          * embedded-sourced with no --policy file at all: FAIL
            (exporter weakened its own gate, unpinned);
          * embedded-sourced merged in beside a --policy file that did
            not pin the key: WARN naming the key (never clean PASS);
          * --policy-file-sourced: WARN naming the key (operator's
            deliberate choice, but never a silent clean PASS).
        - Waivers sourced from the embedded policy: WARN
          (embedded-policy-waivers) unless --policy pins "waivers".
        """
        embedded = self.export.get("policy")
        if embedded is not None and not isinstance(embedded, dict):
            self.fail("schema-validation", "policy",
                      "embedded policy must be an object")
            embedded = None
        embedded = embedded or {}
        file_data = self.policy_file_data or {}
        merged = dict(embedded)
        merged.update(file_data)
        embedded_contributes = any(k not in file_data for k in embedded)
        if self.policy_file_data is not None and embedded_contributes:
            source = "file+embedded"
        elif self.policy_file_data is not None:
            source = "file"
        elif embedded:
            source = "embedded"
        else:
            source = "default"
        self.policy_source = source
        self.attempted_policy = dict(merged)
        waivers = merged.pop("waivers", [])
        self.attempted_policy["waivers"] = waivers
        waivers_from_embedded = ("waivers" in embedded
                                 and "waivers" not in file_data)
        for key in list(merged):
            if key not in POLICY_SPEC:
                if key in file_data:
                    raise InputError("unknown field in --policy file")
                self.mark_sensitive(key, "field")
                self.check()
                self.fail("schema-validation", "policy",
                          f"unknown policy field {key!r}")
                merged.pop(key)
        effective = {}
        for key, (default, bound, direction) in POLICY_SPEC.items():
            self.check()
            if key not in merged:
                effective[key] = default
                continue
            v = merged[key]
            if not is_num(v):
                if key in file_data:
                    raise InputError("--policy values must be numbers")
                self.fail("schema-validation", "policy",
                          f"policy field {key!r} must be a number")
                effective[key] = default
                continue
            v = float(v) if isinstance(default, float) else v
            clamped = False
            if direction == "min" and v < bound:
                self.fail("policy-weakening", "global",
                          f"policy {key}={v} is below hard floor {bound}; "
                          f"hard floor applied")
                v = bound
                clamped = True
            if direction == "max" and v > bound:
                self.fail("policy-weakening", "global",
                          f"policy {key}={v} exceeds hard cap {bound}; "
                          f"hard cap applied")
                v = bound
                clamped = True
            if isinstance(default, float) and not (0 <= v <= 1):
                self.fail("schema-validation", "policy",
                          f"policy field {key!r} must be within [0,1]")
                v = min(max(v, 0.0), 1.0)
            effective[key] = v
            weaker = (v < default if direction == "min" else v > default)
            if weaker and not clamped:
                origin = "file" if key in file_data else "embedded"
                msg = (f"policy {key}={v} is weaker than the default "
                       f"{default} (source: {origin})")
                if origin == "embedded" and \
                        self.policy_file_data is None:
                    self.fail("policy-weakening", "global",
                              msg + "; embedded policy may not weaken "
                              "the gate without a pinned --policy file")
                else:
                    self.warn("policy-weakening", "global", msg)
        self.policy = effective
        if not isinstance(waivers, list):
            if "waivers" in file_data:
                raise InputError("--policy waivers must be a list")
            self.fail("schema-validation", "policy",
                      "policy waivers must be a list")
            waivers = []
        if waivers_from_embedded and waivers:
            self.warn("embedded-policy-waivers", "global",
                      f"{len(waivers)} waiver(s) came from the embedded "
                      f"policy, not a pinned --policy file")
        self.raw_waivers = waivers

    def validate_waivers(self):
        valid = []
        for i, w in enumerate(self.raw_waivers):
            subj = f"waiver[{i}]"
            self.check()
            if not isinstance(w, dict):
                self.fail("invalid-waiver", subj, "waiver must be an object")
                continue
            for key in w:
                if key not in WAIVER_FIELDS:
                    self.mark_sensitive(key, "field")
                    self.fail("invalid-waiver", subj,
                              f"unknown waiver field {key!r}")
            rule = w.get("rule")
            subject = w.get("subject")
            requester = w.get("requester")
            approver = w.get("approver")
            reason = w.get("reason")
            expires = w.get("expires_at")
            for person in (requester, approver):
                self.mark_sensitive(person, "person")
            self.mark_sensitive(reason, "reason")
            self.mark_sensitive(subject, "subject")
            if isinstance(subject, str):
                self.mark_sensitive(subject.strip(), "subject")
            ok = True
            if not isinstance(rule, str) or rule not in RULE_DESCRIPTIONS:
                self.fail("invalid-waiver", subj, "waiver rule is unknown")
                ok = False
            elif rule in INTEGRITY_RULES:
                self.fail("invalid-waiver", subj,
                          f"rule {rule} is an integrity rule and unwaivable")
                ok = False
            if not isinstance(subject, str) or not subject.strip():
                self.fail("invalid-waiver", subj,
                          "waiver subject must be a non-empty string")
                ok = False
            if not isinstance(requester, str) or not requester.strip() \
                    or not isinstance(approver, str) or not approver.strip():
                self.fail("invalid-waiver", subj,
                          "waiver requester/approver must be named people")
                ok = False
            elif persons_match(requester, approver):
                self.fail("invalid-waiver", subj,
                          "waiver requester and approver are the same person "
                          "(identity folding)")
                ok = False
            if not substantive(reason):
                self.fail("invalid-waiver", subj,
                          "waiver reason is missing, filler, or too vague")
                ok = False
            exp_dt = None
            try:
                exp_dt = parse_time(expires, "waiver expires_at")
            except InputError:
                self.fail("invalid-waiver", subj,
                          "waiver expires_at must be timezone-aware ISO-8601")
                ok = False
            if exp_dt is not None:
                if exp_dt <= self.now:
                    self.fail("invalid-waiver", subj, "waiver has expired")
                    ok = False
                elif (exp_dt - self.now) > timedelta(
                        days=self.policy["max_waiver_days"]):
                    self.fail("invalid-waiver", subj,
                              "waiver duration exceeds max_waiver_days")
                    ok = False
            if ok:
                valid.append({"rule": rule, "subject": subject,
                              "requester": requester, "approver": approver,
                              "reason": reason, "expires_at": expires})
        self.waivers = valid

    def apply_waivers(self):
        # Index failures by (rule, subject) and (rule, normalized
        # subject) so matching is O(findings + waivers), not quadratic.
        by_exact = defaultdict(list)
        by_norm = defaultdict(list)
        global_by_rule = defaultdict(list)
        for f in self.findings:
            if f["severity"] != "failure" or f["rule"] in INTEGRITY_RULES:
                continue
            by_exact[(f["rule"], f["subject"])].append(f)
            by_norm[(f["rule"], normalize_path(f["subject"]))].append(f)
            if f["subject"] == "global":
                global_by_rule[f["rule"]].append(f)
        applied = []
        for w in self.waivers:
            self.check()
            if w["subject"] == "*":
                candidates = global_by_rule.get(w["rule"], [])
            else:
                seen_ids = set()
                candidates = []
                for f in (by_exact.get((w["rule"], w["subject"]), []) +
                          by_norm.get((w["rule"],
                                       normalize_path(w["subject"])), [])):
                    if id(f) not in seen_ids:
                        seen_ids.add(id(f))
                        candidates.append(f)
            matched = False
            for f in candidates:
                if not f["waived"]:
                    f["waived"] = True
                    matched = True
            if matched:
                applied.append({"rule": w["rule"], "subject": w["subject"],
                                "requester": w["requester"],
                                "approver": w["approver"],
                                "reason": w["reason"],
                                "expires_at": w["expires_at"]})
            else:
                self.warn("invalid-waiver", w["subject"],
                          f"waiver for rule {w['rule']} matched no failure "
                          f"(unused waiver)")
        return applied

    # ---------- entity parsing ----------
    def parse_files(self):
        raw = self.export.get("files")
        files = []
        if raw is None:
            self.fail("schema-validation", "global", "missing 'files' list")
            return files
        if not isinstance(raw, list):
            self.fail("schema-validation", "global", "'files' must be a list")
            return files
        if len(raw) > MAX_FILES:
            self.fail("plausibility-cap", "global",
                      f"files count {len(raw)} exceeds cap {MAX_FILES}")
            raw = raw[:MAX_FILES]
        seen = {}
        for i, entry in enumerate(raw):
            subj = f"files[{i}]"
            self.check()
            if not isinstance(entry, dict):
                self.fail("schema-validation", subj, "file entry must be an object")
                continue
            self.unknown_fields(entry, FILE_FIELDS, subj)
            path = self.req_str(entry, "path", subj)
            if path is None:
                continue
            self.mark_sensitive(path, "file")
            subj = path
            crit = entry.get("criticality")
            self.check()
            if crit not in CRITICALITIES:
                self.fail("schema-validation", subj,
                          "criticality must be critical|high|normal|low")
                crit = "normal"
            generated = self.opt_bool(entry, "generated", subj)
            gen_evidence = self.opt_bool(entry, "generated_evidence", subj)
            gen_just = entry.get("generated_justification")
            if gen_just is not None and not isinstance(gen_just, str):
                self.fail("schema-validation", subj,
                          "generated_justification must be a string or null")
                gen_just = None
            self.mark_sensitive(gen_just, "reason")
            exe = self.req_int(entry, "executable_lines", subj,
                               cap=MAX_LINES_PER_FILE)
            cov = self.req_int(entry, "covered_lines", subj,
                               cap=MAX_LINES_PER_FILE)
            bt = self.req_int(entry, "branches_total", subj, nullable=True)
            bc = self.req_int(entry, "branches_covered", subj, nullable=True)
            ft = self.req_int(entry, "functions_total", subj, nullable=True)
            fc = self.req_int(entry, "functions_covered", subj, nullable=True)
            if exe is None or cov is None:
                continue
            if cov > exe:
                self.fail("covered-exceeds-executable", subj,
                          f"covered_lines {cov} > executable_lines {exe}")
                cov = exe
            for total, covered, label in ((bt, bc, "branches"),
                                          (ft, fc, "functions")):
                self.check()
                if (total is None) != (covered is None):
                    self.fail("schema-validation", subj,
                              f"{label}_total/{label}_covered must both be "
                              f"measured or both null")
                elif total is not None and covered > total:
                    self.fail("covered-exceeds-executable", subj,
                              f"{label}_covered {covered} > {label}_total {total}")
            # clamp so reported coverage ratios never exceed 1.0
            if bt is not None and bc is not None:
                bc = min(bc, bt)
            if ft is not None and fc is not None:
                fc = min(fc, ft)
            norm = normalize_path(path)
            if norm in seen:
                self.fail("duplicate-file", subj,
                          f"duplicate file path (normalized) also exported "
                          f"as {seen[norm]!r}")
                continue
            seen[norm] = path
            files.append({"path": path, "norm": norm, "criticality": crit,
                          "generated": generated,
                          "generated_evidence": gen_evidence,
                          "generated_justification": gen_just,
                          "executable": exe,
                          "covered": cov, "branches_total": bt,
                          "branches_covered": bc, "functions_total": ft,
                          "functions_covered": fc})
        return files

    def parse_diff(self, file_by_norm, excluded_norms=frozenset()):
        raw = self.export.get("diff")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.fail("schema-validation", "diff", "'diff' must be an object")
            return None
        self.unknown_fields(raw, DIFF_FIELDS, "diff")
        total = self.req_int(raw, "changed_files_total", "diff", cap=MAX_DIFF)
        entries = raw.get("files")
        if not isinstance(entries, list):
            self.fail("schema-validation", "diff", "diff.files must be a list")
            return {"changed_files_total": total or 0, "files": []}
        if len(entries) > MAX_DIFF:
            self.fail("plausibility-cap", "diff", "diff files exceed cap")
            entries = entries[:MAX_DIFF]
        out, seen = [], set()
        for i, e in enumerate(entries):
            subj = f"diff.files[{i}]"
            self.check()
            if not isinstance(e, dict):
                self.fail("schema-validation", subj, "diff entry must be object")
                continue
            self.unknown_fields(e, DIFF_FILE_FIELDS, subj)
            path = self.req_str(e, "path", subj)
            if path is None:
                continue
            self.mark_sensitive(path, "file")
            subj = path
            exe = self.req_int(e, "changed_executable_lines", subj,
                               cap=MAX_LINES_PER_FILE)
            cov = self.req_int(e, "changed_covered_lines", subj,
                               cap=MAX_LINES_PER_FILE)
            if exe is None or cov is None:
                continue
            if cov > exe:
                self.fail("covered-exceeds-executable", subj,
                          f"changed_covered_lines {cov} > "
                          f"changed_executable_lines {exe}")
                cov = exe
            norm = normalize_path(path)
            if norm in seen:
                self.fail("duplicate-file", subj, "duplicate diff file path")
                continue
            seen.add(norm)
            target = file_by_norm.get(norm)
            eligible = True
            if target is None:
                eligible = False
                if norm in excluded_norms:
                    self.fail("dangling-reference", subj,
                              "diff entry references an excluded file")
                else:
                    self.fail("dangling-reference", subj,
                              "diff entry references a file not in files[]")
            else:
                # cross-check against the file's own counts: impossible
                # numbers are an integrity failure, clamped for scoring
                self.check(2)
                if exe > target["executable"]:
                    self.fail("diff-inconsistency", subj,
                              f"changed_executable_lines {exe} exceeds "
                              f"file executable_lines "
                              f"{target['executable']}")
                    exe = target["executable"]
                if cov > target["covered"]:
                    self.fail("diff-inconsistency", subj,
                              f"changed_covered_lines {cov} exceeds file "
                              f"covered_lines {target['covered']}")
                    cov = target["covered"]
                cov = min(cov, exe)
                if target["generated"] or target["executable"] == 0:
                    eligible = False
            out.append({"path": path, "norm": norm, "executable": exe,
                        "covered": cov, "eligible": eligible})
        if total is not None and total < len(out):
            self.fail("schema-validation", "diff",
                      "changed_files_total is smaller than diff entries")
            total = len(out)
        return {"changed_files_total": total or 0, "files": out}

    def parse_mutants(self, file_by_norm):
        raw = self.export.get("mutants")
        if raw is None:
            return None
        if not isinstance(raw, list):
            self.fail("schema-validation", "global", "'mutants' must be a list")
            return []
        if len(raw) > MAX_MUTANTS:
            self.fail("plausibility-cap", "global", "mutants exceed cap")
            raw = raw[:MAX_MUTANTS]
        out, seen = [], set()
        for i, e in enumerate(raw):
            subj = f"mutants[{i}]"
            self.check()
            if not isinstance(e, dict):
                self.fail("schema-validation", subj, "mutant must be an object")
                continue
            self.unknown_fields(e, MUTANT_FIELDS, subj)
            mid = self.req_str(e, "id", subj)
            path = self.req_str(e, "path", subj)
            operator = self.req_str(e, "operator", subj)
            status = e.get("status")
            self.check()
            if status not in MUTANT_STATUSES:
                self.fail("schema-validation", subj,
                          "mutant status must be one of " +
                          "|".join(MUTANT_STATUSES))
                continue
            if mid is None or path is None or operator is None:
                continue
            self.mark_sensitive(mid, "mutant")
            mid = mid.strip()
            operator = operator.strip()
            self.mark_sensitive(mid, "mutant")
            self.mark_sensitive(path, "file")
            self.mark_sensitive(operator, "operator")
            just = e.get("justification")
            if just is not None:
                if not isinstance(just, str):
                    self.fail("schema-validation", mid,
                              "mutant justification must be a string or null")
                    just = None
                else:
                    self.mark_sensitive(just, "reason")
            if mid in seen:
                self.fail("duplicate-id", mid, "duplicate mutant id")
                continue
            seen.add(mid)
            line = self.req_int(e, "line", mid, cap=MAX_LINES_PER_FILE,
                                nullable=True)
            column = self.req_int(e, "column", mid, cap=MAX_COUNT,
                                  nullable=True)
            for label, val in (("line", line), ("column", column)):
                self.check()
                if val is not None and val < 1:
                    self.fail("schema-validation", mid,
                              f"mutant {label} must be >= 1 when present")
            norm = normalize_path(path)
            if norm not in file_by_norm:
                self.fail("dangling-reference", mid,
                          f"mutant references unknown file {path!r}")
            out.append({"id": mid, "path": path, "norm": norm,
                        "operator": operator, "status": status,
                        "justification": just, "line": line,
                        "column": column})
        return out

    def parse_excluded(self):
        raw = self.export.get("excluded_files", [])
        if raw is None:
            self.fail("schema-validation", "global",
                      "'excluded_files' must not be null")
            return []
        if not isinstance(raw, list):
            self.fail("schema-validation", "global",
                      "'excluded_files' must be a list")
            return []
        if len(raw) > MAX_EXCLUDED:
            self.fail("plausibility-cap", "global", "excluded_files exceed cap")
            raw = raw[:MAX_EXCLUDED]
        out, seen = [], set()
        for i, e in enumerate(raw):
            subj = f"excluded_files[{i}]"
            self.check()
            if not isinstance(e, dict):
                self.fail("schema-validation", subj,
                          "excluded entry must be an object")
                continue
            self.unknown_fields(e, EXCLUDED_FIELDS, subj)
            path = self.req_str(e, "path", subj)
            if path is None:
                continue
            self.mark_sensitive(path, "file")
            subj = path
            exe = self.req_int(e, "executable_lines", subj,
                               cap=MAX_LINES_PER_FILE)
            crit = e.get("criticality")
            self.check()
            if crit not in CRITICALITIES:
                self.fail("schema-validation", subj,
                          "excluded criticality must be critical|high|normal|low")
                crit = "normal"
            cat = e.get("reason_category")
            self.check()
            if cat not in EXCLUSION_CATEGORIES:
                self.fail("schema-validation", subj,
                          "reason_category must be one of " +
                          "|".join(EXCLUSION_CATEGORIES))
                cat = "other"
            just = e.get("justification")
            if not isinstance(just, str):
                self.fail("schema-validation", subj,
                          "exclusion justification must be a string")
                just = ""
            self.mark_sensitive(just, "reason")
            evidence = self.opt_bool(e, "generated_evidence", subj)
            norm = normalize_path(path)
            if norm in seen:
                self.fail("duplicate-file", subj, "duplicate excluded path")
                continue
            seen.add(norm)
            out.append({"path": path, "norm": norm, "executable": exe or 0,
                        "criticality": crit, "category": cat,
                        "justification": just, "evidence": evidence})
        return out

    def parse_tests(self):
        raw = self.export.get("tests")
        if raw is None:
            self.fail("schema-validation", "global", "missing 'tests' list")
            return []
        if not isinstance(raw, list):
            self.fail("schema-validation", "global", "'tests' must be a list")
            return []
        if len(raw) > MAX_TESTS:
            self.fail("plausibility-cap", "global", "tests exceed cap")
            raw = raw[:MAX_TESTS]
        out, seen = [], set()
        for i, e in enumerate(raw):
            subj = f"tests[{i}]"
            self.check()
            if not isinstance(e, dict):
                self.fail("schema-validation", subj, "test must be an object")
                continue
            self.unknown_fields(e, TEST_FIELDS, subj)
            tid = self.req_str(e, "id", subj)
            status = e.get("status")
            self.check()
            if status not in TEST_STATUSES:
                self.fail("schema-validation", subj,
                          "test status must be passed|failed|skipped|xfail|xpass")
                continue
            if tid is None:
                continue
            self.mark_sensitive(tid, "test")
            tid = tid.strip()
            self.mark_sensitive(tid, "test")
            duration = self.req_int(e, "duration_ms", subj, cap=MAX_DURATION_MS)
            flaky = self.opt_bool(e, "flaky", tid)
            reruns = self.req_int(e, "rerun_count", tid, nullable=True)
            assertions = self.req_int(e, "assertions", tid, nullable=True)
            if tid in seen:
                self.fail("duplicate-id", tid, "duplicate test id")
                continue
            seen.add(tid)
            out.append({"id": tid, "status": status,
                        "duration_ms": duration or 0, "flaky": flaky,
                        "rerun_count": reruns, "assertions": assertions})
        return out

    # ---------- evaluation ----------
    def ratio(self, num, den):
        if not den:
            return None
        # never report a coverage/share ratio above 1.0 (impossible
        # counts are findings elsewhere and clamped before scoring)
        return round(min(max(num / den, 0.0), 1.0), 6)

    def run(self):
        exp = self.export
        if not isinstance(exp, dict):
            raise InputError("export must be a JSON object")
        self.unknown_fields(exp, TOP_FIELDS, "global")
        if "schema_version" in exp:
            self.check()
            if not is_int(exp["schema_version"]) or \
                    exp["schema_version"] != 1:
                self.fail("schema-validation", "global",
                          "schema_version must be the integer 1")
        generated_at = parse_time(exp.get("generated_at"), "generated_at")
        self.generated_at = generated_at
        for field in ("environment", "origin"):
            v = exp.get(field)
            if v is not None and not isinstance(v, str):
                self.fail("schema-validation", "global",
                          f"{field} must be a string")
                exp[field] = None
        self.mark_sensitive(exp.get("origin"), "origin")
        self.mark_sensitive(exp.get("environment"), "environment")
        self.resolve_policy()
        self.validate_waivers()
        p = self.policy

        # freshness
        self.check(2)
        age_h = (self.now - generated_at).total_seconds() / 3600
        if age_h < -1:
            self.fail("future-export", "global",
                      f"generated_at is {-age_h:.1f}h in the future")
        elif age_h > p["max_age_hours"]:
            self.fail("stale-export", "global",
                      f"export is {age_h:.1f}h old, max_age_hours="
                      f"{p['max_age_hours']}")

        files = self.parse_files()
        file_by_norm = {f["norm"]: f for f in files}
        excluded = self.parse_excluded()
        diff = self.parse_diff(file_by_norm,
                               {e["norm"] for e in excluded})
        mutants = self.parse_mutants(file_by_norm)
        tests = self.parse_tests()

        eligible = [f for f in files if not f["generated"]]
        generated_files = [f for f in files if f["generated"]]
        zero_exe = [f for f in eligible if f["executable"] == 0]
        scored_files = [f for f in eligible if f["executable"] > 0]
        self.counts = {
            "files": len(files), "eligible_files": len(eligible),
            "generated_files": len(generated_files),
            "zero_executable_files": len(zero_exe),
            "excluded_files": len(excluded),
            "mutants": len(mutants) if mutants is not None else 0,
            "tests": len(tests),
            "diff_files": len(diff["files"]) if diff else 0,
        }
        self.check(3)
        if not files:
            self.fail("empty-export", "global", "export contains no files")
        if files and not scored_files:
            self.fail("empty-export", "global",
                      "no non-generated file has executable lines")
        if not tests:
            self.fail("empty-export", "global", "export contains no tests")
        if zero_exe:
            self.warn("zero-executable-files", "global",
                      f"{len(zero_exe)}/{len(eligible)} eligible files have "
                      f"0 executable lines and are excluded from denominators")

        # overlap: excluded also in files
        for e in excluded:
            self.check()
            if e["norm"] in file_by_norm:
                self.fail("schema-validation", e["path"],
                          "file is both included and excluded")

        m = self.metrics
        total_exe = sum(f["executable"] for f in scored_files)
        total_cov = sum(f["covered"] for f in scored_files)
        gen_exe = sum(f["executable"] for f in generated_files)
        excl_exe = sum(e["executable"] for e in excluded)
        line_cov = self.ratio(total_cov, total_exe)
        per_file = sorted((f["covered"] / f["executable"], f["path"])
                          for f in scored_files)
        m["line_coverage"] = line_cov
        m["line_covered"] = total_cov
        m["line_executable"] = total_exe
        m["median_file_line_coverage"] = (
            round(statistics.median([r for r, _ in per_file]), 6)
            if per_file else None)
        m["worst_files"] = [{"path": path, "line_coverage": round(r, 6)}
                            for r, path in per_file[:5]]
        self.check()
        if line_cov is not None and line_cov < p["min_line_coverage"]:
            self.fail("line-coverage", "global",
                      f"line coverage {line_cov} ({total_cov}/{total_exe}) "
                      f"below floor {p['min_line_coverage']}")

        # branch / function: evidence is executable-line-weighted (a
        # huge unmeasured file cannot hide behind tiny measured ones),
        # with the file-count rate reported and warned on when thin.
        for label, tkey, ckey, floor_key, miss_rule, part_rule, ev_key in (
                ("branch", "branches_total", "branches_covered",
                 "min_branch_coverage", "missing-branch-evidence",
                 "partial-branch-evidence", "min_branch_evidence_rate"),
                ("function", "functions_total", "functions_covered",
                 "min_function_coverage", "missing-function-evidence",
                 "partial-function-evidence", "min_function_evidence_rate")):
            measured = [f for f in scored_files if f[tkey] is not None and f[ckey] is not None]
            tot = sum(f[tkey] for f in measured)
            cov = sum(f[ckey] for f in measured)
            measured_exe = sum(f["executable"] for f in measured)
            rate = self.ratio(measured_exe, total_exe)
            file_rate = self.ratio(len(measured), len(scored_files))
            m[f"{label}_coverage"] = self.ratio(cov, tot)
            m[f"{label}_covered"] = cov
            m[f"{label}_total"] = tot
            m[f"{label}_evidence_rate"] = rate
            m[f"{label}_evidence_file_rate"] = file_rate
            m[f"{label}_evidence_lines"] = f"{measured_exe}/{total_exe}"
            m[f"{label}_evidence_files"] = f"{len(measured)}/{len(scored_files)}"
            self.check(3)
            if measured and tot == 0:
                self.warn(miss_rule, "global",
                          f"{label} totals are zero on all measured files "
                          f"({len(measured)}/{len(scored_files)}); unchecked")
                self.skip(miss_rule)
            elif not measured:
                self.warn(miss_rule, "global",
                          f"{label} coverage not measured on any file "
                          f"(0/{len(scored_files)}); unchecked")
                self.skip(miss_rule)
            elif rate is not None and rate < p[ev_key]:
                self.fail(part_rule, "global",
                          f"{label} counts cover {measured_exe}/{total_exe} "
                          f"executable lines (rate {rate}, files "
                          f"{len(measured)}/{len(scored_files)}) below "
                          f"evidence floor {p[ev_key]}")
            else:
                if file_rate is not None and file_rate < 0.5:
                    self.warn(part_rule, "global",
                              f"{label} counts on only "
                              f"{len(measured)}/{len(scored_files)} files "
                              f"(line-weighted rate {rate} passes, file "
                              f"rate {file_rate} is thin)")
                if m[f"{label}_coverage"] is not None and \
                        m[f"{label}_coverage"] < p[floor_key]:
                    self.fail(f"{label}-coverage", "global",
                              f"{label} coverage {m[f'{label}_coverage']} "
                              f"({cov}/{tot}) below floor {p[floor_key]}")
            # plausibility: totals implausibly low vs executable lines
            for f in measured:
                self.check()
                if label == "branch" and f["executable"] >= 100 and \
                        f[tkey] < max(2, f["executable"] // 100):
                    self.fail("implausible-branch-evidence", f["path"],
                              f"branches_total {f[tkey]} on "
                              f"{f['executable']} executable lines is "
                              f"implausibly low")
                if label == "function" and f["executable"] >= 500 and \
                        f[tkey] < max(2, f["executable"] // 500):
                    self.warn("implausible-function-evidence", f["path"],
                              f"functions_total {f[tkey]} on "
                              f"{f['executable']} executable lines is "
                              f"implausibly low")

        # per-criticality + per-file
        crit_break = {}
        for crit in CRITICALITIES:
            group = [f for f in scored_files if f["criticality"] == crit]
            if not group:
                continue
            exe = sum(f["executable"] for f in group)
            cov = sum(f["covered"] for f in group)
            cov_ratio = self.ratio(cov, exe)
            crit_break[crit] = {"files": len(group), "executable": exe,
                                "covered": cov, "line_coverage": cov_ratio,
                                "uncovered": exe - cov}
            floor = p[f"{crit}_min_line_coverage"]
            self.check()
            if cov_ratio is not None and cov_ratio < floor:
                self.fail("criticality-coverage", crit,
                          f"{crit} line coverage {cov_ratio} ({cov}/{exe}) "
                          f"below floor {floor}")
            for f in group:
                self.check()
                r = f["covered"] / f["executable"]
                if r < floor:
                    msg = (f"{crit} file line coverage {round(r,6)} "
                           f"({f['covered']}/{f['executable']}, "
                           f"{f['executable']-f['covered']} uncovered) "
                           f"below floor {floor}")
                    if crit in ("critical", "high"):
                        self.fail("file-coverage", f["path"], msg)
                    else:
                        self.warn("file-coverage", f["path"], msg)
        self.breakdowns["by_criticality"] = crit_break

        # generated share
        gen_den = total_exe + gen_exe
        m["generated_share"] = self.ratio(gen_exe, gen_den)
        m["generated_executable"] = gen_exe
        self.check()
        if m["generated_share"] is not None and \
                m["generated_share"] > p["max_generated_share"]:
            self.fail("generated-share", "global",
                      f"generated executable share {m['generated_share']} "
                      f"({gen_exe}/{gen_den}) above cap "
                      f"{p['max_generated_share']}")
        for f in generated_files:
            self.check(2)
            if f["criticality"] == "critical":
                self.fail("generated-critical-file", f["path"],
                          "critical file flagged generated and hidden "
                          "from coverage denominators")
            if not f["generated_evidence"] or not substantive(
                    f["generated_justification"]):
                self.fail("generated-evidence", f["path"],
                          "generated file without generated_evidence and "
                          "a substantive generated_justification")
        important_exe = sum(f["executable"] for f in scored_files
                            if f["criticality"] in ("critical", "high"))
        m["important_executable"] = important_exe
        m["important_share"] = self.ratio(important_exe, total_exe)
        self.check()
        if total_exe >= TOKEN_IMPORTANT_MIN_LINES and important_exe == 0:
            self.warn("no-important-files", "global",
                      f"{total_exe} executable lines but no critical/high "
                      f"files; criticality labelling looks meaningless")
        elif total_exe >= TOKEN_IMPORTANT_MIN_LINES and \
                m["important_share"] is not None and \
                m["important_share"] < TOKEN_IMPORTANT_MAX_SHARE:
            self.warn("token-important-share", "global",
                      f"critical/high files hold only "
                      f"{important_exe}/{total_exe} executable lines "
                      f"(share {m['important_share']}, below "
                      f"{TOKEN_IMPORTANT_MAX_SHARE}); criticality "
                      f"labelling looks token-sized and dilution can "
                      f"hide weak normal/low files")

        # exclusions
        excl_den = total_exe + gen_exe + excl_exe
        m["excluded_share"] = self.ratio(excl_exe, excl_den)
        m["excluded_executable"] = excl_exe
        m["excluded_denominator"] = excl_den
        self.check()
        if m["excluded_share"] is not None and \
                m["excluded_share"] > p["max_excluded_share"]:
            self.fail("exclusion-share", "global",
                      f"excluded share {m['excluded_share']} "
                      f"({excl_exe}/{excl_den}) above cap "
                      f"{p['max_excluded_share']}")
        unmeasured = gen_exe + excl_exe
        m["unmeasured_share"] = self.ratio(unmeasured, excl_den)
        m["unmeasured_executable"] = unmeasured
        self.check()
        if m["unmeasured_share"] is not None and \
                m["unmeasured_share"] > p["max_unmeasured_share"]:
            self.fail("unmeasured-share", "global",
                      f"combined generated+excluded share "
                      f"{m['unmeasured_share']} ({unmeasured}/{excl_den}) "
                      f"above cap {p['max_unmeasured_share']}")
        for e in excluded:
            self.check(3)
            if e["criticality"] == "critical":
                self.fail("excluded-critical-file", e["path"],
                          "critical file excluded from coverage")
            min_chars = 40 if e["category"] == "other" else 20
            if not substantive(e["justification"], min_chars=min_chars):
                self.fail("exclusion-justification", e["path"],
                          "exclusion justification is filler/vague/too short")
            if e["category"] == "generated" and not e["evidence"]:
                self.fail("exclusion-justification", e["path"],
                          "generated exclusion without generated_evidence")

        # diff: only eligible entries (known, non-generated,
        # executable > 0) count toward diff coverage and evidence;
        # ineligible entries are flagged and excluded, never diluting
        # or inflating the score.
        if diff is None:
            m["diff_coverage"] = None
            self.warn("missing-diff-evidence", "global",
                      "no diff section; diff coverage unchecked")
            self.skip("missing-diff-evidence")
        else:
            eligible_diff = [d for d in diff["files"] if d["eligible"]]
            ineligible_diff = [d for d in diff["files"]
                               if not d["eligible"]]
            d_exe = sum(d["executable"] for d in eligible_diff)
            d_cov = sum(d["covered"] for d in eligible_diff)
            m["diff_coverage"] = self.ratio(d_cov, d_exe)
            m["diff_covered"] = d_cov
            m["diff_executable"] = d_exe
            m["diff_ineligible_files"] = len(ineligible_diff)
            ev = self.ratio(len(eligible_diff),
                            diff["changed_files_total"])
            m["diff_evidence_rate"] = ev
            m["diff_evidence_files"] = (f"{len(eligible_diff)}/"
                                        f"{diff['changed_files_total']}")
            self.check(4)
            if ineligible_diff:
                self.warn("diff-ineligible-entries", "global",
                          f"{len(ineligible_diff)}/{len(diff['files'])} "
                          f"diff entries are on generated/zero-executable/"
                          f"unknown files and excluded from diff coverage")
            if diff["changed_files_total"] == 0:
                self.warn("missing-diff-evidence", "global",
                          "diff declares 0 changed files; diff coverage "
                          "unchecked")
                self.skip("missing-diff-evidence")
            elif ev is not None and ev < p["min_diff_evidence_rate"]:
                self.fail("partial-diff-evidence", "global",
                          f"eligible diff entries {len(eligible_diff)}/"
                          f"{diff['changed_files_total']} (rate {ev}) "
                          f"below evidence floor "
                          f"{p['min_diff_evidence_rate']}")
            if diff["changed_files_total"] and d_exe == 0:
                self.warn("missing-diff-evidence", "global",
                          "eligible diff entries declare 0 changed "
                          "executable lines; diff coverage unchecked")
                self.skip("missing-diff-evidence")
            if m["diff_coverage"] is not None and \
                    m["diff_coverage"] < p["min_diff_coverage"]:
                self.fail("diff-coverage", "global",
                          f"diff coverage {m['diff_coverage']} "
                          f"({d_cov}/{d_exe}) below floor "
                          f"{p['min_diff_coverage']}")
            for d in eligible_diff:
                self.check()
                f = file_by_norm.get(d["norm"])
                if f and f["criticality"] == "critical" and d["executable"] \
                        and d["covered"] / d["executable"] < \
                        p["critical_min_line_coverage"]:
                    self.fail("diff-coverage", d["path"],
                              f"critical file diff coverage "
                              f"{round(d['covered']/d['executable'],6)} "
                              f"({d['covered']}/{d['executable']}) below "
                              f"critical floor "
                              f"{p['critical_min_line_coverage']}")

        self.evaluate_mutants(mutants, scored_files, file_by_norm)
        self.evaluate_tests(tests)
        self.evaluate_declared(tests)
        self.evaluate_baseline(files, scored_files, excluded)

        applied = self.apply_waivers()
        self.findings.sort(key=lambda f: (
            0 if f["severity"] == "failure" and not f["waived"] else
            1 if f["waived"] else 2, f["rule"], f["subject"]))
        failures = [f for f in self.findings
                    if f["severity"] == "failure" and not f["waived"]]
        waived = [f for f in self.findings if f["waived"]]
        warnings = [f for f in self.findings if f["severity"] == "warning"]
        if failures:
            verdict = "FAIL"
        elif waived:
            verdict = "PASS_WITH_WAIVERS"
        elif warnings:
            verdict = "PASS_WITH_WARNINGS"
        else:
            verdict = "PASS"
        return {
            "tool": "coverage-mutation-quality-gate", "version": VERSION,
            "verdict": verdict,
            "as_of": _fmt_dt(self.now),
            "generated_at": _fmt_dt(generated_at),
            "environment": exp.get("environment"),
            "origin": exp.get("origin"),
            "policy_source": self.policy_source,
            "fingerprint": fingerprint(self.export, self.policy,
                                       self.attempted_policy),
            "checks_run": self.checks_run,
            "skipped_checks": dict(sorted(self.skipped.items())),
            "counts": self.counts,
            "failures": len(failures), "warnings": len(warnings),
            "waived": len(waived),
            "metrics": m, "breakdowns": self.breakdowns,
            "findings": self.findings,
            "waivers_applied": applied,
            "remediation": self.remediation(scored_files, mutants,
                                            file_by_norm),
        }

    def evaluate_mutants(self, mutants, scored_files, file_by_norm):
        p, m = self.policy, self.metrics
        if mutants is None:
            m["mutation_score"] = None
            m["effective_mutation_score"] = None
            self.warn("missing-mutation-evidence", "global",
                      "no mutants section; mutation quality unchecked")
            self.skip("missing-mutation-evidence")
            return
        # Mutants on generated / zero-executable / unknown files are
        # excluded from every score so they cannot dilute survivors.
        eligible_mutants, ineligible = [], []
        for mu in mutants:
            f = file_by_norm.get(mu["norm"])
            if f is not None and not f["generated"] and \
                    f["executable"] > 0:
                eligible_mutants.append(mu)
            else:
                ineligible.append(mu)
        m["mutants_excluded_from_scoring"] = len(ineligible)
        m["ineligible_mutant_share"] = self.ratio(len(ineligible),
                                                  len(mutants))
        self.check()
        if ineligible:
            material = len(ineligible) > max(5, len(mutants) // 10)
            msg = (f"{len(ineligible)}/{len(mutants)} mutants are on "
                   f"generated/zero-executable/unknown files and "
                   f"excluded from scoring")
            if material:
                self.fail("ineligible-mutants", "global", msg)
            else:
                self.warn("ineligible-mutants", "global", msg)
        mutants = eligible_mutants
        status = Counter(mu["status"] for mu in mutants)
        total = len(mutants)
        killed = status["killed"]
        scored = killed + status["survived"] + status["timeout"]
        effective_den = scored + status["no_coverage"]
        m["mutant_status"] = {s: status[s] for s in MUTANT_STATUSES}
        m["mutation_score"] = self.ratio(killed, scored)
        m["mutation_scored_denominator"] = scored
        m["effective_mutation_score"] = self.ratio(killed, effective_den)
        m["effective_mutation_denominator"] = effective_den
        m["no_coverage_share"] = self.ratio(status["no_coverage"], total)
        m["ignored_share"] = self.ratio(status["ignored"], total)
        m["mutant_error_share"] = self.ratio(
            status["compile_error"] + status["runtime_error"], total)
        m["timeout_share"] = self.ratio(status["timeout"], total)
        non_killed = total - killed
        inconclusive = (status["timeout"] + status["no_coverage"] +
                        status["ignored"] + status["compile_error"] +
                        status["runtime_error"])
        m["non_killed_share"] = self.ratio(non_killed, total)
        m["inconclusive_mutant_share"] = self.ratio(inconclusive, total)
        touched = {mu["norm"] for mu in mutants}
        eligible_norms = {f["norm"] for f in scored_files}
        touched_eligible = touched & eligible_norms
        file_cov = self.ratio(len(touched_eligible), len(eligible_norms))
        total_exe = sum(f["executable"] for f in scored_files)
        touched_exe = sum(f["executable"] for f in scored_files
                          if f["norm"] in touched_eligible)
        line_cov = self.ratio(touched_exe, total_exe)
        important = [f for f in scored_files
                     if f["criticality"] in ("critical", "high")]
        important_exe = sum(f["executable"] for f in important)
        important_touched = sum(f["executable"] for f in important
                                if f["norm"] in touched_eligible)
        important_cov = self.ratio(important_touched, important_exe)
        m["mutation_file_coverage"] = file_cov
        m["mutation_files"] = f"{len(touched_eligible)}/{len(eligible_norms)}"
        m["mutation_line_coverage"] = line_cov
        m["mutation_lines"] = f"{touched_exe}/{total_exe}"
        m["important_mutation_coverage"] = important_cov
        m["important_mutation_lines"] = f"{important_touched}/{important_exe}"
        self.check(11)
        if total == 0:
            self.warn("missing-mutation-evidence", "global",
                      "no eligible mutants; mutation quality unchecked")
            self.skip("missing-mutation-evidence")
            return
        if scored < p["min_mutants_for_score"]:
            self.warn("small-mutation-sample", "global",
                      f"only {scored} scored mutants "
                      f"(killed+survived+timeout), below "
                      f"min_mutants_for_score {p['min_mutants_for_score']}")
        if file_cov is not None and file_cov < p["min_mutation_file_coverage"]:
            self.fail("partial-mutation-evidence", "global",
                      f"mutants touch {len(touched_eligible)}/"
                      f"{len(eligible_norms)} eligible files (rate "
                      f"{file_cov}) below floor "
                      f"{p['min_mutation_file_coverage']}")
        if line_cov is not None and \
                line_cov < p["min_mutation_line_coverage"]:
            self.fail("partial-mutation-evidence", "global",
                      f"mutants touch files holding {touched_exe}/"
                      f"{total_exe} executable lines (rate {line_cov}) "
                      f"below floor {p['min_mutation_line_coverage']}")
        if important_cov is not None and \
                important_cov < p["min_important_mutation_coverage"]:
            self.fail("partial-mutation-evidence", "global",
                      f"mutants touch critical/high files holding "
                      f"{important_touched}/{important_exe} executable "
                      f"lines (rate {important_cov}) below floor "
                      f"{p['min_important_mutation_coverage']}")
        if m["mutation_score"] is not None and \
                m["mutation_score"] < p["min_mutation_score"]:
            self.fail("mutation-score", "global",
                      f"mutation score {m['mutation_score']} "
                      f"({killed}/{scored} killed/(killed+survived+timeout)) "
                      f"below floor {p['min_mutation_score']}")
        if m["effective_mutation_score"] is not None and \
                m["effective_mutation_score"] < \
                p["min_effective_mutation_score"]:
            self.fail("effective-mutation-score", "global",
                      f"effective mutation score "
                      f"{m['effective_mutation_score']} "
                      f"({killed}/{effective_den} incl. no_coverage) below "
                      f"floor {p['min_effective_mutation_score']}")
        for share_key, cap_key, rule, label in (
                ("no_coverage_share", "max_no_coverage_share",
                 "no-coverage-share", "no_coverage"),
                ("ignored_share", "max_ignored_share", "ignored-mutant",
                 "ignored"),
                ("mutant_error_share", "max_mutant_error_share",
                 "mutant-error-share", "compile/runtime-error"),
                ("timeout_share", "max_timeout_share", "timeout-share",
                 "timeout"),
                ("non_killed_share", "max_non_killed_share",
                 "non-killed-share", "combined non-killed"),
                ("inconclusive_mutant_share",
                 "max_inconclusive_mutant_share",
                 "inconclusive-mutant-share", "combined inconclusive")):
            self.check()
            if m[share_key] is not None and m[share_key] > p[cap_key]:
                self.fail(rule, "global",
                          f"{label} mutant share {m[share_key]} above cap "
                          f"{p[cap_key]}")
        # duplicate substance + density: identical mutants cannot dilute
        seen_loc = {}
        per_file_op = Counter()
        per_file = Counter()
        for mu in mutants:
            self.check()
            per_file[mu["norm"]] += 1
            per_file_op[(mu["norm"], mu["operator"])] += 1
            if mu["line"] is not None:
                loc = (mu["norm"], mu["operator"], mu["line"],
                       mu["column"])
                if loc in seen_loc:
                    self.fail("duplicate-mutant", mu["id"],
                              f"duplicate mutant at same file+operator+"
                              f"line as {seen_loc[loc]!r}")
                else:
                    seen_loc[loc] = mu["id"]
        for (norm, operator), count in sorted(per_file_op.items()):
            self.check()
            f = file_by_norm[norm]
            cap = max(25, f["executable"] // 2)
            if count > cap:
                self.fail("mutant-density", f["path"],
                          f"{count} mutants with operator {operator!r} on "
                          f"a {f['executable']}-line file exceeds density "
                          f"cap {cap}")
        for norm, count in sorted(per_file.items()):
            self.check()
            f = file_by_norm[norm]
            cap = max(50, f["executable"])
            if count > cap:
                self.fail("mutant-density", f["path"],
                          f"{count} mutants on a {f['executable']}-line "
                          f"file exceeds density cap {cap}")
        # survived in critical files, per file
        survived_crit = Counter()
        no_cov_crit = Counter()
        inconclusive_crit = Counter()
        for mu in mutants:
            f = file_by_norm.get(mu["norm"])
            if f and f["criticality"] == "critical":
                if mu["status"] == "survived":
                    survived_crit[f["path"]] += 1
                elif mu["status"] == "no_coverage":
                    no_cov_crit[f["path"]] += 1
                elif mu["status"] in ("timeout", "compile_error",
                                      "runtime_error"):
                    inconclusive_crit[(f["path"], mu["status"])] += 1
        for path in sorted(survived_crit):
            self.check()
            self.fail("survived-critical-mutant", path,
                      f"{survived_crit[path]} survived mutant(s) in "
                      f"critical file")
        for path in sorted(no_cov_crit):
            self.check()
            self.warn("no-coverage-share", path,
                      f"{no_cov_crit[path]} no_coverage mutant(s) in "
                      f"critical file")
        for (path, status) in sorted(inconclusive_crit):
            self.check()
            self.warn("inconclusive-critical-mutant", path,
                      f"{inconclusive_crit[(path, status)]} {status} "
                      f"mutant(s) in critical file; inconclusive, "
                      f"never counted as killed")
        for mu in mutants:
            self.check()
            if mu["status"] == "ignored" and not substantive(
                    mu["justification"]):
                self.fail("ignored-mutant", mu["id"],
                          "ignored mutant without substantive justification")
        # per-operator + per-criticality breakdowns (eligible only)
        by_op = {}
        ops = defaultdict(list)
        for mu in mutants:
            ops[mu["operator"]].append(mu)
        for op in sorted(ops):
            group = ops[op]
            st = Counter(x["status"] for x in group)
            den = st["killed"] + st["survived"] + st["timeout"]
            score = self.ratio(st["killed"], den)
            by_op[op] = {"mutants": len(group), "killed": st["killed"],
                         "survived": st["survived"], "timeout": st["timeout"],
                         "no_coverage": st["no_coverage"], "score": score}
            self.check()
            if den >= 10 and score is not None and \
                    score < p["min_mutation_score"] - 0.2:
                self.warn("low-operator-score", op,
                          f"operator score {score} ({st['killed']}/{den}) "
                          f"far below mutation floor")
        self.breakdowns["by_operator"] = by_op
        by_crit = {}
        for crit in CRITICALITIES:
            group = [mu for mu in mutants
                     if file_by_norm.get(mu["norm"], {}).get("criticality")
                     == crit]
            if not group:
                continue
            st = Counter(x["status"] for x in group)
            den = st["killed"] + st["survived"] + st["timeout"]
            by_crit[crit] = {"mutants": len(group), "killed": st["killed"],
                             "survived": st["survived"],
                             "timeout": st["timeout"],
                             "no_coverage": st["no_coverage"],
                             "score": self.ratio(st["killed"], den)}
        self.breakdowns["by_mutant_criticality"] = by_crit

    def evaluate_tests(self, tests):
        p, m = self.policy, self.metrics
        status = Counter(t["status"] for t in tests)
        total = len(tests)
        m["test_status"] = {s: status[s] for s in TEST_STATUSES}
        m["skipped_share"] = self.ratio(status["skipped"], total)
        m["xfail_share"] = self.ratio(status["xfail"], total)
        flaky = sum(1 for t in tests
                    if t["flaky"] or (t["rerun_count"] or 0) > 0)
        m["flaky_tests"] = flaky
        m["flaky_rate"] = self.ratio(flaky, total)
        m["total_reruns"] = sum(t["rerun_count"] or 0 for t in tests)
        m["total_duration_ms"] = sum(t["duration_ms"] for t in tests)
        non_skipped = [t for t in tests if t["status"] != "skipped"]
        measured = [t for t in non_skipped if t["assertions"] is not None]
        zero_assert = sum(1 for t in measured if t["assertions"] == 0)
        m["assertion_evidence"] = f"{len(measured)}/{len(non_skipped)}"
        m["assertion_evidence_rate"] = self.ratio(len(measured),
                                                  len(non_skipped))
        m["zero_assertion_share"] = self.ratio(zero_assert, len(measured))
        rerun_measured = [t for t in non_skipped
                          if t["rerun_count"] is not None]
        m["rerun_evidence"] = f"{len(rerun_measured)}/{len(non_skipped)}"
        m["rerun_evidence_rate"] = self.ratio(len(rerun_measured),
                                              len(non_skipped))
        self.check(10)
        if total and total < p["min_tests"]:
            self.warn("small-test-suite", "global",
                      f"only {total} tests, below min_tests {p['min_tests']}")
        if status["failed"]:
            self.fail("failed-tests", "global",
                      f"{status['failed']}/{total} tests failed")
        if status["xpass"]:
            self.fail("xpass-tests", "global",
                      f"{status['xpass']}/{total} unexpected passes (xpass)")
        if m["skipped_share"] is not None and \
                m["skipped_share"] > p["max_skipped_share"]:
            self.fail("skipped-share", "global",
                      f"skipped share {m['skipped_share']} "
                      f"({status['skipped']}/{total}) above cap "
                      f"{p['max_skipped_share']}")
        if m["xfail_share"] is not None and \
                m["xfail_share"] > p["max_xfail_share"]:
            self.fail("xfail-share", "global",
                      f"xfail share {m['xfail_share']} "
                      f"({status['xfail']}/{total}) above cap "
                      f"{p['max_xfail_share']}")
        if m["flaky_rate"] is not None and m["flaky_rate"] > p["max_flaky_rate"]:
            self.fail("flaky-rate", "global",
                      f"flaky rate {m['flaky_rate']} ({flaky}/{total}) "
                      f"above cap {p['max_flaky_rate']}")
        for t in tests:
            self.check()
            if t["rerun_count"] is not None and \
                    t["rerun_count"] > p["max_reruns_per_test"]:
                self.fail("flaky-rate", t["id"],
                          f"rerun_count {t['rerun_count']} exceeds "
                          f"max_reruns_per_test {p['max_reruns_per_test']}")
        if total and m["total_reruns"] > max(10, total):
            self.fail("flaky-rate", "global",
                      f"total reruns {m['total_reruns']} exceed one per "
                      f"test ({total} tests)")
        if m["total_duration_ms"] > p["max_total_duration_ms"]:
            self.fail("duration-budget", "global",
                      f"total duration {m['total_duration_ms']}ms above "
                      f"budget {p['max_total_duration_ms']}ms")
        if non_skipped:
            zero_dur = sum(1 for t in non_skipped if t["duration_ms"] == 0)
            m["zero_duration_share"] = self.ratio(zero_dur,
                                                  len(non_skipped))
            if zero_dur / len(non_skipped) >= 0.9 and \
                    len(non_skipped) >= p["min_tests"]:
                self.warn("missing-duration-evidence", "global",
                          f"{zero_dur}/{len(non_skipped)} non-skipped "
                          f"tests report 0ms duration; duration evidence "
                          f"is not credible")
        if non_skipped and not measured:
            self.warn("missing-assertion-evidence", "global",
                      f"assertion counts measured on 0/{len(non_skipped)} "
                      f"non-skipped tests; unchecked")
            self.skip("missing-assertion-evidence")
        elif m["assertion_evidence_rate"] is not None and \
                m["assertion_evidence_rate"] < \
                p["min_assertion_evidence_rate"]:
            self.fail("partial-assertion-evidence", "global",
                      f"assertion counts on {len(measured)}/"
                      f"{len(non_skipped)} non-skipped tests (rate "
                      f"{m['assertion_evidence_rate']}) below evidence "
                      f"floor {p['min_assertion_evidence_rate']}")
        if non_skipped and not rerun_measured:
            self.warn("missing-flaky-evidence", "global",
                      f"rerun_count measured on 0/{len(non_skipped)} "
                      f"non-skipped tests; flaky/rerun evidence "
                      f"unchecked")
            self.skip("missing-flaky-evidence")
        elif m["rerun_evidence_rate"] is not None and \
                m["rerun_evidence_rate"] < p["min_rerun_evidence_rate"]:
            self.fail("partial-flaky-evidence", "global",
                      f"rerun_count measured on "
                      f"{len(rerun_measured)}/{len(non_skipped)} "
                      f"non-skipped tests (rate "
                      f"{m['rerun_evidence_rate']}) below evidence "
                      f"floor {p['min_rerun_evidence_rate']}")
        if measured and m["zero_assertion_share"] is not None and \
                m["zero_assertion_share"] > p["max_zero_assertion_share"]:
            self.fail("zero-assertion-share", "global",
                      f"zero-assertion share {m['zero_assertion_share']} "
                      f"({zero_assert}/{len(measured)}) above cap "
                      f"{p['max_zero_assertion_share']}")

    def evaluate_declared(self, tests):
        p, m = self.policy, self.metrics
        raw = self.export.get("declared_metrics")
        if raw is None:
            self.warn("missing-declared-metrics", "global",
                      "no declared_metrics to cross-check against "
                      "recomputation")
            self.skip("missing-declared-metrics")
            return
        if not isinstance(raw, dict):
            self.fail("schema-validation", "declared_metrics",
                      "declared_metrics must be an object")
            return
        self.unknown_fields(raw, DECLARED_FIELDS, "declared_metrics")
        status = Counter(t["status"] for t in tests)
        recomputed = {
            "line_coverage": m.get("line_coverage"),
            "branch_coverage": m.get("branch_coverage"),
            "function_coverage": m.get("function_coverage"),
            "diff_coverage": m.get("diff_coverage"),
            "mutation_score": m.get("mutation_score"),
            "effective_mutation_score": m.get("effective_mutation_score"),
        }
        present = 0
        for field, actual in recomputed.items():
            self.check()
            if field not in raw or raw[field] is None:
                continue
            declared = self.opt_ratio(raw, field, "declared_metrics")
            if declared is None:
                continue
            present += 1
            if actual is None:
                self.fail("declared-metric-mismatch", "global",
                          f"declared {field}={declared} but it was not "
                          f"measured in the raw data")
            elif abs(declared - actual) > p["declared_tolerance"]:
                self.fail("declared-metric-mismatch", "global",
                          f"declared {field}={declared} vs recomputed "
                          f"{actual} (tolerance {p['declared_tolerance']})")
        counts = {"tests_total": len(tests), "tests_passed": status["passed"],
                  "tests_failed": status["failed"],
                  "tests_skipped": status["skipped"]}
        for field, actual in counts.items():
            self.check()
            if field not in raw or raw[field] is None:
                continue
            declared = self.req_int(raw, field, "declared_metrics")
            if declared is None:
                continue
            present += 1
            if declared != actual:
                self.fail("declared-metric-mismatch", "global",
                          f"declared {field}={declared} vs recomputed {actual}")
        self.check()
        if present == 0:
            self.warn("missing-declared-metrics", "global",
                      "declared_metrics present but empty")
            self.skip("missing-declared-metrics")
        elif present < len(DECLARED_FIELDS):
            self.warn("partial-declared-metrics", "global",
                      f"only {present}/{len(DECLARED_FIELDS)} declared "
                      f"metrics present for cross-check")

    def evaluate_baseline(self, files, scored_files, excluded=()):
        p, m = self.policy, self.metrics
        raw = self.export.get("baseline")
        if raw is None:
            self.warn("missing-baseline-evidence", "global",
                      "no baseline section; regression and "
                      "criticality-downgrade checks unchecked")
            self.skip("missing-baseline-evidence")
            return
        if not isinstance(raw, dict):
            self.fail("schema-validation", "baseline",
                      "baseline must be an object")
            return
        self.unknown_fields(raw, BASELINE_FIELDS, "baseline")
        label = raw.get("label")
        if label is not None:
            if not isinstance(label, str):
                self.fail("schema-validation", "baseline",
                          "baseline label must be a string")
            else:
                self.mark_sensitive(label, "origin")
        base_files = raw.get("files", [])
        if not isinstance(base_files, list):
            self.fail("schema-validation", "baseline",
                      "baseline.files must be a list")
            base_files = []
        if len(base_files) > MAX_FILES:
            self.fail("plausibility-cap", "baseline", "baseline files exceed cap")
            base_files = base_files[:MAX_FILES]
        rank = {"low": 0, "normal": 1, "high": 2, "critical": 3}
        base = {}
        null_coverage = 0
        for i, e in enumerate(base_files):
            subj = f"baseline.files[{i}]"
            self.check()
            if not isinstance(e, dict):
                self.fail("schema-validation", subj,
                          "baseline file must be an object")
                continue
            self.unknown_fields(e, BASELINE_FILE_FIELDS, subj)
            path = self.req_str(e, "path", subj)
            if path is None:
                continue
            self.mark_sensitive(path, "file")
            if "line_coverage" not in e:
                self.fail("schema-validation", subj,
                          "baseline file missing line_coverage")
                continue
            cov = self.opt_ratio(e, "line_coverage", subj)
            crit = e.get("criticality")
            self.check()
            if crit is not None and crit not in CRITICALITIES:
                self.fail("schema-validation", subj,
                          "baseline criticality must be "
                          "critical|high|normal|low")
                crit = None
            norm = normalize_path(path)
            if norm in base:
                self.fail("duplicate-file", path,
                          "duplicate baseline file path")
                continue
            if cov is None:
                null_coverage += 1
            base[norm] = {"path": path, "coverage": cov,
                          "criticality": crit}
        current = {f["norm"]: f for f in scored_files}
        all_current = {f["norm"]: f for f in files}
        excluded_norms = {e["norm"] for e in excluded}
        # paired = present in both AND baseline coverage measured;
        # null baseline coverage counts as unpaired, never dropped
        paired = sorted(n for n in set(base) & set(current)
                        if base[n]["coverage"] is not None)
        new_files = sorted(set(current) - set(base))
        deleted = sorted(set(base) - set(current))
        m["baseline_paired_files"] = len(paired)
        m["baseline_new_files"] = len(new_files)
        m["baseline_deleted_files"] = len(deleted)
        m["baseline_null_coverage_files"] = null_coverage
        union = len(set(base) | set(current))
        paired_rate = self.ratio(len(paired), union)
        m["baseline_paired_rate"] = paired_rate
        self.check(4)
        if null_coverage:
            self.warn("baseline-file-set", "global",
                      f"{null_coverage}/{len(base)} baseline files have "
                      f"null line_coverage and count as unpaired")
        if union and paired_rate is not None and \
                paired_rate < p["min_baseline_paired_rate"]:
            self.fail("baseline-file-set", "global",
                      f"only {len(paired)}/{union} files paired with "
                      f"baseline (rate {paired_rate}, {len(new_files)} "
                      f"new, {len(deleted)} deleted) below floor "
                      f"{p['min_baseline_paired_rate']}")
        elif union and paired_rate is not None and paired_rate < 0.85:
            self.warn("baseline-file-set", "global",
                      f"only {len(paired)}/{union} files paired with "
                      f"baseline (rate {paired_rate}); regression "
                      f"comparison is thin")
        # criticality downgrade / disappearance of important files
        for norm in sorted(base):
            self.check()
            bcrit = base[norm]["criticality"]
            if bcrit is None:
                continue
            cand = all_current.get(norm)
            if cand is None:
                if bcrit in ("critical", "high"):
                    where = ("excluded" if norm in excluded_norms
                             else "deleted")
                    self.fail("criticality-downgrade", base[norm]["path"],
                              f"baseline {bcrit} file is {where} in the "
                              f"candidate")
                continue
            if cand["generated"] and bcrit in ("critical", "high"):
                self.fail("criticality-downgrade", cand["path"],
                          f"baseline {bcrit} file is flagged generated "
                          f"in the candidate")
            elif rank[cand["criticality"]] < rank[bcrit]:
                self.fail("criticality-downgrade", cand["path"],
                          f"criticality downgraded {bcrit} -> "
                          f"{cand['criticality']} vs baseline")
        for norm in paired:
            self.check()
            f = current[norm]
            cur = f["covered"] / f["executable"]
            drop = base[norm]["coverage"] - cur
            if drop > p["max_file_regression_drop"]:
                self.fail("file-regression", f["path"],
                          f"line coverage dropped {round(drop,6)} vs "
                          f"baseline ({base[norm]['coverage']} -> "
                          f"{round(cur,6)})")
            elif drop > p["max_file_regression_drop"] / 2:
                self.warn("file-regression", f["path"],
                          f"line coverage dropped {round(drop,6)} vs "
                          f"baseline ({base[norm]['coverage']} -> "
                          f"{round(cur,6)})")
        base_line = self.opt_ratio(raw, "line_coverage", "baseline")
        base_mut = self.opt_ratio(raw, "mutation_score", "baseline")
        self.check(2)
        if base_line is not None and m.get("line_coverage") is not None:
            drop = base_line - m["line_coverage"]
            if drop > p["max_regression_drop"]:
                self.fail("baseline-regression", "global",
                          f"line coverage dropped {round(drop,6)} vs "
                          f"baseline ({base_line} -> {m['line_coverage']})")
        if base_mut is not None and m.get("mutation_score") is not None:
            drop = base_mut - m["mutation_score"]
            if drop > p["max_regression_drop"]:
                self.fail("baseline-regression", "global",
                          f"mutation score dropped {round(drop,6)} vs "
                          f"baseline ({base_mut} -> {m['mutation_score']})")

    def remediation(self, scored_files, mutants, file_by_norm):
        items = []
        crit_uncovered = sorted(
            (f for f in scored_files if f["criticality"] == "critical"),
            key=lambda f: -(f["executable"] - f["covered"]))
        for f in crit_uncovered:
            unc = f["executable"] - f["covered"]
            if unc:
                items.append(f"Cover {unc} uncovered line(s) in critical "
                             f"file {f['path']} "
                             f"({f['covered']}/{f['executable']}).")
        if mutants:
            survived = Counter()
            for mu in mutants:
                f = file_by_norm.get(mu["norm"])
                if mu["status"] == "survived" and f and \
                        f["criticality"] == "critical":
                    survived[f["path"]] += 1
            for path in sorted(survived):
                items.append(f"Kill {survived[path]} survived mutant(s) in "
                             f"critical file {path} with stronger assertions.")
        seen_rules = set()
        for f in self.findings:
            if f["severity"] == "failure" and not f["waived"] and \
                    f["rule"] not in seen_rules:
                seen_rules.add(f["rule"])
                items.append(f"Fix {f['rule']} ({f['subject']}): "
                             f"{f['message']}")
        for f in self.findings:
            if f["severity"] == "warning" and f["rule"] not in seen_rules:
                seen_rules.add(f["rule"])
                items.append(f"Address warning {f['rule']} ({f['subject']}): "
                             f"{f['message']}")
        if not items:
            items.append("Nothing to remediate.")
        return items[:30]


# ---------- fingerprint ----------
def _canon(node):
    if isinstance(node, dict):
        return ["dict", [[k, _canon(node[k])] for k in sorted(node)]]
    if isinstance(node, list):
        return ["list", [_canon(v) for v in node]]
    if isinstance(node, bool):
        return ["bool", node]
    if isinstance(node, int):
        return ["int", node]
    if isinstance(node, float):
        return ["float", repr(node)]
    if node is None:
        return ["null"]
    return ["str", node]


def _sorted_entities(export):
    exp = json.loads(json.dumps(export)) if isinstance(export, dict) else {}
    def sort_list(key, sort_key):
        v = exp.get(key)
        if isinstance(v, list):
            exp[key] = sorted(v, key=lambda e: sort_key(e)
                              if isinstance(e, dict) else "")
    sort_list("files", lambda e: normalize_path(str(e.get("path", ""))))
    sort_list("mutants", lambda e: str(e.get("id", "")))
    sort_list("tests", lambda e: str(e.get("id", "")))
    sort_list("excluded_files",
              lambda e: normalize_path(str(e.get("path", ""))))
    if isinstance(exp.get("diff"), dict) and \
            isinstance(exp["diff"].get("files"), list):
        exp["diff"]["files"] = sorted(
            exp["diff"]["files"],
            key=lambda e: normalize_path(str(e.get("path", "")))
            if isinstance(e, dict) else "")
    if isinstance(exp.get("baseline"), dict) and \
            isinstance(exp["baseline"].get("files"), list):
        exp["baseline"]["files"] = sorted(
            exp["baseline"]["files"],
            key=lambda e: normalize_path(str(e.get("path", "")))
            if isinstance(e, dict) else "")
    pol = exp.get("policy")
    if isinstance(pol, dict) and isinstance(pol.get("waivers"), list):
        pol["waivers"] = sorted(pol["waivers"],
                                key=lambda w: json.dumps(w, sort_keys=True,
                                                         default=str))
    return exp


def fingerprint(export, effective_policy, attempted_policy):
    attempted = dict(attempted_policy or {})
    if isinstance(attempted.get("waivers"), list):
        attempted["waivers"] = sorted(
            attempted["waivers"],
            key=lambda w: json.dumps(w, sort_keys=True, default=str))
    payload = {"export": _sorted_entities(export),
               "effective_policy": effective_policy,
               "attempted_policy": attempted}
    blob = json.dumps(_canon(payload), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------- masking ----------
class _AhoCorasick:
    """Single-pass multi-pattern substring matcher.

    Masking used to try every sensitive value against every report
    string (quadratic: 5k files / 30k mutants took >120s). This scans
    each string once: O(text + matches). Each state remembers only the
    longest pattern ending there, so matches per string are O(len).
    """

    def __init__(self, patterns):
        # patterns: dict pattern -> replacement
        self.next = [{}]
        self.fail = [0]
        self.out = [None]  # (pattern_length, replacement) longest ending here
        for pat, repl in patterns.items():
            node = 0
            for ch in pat:
                nxt = self.next[node].get(ch)
                if nxt is None:
                    nxt = len(self.next)
                    self.next[node][ch] = nxt
                    self.next.append({})
                    self.fail.append(0)
                    self.out.append(None)
                node = nxt
            cur = self.out[node]
            if cur is None or len(pat) > cur[0]:
                self.out[node] = (len(pat), repl)
        # failure links, BFS
        from collections import deque
        queue = deque()
        for ch, node in self.next[0].items():
            self.fail[node] = 0
            queue.append(node)
        while queue:
            node = queue.popleft()
            # inherit longest output from failure ancestor if longer
            f = self.fail[node]
            if self.out[f] is not None and (self.out[node] is None or
                                            self.out[f][0] >
                                            self.out[node][0]):
                self.out[node] = self.out[f]
            for ch, child in self.next[node].items():
                g = self.fail[node]
                while g and ch not in self.next[g]:
                    g = self.fail[g]
                self.fail[child] = self.next[g].get(ch, 0)
                queue.append(child)

    def scrub(self, text):
        matches = []  # (start, end, replacement)
        node = 0
        nxt, fail, out = self.next, self.fail, self.out
        for i, ch in enumerate(text):
            while node and ch not in nxt[node]:
                node = fail[node]
            node = nxt[node].get(ch, 0)
            hit = out[node]
            if hit is not None:
                length, repl = hit
                matches.append((i - length + 1, i + 1, repl))
        if not matches:
            return text
        # earliest start wins; longest at that start wins; non-overlap
        matches.sort(key=lambda t: (t[0], -(t[1] - t[0])))
        parts = []
        pos = 0
        for start, end, repl in matches:
            if start < pos:
                continue
            parts.append(text[pos:start])
            parts.append(repl)
            pos = end
        parts.append(text[pos:])
        return "".join(parts)


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def masked_report(report, sensitive):
    salt = secrets.token_hex(16)
    replacements = {}
    for value, kind in sensitive.items():
        digest = hashlib.sha256((salt + value).encode()).hexdigest()[:8]
        replacements[value] = f"{kind}-{digest}"
    # substring patterns: values of length >= 3 plus their repr/JSON
    # escaped forms (as they appear inside finding messages)
    patterns = {}
    short = {}
    for value, pseudo in replacements.items():
        if len(value) < 3:
            short[value] = pseudo
            continue
        patterns.setdefault(value, pseudo)
        for variant in (repr(value)[1:-1],
                        json.dumps(value, ensure_ascii=True)[1:-1]):
            if variant != value and len(variant) >= 3:
                patterns.setdefault(variant, pseudo)
    ac = _AhoCorasick(patterns) if patterns else None

    def scrub(s):
        exact = replacements.get(s)
        if exact is not None:
            return exact
        out = ac.scrub(s) if ac is not None else s
        if short:
            # token-boundary replacement for <3-char values, one pass
            def _sub(match):
                return short.get(match.group(0), match.group(0))
            out = _TOKEN_RE.sub(_sub, out)
        return out

    def walk(node):
        if isinstance(node, dict):
            # structural keys are never rewritten, even when a sensitive
            # value equals one; exporter-keyed maps are handled below
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            return scrub(node)
        return node

    out = walk(report)
    by_op = out.get("breakdowns", {}).get("by_operator")
    if isinstance(by_op, dict):
        out["breakdowns"]["by_operator"] = {
            replacements.get(k, scrub(k)): v for k, v in by_op.items()}
    out["fingerprint"] = "masked"
    out["masked"] = True
    return out


# ---------- rendering ----------
def _clean_text(value):
    """Escape control/format chars in echoed strings for text output.

    A path or environment containing a newline must not forge a report
    line (log injection); ESC/CR/TAB and other Cc/Cf/Zl/Zp chars are shown
    as visible escapes. JSON output is already safe and unchanged.
    """
    out = []
    for ch in str(value):
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def render_text(r):
    lines = [f"Coverage & Mutation Quality Gate — {r['verdict']}",
             f"as-of: {r['as_of']} · generated_at: {r['generated_at']} · "
             f"environment: {r['environment']} · policy source: "
             f"{r['policy_source']} · fingerprint: {r['fingerprint']}",
             f"checks run: {r['checks_run']} · skipped: "
             f"{sum(r['skipped_checks'].values())} {r['skipped_checks']}",
             f"failures: {r['failures']} · warnings: {r['warnings']} · "
             f"waived: {r['waived']} · files: {r['counts']['files']} · "
             f"mutants: {r['counts']['mutants']} · tests: {r['counts']['tests']}",
             "", "Metrics"]
    m = r["metrics"]
    lines.append(f"- line coverage {m.get('line_coverage')} "
                 f"({m.get('line_covered')}/{m.get('line_executable')}) · "
                 f"median file {m.get('median_file_line_coverage')}")
    lines.append(f"- branch coverage {m.get('branch_coverage')} "
                 f"({m.get('branch_covered')}/{m.get('branch_total')}, "
                 f"evidence {m.get('branch_evidence_files')}) · function "
                 f"coverage {m.get('function_coverage')} "
                 f"({m.get('function_covered')}/{m.get('function_total')}, "
                 f"evidence {m.get('function_evidence_files')})")
    lines.append(f"- diff coverage {m.get('diff_coverage')} "
                 f"({m.get('diff_covered')}/{m.get('diff_executable')}, "
                 f"evidence {m.get('diff_evidence_files')})")
    lines.append(f"- mutation score {m.get('mutation_score')} "
                 f"(denominator {m.get('mutation_scored_denominator')}) · "
                 f"effective {m.get('effective_mutation_score')} "
                 f"(denominator {m.get('effective_mutation_denominator')}) · "
                 f"files touched {m.get('mutation_files')}")
    lines.append(f"- excluded share {m.get('excluded_share')} "
                 f"({m.get('excluded_executable')}/"
                 f"{m.get('excluded_denominator')}) · generated share "
                 f"{m.get('generated_share')} · combined unmeasured "
                 f"share {m.get('unmeasured_share')}")
    lines.append(f"- mutation line coverage "
                 f"{m.get('mutation_line_coverage')} "
                 f"({m.get('mutation_lines')}) · critical/high "
                 f"{m.get('important_mutation_coverage')} "
                 f"({m.get('important_mutation_lines')}) · non-killed "
                 f"share {m.get('non_killed_share')} · inconclusive "
                 f"{m.get('inconclusive_mutant_share')} · ineligible "
                 f"mutants {m.get('mutants_excluded_from_scoring')}")
    lines.append(f"- tests {m.get('test_status')} · skipped share "
                 f"{m.get('skipped_share')} · flaky rate "
                 f"{m.get('flaky_rate')} · duration "
                 f"{m.get('total_duration_ms')}ms")
    if m.get("worst_files"):
        lines.append("- worst files: " + ", ".join(
            f"{w['path']}={w['line_coverage']}" for w in m["worst_files"]))
    for crit, b in r["breakdowns"].get("by_criticality", {}).items():
        lines.append(f"- {crit}: line {b['line_coverage']} "
                     f"({b['covered']}/{b['executable']}, {b['files']} files, "
                     f"{b['uncovered']} uncovered)")
    lines += ["", "Findings"]
    if not r["findings"]:
        lines.append("- none")
    for f in r["findings"]:
        tag = "WAIVED" if f["waived"] else f["severity"].upper()
        lines.append(f"- [{tag}] {f['rule']} ({f['subject']}): {f['message']}")
    lines += ["", "Remediation plan (critical first)"]
    lines += [f"- {item}" for item in r["remediation"]]
    return "\n".join(_clean_text(line) for line in lines) + "\n"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("check", "fingerprint", "explain"):
        command, argv = argv[0], argv[1:]
    elif argv and argv[0] in ("-h", "--help"):
        command = "check"
    else:
        command = "check"
    parser = argparse.ArgumentParser(
        prog="coverage_mutation_guard.py",
        description="Offline coverage & mutation quality gate. "
                    "Commands: check (default), fingerprint, explain "
                    "<rule>. fingerprint is informational only: it "
                    "prints the canonical fingerprint and exits 0 for "
                    "any parseable export, even one whose verdict is "
                    "FAIL; use check for the gate exit code.")
    parser.add_argument("export", nargs="?",
                        help="export JSON path, or - for stdin "
                             "(for explain: the rule name)")
    parser.add_argument("--policy", help="policy JSON file")
    parser.add_argument("--now", help="timezone-aware ISO-8601 'now'")
    parser.add_argument("--masked", action="store_true",
                        help="pseudonymize paths/ids/people in the report")
    parser.add_argument("--format", choices=("text", "json"), default="text",
                        help="output format (default text)")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)
    try:
        if command == "explain":
            if not args.export or args.export not in RULE_DESCRIPTIONS:
                raise InputError("explain requires a known rule name; "
                                 "see docs/protocol.md")
            print(f"{args.export}: {RULE_DESCRIPTIONS[args.export]}")
            return 0
        if not args.export:
            parser.print_usage(sys.stderr)
            return 2
        export = read_input(args.export, "export")
        if not isinstance(export, dict):
            raise InputError("export must be a JSON object")
        policy_data = None
        if args.policy:
            policy_data = read_input(args.policy, "policy")
            if not isinstance(policy_data, dict):
                raise InputError("--policy file must contain a JSON object")
            for key in policy_data:
                if key not in POLICY_SPEC and key != "waivers":
                    raise InputError("unknown field in --policy file")
        now = parse_time(args.now, "--now") if args.now else \
            datetime.now(timezone.utc)
        gate = Gate(export, policy_data, now)
        report = gate.run()
        if command == "fingerprint":
            print(report["fingerprint"])
            return 0
        if args.masked:
            report = masked_report(report, gate.sensitive)
        if args.format == "json":
            print(json.dumps(report, indent=2, sort_keys=False,
                             ensure_ascii=False))
        else:
            sys.stdout.write(render_text(report))
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
