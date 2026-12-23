#!/usr/bin/env python3
"""Firewall Rule Hygiene Guard.

Offline, read-only gate over a normalized JSON export of firewall /
security-group rules. Recomputes exposure, shadowing (real CIDR/port
interval arithmetic), unused/expired rules, and exporter consistency
from raw evidence; never trusts a declared summary.

Exit codes: 0 = clean PASS only; 1 = FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 = input/usage error (clean message, never a
traceback). No network, no file writes, stdlib only.
"""
__version__ = "1.3.0"

import argparse
import hashlib
import ipaddress
import json
import math
import re
import secrets
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_RULES = 2000          # pairwise shadow analysis stays tractable
MAX_CIDRS_PER_SIDE = 64
MAX_PORT_RANGES = 64
MAX_WAIVERS = 1000
MAX_STRING = 500
MAX_ID = 200
MAX_HIT_COUNT = 10 ** 15
MAX_PRIORITY = 1000000
MAX_PERSON_CHARS = 200   # waiver approver/requester plausibility cap
MAX_PERSON_TOKENS = 16
MAX_FLOAT_EXPONENT = 400  # |exponent| cap; 1e-999999 is an input error
MAX_FLOAT_TEXT = 400      # coefficient digits cap for JSON floats

# Built-in sensitive ports: remote administration, databases, caches,
# container/cluster control planes, file sharing, legacy cleartext.
BUILTIN_SENSITIVE_PORTS = frozenset({
    21, 22, 23, 25, 53, 69, 111, 135, 136, 137, 138, 139, 161, 389, 445,
    512, 513, 514, 873, 1080, 1433, 1521, 2049, 2181, 2375, 2376, 3306,
    3389, 4369, 5432, 5900, 5985, 5986, 6379, 6443, 7001, 8086, 9200,
    9300, 10050, 11211, 15672, 27017, 50070,
})
MANAGEMENT_PORTS = frozenset({22, 23, 111, 161, 2375, 3389, 5900, 5985,
                              5986, 6443})
PUBLIC_SERVICE_PORTS = frozenset({80, 443})
STANDARD_EGRESS_PORTS = frozenset({53, 80, 123, 443, 465, 587, 993, 995,
                                   8443})

# Non-global (private/reserved/documentation/multicast/...) ranges per
# family. A CIDR is "public" when its integer interval is not fully
# covered by the union of these ranges, i.e. it contains at least one
# globally routable address. Documentation ranges (TEST-NET, 2001:db8)
# are deliberately non-public: they never carry real traffic.
NON_GLOBAL_V4 = [ipaddress.ip_network(s) for s in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
)]
NON_GLOBAL_V6 = [ipaddress.ip_network(s) for s in (
    "::/128", "::1/128", "64:ff9b::/96", "100::/64", "2001::/32",
    "2001:2::/48", "2001:db8::/32", "2001:10::/28", "fc00::/7",
    "fe80::/10", "ff00::/8",
)]
# CGNAT shared address space is non-global but NOT trusted-private:
# it is operated by an ISP and shared with other subscribers, so
# sensitive/management exposure to/from it is treated like public.
CGNAT_V4 = ipaddress.ip_network("100.64.0.0/10")

# rule -> (default severity, integrity/unwaivable, description)
RULES = {
    "schema-validation": ("fail", True, "Strict schema violation: unknown/missing field, wrong type (booleans are not numbers), present-but-null where not nullable, invalid CIDR/port/timestamp, host bits set in a CIDR, or out-of-range value."),
    "empty-export": ("fail", True, "Export has no rules; empty proves nothing."),
    "stale-export": ("fail", True, "generated_at is older than the policy maximum export age."),
    "future-export": ("fail", True, "generated_at is in the future beyond the policy tolerance."),
    "duplicate-id": ("fail", True, "Duplicate rule id; the first copy is kept."),
    "dangling-reference": ("fail", True, "A waiver references a rule_id that does not exist."),
    "policy-weakening": ("fail", True, "Policy attempted to weaken a threshold past its hard floor/cap (or to allowlist a sensitive egress port / an over-broad DNS resolver); the effective value was clamped or the entry ignored."),
    "unknown-policy-field": ("fail", True, "Embedded policy contains an unknown field."),
    "declared-summary-mismatch": ("fail", True, "declared_summary disagrees with counts recomputed from the rules."),
    "any-any-allow": ("fail", True, "Enabled allow with 0.0.0.0/0 or ::/0 on both source and destination (integrity in prod)."),
    "shadowed-deny": ("fail", True, "A deny rule can never match because earlier allows (one rule, or the union of several) fully cover it (integrity in prod). One finding per shadowed rule, naming the earliest coverer(s)."),
    "invalid-waiver": ("fail", True, "Waiver is expired, self-approved (Unicode-aware name folding incl. initials/token order, polynomial matching; names over 200 chars/16 tokens invalid), filler-reasoned, over-long, or references an unknown rule/check."),
    "waiver-integrity-attempt": ("fail", True, "A waiver attempted to waive an integrity finding; integrity findings are unwaivable."),
    "sensitive-port-public": ("fail", False, "Sensitive port (tcp or udp; icmp has no ports and is excluded) allowed to/from an untrusted CIDR (public, or CGNAT 100.64.0.0/10 which is not trusted-private); fail unless the total untrusted remote space is exactly one host (/32 or /128), which warns."),
    "management-plane-public": ("fail", False, "Management-plane port (SSH/RDP/WinRM/Docker/Kubernetes API/...) allowed to/from an untrusted CIDR (public or CGNAT); always fail, even for a single host (the exactly-one-host warn applies only to sensitive-port-public)."),
    "broad-cidr-allow": ("fail", False, "Allow rule whose remote CIDR prefix is shorter than the policy minimum (overly broad) and which contains globally routable addresses, outside public web ports (tcp 80/443, udp 443); also fails when the union of the rule's remote CIDRs (however many, each individually at/above the floor) exceeds the largest single CIDR the floor allows, so packing many /8s (or v6 /16s) into one rule does not evade it. Fully non-global CIDRs (private/ULA/link-local/...) are exempt."),
    "broad-local-allow": ("fail", False, "Allow rule whose local-side CIDR (destination for ingress, source for egress) prefix is shorter than the policy minimum and contains globally routable addresses, or whose local-side CIDR union exceeds the single-rule floor; the local side must be scoped too (no web-port exemption)."),
    "aggregate-exposure": ("fail", False, "Split-exposure aggregate: the union of remote (or local) CIDRs across enabled allows sharing direction/environment/protocol exceeds the single-rule breadth floor (including a single rule packing many at-floor CIDRs, and mixes where one rule already exceeds the floor without a per-rule broad finding), or 256+ single-host untrusted remotes on sensitive ports aggregate across ports and environments per direction; splitting one broad exposure across rules, ports, or environments does not evade the gate."),
    "all-ports-allow": ("fail", False, "Allow rule spanning all ports 0-65535 (or protocol any); fail when the remote side is public/broad, warn when private."),
    "protocol-any-allow": ("warn", False, "Enabled allow with protocol 'any'; fail when the remote side is public."),
    "broad-port-range": ("warn", False, "Allow port range wider than the policy maximum span."),
    "shadowed-rule": ("warn", False, "A rule can never match because earlier rules with a different action (one, or their union) fully cover it. One finding per shadowed rule."),
    "redundant-rule": ("warn", False, "A rule can never change the outcome because earlier rules with the same action (one, or their union) fully cover it. One finding per redundant rule."),
    "overlapping-conflict": ("warn", False, "A rule partially overlaps earlier different-action rules without being fully covered; the overlap is decided by order alone. One aggregated finding per later rule, with the overlap count."),
    "duplicate-rule": ("fail", False, "Two rules are identical in direction, action, protocol, CIDRs and ports (fail when both enabled, warn otherwise)."),
    "duplicate-priority": ("fail", False, "Two enabled rules share a priority within the same direction and environment, so evaluation order is ambiguous. Disabled rules do not participate."),
    "duplicate-name": ("warn", False, "Two rules share a name within the same direction and environment."),
    "family-mismatch": ("fail", False, "Source and destination CIDRs share no address family, so the rule can never match real traffic."),
    "unused-rule": ("warn", False, "Enabled rule with no hits inside the policy unused window (hit_count 0 past the grace period, or last hit older than the window)."),
    "hit-evidence-inconsistent": ("warn", False, "hit_count and last_hit_at contradict each other, or hit timestamps are implausible (future, before creation)."),
    "expired-temporary-rule": ("fail", False, "Temporary rule past its expires_at is still enabled."),
    "temporary-without-expiry": ("fail", False, "Temporary rule has no expires_at."),
    "temporary-too-long": ("fail", False, "Temporary rule lifetime exceeds the policy maximum temporary duration."),
    "temporary-expiring-soon": ("warn", False, "Temporary rule expires inside the policy warning window."),
    "expiry-on-permanent-rule": ("warn", False, "Non-temporary rule carries an expires_at; clarify whether it is temporary."),
    "owner-missing": ("fail", False, "Enabled prod allow has no substantive owner (fail); enabled nonprod allow or enabled prod deny warns. Disabled rules are exempt. Placeholder values such as 'x', 'a b', 'aaa', 'foo', 'abc def' (owner), '123'/'TEST1' (ticket) or lorem-ipsum text count as missing."),
    "justification-missing": ("fail", False, "Enabled prod allow has no substantive justification (fail); enabled nonprod allow warns. Deny and disabled rules are exempt. Placeholder values (including lorem-ipsum and suffix-gamed 'loremx ipsumx' text, repeated-character padding) count as missing."),
    "ticket-missing": ("fail", False, "Enabled prod allow has no substantive ticket_ref (fail); enabled nonprod allow warns. Deny and disabled rules are exempt. Placeholder values (including lorem-ipsum text) count as missing."),
    "logging-disabled-deny": ("fail", False, "Enabled deny rule has logging disabled (fail in prod, warn otherwise)."),
    "logging-disabled-sensitive": ("fail", False, "Enabled tcp/udp allow touching sensitive ports has logging disabled (icmp has no ports and is excluded)."),
    "ipv6-parity-gap": ("warn", False, "Within a direction/environment that publicly exposes services on both families, a service exposed on one family has no equivalent public rule on the other; the forgotten family is a classic blind spot. A merely private rule on the other family does not trigger parity."),
    "egress-nonstandard-port": ("warn", False, "Egress tcp/udp allow to an untrusted CIDR (public, or CGNAT 100.64.0.0/10) on a port outside the standard egress set (fail in prod when the port is sensitive; icmp excluded)."),
    "dns-egress-broad": ("warn", False, "Egress on port 53 to an untrusted (public or CGNAT) destination that is not a declared resolver, including a single undeclared host; a DNS-tunneling path (fail for 0.0.0.0/0 or ::/0)."),
    "disabled-rule-lingering": ("warn", False, "Disabled rule older than the policy lingering window; delete it or re-enable it deliberately."),
    "unused-waiver": ("warn", False, "A valid waiver matched no finding."),
}

# Numeric policy: field -> (default, hard_bound, sanity_lo, sanity_hi,
# weakening) where weakening "high" means larger values weaken (hard cap)
# and "low" means smaller values weaken (hard floor).
POLICY_SPEC = {
    "max_export_age_days": (Decimal("7"), Decimal("30"), Decimal("0"), Decimal("30"), "high"),
    "future_tolerance_hours": (Decimal("1"), Decimal("24"), Decimal("0"), Decimal("24"), "high"),
    "unused_rule_days": (Decimal("90"), Decimal("180"), Decimal("1"), Decimal("180"), "high"),
    "unused_grace_days": (Decimal("30"), Decimal("90"), Decimal("0"), Decimal("90"), "high"),
    "disabled_lingering_days": (Decimal("90"), Decimal("365"), Decimal("1"), Decimal("365"), "high"),
    "temporary_max_days": (Decimal("90"), Decimal("180"), Decimal("1"), Decimal("180"), "high"),
    "expiry_warn_days": (Decimal("7"), Decimal("1"), Decimal("1"), Decimal("90"), "low"),
    "min_prefix_v4": (Decimal("8"), Decimal("8"), Decimal("8"), Decimal("32"), "low"),
    "min_prefix_v6": (Decimal("16"), Decimal("16"), Decimal("16"), Decimal("128"), "low"),
    "max_port_span": (Decimal("1024"), Decimal("8192"), Decimal("1"), Decimal("8192"), "high"),
    "waiver_max_days": (Decimal("180"), Decimal("365"), Decimal("1"), Decimal("365"), "high"),
}
# Policy fields that are counts/prefix lengths: a fractional value
# (min_prefix_v4: 8.9) is rejected, never silently truncated. Day/hour
# windows may legitimately be fractional.
INTEGER_POLICY_FIELDS = {"min_prefix_v4", "min_prefix_v6", "max_port_span"}
# List policy fields (additive only; built-ins can never be removed).
POLICY_LIST_FIELDS = {"extra_sensitive_ports", "extra_allowed_egress_ports",
                      "dns_resolver_cidrs"}
POLICY_FIELDS = set(POLICY_SPEC) | POLICY_LIST_FIELDS
MAX_EXTRA_PORTS = 256
MAX_RESOLVERS = 64


class InputError(Exception):
    pass


def _reject_constant(name):
    raise InputError(f"invalid JSON constant: {name}")


def _parse_float(text):
    # Cap the exponent and coefficient length before constructing the
    # Decimal: 1e-999999 is tiny in magnitude but expands to ~1M
    # characters in fixed-point formatting (dec_str / fingerprint),
    # so a handful of such numbers amplify output without bound.
    if len(text) > MAX_FLOAT_TEXT:
        raise InputError("JSON number magnitude exceeds plausibility cap")
    mantissa, sep, exponent = text.lower().partition("e")
    if sep:
        digits = exponent.lstrip("+-").lstrip("0") or "0"
        if len(digits) > 3 or int(digits) > MAX_FLOAT_EXPONENT:
            raise InputError(
                "JSON number exponent exceeds plausibility cap")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise InputError("invalid JSON number")
    if not value.is_finite() or abs(value) > Decimal(10) ** 18:
        raise InputError("JSON number magnitude exceeds plausibility cap")
    if value and value.adjusted() < -MAX_FLOAT_EXPONENT:
        raise InputError("JSON number exponent exceeds plausibility cap")
    return value


def _parse_int(text):
    if len(text.lstrip("-")) > 18:
        raise InputError("JSON integer magnitude exceeds plausibility cap")
    return int(text)


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError("duplicate JSON object key")
        obj[key] = value
    return obj


def _check_string(text):
    for ch in text:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise InputError("lone surrogate in JSON string")


def _check_depth_and_surrogates(node, depth=0):
    if depth > MAX_DEPTH:
        raise InputError("JSON nesting exceeds 100 levels")
    if isinstance(node, dict):
        for key, value in node.items():
            _check_string(key)
            _check_depth_and_surrogates(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _check_depth_and_surrogates(item, depth + 1)
    elif isinstance(node, str):
        _check_string(node)


def load_json_file(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read file: {exc.strerror or exc}")
    if len(raw) > MAX_BYTES:
        raise InputError("input exceeds 5 MB cap")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("input is not valid UTF-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_keys,
                          parse_float=_parse_float, parse_int=_parse_int,
                          parse_constant=_reject_constant)
    except InputError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise InputError("invalid JSON")
    _check_depth_and_surrogates(data)
    return data


def parse_timestamp(value):
    """Return aware datetime or None (naive/malformed -> None)."""
    if not isinstance(value, str):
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
    return dt


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value):
    return isinstance(value, (int, Decimal)) and not isinstance(value, bool)


def as_decimal(value):
    return value if isinstance(value, Decimal) else Decimal(value)


def dec_str(value):
    """Bounded Decimal rendering. Fixed-point only inside a sane
    exponent window; outside it, scientific notation, so a Decimal
    constructed programmatically (bypassing _parse_float) such as
    1e-999999 or 1e999999 renders in a few characters, never ~1M.
    The normalized scientific form is unique per value, so it is
    safe for fingerprint canonicalization too."""
    if value == 0:
        return "0"
    normalized = value.normalize()
    if normalized.adjusted() > 18 or \
            normalized.as_tuple().exponent < -100:
        return format(normalized, "e")
    if value == value.to_integral_value():
        return str(int(value))
    return format(normalized, "f")


def fold_person(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    cleaned = re.sub(r"[^0-9a-zA-Z ]+", " ", stripped.casefold())
    return " ".join(cleaned.split())


# Honorifics and generational/credential suffixes never distinguish a
# person for self-approval purposes: "Dr Sam Lee" and "Sam Lee Jr" are
# "Sam Lee".
PERSON_TITLES = {"dr", "mr", "mrs", "ms", "miss", "prof", "professor",
                 "sir", "madam", "rev", "reverend", "hon", "fr", "rabbi",
                 "imam", "sheikh", "dame", "lord", "lady"}
PERSON_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "phd", "md",
                   "esq", "dds", "rn", "pe", "cpa", "dvm", "edd", "jd"}


def person_tokens(text):
    """Tokens identifying a person. An email-like identity contributes
    only its local part (sam.lee@corp.example -> [sam, lee]); the
    domain never identifies the person."""
    raw = str(text).strip()
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    tokens = fold_person(raw).split()
    while len(tokens) > 1 and tokens[0] in PERSON_TITLES:
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in PERSON_SUFFIXES:
        tokens = tokens[:-1]
    return tokens


def _max_bipartite_matching(adjacency, right_size):
    """Maximum bipartite matching size via Hopcroft-Karp.

    Polynomial (O(E * sqrt(V))) for every input, unlike the naive
    backtracking search this replaced: a waiver approver of eleven
    repeated single-letter tokens against a near-miss requester
    ("a a a ... a" vs "a a a ... b") made backtracking explore
    permutations for >8s. adjacency[i] lists right vertices that
    left vertex i may take."""
    from collections import deque
    pair_left = [-1] * len(adjacency)
    pair_right = [-1] * right_size
    dist = [0] * len(adjacency)
    infinity = float("inf")

    def bfs():
        queue = deque()
        for u in range(len(adjacency)):
            if pair_left[u] == -1:
                dist[u] = 0
                queue.append(u)
            else:
                dist[u] = infinity
        found = False
        while queue:
            u = queue.popleft()
            for v in adjacency[u]:
                w = pair_right[v]
                if w != -1 and dist[w] == infinity:
                    dist[w] = dist[u] + 1
                    queue.append(w)
                if w == -1:
                    found = True
        return found

    def dfs(u):
        for v in adjacency[u]:
            w = pair_right[v]
            if w == -1 or (dist[w] == dist[u] + 1 and dfs(w)):
                pair_left[u] = v
                pair_right[v] = u
                return True
        dist[u] = infinity
        return False

    matching = 0
    while bfs():
        for u in range(len(adjacency)):
            if pair_left[u] == -1 and dfs(u):
                matching += 1
    return matching


def _tokens_pair_up(ta, tb):
    """Order-insensitive token pairing; a single-letter token matches as
    an initial of a full token. Full given names must match exactly, so
    distinct people sharing a surname/initial never merge. Nicknames
    are deliberately not folded (documented limitation). Decided by
    polynomial bipartite matching at every length: the previous
    >8-token exact-multiset shortcut let a 9-token initials+reorder
    self-approval ("Lee A B C D E F G H" vs "Ann Beth Cara Dana Erin
    Fay Gia Hope Lee") slip through as two different people."""
    if len(ta) != len(tb):
        return False
    adjacency = [[j for j, y in enumerate(tb)
                  if x == y or (len(x) == 1 and y.startswith(x))
                  or (len(y) == 1 and x.startswith(y))]
                 for x in ta]
    return _max_bipartite_matching(adjacency, len(tb)) == len(ta)


def _tokens_subset(short, full):
    """Every token of `short` matches a distinct token of `full`
    (exact, or single-letter initial). A bare given name or surname
    ("Sam", "Lee") therefore matches the fuller "Sam Lee": for
    self-approval the gate fails closed rather than guessing that a
    partial name is a different person. Polynomial bipartite
    matching, never backtracking (see _max_bipartite_matching)."""
    if not short or len(short) >= len(full):
        return False
    adjacency = [[j for j, y in enumerate(full)
                  if x == y or (len(x) == 1 and y.startswith(x))]
                 for x in short]
    return _max_bipartite_matching(adjacency, len(full)) == len(short)


def persons_match(a, b):
    ta, tb = person_tokens(a), person_tokens(b)
    if not ta or not tb:
        return False
    if ta == tb or "".join(ta) == "".join(tb):
        return True
    if _tokens_pair_up(ta, tb):
        return True
    if _tokens_subset(ta, tb) or _tokens_subset(tb, ta):
        return True
    for short, full in ((ta, tb), (tb, ta)):
        long_tokens = [t for t in short if len(t) > 1]
        initials = [t for t in short if len(t) == 1]
        if len(short) == 2 and len(long_tokens) == 1 and len(initials) == 1 \
                and len(full) > 2 and long_tokens[0] in full and \
                any(t != long_tokens[0] and t.startswith(initials[0])
                    for t in full):
            return True
    if len(ta) >= 2 and len(tb) >= 2:
        def surname_initial(tokens):
            long_tokens = [t for t in tokens if len(t) > 1]
            return (long_tokens[-1] if long_tokens else None,
                    tokens[0][0] if tokens[0] else None)
        sa, ia = surname_initial(ta)
        sb, ib = surname_initial(tb)
        if sa and sa == sb and ia and ib and ia == ib:
            if len(ta[0]) == 1 or len(tb[0]) == 1 or ta[0] == tb[0]:
                return True
    return False


FILLER_REASONS = {
    "ok", "okay", "approved", "approve", "waived", "waiver", "n/a", "na",
    "none", "test", "testing", "business reason", "business reasons",
    "as discussed", "per discussion", "see above", "tbd", "todo", "x",
    "accepted", "accept", "known issue", "not relevant", "irrelevant",
}


FILLER_TOKENS = {
    "ok", "okay", "approved", "approve", "approves", "approval",
    "waived", "waiver", "business", "reason", "reasons", "discussed",
    "discussion", "per", "as", "see", "above", "below", "tbd", "todo",
    "accepted", "accept", "known", "issue", "relevant", "irrelevant",
    "test", "testing", "none", "na", "n", "a", "x", "yes", "no",
    "needed", "required", "request", "requested", "please",
}


# Placeholder / lorem-ipsum lexicon. A single strong marker
# ("lorem", "placeholder", "foobar", keyboard-mash) or two or more
# lorem-vocabulary words ("dolor sit amet") make any justification,
# waiver reason, owner, or ticket non-substantive, however long.
LOREM_TOKENS = {
    "lorem", "ipsum", "dolor", "sit", "amet", "consectetur",
    "adipiscing", "elit", "sed", "eiusmod", "tempor", "incididunt",
    "labore", "dolore", "magna", "aliqua", "enim", "minim", "veniam",
    "quis", "nostrud", "exercitation", "ullamco", "laboris", "nisi",
    "aliquip", "commodo", "consequat", "duis", "aute", "irure",
    "reprehenderit", "voluptate", "velit", "esse", "cillum", "fugiat",
    "nulla", "pariatur", "excepteur", "sint", "occaecat", "cupidatat",
    "proident", "sunt", "culpa", "officia", "deserunt", "mollit",
    "anim", "laborum",
}
STRONG_PLACEHOLDER_TOKENS = {
    "lorem", "ipsum", "placeholder", "foobar", "asdf", "qwerty",
    "sampletext", "xxx",
}
# "foo"/"bar"/"baz" alone can be real words/names; two or more
# together are the classic placeholder sequence.
FOO_BAR_TOKENS = {"foo", "bar", "baz", "qux", "quux"}
PLACEHOLDER_PHRASES = (
    "sample text", "example text", "insert text", "your text here",
    "text goes here", "to be filled", "fill me in", "fill in later",
    "coming soon", "lorem ipsum",
)


def _lexicon_form(token):
    """Token with gaming suffixes stripped for lexicon matching:
    "loremx" -> "lorem", "ipsum123" -> "ipsum", "dolorx1" -> "dolor".
    Only ever compared against the placeholder/lorem lexicons, so
    real words ending in x or digits ("matrix", "net100") are
    unaffected unless their stripped form is itself a marker."""
    form = token.rstrip("0123456789").rstrip("x")
    return form.rstrip("0123456789")


def _is_repeated_char_token(token, min_len=3):
    return len(token) >= min_len and len(set(token)) == 1


def _is_sequence_token(token):
    """Alphabet/number runs: "abc", "def", "xyz", "cba", "1234"."""
    if len(token) < 3 or not (token.isalpha() or token.isdigit()):
        return False
    diffs = {ord(b) - ord(a) for a, b in zip(token, token[1:])}
    return diffs == {1} or diffs == {-1}


KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


def _is_junk_token(token):
    """A token with no information: repeated character ("aaa",
    "111"), alphabet/number sequence ("abc", "def"), keyboard mash
    ("asdfgh"), foo/bar vocabulary, or a (suffix-tolerant) lorem /
    strong-placeholder marker."""
    form = _lexicon_form(token)
    return (_is_repeated_char_token(token, min_len=2)
            or _is_sequence_token(token)
            or token in FOO_BAR_TOKENS or form in FOO_BAR_TOKENS
            or form in LOREM_TOKENS
            or form in STRONG_PLACEHOLDER_TOKENS
            or (len(token) >= 4
                and any(token in row for row in KEYBOARD_ROWS)))


def placeholder_text(text):
    """True for lorem-ipsum / placeholder-marker text at any length.
    Lexicon matching is suffix-tolerant ("loremx ipsumx dolorx sitx"
    is lorem ipsum), a long repeated-character token
    ("aaaaaaaa bbbbbbbb") is padding, and text built entirely from
    junk tokens ("abc def", "aaa bbb") says nothing. A single junk
    token beside real words ("AAAA records for the ipv6 service",
    "Sam Stu") does not condemn the whole value."""
    if not isinstance(text, str):
        return True
    cleaned = " ".join(text.strip().casefold().split())
    tokens = re.findall(r"[0-9a-z]+", cleaned)
    forms = [_lexicon_form(t) for t in tokens]
    if any(t in STRONG_PLACEHOLDER_TOKENS
           or f in STRONG_PLACEHOLDER_TOKENS
           for t, f in zip(tokens, forms)):
        return True
    if sum(1 for f in forms if f in FOO_BAR_TOKENS) >= 2:
        return True
    if sum(1 for f in forms if f in LOREM_TOKENS) >= 2:
        return True
    # One long repeated-character token is padding, not a word
    # (threshold 5 keeps the DNS "AAAA" record type legitimate).
    if any(_is_repeated_char_token(t, min_len=5) for t in tokens):
        return True
    if len(tokens) >= 2 and all(_is_junk_token(t) for t in tokens):
        return True
    return any(phrase in cleaned for phrase in PLACEHOLDER_PHRASES)


def filler_reason(text):
    if not isinstance(text, str):
        return True
    if placeholder_text(text):
        return True
    cleaned = " ".join(text.strip().casefold().split())
    if len(cleaned) < 12 or cleaned in FILLER_REASONS:
        return True
    tokens = re.findall(r"[0-9a-z]+", cleaned)
    if not tokens:
        return True
    if len(set(tokens)) == 1:
        return True
    # A reason built only from filler vocabulary ("approved approved
    # approved ok", "business reason business reason") says nothing.
    if all(t in FILLER_TOKENS for t in tokens):
        return True
    # A shorter phrase repeated verbatim is padding, not substance.
    for period in range(1, len(tokens) // 2 + 1):
        if len(tokens) >= 2 * period and all(
                tokens[i] == tokens[i % period]
                for i in range(len(tokens))):
            return True
    # Mostly-repeated vocabulary: at most half the tokens distinct.
    if len(tokens) >= 4 and len(set(tokens)) * 2 <= len(tokens):
        return True
    return False


# Minimum substance for accountability fields. Placeholder values
# ("x", "tbd", "none", a one-word justification) count as missing:
# an export full of "x" must never clean-PASS.
PLACEHOLDER_VALUES = {"x", "xx", "xxx", "tbd", "todo", "none", "n/a",
                      "na", "-", "--", ".", "?", "unknown", "test",
                      "placeholder", "lorem", "ipsum"}


def substantive_field(field, value):
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or text.casefold() in PLACEHOLDER_VALUES:
        return False
    if placeholder_text(text):
        return False
    if field == "justification":
        tokens = re.findall(r"[^\W_]+", text.casefold(), re.UNICODE)
        if len(text) < 8 or len(set(tokens)) < 2:
            return False
        if all(t in FILLER_TOKENS for t in tokens):
            return False
        return len(text) < 12 or not filler_reason(text)
    if field == "owner":
        # A real name/team token pattern, not initials or fragments:
        # at least one token with 3+ letters ("netops", "Sam Lee",
        # "S. Lee", "netops-lead", an email local part). "a b",
        # "ab cd", "123" and a repeated token ("abc abc") are not
        # substantive owners.
        tokens = person_tokens(text)
        if not tokens:
            return False
        if len(tokens) > 1 and len(set(tokens)) == 1:
            return False
        if all(t in PLACEHOLDER_VALUES or t in FILLER_TOKENS
               for t in tokens):
            return False
        # Junk-only owners: "aaa" (repeated character), "foo"
        # (foo/bar vocabulary), "abc" / "abc def" (sequences).
        # One junk token beside a real name ("Sam Stu") still
        # passes; every token must be junk to fail here.
        if all(_is_junk_token(t) for t in tokens):
            return False
        return any(sum(c.isalpha() for c in t) >= 3 for t in tokens)
    if field == "ticket_ref":
        # A plausible reference, not a bare short number: 5+ chars
        # containing a letter and a digit ("NET-100", "INC0012345"),
        # or a 6+ digit numeric id, with 3+ distinct alphanumerics
        # (so "123", "12345" and "111111" are not tickets).
        # Test-marker references ("TEST1", "TEST-123", "DEMO42",
        # "SAMPLE-1", "FOO123") are placeholders, not tickets; a
        # real prefix merely containing such a word ("ATTEST-1",
        # "CONTEST-42") is unaffected.
        if re.fullmatch(
                r"(?i)(?:test|testing|demo|sample|example|dummy|fake|"
                r"placeholder|foo|xxx)[-_ ]?\d+", text):
            return False
        alnum = [c for c in text if c.isalnum()]
        if len(text) < 5 or len(set(alnum)) < 3:
            return False
        has_letter = any(c.isalpha() for c in alnum)
        digits = sum(c.isdigit() for c in alnum)
        return (has_letter and digits >= 1) or digits >= 6
    return len(text) >= 3 and any(c.isalnum() for c in text)


# -- interval arithmetic ---------------------------------------------------
# Intervals are inclusive integer (lo, hi) pairs: IP addresses as ints
# (v4 and v6 kept in separate lists) and ports as ints.

def merge_intervals(intervals):
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged = [list(ordered[0])]
    for lo, hi in ordered[1:]:
        if lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return [(lo, hi) for lo, hi in merged]


def intervals_cover(cover, targets):
    """True when the union of `cover` intervals covers every target."""
    merged = merge_intervals(cover)
    for lo, hi in targets:
        cursor = lo
        for clo, chi in merged:
            if chi < cursor:
                continue
            if clo > cursor:
                break
            cursor = max(cursor, chi + 1)
            if cursor > hi:
                break
        if cursor <= hi:
            return False
    return True


def intervals_cover_merged(merged, targets):
    """intervals_cover with a pre-merged cover list (hot path)."""
    for lo, hi in targets:
        cursor = lo
        for clo, chi in merged:
            if chi < cursor:
                continue
            if clo > cursor:
                break
            cursor = max(cursor, chi + 1)
            if cursor > hi:
                break
        if cursor <= hi:
            return False
    return True


def intervals_overlap(a_list, b_list):
    for alo, ahi in a_list:
        for blo, bhi in b_list:
            if alo <= bhi and blo <= ahi:
                return True
    return False


def net_interval(net):
    return (int(net.network_address), int(net.broadcast_address))


def cidr_has_public(net):
    """True when the network contains a globally routable address."""
    non_global = NON_GLOBAL_V4 if net.version == 4 else NON_GLOBAL_V6
    cover = [net_interval(n) for n in non_global]
    return not intervals_cover(cover, [net_interval(net)])


def cidr_has_untrusted(net):
    """Public, or CGNAT shared space (100.64.0.0/10): reachable by
    parties outside the organization, so sensitive/management
    exposure and DNS egress treat it like public space. Other
    non-global ranges (private, ULA, link-local, documentation) are
    trusted/non-routable for those checks."""
    if cidr_has_public(net):
        return True
    return net.version == 4 and net.overlaps(CGNAT_V4)


def untrusted_address_count(nets):
    """Number of untrusted (public or CGNAT) addresses in the union of
    `nets`, per family summed. Used for severity-by-breadth and the
    aggregate-exposure check so splitting cannot shrink the total."""
    total = 0
    for version in (4, 6):
        intervals = [net_interval(n) for n in nets if n.version == version]
        if not intervals:
            continue
        non_global = NON_GLOBAL_V4 if version == 4 else NON_GLOBAL_V6
        trusted = merge_intervals(
            [net_interval(n) for n in non_global
             if not (version == 4 and n == CGNAT_V4)])
        for lo, hi in merge_intervals(intervals):
            cursor = lo
            for tlo, thi in trusted:
                if thi < cursor:
                    continue
                if tlo > hi:
                    break
                if tlo > cursor:
                    total += min(tlo - 1, hi) - cursor + 1
                cursor = max(cursor, thi + 1)
                if cursor > hi:
                    break
            if cursor <= hi:
                total += hi - cursor + 1
    return total


def parse_cidr(text):
    """Strict CIDR parse. Returns (network, error_message)."""
    if not isinstance(text, str):
        return None, "must be a CIDR string"
    value = text.strip()
    match = re.fullmatch(r"([^/\s%]+)/(\d{1,3})", value)
    if not match:
        return None, f"'{text}' is not CIDR notation with an explicit numeric prefix length"
    try:
        net = ipaddress.ip_network(value, strict=True)
    except ValueError:
        # Distinguish host-bits-set (a common exporter ambiguity) from
        # a wholly invalid network.
        try:
            loose = ipaddress.ip_network(value, strict=False)
        except ValueError:
            return None, f"'{text}' is not a valid IPv4/IPv6 CIDR"
        return None, (f"'{text}' has host bits set; export the network "
                      f"address '{loose}' instead")
    if net.version == 6 and net.network_address.ipv4_mapped is not None:
        return None, f"'{text}' is an IPv4-mapped IPv6 network; export the IPv4 CIDR"
    return net, None


def _type_tag(value):
    return f"<{type(value).__name__}>"


def attempted_policy_repr(key, value):
    """Render an attempted policy value for the report without ever
    emitting a raw exporter string. Only values in their valid shape
    are shown verbatim: numbers (bounded dec_str), integer ports,
    and canonical valid resolver CIDRs (registered sensitive, so a
    masked report reduces them to a family/prefix class). Every
    other shape -- a string in a port list, a list where a number
    belongs, a nested dict/list -- is type-tagged ("<str>",
    "<list>", "<dict>"), so a canary planted in any policy field
    shape cannot leak through policy.attempted in any format,
    masked or not. List rendering is capped at the schema maxima."""
    if is_number(value):
        return dec_str(as_decimal(value))
    if isinstance(value, list) and key in (
            "extra_sensitive_ports", "extra_allowed_egress_ports"):
        items = [str(v) if is_int(v) and abs(v) < 10 ** 7
                 else _type_tag(v)
                 for v in value[:MAX_EXTRA_PORTS]]
        if len(value) > MAX_EXTRA_PORTS:
            items.append(f"<truncated:{len(value) - MAX_EXTRA_PORTS} more>")
        return items
    if isinstance(value, list) and key == "dns_resolver_cidrs":
        items = []
        for v in value[:MAX_RESOLVERS]:
            net, _error = parse_cidr(v)
            items.append(str(net) if net is not None else _type_tag(v))
        if len(value) > MAX_RESOLVERS:
            items.append(f"<truncated:{len(value) - MAX_RESOLVERS} more>")
        return items
    return _type_tag(value)


class Finding:
    __slots__ = ("rule", "severity", "message", "rule_id", "remediation",
                 "integrity", "waived", "exposure")

    def __init__(self, rule, message, severity=None, rule_id=None,
                 remediation="", integrity=None, exposure=0.0):
        self.rule = rule
        default_sev, default_integrity, _ = RULES[rule]
        self.severity = severity or default_sev
        self.integrity = default_integrity if integrity is None else integrity
        self.message = message
        self.rule_id = rule_id
        self.remediation = remediation or \
            "Review and correct the rule or the exporter record."
        self.waived = False
        self.exposure = exposure  # log2(addresses x ports), for ordering

    def to_dict(self):
        return {
            "rule": self.rule,
            "severity": self.severity,
            "integrity": self.integrity,
            "waived": self.waived,
            "rule_id": self.rule_id,
            "message": self.message,
            "remediation": self.remediation,
            "exposure_score": round(self.exposure, 2),
        }


TOP_FIELDS = {"generated_at", "rules", "policy", "waivers",
              "declared_summary"}
RULE_FIELDS = {
    "id", "name", "direction", "action", "protocol", "source_cidrs",
    "destination_cidrs", "port_ranges", "priority", "enabled", "logging",
    "owner", "justification", "ticket_ref", "created_at", "expires_at",
    "last_hit_at", "hit_count", "environment", "temporary",
}
PORT_RANGE_FIELDS = {"from", "to"}
WAIVER_FIELDS = {"rule", "rule_id", "approver", "requested_by", "reason",
                 "approved_at", "expires_at"}
SUMMARY_FIELDS = {"rule_count", "enabled_count", "disabled_count",
                  "prod_allow_count", "any_any_allow_count"}
DIRECTIONS = {"ingress", "egress"}
ACTIONS = {"allow", "deny"}
PROTOCOLS = {"tcp", "udp", "icmp", "any"}
ENVIRONMENTS = {"prod", "nonprod"}


class Evaluator:
    def __init__(self, data, external_policy, now, masked=False):
        self.data = data
        self.external_policy = external_policy
        self.now = now
        self.masked = masked
        self.findings = []
        self.skipped = Counter()
        self.skipped_reasons = {}
        self.sensitive = []        # strings to pseudonymize when masked
        self.cidr_tokens = {}      # cidr string -> family/prefix token
        self.rules = []            # parsed rule records (unique ids)
        self.rules_by_id = {}
        self.policy = {}
        self.attempted_policy = {}
        self.sensitive_ports = set(BUILTIN_SENSITIVE_PORTS)
        self.allowed_egress_ports = set(STANDARD_EGRESS_PORTS)
        self.dns_resolvers = []    # list of networks
        self.generated_at = None
        self.metrics = {}
        self.raw_rule_count = 0
        self._broad_fired = set()  # (rule_id, side, version)

    # -- helpers ---------------------------------------------------------
    def add(self, rule, message, **kwargs):
        finding = Finding(rule, message, **kwargs)
        self.findings.append(finding)
        return finding

    def skip(self, check, reason):
        self.skipped[check] += 1
        self.skipped_reasons.setdefault(check, reason)

    def schema(self, message, rule_id=None):
        return self.add(
            "schema-validation", message, rule_id=rule_id,
            remediation="Fix the exporter to match docs/protocol.md exactly; unknown or mistyped fields fail closed.")

    def mark_sensitive(self, value):
        if isinstance(value, str) and value:
            self.sensitive.append(value)

    def _mark_policy_strings(self, node):
        """Register every string inside an attempted policy value
        (nested lists/dicts included, keys too) as sensitive, as
        defense in depth behind attempted_policy_repr's type tags:
        finding messages that quote a raw policy entry (e.g. an
        invalid dns_resolver_cidrs string) are then scrubbed in a
        masked report in every format. Traversal is budgeted so a
        huge malformed list cannot blow up the sensitive registry;
        values past the budget are never emitted (type-tagged)."""
        seen = set(self.sensitive)
        stack = [node]
        budget = 2000
        while stack and budget > 0:
            budget -= 1
            item = stack.pop()
            if isinstance(item, str):
                if item and item not in seen:
                    seen.add(item)
                    self.sensitive.append(item)
            elif isinstance(item, list):
                stack.extend(item[:budget])
            elif isinstance(item, dict):
                for key, value in list(item.items())[:budget]:
                    stack.append(key)
                    stack.append(value)

    def mark_cidr(self, text, net=None):
        """Register every textual form a CIDR may take in the report:
        the raw export string, the canonical str(net) the report
        itself prints (expanded/uppercase input must not leak its
        canonical form), and case variants of both. All map to the
        family+prefix-length class token when the network is known."""
        forms = []
        if isinstance(text, str) and text:
            forms.append(text)
        if net is not None:
            forms.append(str(net))
        token = None
        if net is not None:
            token = f"cidr-v{net.version}-prefix-{net.prefixlen}"
        for form in list(forms):
            forms.extend([form.upper(), form.lower()])
        for form in forms:
            if form and form not in self.sensitive:
                self.sensitive.append(form)
            if token is not None and form:
                self.cidr_tokens.setdefault(form, token)

    def check_fields(self, obj, allowed, where, rule_id=None):
        ok = True
        if not isinstance(obj, dict):
            self.schema(f"{where} must be an object", rule_id)
            return False
        for key in obj:
            if key not in allowed:
                self.mark_sensitive(key)
                self.schema(f"{where} has unknown field '{key}'", rule_id)
                ok = False
        for key in sorted(allowed):
            if key not in obj:
                self.schema(f"{where} is missing required field '{key}'",
                            rule_id)
                ok = False
        return ok

    def valid_string(self, value, where, max_len=MAX_STRING,
                     allow_blank=False, rule_id=None):
        if not isinstance(value, str):
            self.schema(f"{where} must be a string", rule_id)
            return None
        if len(value) > max_len:
            raise InputError(f"{where} exceeds string length cap")
        if not allow_blank and not value.strip():
            self.schema(f"{where} must not be blank", rule_id)
            return None
        return value

    def valid_bool(self, value, where, rule_id=None):
        if not isinstance(value, bool):
            self.schema(f"{where} must be a boolean", rule_id)
            return None
        return value

    def valid_int_range(self, value, where, lo, hi, rule_id=None):
        if not is_int(value):
            self.schema(f"{where} must be an integer", rule_id)
            return None
        if value < lo or value > hi:
            self.schema(f"{where}={value} is outside [{lo}, {hi}]", rule_id)
            return None
        return value

    def pol(self, key):
        return self.policy[key]

    # -- policy ------------------------------------------------------------
    def resolve_policy(self):
        embedded = self.data.get("policy")
        attempted = {}
        if embedded is not None:
            if not isinstance(embedded, dict):
                self.schema("policy must be an object")
                embedded = {}
            for key, value in embedded.items():
                if key not in POLICY_FIELDS:
                    self.mark_sensitive(key)
                    self.add("unknown-policy-field",
                             f"embedded policy has unknown field '{key}'",
                             remediation="Remove the unknown embedded policy field.")
                else:
                    attempted[key] = value
        if self.external_policy is not None:
            attempted.update(self.external_policy)
        self.attempted_policy = dict(attempted)
        for value in attempted.values():
            self._mark_policy_strings(value)
        external = self.external_policy or {}

        def invalid(key, why):
            if key in external:
                raise InputError(f"policy field '{key}' {why}")
            self.schema(f"policy.{key} {why}")

        effective = {}
        for key, (default, hard, lo, hi, weakening) in POLICY_SPEC.items():
            raw = attempted.get(key, default)
            if not is_number(raw):
                invalid(key, "must be a number")
                raw = default
            value = as_decimal(raw)
            if key in INTEGER_POLICY_FIELDS and \
                    value != value.to_integral_value():
                invalid(key, "must be an integer (fractional values are "
                             "rejected, not truncated)")
                value = default
            if value < lo or value > hi:
                if weakening == "high" and value > hi:
                    pass  # weakening attempt, handled by clamp below
                elif weakening == "low" and value < lo:
                    pass
                else:
                    invalid(key, f"is outside [{dec_str(lo)}, {dec_str(hi)}]")
                    value = default
            clamped = value
            if weakening == "high" and value > hard:
                clamped = hard
            if weakening == "low" and value < hard:
                clamped = hard
            if clamped != value:
                self.add("policy-weakening",
                         f"policy {key}={dec_str(value)} attempts to weaken "
                         f"past the hard {'cap' if weakening == 'high' else 'floor'} "
                         f"{dec_str(hard)}; clamped to {dec_str(clamped)}",
                         remediation=f"Set {key} within the hard bound in docs/protocol.md.")
            effective[key] = clamped
        # Cross-field sanity.
        if effective["unused_grace_days"] > effective["unused_rule_days"]:
            self.add("policy-weakening",
                     "unused_grace_days exceeds unused_rule_days; grace clamped to the unused window",
                     remediation="Set unused_grace_days <= unused_rule_days.")
            effective["unused_grace_days"] = effective["unused_rule_days"]
        if effective["expiry_warn_days"] > effective["temporary_max_days"]:
            self.add("policy-weakening",
                     "expiry_warn_days exceeds temporary_max_days; warning window clamped",
                     remediation="Set expiry_warn_days <= temporary_max_days.")
            effective["expiry_warn_days"] = effective["temporary_max_days"]
        self.policy = effective
        self._resolve_policy_lists(attempted, external, invalid)

    def _resolve_policy_lists(self, attempted, external, invalid):
        for key in ("extra_sensitive_ports", "extra_allowed_egress_ports"):
            raw = attempted.get(key)
            if raw is None:
                continue
            if not isinstance(raw, list) or len(raw) > MAX_EXTRA_PORTS:
                invalid(key, "must be a list of at most 256 ports")
                continue
            ports = []
            bad = False
            for item in raw:
                if not is_int(item) or not 0 <= item <= 65535:
                    bad = True
                    break
                ports.append(item)
            if bad:
                invalid(key, "must contain only integer ports 0-65535")
                continue
            if key == "extra_sensitive_ports":
                # Additive only: the built-in list can never shrink.
                self.sensitive_ports |= set(ports)
            else:
                for port in ports:
                    if port in self.sensitive_ports or \
                            port in MANAGEMENT_PORTS:
                        self.add("policy-weakening",
                                 f"policy extra_allowed_egress_ports attempts to allowlist sensitive port {port}; entry ignored",
                                 remediation="Sensitive/management ports can never be standard egress.")
                    else:
                        self.allowed_egress_ports.add(port)
        raw = attempted.get("dns_resolver_cidrs")
        if raw is not None:
            if not isinstance(raw, list) or len(raw) > MAX_RESOLVERS:
                invalid("dns_resolver_cidrs",
                        "must be a list of at most 64 CIDRs")
            else:
                for item in raw:
                    net, error = parse_cidr(item)
                    if net is None:
                        # Register the raw string and any corrected
                        # network named in the error as sensitive, so
                        # a masked report leaks neither form.
                        self.mark_cidr(item)
                        for token in re.findall(r"'([^']+/\d+)'",
                                                error or ""):
                            loose, _ = parse_cidr(token)
                            self.mark_cidr(token, loose)
                        invalid("dns_resolver_cidrs",
                                f"contains an invalid CIDR ({error})")
                        continue
                    self.mark_cidr(item, net)
                    # A resolver must be a specific host/small range;
                    # declaring 0.0.0.0/0 a "resolver" would gut the
                    # DNS-egress check.
                    floor = 24 if net.version == 4 else 64
                    if net.prefixlen < floor:
                        self.add("policy-weakening",
                                 f"policy dns_resolver_cidrs entry '{item}' is broader than /{floor}; entry ignored",
                                 remediation="Declare only specific resolver hosts/ranges.")
                        continue
                    self.dns_resolvers.append(net)

    # -- rule loading --------------------------------------------------------
    def load_cidrs(self, raw, where, rule_id):
        nets = []
        if not isinstance(raw, list):
            self.schema(f"{where} must be a list of CIDR strings", rule_id)
            return nets
        if len(raw) > MAX_CIDRS_PER_SIDE:
            raise InputError(f"{where} count exceeds plausibility cap")
        if not raw:
            self.schema(f"{where} must not be empty", rule_id)
            return nets
        seen = set()
        for i, item in enumerate(raw):
            net, error = parse_cidr(item)
            self.mark_cidr(item, net)
            if net is None:
                # The error may name the corrected network address;
                # that CIDR is sensitive too (masked reports).
                for token in re.findall(r"'([^']+/\d+)'", error or ""):
                    loose, _ = parse_cidr(token)
                    self.mark_cidr(token, loose)
                self.schema(f"{where}[{i}] {error}", rule_id)
                continue
            key = str(net)
            if key in seen:
                self.schema(f"{where} duplicates CIDR '{item}'", rule_id)
                continue
            seen.add(key)
            nets.append(net)
        return nets

    def load_port_ranges(self, raw, protocol, where, rule_id):
        """tcp/udp: non-empty list of {from,to}; icmp/any: must be null."""
        if protocol in ("icmp", "any"):
            if raw is not None:
                self.schema(f"{where} must be null for protocol '{protocol}' "
                            "(ports do not apply)", rule_id)
            return None
        if not isinstance(raw, list):
            self.schema(f"{where} must be a list of port ranges for "
                        f"protocol '{protocol}'", rule_id)
            return []
        if len(raw) > MAX_PORT_RANGES:
            raise InputError(f"{where} count exceeds plausibility cap")
        if not raw:
            self.schema(f"{where} must not be empty for protocol "
                        f"'{protocol}'", rule_id)
            return []
        ranges = []
        for i, item in enumerate(raw):
            pw = f"{where}[{i}]"
            if not isinstance(item, dict):
                self.schema(f"{pw} must be an object", rule_id)
                continue
            self.check_fields(item, PORT_RANGE_FIELDS, pw, rule_id)
            lo = self.valid_int_range(item.get("from"), f"{pw}.from",
                                      0, 65535, rule_id)
            hi = self.valid_int_range(item.get("to"), f"{pw}.to",
                                      0, 65535, rule_id)
            if lo is None or hi is None:
                continue
            if lo > hi:
                self.schema(f"{pw} has from > to", rule_id)
                continue
            ranges.append((lo, hi))
        return ranges

    def load_rules(self, raw_rules):
        if len(raw_rules) > MAX_RULES:
            raise InputError("rules count exceeds plausibility cap")
        self.raw_rule_count = len(raw_rules)
        for index, raw in enumerate(raw_rules):
            where = f"rules[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            rid = raw.get("id") if isinstance(raw.get("id"), str) else None
            self.check_fields(raw, RULE_FIELDS, where, rid)
            rid = self.valid_string(raw.get("id"), f"{where}.id", MAX_ID)
            if rid is None:
                continue
            self.mark_sensitive(rid)
            if rid in self.rules_by_id:
                self.add("duplicate-id",
                         f"duplicate rule id '{rid}'; first copy kept",
                         rule_id=rid,
                         remediation="Emit each rule once with a unique id.")
                continue
            name = self.valid_string(raw.get("name"), f"{where}.name",
                                     rule_id=rid)
            self.mark_sensitive(name)
            # Enum membership is only tested on strings: an
            # unhashable raw value (list/dict) must be a clean
            # schema FAIL, never a TypeError traceback.
            def enum_value(field, allowed, label):
                value = raw.get(field)
                if not isinstance(value, str) or value not in allowed:
                    self.schema(f"{where}.{field} must be {label}", rid)
                    return None
                return value
            direction = enum_value("direction", DIRECTIONS,
                                   "ingress or egress")
            action = enum_value("action", ACTIONS, "allow or deny")
            protocol = enum_value("protocol", PROTOCOLS,
                                  "tcp, udp, icmp or any")
            environment = enum_value("environment", ENVIRONMENTS,
                                     "prod or nonprod")
            sources = self.load_cidrs(raw.get("source_cidrs"),
                                      f"{where}.source_cidrs", rid)
            destinations = self.load_cidrs(raw.get("destination_cidrs"),
                                           f"{where}.destination_cidrs", rid)
            ports = self.load_port_ranges(raw.get("port_ranges"), protocol,
                                          f"{where}.port_ranges", rid) \
                if protocol is not None else []
            priority = self.valid_int_range(raw.get("priority"),
                                            f"{where}.priority",
                                            0, MAX_PRIORITY, rid)
            enabled = self.valid_bool(raw.get("enabled"),
                                      f"{where}.enabled", rid)
            logging_ = self.valid_bool(raw.get("logging"),
                                       f"{where}.logging", rid)
            temporary = self.valid_bool(raw.get("temporary"),
                                        f"{where}.temporary", rid)
            nullable = {}
            for field in ("owner", "justification", "ticket_ref"):
                value = raw.get(field)
                if value is not None:
                    value = self.valid_string(value, f"{where}.{field}",
                                              rule_id=rid)
                    self.mark_sensitive(value)
                nullable[field] = value
            created = parse_timestamp(raw.get("created_at"))
            if created is None:
                self.schema(f"{where}.created_at must be a timezone-aware "
                            "ISO timestamp", rid)
            expires = None
            if raw.get("expires_at") is not None:
                expires = parse_timestamp(raw.get("expires_at"))
                if expires is None:
                    self.schema(f"{where}.expires_at must be a "
                                "timezone-aware ISO timestamp or null", rid)
            last_hit = None
            if raw.get("last_hit_at") is not None:
                last_hit = parse_timestamp(raw.get("last_hit_at"))
                if last_hit is None:
                    self.schema(f"{where}.last_hit_at must be a "
                                "timezone-aware ISO timestamp or null", rid)
            hit_count = raw.get("hit_count")
            if not is_int(hit_count):
                self.schema(f"{where}.hit_count must be an integer", rid)
                hit_count = None
            elif abs(hit_count) > MAX_HIT_COUNT:
                raise InputError(f"{where}.hit_count exceeds plausibility cap")
            elif hit_count < 0:
                self.schema(f"{where}.hit_count must not be negative", rid)
                hit_count = None
            record = {
                "id": rid, "name": name, "direction": direction,
                "action": action, "protocol": protocol,
                "environment": environment, "sources": sources,
                "destinations": destinations, "ports": ports,
                "priority": priority,
                "enabled": bool(enabled), "logging": bool(logging_),
                "temporary": bool(temporary),
                "owner": nullable["owner"],
                "justification": nullable["justification"],
                "ticket_ref": nullable["ticket_ref"],
                "created_at": created, "expires_at": expires,
                "last_hit_at": last_hit, "hit_count": hit_count,
                "index": index,
            }
            record["remote"] = sources if direction == "ingress" \
                else destinations
            record["local"] = destinations if direction == "ingress" \
                else sources
            self.rules.append(record)
            self.rules_by_id[rid] = record

    # -- per-rule helpers ----------------------------------------------------
    @staticmethod
    def port_intervals(rec):
        """Port intervals; icmp/any span the whole port space."""
        if rec["ports"] is None:
            return [(0, 65535)]
        return list(rec["ports"])

    @staticmethod
    def ports_touched(rec, port_set):
        return sorted(p for p in port_set
                      if any(lo <= p <= hi
                             for lo, hi in Evaluator.port_intervals(rec)))

    def sensitive_touched(self, rec, port_set=None):
        """Sensitive/management ports touched. icmp has no ports and
        is excluded from every port-based check; protocol any spans
        all ports. Sensitive ports apply to udp as well as tcp
        (SNMP/TFTP/DNS/NTP-style services are udp; a udp exposure of a
        listed port is flagged conservatively)."""
        if rec["protocol"] == "icmp":
            return []
        return self.ports_touched(
            rec, self.sensitive_ports if port_set is None else port_set)

    @staticmethod
    def is_web_only(rec):
        """Public-web shape exempt from broad-CIDR: tcp 80/443 only,
        or udp 443 only (QUIC). udp/80 is not a web service."""
        if rec["protocol"] not in ("tcp", "udp") or not rec["ports"]:
            return False
        union = merge_intervals(rec["ports"])
        if rec["protocol"] == "tcp":
            return all(lo == hi and lo in PUBLIC_SERVICE_PORTS
                       for lo, hi in union)
        return union == [(443, 443)]

    @staticmethod
    def exposure(rec):
        addresses = 0
        for net in rec["remote"]:
            addresses += net.num_addresses
        # icmp has no ports: count one "port" so ordering is by
        # address breadth alone. Protocol any spans all ports.
        ports = 1 if rec["protocol"] == "icmp" else sum(
            hi - lo + 1
            for lo, hi in merge_intervals(
                Evaluator.port_intervals(rec)))
        return math.log2(max(addresses, 1) * max(ports, 1))

    @staticmethod
    def is_any_any(rec):
        return rec["action"] == "allow" and \
            any(n.prefixlen == 0 for n in rec["sources"]) and \
            any(n.prefixlen == 0 for n in rec["destinations"])

    def check_rule(self, rec):
        rid = rec["id"]
        if rec["direction"] is None or rec["action"] is None or \
                rec["protocol"] is None or rec["environment"] is None:
            self.skip("per-rule-checks",
                      "rule has invalid direction/action/protocol/environment")
            return
        prod = rec["environment"] == "prod"
        enabled_allow = rec["enabled"] and rec["action"] == "allow"
        exposure = self.exposure(rec)
        remote_public = [n for n in rec["remote"] if cidr_has_public(n)]
        sensitive = self.sensitive_touched(rec)
        management = self.sensitive_touched(rec, MANAGEMENT_PORTS)
        # Family mismatch: no shared family between the two sides.
        src_families = {n.version for n in rec["sources"]}
        dst_families = {n.version for n in rec["destinations"]}
        if rec["sources"] and rec["destinations"] and \
                not (src_families & dst_families):
            self.add("family-mismatch",
                     f"rule '{rid}' source families {sorted(src_families)} "
                     f"and destination families {sorted(dst_families)} "
                     "share no address family",
                     rule_id=rid, exposure=exposure,
                     remediation="Align source/destination families or split the rule per family.")
        if enabled_allow:
            self._check_allow_exposure(rec, remote_public, sensitive,
                                       management, exposure, prod)
        # Accountability. Placeholder values ("x", "tbd", ...) count
        # as missing: substance is required, not just presence.
        for field, rule in (("owner", "owner-missing"),
                            ("justification", "justification-missing"),
                            ("ticket_ref", "ticket-missing")):
            if not substantive_field(field, rec[field]) and rec["enabled"]:
                if enabled_allow and prod:
                    severity = "fail"
                elif rec["action"] == "allow":
                    severity = "warn"
                elif field == "owner" and prod:
                    severity = "warn"
                else:
                    continue
                self.add(rule,
                         f"rule '{rid}' ({rec['environment']} "
                         f"{rec['action']}) has no substantive {field} "
                         "(missing or placeholder value)",
                         severity=severity, rule_id=rid, exposure=exposure,
                         remediation=f"Record a substantive {field} for every enabled rule; placeholders such as 'x' count as missing.")
        # Logging.
        if rec["enabled"] and not rec["logging"]:
            if rec["action"] == "deny":
                self.add("logging-disabled-deny",
                         f"deny rule '{rid}' has logging disabled",
                         severity="fail" if prod else "warn",
                         rule_id=rid, exposure=exposure,
                         remediation="Enable logging on deny rules so blocked traffic is visible.")
            elif sensitive:
                self.add("logging-disabled-sensitive",
                         f"allow rule '{rid}' touches sensitive port(s) "
                         f"{sensitive} with logging disabled",
                         rule_id=rid, exposure=exposure,
                         remediation="Enable logging on sensitive allows.")
        self._check_lifecycle(rec, exposure, prod)

    def _check_broad_side(self, rec, side, rule, exposure):
        """Broad-CIDR check for one side of one enabled allow: any
        single CIDR shorter than the prefix floor (and containing
        public space), AND the union of the side's CIDRs per family.
        The union half is what stops packing many at-floor CIDRs
        (64 x /8, 64 x v6 /16) into one rule: each prefix meets the
        floor, but the untrusted-address union exceeds the largest
        single CIDR the floor allows. Overlaps are unioned, not
        summed, and trusted (private/ULA/documentation) space does
        not count toward the union."""
        rid = rec["id"]
        nets = rec[side]
        label = "remote" if side == "remote" else "local-side"
        scope = ("Narrow the remote CIDR to the networks that "
                 "actually need access." if side == "remote" else
                 "Scope the local side to the specific hosts/subnets "
                 "involved.")
        for net in nets:
            floor = int(self.pol("min_prefix_v4" if net.version == 4
                                 else "min_prefix_v6"))
            if net.prefixlen < floor and cidr_has_public(net):
                self._broad_fired.add((rid, side, net.version))
                suffix = ("; the local side must be scoped to the "
                          "hosts that actually serve/originate"
                          if side == "local" else "")
                self.add(rule,
                         f"rule '{rid}' {label} CIDR '{net}' prefix "
                         f"/{net.prefixlen} is shorter than the policy "
                         f"minimum /{floor}{suffix}",
                         rule_id=rid, exposure=exposure,
                         remediation=scope)
        for version in (4, 6):
            family = [n for n in nets if n.version == version]
            if not family:
                continue
            floor = int(self.pol("min_prefix_v4" if version == 4
                                 else "min_prefix_v6"))
            limit = 1 << ((32 if version == 4 else 128) - floor)
            count = untrusted_address_count(family)
            if count > limit and (rid, side, version) not in \
                    self._broad_fired:
                self._broad_fired.add((rid, side, version))
                self.add(rule,
                         f"rule '{rid}' {label} CIDRs aggregate within "
                         f"the rule to {count} untrusted IPv{version} "
                         f"addresses across {len(family)} CIDRs, "
                         f"exceeding the single-rule /{floor} floor "
                         f"({limit} addresses); packing many at-floor "
                         "CIDRs into one rule does not evade it",
                         rule_id=rid, exposure=exposure,
                         remediation=scope)

    def _check_allow_exposure(self, rec, remote_public, sensitive,
                              management, exposure, prod):
        rid = rec["id"]
        remote_untrusted = [n for n in rec["remote"]
                            if cidr_has_untrusted(n)]
        if self.is_any_any(rec):
            self.add("any-any-allow",
                     f"rule '{rid}' allows any source to any destination "
                     f"({rec['protocol']})",
                     rule_id=rid, integrity=prod, exposure=exposure,
                     remediation="Replace the any-any allow with scoped source, destination and port rules.")
        if rec["protocol"] == "any":
            self.add("protocol-any-allow",
                     f"rule '{rid}' allows protocol 'any'",
                     severity="fail" if remote_untrusted else "warn",
                     rule_id=rid, exposure=exposure,
                     remediation="Split into explicit tcp/udp/icmp rules.")
        port_union = merge_intervals(self.port_intervals(rec))
        all_ports = port_union == [(0, 65535)]
        if all_ports and rec["protocol"] != "icmp":
            broad_remote = bool(remote_untrusted) or any(
                n.prefixlen < (8 if n.version == 4 else 16)
                and cidr_has_public(n) for n in rec["remote"])
            self.add("all-ports-allow",
                     f"rule '{rid}' allows all ports 0-65535",
                     severity="fail" if broad_remote else "warn",
                     rule_id=rid, exposure=exposure,
                     remediation="Restrict to the ports the service actually uses.")
        elif rec["ports"]:
            span = max(hi - lo + 1 for lo, hi in rec["ports"])
            if span > int(self.pol("max_port_span")):
                self.add("broad-port-range",
                         f"rule '{rid}' has a port range spanning {span} "
                         f"ports (policy max {dec_str(self.pol('max_port_span'))})",
                         rule_id=rid, exposure=exposure,
                         remediation="Narrow the port range or split the rule.")
        # Broad remote CIDR (public web ports exempt: 0.0.0.0/0 -> 443
        # is the normal shape of a public web service; udp/443 QUIC
        # likewise). Fully non-global CIDRs (private, ULA, link-local,
        # documentation) are exempt: fd00::/8 or fe80::/10 is no
        # broader in trust terms than 10.0.0.0/8. A CIDR that merely
        # contains public space (10.0.0.0/7) is still broad.
        web_only = self.is_web_only(rec)
        if not web_only:
            self._check_broad_side(rec, "remote", "broad-cidr-allow",
                                   exposure)
        # Broad local side: ingress to 0.0.0.0/0 (every local host) or
        # egress from 0.0.0.0/0 is exposure too, even when the remote
        # side is narrow. Same non-global exemption; no web exemption
        # (a web service still lives on specific local hosts).
        self._check_broad_side(rec, "local", "broad-local-allow",
                               exposure)
        # Sensitive / management ports to untrusted remote CIDRs
        # (public, or CGNAT shared space which is not trusted-private).
        # Port 53 egress is excluded here: DNS to a resolver is normal
        # egress and is governed by the dedicated dns-egress-broad
        # check; port 53 ingress (open resolver) stays sensitive.
        # icmp never reaches here with sensitive ports (no ports).
        public_sensitive = sensitive if rec["direction"] == "ingress" \
            else [p for p in sensitive if p != 53]
        if remote_untrusted and public_sensitive:
            sensitive = public_sensitive
            # Warn only when the total untrusted remote space is
            # exactly one host; anything broader (a /25, a v6 /65,
            # several /32s in one rule) fails, so splitting a broad
            # range cannot downgrade the finding.
            untrusted_count = untrusted_address_count(remote_untrusted)
            nets = ", ".join(str(n) for n in remote_untrusted)
            self.add("sensitive-port-public",
                     f"rule '{rid}' allows sensitive port(s) {sensitive} "
                     f"to/from untrusted CIDR(s) {nets} "
                     f"({untrusted_count} untrusted addresses)",
                     severity="warn" if untrusted_count == 1 else "fail",
                     rule_id=rid, exposure=exposure,
                     remediation="Restrict sensitive ports to private/bastion sources; never expose them publicly or to CGNAT space.")
            if management:
                self.add("management-plane-public",
                         f"rule '{rid}' exposes management port(s) "
                         f"{management} to/from untrusted CIDR(s) {nets}",
                         rule_id=rid, exposure=exposure,
                         remediation="Put management access behind a bastion/VPN; remove the public/CGNAT path.")
        # Egress posture (tcp/udp only; icmp has no ports and is
        # excluded from port-based egress/DNS checks). Gated on
        # untrusted (public OR CGNAT), not merely public: DNS or a
        # non-standard port to CGNAT space is still egress to a
        # party outside the organization.
        if rec["direction"] == "egress" and remote_untrusted and \
                rec["protocol"] in ("tcp", "udp"):
            nonstandard = sorted(
                p for lo, hi in port_union for p in range(lo, hi + 1)
                if p not in self.allowed_egress_ports) \
                if sum(hi - lo for lo, hi in port_union) <= 4096 else None
            if nonstandard is None:
                nonstandard = ["(wide range)"]
            if nonstandard:
                sev = "fail" if prod and public_sensitive else "warn"
                shown = nonstandard[:12]
                self.add("egress-nonstandard-port",
                         f"egress rule '{rid}' allows untrusted destination "
                         f"port(s) {shown} outside the standard egress set",
                         severity=sev, rule_id=rid, exposure=exposure,
                         remediation="Allowlist egress destinations/ports; investigate non-standard egress.")
            if 53 in self.ports_touched(rec, {53}):
                for net in rec["remote"]:
                    if not cidr_has_untrusted(net):
                        continue
                    covered = any(
                        r.version == net.version and
                        intervals_cover([net_interval(r)],
                                        [net_interval(net)])
                        for r in self.dns_resolvers)
                    # An undeclared resolver warns even as a single
                    # host: DNS to an arbitrary public host is a
                    # tunneling path until declared.
                    if not covered:
                        self.add("dns-egress-broad",
                                 f"egress rule '{rid}' allows port 53 to "
                                 f"'{net}', not a declared resolver",
                                 severity="fail" if net.prefixlen == 0
                                 else "warn",
                                 rule_id=rid, exposure=exposure,
                                 remediation="Restrict DNS egress to declared resolvers (policy dns_resolver_cidrs).")

    def _check_lifecycle(self, rec, exposure, prod):
        rid = rec["id"]
        now, created = self.now, rec["created_at"]
        if created is not None and created > now + timedelta(
                hours=float(self.pol("future_tolerance_hours"))):
            self.add("hit-evidence-inconsistent",
                     f"rule '{rid}' created_at is in the future",
                     rule_id=rid, exposure=exposure,
                     remediation="Fix the exporter clock or created_at.")
        if rec["expires_at"] is not None and created is not None and \
                rec["expires_at"] <= created:
            self.schema(f"rule '{rid}' expires_at is not after created_at",
                        rid)
        if rec["temporary"]:
            if rec["expires_at"] is None:
                self.add("temporary-without-expiry",
                         f"temporary rule '{rid}' has no expires_at",
                         severity="fail" if rec["enabled"] else "warn",
                         rule_id=rid, exposure=exposure,
                         remediation="Give every temporary rule a hard expiry.")
            else:
                if created is not None and (rec["expires_at"] - created) > \
                        timedelta(days=float(self.pol("temporary_max_days"))):
                    self.add("temporary-too-long",
                             f"temporary rule '{rid}' lifetime exceeds "
                             f"temporary_max_days={dec_str(self.pol('temporary_max_days'))}",
                             rule_id=rid, exposure=exposure,
                             remediation="Shorten the temporary window or make the rule permanent with full review.")
                if rec["expires_at"] <= now:
                    if rec["enabled"]:
                        self.add("expired-temporary-rule",
                                 f"temporary rule '{rid}' expired at "
                                 f"{rec['expires_at'].isoformat()} but is "
                                 "still enabled",
                                 rule_id=rid, exposure=exposure,
                                 remediation="Disable and delete the expired temporary rule.")
                elif rec["enabled"] and rec["expires_at"] - now <= \
                        timedelta(days=float(self.pol("expiry_warn_days"))):
                    self.add("temporary-expiring-soon",
                             f"temporary rule '{rid}' expires at "
                             f"{rec['expires_at'].isoformat()}",
                             rule_id=rid, exposure=exposure,
                             remediation="Confirm the temporary access is still needed or let it expire.")
        elif rec["expires_at"] is not None:
            self.add("expiry-on-permanent-rule",
                     f"rule '{rid}' is not temporary but carries "
                     "expires_at",
                     rule_id=rid, exposure=exposure,
                     remediation="Mark the rule temporary or drop expires_at.")
        # Hit evidence and unused rules.
        hit, last = rec["hit_count"], rec["last_hit_at"]
        if hit is not None and last is not None and hit == 0:
            self.add("hit-evidence-inconsistent",
                     f"rule '{rid}' has hit_count 0 but a last_hit_at",
                     rule_id=rid, exposure=exposure,
                     remediation="Reconcile hit counters in the exporter.")
        if hit is not None and hit > 0 and last is None:
            self.add("hit-evidence-inconsistent",
                     f"rule '{rid}' has hit_count {hit} but no last_hit_at",
                     rule_id=rid, exposure=exposure,
                     remediation="Export last_hit_at alongside hit_count.")
        if last is not None and last > now + timedelta(
                hours=float(self.pol("future_tolerance_hours"))):
            self.add("hit-evidence-inconsistent",
                     f"rule '{rid}' last_hit_at is in the future",
                     rule_id=rid, exposure=exposure,
                     remediation="Fix the exporter clock or last_hit_at.")
        if last is not None and created is not None and last < created:
            self.add("hit-evidence-inconsistent",
                     f"rule '{rid}' last_hit_at predates created_at",
                     rule_id=rid, exposure=exposure,
                     remediation="Reconcile rule timestamps in the exporter.")
        if rec["enabled"] and created is not None and hit is not None:
            unused_window = timedelta(days=float(self.pol("unused_rule_days")))
            grace = timedelta(days=float(self.pol("unused_grace_days")))
            age = now - created
            if hit == 0 and last is None and age > grace and \
                    age > unused_window:
                self.add("unused-rule",
                         f"rule '{rid}' has zero hits since creation "
                         f"{created.date().isoformat()} "
                         f"(unused window {dec_str(self.pol('unused_rule_days'))}d)",
                         rule_id=rid, exposure=exposure,
                         remediation="Remove the unused rule or document why it must stay.")
            elif last is not None and now - last > unused_window and \
                    age > grace:
                self.add("unused-rule",
                         f"rule '{rid}' last hit "
                         f"{last.date().isoformat()}, older than the "
                         f"{dec_str(self.pol('unused_rule_days'))}d unused window",
                         rule_id=rid, exposure=exposure,
                         remediation="Remove the stale rule or document why it must stay.")
        elif rec["enabled"] and hit is None:
            self.skip("unused-rule", "hit_count missing/invalid")
        if not rec["enabled"] and created is not None:
            if now - created > timedelta(
                    days=float(self.pol("disabled_lingering_days"))):
                self.add("disabled-rule-lingering",
                         f"rule '{rid}' has been disabled in the export "
                         f"since creation {created.date().isoformat()} "
                         f"(> {dec_str(self.pol('disabled_lingering_days'))}d old)",
                         rule_id=rid, exposure=exposure,
                         remediation="Delete lingering disabled rules; version control is the archive.")

    # -- aggregate (split-exposure) checks ------------------------------------
    def check_aggregate(self):
        """Union exposure across rules, so splitting one broad
        exposure across many rules (256 x /8), packing it into one
        rule's CIDR list, or spreading single-host sensitive
        exceptions across ports/environments cannot pass clean where
        the equivalent single broad rule would fail. icmp is
        excluded (no ports)."""
        allows = [r for r in self.rules
                  if r["enabled"] and r["action"] == "allow"
                  and r["protocol"] in ("tcp", "udp", "any")
                  and r["direction"] is not None
                  and r["environment"] is not None]
        # Broad aggregate: non-web allows grouped by
        # direction/environment/protocol; the untrusted-address union
        # of the remote (and separately local) side must not exceed
        # the largest single CIDR the prefix floor allows.
        # Single-member groups are judged too (defense in depth with
        # the per-rule union check), and suppression applies only
        # when every member that alone exceeds the floor actually
        # drew a per-rule broad finding for that side/family -- a
        # member exceeding the floor in a way the per-rule check did
        # not flag (e.g. many at-floor CIDRs in one rule, before the
        # union half existed) must not suppress the aggregate.
        groups = {}
        for rec in allows:
            groups.setdefault((rec["direction"], rec["environment"],
                               rec["protocol"]), []).append(rec)
        for (direction, env, protocol), members in sorted(groups.items()):
            for side in ("remote", "local"):
                # The public-web exemption covers only the remote
                # side: web rules still aggregate on the local side,
                # so splitting a broad local side across web rules
                # does not evade the aggregate.
                if side == "remote":
                    side_members = [r for r in members
                                    if not self.is_web_only(r)]
                else:
                    side_members = members
                for version, floor_key in ((4, "min_prefix_v4"),
                                           (6, "min_prefix_v6")):
                    nets = [n for r in side_members for n in r[side]
                            if n.version == version]
                    if not nets:
                        continue
                    floor = int(self.pol(floor_key))
                    limit = 1 << ((32 if version == 4 else 128) - floor)
                    count = untrusted_address_count(nets)
                    if count <= limit:
                        continue
                    exceeding = [
                        r for r in side_members
                        if untrusted_address_count(
                            [n for n in r[side] if n.version == version])
                        > limit]
                    if exceeding and all(
                            (r["id"], side, version) in self._broad_fired
                            for r in exceeding):
                        continue  # per-rule broad finding already fails
                    contributors = [r for r in side_members
                                    if any(n.version == version
                                           and cidr_has_untrusted(n)
                                           for n in r[side])]
                    ids = ", ".join(r["id"] for r in contributors[:5])
                    if len(contributors) > 5:
                        ids += f", and {len(contributors) - 5} more"
                    self.add(
                        "aggregate-exposure",
                        f"{len(contributors)} {direction}/{env} "
                        f"{protocol} allow rule(s) ({ids}) aggregate "
                        f"to {count} untrusted IPv{version} "
                        f"addresses on the {side} side, exceeding "
                        f"the single-rule /{floor} floor "
                        f"({limit} addresses); splitting a broad "
                        "exposure across rules or CIDRs does not "
                        "evade it",
                        rule_id=contributors[0]["id"],
                        exposure=max(self.exposure(r)
                                     for r in contributors),
                        remediation="Narrow the aggregate exposure; review the contributing rules as one exposure.")
        # Sensitive aggregate: single-host untrusted remotes on
        # sensitive ports (each only warns alone) aggregate per
        # DIRECTION across ports and environments -- 200 hosts on
        # 5432 plus 200 on 3306, or 200 in prod plus 200 in
        # nonprod, is the same broad sensitive exposure as 400 on
        # one port in one environment. Distinct untrusted addresses
        # are unioned, so the same host on two ports counts once.
        by_direction = {}
        for rec in allows:
            ports = self.sensitive_touched(rec)
            if rec["direction"] == "egress":
                ports = [p for p in ports if p != 53]
            untrusted = [n for n in rec["remote"]
                         if cidr_has_untrusted(n)]
            if not ports or not untrusted:
                continue
            # Only single-host exceptions aggregate; a broader
            # member already fails sensitive-port-public on its own
            # and must not drag an aggregate finding behind it.
            if untrusted_address_count(rec["remote"]) != 1:
                continue
            entry = by_direction.setdefault(
                rec["direction"], {"members": [], "ports": set(),
                                   "envs": set()})
            entry["members"].append(rec)
            entry["ports"].update(ports)
            entry["envs"].add(rec["environment"])
        for direction, entry in sorted(by_direction.items()):
            members = entry["members"]
            if len(members) < 2:
                continue
            nets = [n for r in members for n in r["remote"]]
            count = untrusted_address_count(nets)
            if count >= 256:
                ids = ", ".join(r["id"] for r in members[:5])
                if len(members) > 5:
                    ids += f", and {len(members) - 5} more"
                ports = sorted(entry["ports"])
                shown_ports = ports[:8]
                port_text = ", ".join(str(p) for p in shown_ports)
                if len(ports) > len(shown_ports):
                    port_text += f", and {len(ports) - len(shown_ports)} more"
                self.add(
                    "aggregate-exposure",
                    f"{len(members)} {direction} allow rules "
                    f"({ids}) aggregate to {count} untrusted remote "
                    f"addresses on sensitive port(s) {port_text} "
                    f"across environment(s) "
                    f"{', '.join(sorted(entry['envs']))}; many "
                    "single-host exceptions are a broad exposure, "
                    "however they are split across ports or "
                    "environments",
                    rule_id=members[0]["id"],
                    exposure=max(self.exposure(r) for r in members),
                    remediation="Consolidate sensitive-port access behind a bastion/VPN; remove the accumulated exceptions.")

    # -- pairwise checks -------------------------------------------------------
    @staticmethod
    def _family_intervals(nets, version):
        return [net_interval(n) for n in nets if n.version == version]

    @classmethod
    def _cidrs_cover(cls, earlier, later):
        """Per-family union coverage of later CIDRs by earlier CIDRs."""
        if not later:
            return False
        for version in (4, 6):
            targets = cls._family_intervals(later, version)
            if targets and not intervals_cover(
                    cls._family_intervals(earlier, version), targets):
                return False
        return True

    @classmethod
    def _cidrs_overlap(cls, a, b):
        return any(intervals_overlap(cls._family_intervals(a, v),
                                     cls._family_intervals(b, v))
                   for v in (4, 6))

    @staticmethod
    def _protocol_covers(earlier, later):
        return earlier == "any" or earlier == later

    @staticmethod
    def _protocol_overlaps(a, b):
        return a == "any" or b == "any" or a == b

    @staticmethod
    def _id_list(records, cap=5):
        ids = [r["id"] for r in records]
        shown = ", ".join(ids[:cap])
        if len(ids) > cap:
            shown += f", and {len(ids) - cap} more"
        return shown

    def _prepare_pair_data(self, rec):
        if "_src" in rec:
            return
        rec["_src"] = {v: merge_intervals(
            self._family_intervals(rec["sources"], v)) for v in (4, 6)}
        rec["_dst"] = {v: merge_intervals(
            self._family_intervals(rec["destinations"], v))
            for v in (4, 6)}
        rec["_ports"] = merge_intervals(self.port_intervals(rec))
        # Rectangle per family: source-list x destination-list x
        # ports. Under list semantics every cross pair is matched by
        # the rule, so per-dimension union coverage is exact for a
        # single covering rule.
        rec["_rects"] = {
            v: (rec["_src"][v], rec["_dst"][v], tuple(rec["_ports"]))
            for v in (4, 6) if rec["_src"][v] and rec["_dst"][v]
            and rec["_ports"]}
        rec["_bounds"] = {
            v: (rect[0][0][0], rect[0][-1][1], rect[1][0][0],
                rect[1][-1][1], rect[2][0][0], rect[2][-1][1])
            for v, rect in rec["_rects"].items()}

    @staticmethod
    def _single_covers(earlier, later):
        """Exact single-rule coverage (protocol + per-dimension union
        within the rule's lists, per family)."""
        if not Evaluator._protocol_covers(earlier["protocol"],
                                          later["protocol"]):
            return False
        if not later["_rects"]:
            return False
        for version, (src, dst, ports) in later["_rects"].items():
            rect = earlier["_rects"].get(version)
            if rect is None:
                return False
            eb, lb = earlier["_bounds"][version], later["_bounds"][version]
            if eb[0] > lb[0] or eb[1] < lb[1] or eb[2] > lb[2] or \
                    eb[3] < lb[3] or eb[4] > lb[4] or eb[5] < lb[5]:
                return False
            if not (intervals_cover_merged(rect[0], src)
                    and intervals_cover_merged(rect[1], dst)
                    and intervals_cover_merged(rect[2], ports)):
                return False
        return True

    # Node budget for exact rectangle-union subdivision per
    # later-rule/action query. Exhaustion is conservative: coverage
    # is reported as not proven (never a false shadow claim).
    UNION_NODE_BUDGET = 20000

    def _covered_by_union(self, later, entries):
        """True/False/None(budget): is `later` fully covered by the
        union of accumulator `entries` (each {rec, ids})? Exact
        rectangle-union coverage via recursive subdivision, so
        cross-product holes (A x X plus B x Y does not cover
        (A|B) x (X|Y)) are not falsely claimed covered, while split
        coverage (two /25s covering a /24, ports 22+23 covering
        22-23) is caught."""
        if not entries or not later["_rects"]:
            return False
        # Fast path: one earlier rule covers it alone.
        for entry in entries:
            if self._single_covers(entry["rec"], later):
                return True
        # Necessary condition: per-dimension unions cover.
        for version, (src, dst, ports) in later["_rects"].items():
            rects = [e["rec"]["_rects"][version] for e in entries
                     if version in e["rec"]["_rects"]]
            if not rects:
                return False
            if not intervals_cover(
                    [iv for r in rects for iv in r[0]], src):
                return False
            if not intervals_cover(
                    [iv for r in rects for iv in r[1]], dst):
                return False
            if not intervals_cover(
                    [iv for r in rects for iv in r[2]], ports):
                return False
        budget = [self.UNION_NODE_BUDGET]

        def rect_overlaps_box(rect, box):
            return all(intervals_overlap(rect[d], [box[d]])
                       for d in range(3))

        def rect_contains_box(rect, box):
            return all(intervals_cover_merged(rect[d], [box[d]])
                       for d in range(3))

        def cover_box(box, rects):
            overlapping = [r for r in rects
                           if rect_overlaps_box(r, box)]
            if not overlapping:
                return False
            if any(rect_contains_box(r, box) for r in overlapping):
                return True
            budget[0] -= 1
            if budget[0] < 0:
                return None
            # Split the box at an edge of an overlapping rectangle
            # in a dimension it does not fully cover.
            for rect in overlapping:
                for dim in range(3):
                    lo, hi = box[dim]
                    if intervals_cover(rect[dim], [(lo, hi)]):
                        continue
                    for clo, chi in rect[dim]:
                        if chi < lo or clo > hi:
                            continue
                        if clo > lo:
                            split = clo
                        elif chi < hi:
                            split = chi + 1
                        else:
                            continue
                        left = list(box)
                        right = list(box)
                        left[dim] = (lo, split - 1)
                        right[dim] = (split, hi)
                        a = cover_box(tuple(left), overlapping)
                        if a is not True:
                            return a
                        return cover_box(tuple(right), overlapping)
            return False

        for version, (src, dst, ports) in later["_rects"].items():
            rects = [e["rec"]["_rects"][version] for e in entries
                     if version in e["rec"]["_rects"]]
            for s_iv in src:
                for d_iv in dst:
                    for p_iv in ports:
                        result = cover_box((s_iv, d_iv, p_iv), rects)
                        if result is not True:
                            return result
        return True

    def _coverer_names(self, later, entries):
        """Earliest overlapping coverer ids (capped) for messages."""
        names = []
        total = 0
        for entry in entries:
            rec = entry["rec"]
            overlaps = any(
                version in rec["_rects"] and
                intervals_overlap(rec["_rects"][version][0], rect[0]) and
                intervals_overlap(rec["_rects"][version][1], rect[1]) and
                intervals_overlap(rec["_rects"][version][2], rect[2])
                for version, rect in later["_rects"].items())
            if overlaps:
                total += 1
                for rid in entry["ids"]:
                    if len(names) < 4 and rid not in names:
                        names.append(rid)
        text = ", ".join(f"'{n}'" for n in names)
        if total > len(names):
            text += f" (and {total - len(names)} more earlier rules)"
        return text

    def check_pairs(self):
        for rec in self.rules:
            self._prepare_pair_data(rec)
        groups = {}
        for rec in self.rules:
            if rec["direction"] is None or rec["environment"] is None or \
                    rec["action"] is None or rec["protocol"] is None:
                continue
            groups.setdefault((rec["direction"], rec["environment"]),
                              []).append(rec)
        # Duplicate priority (enabled only: a disabled rule sharing a
        # priority creates no order ambiguity) / name within a group.
        for (direction, env), members in sorted(groups.items()):
            by_priority = {}
            by_name = {}
            for rec in members:
                if rec["enabled"] and rec["priority"] is not None:
                    by_priority.setdefault(rec["priority"], []).append(rec)
                if rec["name"]:
                    by_name.setdefault(rec["name"].casefold(),
                                       []).append(rec)
            for priority, dupes in sorted(by_priority.items()):
                if len(dupes) > 1:
                    self.add("duplicate-priority",
                             f"enabled rules {self._id_list(dupes)} share "
                             f"priority {priority} in {direction}/{env}; "
                             "order is ambiguous",
                             rule_id=dupes[0]["id"],
                             exposure=max(self.exposure(r) for r in dupes),
                             remediation="Give every enabled rule a unique priority per direction/environment.")
            for name_key, dupes in sorted(by_name.items()):
                if len(dupes) > 1:
                    self.add("duplicate-name",
                             f"rules {self._id_list(dupes)} share a name "
                             f"in {direction}/{env}",
                             rule_id=dupes[0]["id"],
                             remediation="Rename rules so names are unique per direction/environment.")
        # Duplicate rules (identical match+action, any priority).
        signatures = {}
        for rec in self.rules:
            if rec["direction"] is None or rec["action"] is None or \
                    rec["protocol"] is None:
                continue
            signature = (
                rec["direction"], rec["environment"], rec["action"],
                rec["protocol"],
                tuple(sorted(str(n) for n in rec["sources"])),
                tuple(sorted(str(n) for n in rec["destinations"])),
                tuple(sorted(self.port_intervals(rec)))
                if rec["ports"] is not None else None,
            )
            signatures.setdefault(signature, []).append(rec)
        for dupes in signatures.values():
            if len(dupes) > 1:
                both_enabled = sum(1 for r in dupes if r["enabled"]) > 1
                self.add("duplicate-rule",
                         f"rules {self._id_list(dupes)} are identical in "
                         "direction, action, protocol, CIDRs and ports",
                         severity="fail" if both_enabled else "warn",
                         rule_id=dupes[0]["id"],
                         exposure=max(self.exposure(r) for r in dupes),
                         remediation="Delete the duplicate rule copies.")
        # Shadowing / redundancy / overlap among enabled rules in
        # priority order. Coverage accumulates per action: the union
        # of earlier same-action rules (redundant) and earlier
        # different-action rules (shadowed) is tested exactly.
        # Findings are capped at one per later rule per class, and
        # overlapping conflicts aggregate to one per later rule with
        # a count, so finding volume is linear in rule count.
        if not groups:
            self.skip("shadow-analysis", "no evaluable rules")
        for (direction, env), members in sorted(groups.items()):
            enabled = sorted((r for r in members if r["enabled"]),
                             key=lambda r: (r["priority"]
                                            if r["priority"] is not None
                                            else MAX_PRIORITY + 1,
                                            r["id"]))
            if len(enabled) < 2:
                self.skip("shadow-analysis",
                          f"fewer than two enabled rules in {direction}/{env}")
                continue
            # Accumulators keyed (action, protocol); entries are
            # earlier rules not subsumed by the same-action union.
            accumulators = {}
            earlier = []
            earlier_actions = Counter()
            for later in enabled:
                def candidates(action):
                    entries = list(accumulators.get(
                        (action, later["protocol"]), []))
                    if later["protocol"] != "any":
                        entries += accumulators.get((action, "any"), [])
                    return entries
                other_action = "deny" if later["action"] == "allow" \
                    else "allow"
                same_entries = candidates(later["action"])
                diff_entries = candidates(other_action)
                same_covered = self._covered_by_union(later, same_entries)
                diff_covered = self._covered_by_union(later, diff_entries)
                exposure = self.exposure(later)
                if same_covered:
                    self.add(
                        "redundant-rule",
                        f"rule '{later['id']}' is fully covered by the "
                        f"union of earlier same-action ({later['action']}) "
                        f"rules including "
                        f"{self._coverer_names(later, same_entries)} "
                        "and can never change the outcome",
                        rule_id=later["id"], exposure=exposure,
                        remediation="Delete the redundant rule or narrow the earlier rules.")
                if diff_covered:
                    names = self._coverer_names(later, diff_entries)
                    if later["action"] == "deny":
                        self.add(
                            "shadowed-deny",
                            f"deny rule '{later['id']}' can never match: "
                            f"the union of earlier allow rules including "
                            f"{names} fully covers it",
                            rule_id=later["id"],
                            integrity=(env == "prod"), exposure=exposure,
                            remediation="Move the deny above the allows or narrow them; a shadowed deny protects nothing.")
                    else:
                        self.add(
                            "shadowed-rule",
                            f"allow rule '{later['id']}' can never match: "
                            f"the union of earlier deny rules including "
                            f"{names} fully covers it",
                            rule_id=later["id"], exposure=exposure,
                            remediation="Remove the dead allow or narrow the earlier denies deliberately.")
                elif earlier_actions.get(other_action):
                    # Aggregated overlapping conflicts: one finding
                    # per later rule, with the count and the earliest
                    # conflicting rule.
                    count = 0
                    earliest = None
                    for prev in earlier:
                        if prev["action"] != other_action:
                            continue
                        if not self._protocol_overlaps(
                                prev["protocol"], later["protocol"]):
                            continue
                        if not (intervals_overlap(prev["_ports"],
                                                  later["_ports"])):
                            continue
                        if any(
                                intervals_overlap(prev["_src"][v],
                                                  later["_src"][v]) and
                                intervals_overlap(prev["_dst"][v],
                                                  later["_dst"][v])
                                for v in (4, 6)):
                            count += 1
                            if earliest is None:
                                earliest = prev
                    if count:
                        note = ""
                        if diff_covered is None:
                            note = (" Union coverage could not be proven "
                                    "within the analysis budget, so no "
                                    "shadow claim is made.")
                        self.add(
                            "overlapping-conflict",
                            f"rule '{later['id']}' ({later['action']}) "
                            f"partially overlaps {count} earlier "
                            f"{other_action} rule(s), earliest "
                            f"'{earliest['id']}'; the overlapping "
                            "traffic is decided by order alone." + note,
                            rule_id=later["id"], exposure=exposure,
                            remediation="Make the overlap explicit: split or reorder with intent documented.")
                # Add to the same-action accumulator unless already
                # subsumed by it; prune entries this rule alone
                # subsumes, retaining their (earliest) ids.
                if not same_covered:
                    key = (later["action"], later["protocol"])
                    kept = []
                    inherited = []
                    for entry in accumulators.get(key, []):
                        if self._single_covers(later, entry["rec"]):
                            inherited.extend(entry["ids"])
                        else:
                            kept.append(entry)
                    ids = inherited + [later["id"]]
                    kept.append({"rec": later, "ids": ids[:8]})
                    accumulators[key] = kept
                earlier.append(later)
                earlier_actions[later["action"]] += 1

    # -- IPv4/IPv6 parity -------------------------------------------------------
    def check_parity(self):
        # Parity is judged per direction/environment: a gap is only
        # meaningful where that ruleset publicly exposes services on
        # BOTH families. An unrelated private rule on the other
        # family (or public exposure in another direction) does not
        # create an expectation of a counterpart. icmp has no ports
        # and never counts as an exposed service.
        exposed = []  # (rec, family, ports frozenset)
        for rec in self.rules:
            if not (rec["enabled"] and rec["action"] == "allow"):
                continue
            if rec["protocol"] == "icmp":
                continue
            ports = set(self.ports_touched(
                rec, (self.sensitive_ports | PUBLIC_SERVICE_PORTS |
                      MANAGEMENT_PORTS) - {53}))
            if not ports:
                continue
            for version in (4, 6):
                if any(n.version == version and cidr_has_public(n)
                       for n in rec["remote"]):
                    exposed.append((rec, version, ports))
        groups = {}
        for rec, version, ports in exposed:
            groups.setdefault((rec["direction"], rec["environment"]),
                              []).append((rec, version, ports))
        judged = 0
        for (direction, env), members in sorted(groups.items()):
            families = {version for _, version, _ in members}
            if families != {4, 6}:
                continue
            judged += 1
            for rec, version, ports in members:
                other = 6 if version == 4 else 4
                counterpart = any(
                    other_rec is not rec and other_version == other and
                    self._protocol_overlaps(other_rec["protocol"],
                                            rec["protocol"]) and
                    (other_ports & ports)
                    for other_rec, other_version, other_ports in members)
                if not counterpart:
                    self.add("ipv6-parity-gap",
                             f"rule '{rec['id']}' publicly exposes "
                             f"port(s) {sorted(ports)} over IPv{version} "
                             f"with no equivalent public IPv{other} rule "
                             f"in {direction}/{env}, although that "
                             "ruleset publicly exposes both families",
                             rule_id=rec["id"],
                             exposure=self.exposure(rec),
                             remediation="Confirm the other family's posture deliberately; forgotten IPv6 paths bypass IPv4-only thinking.")
        if not judged:
            self.skip("ipv6-parity",
                      "no direction/environment publicly exposes both "
                      "address families")

    # -- metrics / declared summary -------------------------------------------
    def compute_metrics(self):
        rules = self.rules
        enabled = [r for r in rules if r["enabled"]]
        prod_allows = [r for r in enabled if r["action"] == "allow"
                       and r["environment"] == "prod"]
        denies = [r for r in enabled if r["action"] == "deny"]
        sensitive_public = 0
        any_any = 0
        for rec in enabled:
            if rec["action"] == "allow" and self.is_any_any(rec):
                any_any += 1
            if rec["action"] == "allow" and \
                    [x for x in self.sensitive_touched(rec)
                     if rec["direction"] == "ingress" or x != 53] and \
                    any(cidr_has_untrusted(n) for n in rec["remote"]):
                sensitive_public += 1
        def ratio(n, d):
            return f"{n}/{d}"
        self.metrics = {
            "rules_in_export": self.raw_rule_count,
            "rules_evaluated": len(rules),
            "enabled_rules": len(enabled),
            "disabled_rules": len(rules) - len(enabled),
            "prod_allow_rules": len(prod_allows),
            "any_any_allow_rules": any_any,
            "sensitive_public_allow_rules": sensitive_public,
            "prod_allow_owner_coverage": ratio(
                sum(1 for r in prod_allows
                    if substantive_field("owner", r["owner"])),
                len(prod_allows)),
            "prod_allow_ticket_coverage": ratio(
                sum(1 for r in prod_allows
                    if substantive_field("ticket_ref", r["ticket_ref"])),
                len(prod_allows)),
            "deny_logging_coverage": ratio(
                sum(1 for r in denies if r["logging"]), len(denies)),
            "ipv6_rule_coverage": ratio(
                sum(1 for r in rules
                    if any(n.version == 6
                           for n in r["sources"] + r["destinations"])),
                len(rules)),
            "hit_evidence_coverage": ratio(
                sum(1 for r in enabled if r["hit_count"] is not None),
                len(enabled)),
        }
        return {
            "rule_count": len(rules),
            "enabled_count": len(enabled),
            "disabled_count": len(rules) - len(enabled),
            "prod_allow_count": len(prod_allows),
            "any_any_allow_count": any_any,
        }

    def check_declared_summary(self, recomputed):
        raw = self.data.get("declared_summary")
        if raw is None:
            self.skip("declared-summary", "no declared_summary in export")
            return
        if not isinstance(raw, dict):
            self.schema("declared_summary must be an object")
            return
        self.check_fields(raw, SUMMARY_FIELDS, "declared_summary")
        for field in sorted(SUMMARY_FIELDS):
            if field not in raw:
                continue
            value = raw[field]
            if not is_int(value):
                self.schema(f"declared_summary.{field} must be an integer")
                continue
            if abs(value) > MAX_RULES * 10:
                raise InputError(
                    f"declared_summary.{field} exceeds plausibility cap")
            if value != recomputed[field]:
                self.add("declared-summary-mismatch",
                         f"declared_summary.{field}={value} but "
                         f"recomputation gives {recomputed[field]}",
                         remediation="Fix the exporter summary; declared values are cross-checked, never trusted.")

    # -- waivers ------------------------------------------------------------------
    def apply_waivers(self):
        raw_waivers = self.data.get("waivers")
        if raw_waivers is None:
            self.skip("waivers", "no waivers in export")
            return
        if not isinstance(raw_waivers, list):
            self.schema("waivers must be a list")
            return
        if len(raw_waivers) > MAX_WAIVERS:
            raise InputError("waivers count exceeds plausibility cap")
        valid = []
        for index, raw in enumerate(raw_waivers):
            where = f"waivers[{index}]"
            if not isinstance(raw, dict):
                self.schema(f"{where} must be an object")
                continue
            self.check_fields(raw, WAIVER_FIELDS, where)
            rule = raw.get("rule")
            rule_id = raw.get("rule_id")
            approver = raw.get("approver")
            requested = raw.get("requested_by")
            reason = raw.get("reason")
            for person in (approver, requested):
                self.mark_sensitive(person if isinstance(person, str)
                                    else None)
            self.mark_sensitive(rule_id if isinstance(rule_id, str)
                                else None)
            problems = []
            if not isinstance(rule, str) or rule not in RULES:
                problems.append("unknown rule")
                self.mark_sensitive(rule if isinstance(rule, str) else None)
            if not isinstance(rule_id, str) or not rule_id.strip():
                problems.append("rule_id must name the waived rule")
            elif rule_id not in self.rules_by_id:
                self.add("dangling-reference",
                         f"{where} references unknown rule_id '{rule_id}'",
                         rule_id=rule_id,
                         remediation="Point the waiver at an exported rule or remove it.")
                problems.append("dangling rule_id")
            if not isinstance(approver, str) or not approver.strip():
                problems.append("approver missing")
            if not isinstance(requested, str) or not requested.strip():
                problems.append("requested_by missing")
            # Plausibility cap on person identities: an absurd name
            # (over 200 chars or 16 tokens) is an invalid waiver, and
            # the self-approval match is not even attempted on it.
            oversized = False
            for label, person in (("approver", approver),
                                  ("requested_by", requested)):
                if isinstance(person, str) and person.strip() and (
                        len(person) > MAX_PERSON_CHARS or
                        len(person_tokens(person)) > MAX_PERSON_TOKENS):
                    problems.append(
                        f"{label} exceeds name plausibility cap "
                        f"({MAX_PERSON_CHARS} chars / "
                        f"{MAX_PERSON_TOKENS} tokens)")
                    oversized = True
            if not oversized and isinstance(approver, str) \
                    and isinstance(requested, str) \
                    and persons_match(approver, requested):
                problems.append("self-approved")
            if filler_reason(reason):
                problems.append("reason is filler/too short")
            expires = parse_timestamp(raw.get("expires_at"))
            approved = parse_timestamp(raw.get("approved_at"))
            if expires is None:
                problems.append("expires_at missing or not timezone-aware")
            elif expires <= self.now:
                problems.append("expired")
            if approved is None:
                problems.append("approved_at missing or not timezone-aware")
            else:
                if approved > self.now:
                    problems.append("approved_at in the future")
                if expires is not None and approved >= expires:
                    problems.append("approved_at at or after expires_at")
                if expires is not None and (expires - approved) > \
                        timedelta(days=float(self.pol("waiver_max_days"))):
                    problems.append(
                        f"duration exceeds waiver_max_days={dec_str(self.pol('waiver_max_days'))}")
            if problems:
                self.add("invalid-waiver",
                         f"{where} for rule '{rule}' is invalid: "
                         f"{'; '.join(problems)}",
                         rule_id=rule_id if isinstance(rule_id, str)
                         else None,
                         remediation="Replace with an independently approved, rule-scoped, expiring waiver with a substantive reason.")
                continue
            valid.append({"rule": rule, "rule_id": rule_id, "used": False})
        for waiver in valid:
            for finding in self.findings:
                if finding.rule != waiver["rule"] or finding.waived:
                    continue
                if finding.rule_id != waiver["rule_id"]:
                    continue
                if finding.integrity:
                    waiver["used"] = True
                    self.add("waiver-integrity-attempt",
                             f"waiver attempted to waive integrity finding "
                             f"'{finding.rule}' for rule "
                             f"'{finding.rule_id}'",
                             rule_id=finding.rule_id,
                             remediation="Integrity findings cannot be waived; fix the underlying data.")
                    continue
                finding.waived = True
                waiver["used"] = True
        for waiver in valid:
            if not waiver["used"]:
                self.add("unused-waiver",
                         f"valid waiver for rule '{waiver['rule']}' on "
                         f"'{waiver['rule_id']}' matched no finding",
                         rule_id=waiver["rule_id"],
                         remediation="Remove the unused waiver from the export.")

    # -- top level ------------------------------------------------------------------
    def run(self):
        data = self.data
        for key in data:
            if key not in TOP_FIELDS:
                self.mark_sensitive(key)
                self.schema(f"export has unknown top-level field '{key}'")
        generated = parse_timestamp(data.get("generated_at"))
        if generated is None:
            raise InputError("generated_at is required and must be timezone-aware")
        self.generated_at = generated
        self.resolve_policy()
        age = self.now - generated
        if age > timedelta(days=float(self.pol("max_export_age_days"))):
            self.add("stale-export",
                     f"export generated_at {generated.isoformat()} is "
                     f"older than max_export_age_days={dec_str(self.pol('max_export_age_days'))}",
                     remediation="Re-export fresh firewall rules.")
        if age < -timedelta(hours=float(self.pol("future_tolerance_hours"))):
            self.add("future-export",
                     f"export generated_at {generated.isoformat()} is in "
                     "the future beyond future_tolerance_hours="
                     f"{dec_str(self.pol('future_tolerance_hours'))}",
                     remediation="Fix the exporter clock and re-export.")
        raw_rules = data.get("rules")
        if not isinstance(raw_rules, list):
            raise InputError("rules is a required list")
        if not raw_rules:
            self.add("empty-export",
                     "export has 0 rules; empty proves nothing",
                     remediation="Export at least one firewall rule.")
        self.load_rules(raw_rules)
        for rec in self.rules:
            self.check_rule(rec)
        self.check_aggregate()
        self.check_pairs()
        self.check_parity()
        recomputed = self.compute_metrics()
        self.check_declared_summary(recomputed)
        self.apply_waivers()
        return self.report()

    def verdict(self):
        unwaived = [f for f in self.findings if not f.waived]
        if any(f.severity == "fail" for f in unwaived):
            return "FAIL"
        if any(f.waived for f in self.findings):
            return "PASS_WITH_WAIVERS"
        if any(f.severity == "warn" for f in unwaived):
            return "PASS_WITH_WARNINGS"
        return "PASS"

    def remediation_plan(self):
        items = [f for f in self.findings if not f.waived]
        def sort_key(f):
            return (0 if f.severity == "fail" else 1,
                    0 if f.integrity else 1,
                    -f.exposure, f.rule, f.rule_id or "")
        return [{
            "rule": f.rule, "severity": f.severity, "rule_id": f.rule_id,
            "action": f.remediation,
            "exposure_score": round(f.exposure, 2),
        } for f in sorted(items, key=sort_key)]

    def report(self):
        verdict = self.verdict()
        counts = Counter()
        for f in self.findings:
            counts["waived" if f.waived else f.severity] += 1
        rules_detail = []
        for rec in sorted(self.rules, key=lambda r: r["id"]):
            rules_detail.append({
                "rule_id": rec["id"], "name": rec["name"],
                "direction": rec["direction"], "action": rec["action"],
                "protocol": rec["protocol"],
                "environment": rec["environment"],
                "priority": rec["priority"], "enabled": rec["enabled"],
                "source_cidrs": [str(n) for n in rec["sources"]],
                "destination_cidrs": [str(n) for n in rec["destinations"]],
                "port_ranges": None if rec["ports"] is None else
                    [{"from": lo, "to": hi} for lo, hi in rec["ports"]],
                "owner": rec["owner"], "ticket_ref": rec["ticket_ref"],
                "exposure_score": round(self.exposure(rec), 2),
            })
        attempted = {key: attempted_policy_repr(key, value)
                     for key, value in
                     sorted(self.attempted_policy.items())}
        return {
            "verdict": verdict,
            "generated_at": self.generated_at.isoformat(),
            "evaluated_at": self.now.isoformat(),
            "masked": self.masked,
            "summary": {
                "rules_evaluated": self.metrics.get("rules_evaluated", 0),
                "rules_in_export": self.metrics.get("rules_in_export", 0),
                "enabled_rules": self.metrics.get("enabled_rules", 0),
                "findings_fail": counts.get("fail", 0),
                "findings_warn": counts.get("warn", 0),
                "findings_waived": counts.get("waived", 0),
                "skipped_checks": sum(self.skipped.values()),
            },
            "metrics": self.metrics,
            "policy": {
                "effective": {k: dec_str(v)
                              for k, v in sorted(self.policy.items())},
                "attempted": attempted,
                "sensitive_port_count": len(self.sensitive_ports),
                "allowed_egress_ports": sorted(self.allowed_egress_ports),
                "dns_resolver_count": len(self.dns_resolvers),
            },
            "rules": rules_detail,
            "findings": [f.to_dict() for f in self.findings],
            "remediation_plan": self.remediation_plan(),
            "skipped": [{"check": check, "count": count,
                         "reason": self.skipped_reasons.get(check, "")}
                        for check, count in sorted(self.skipped.items())],
        }


# -- fingerprint -----------------------------------------------------------------

def canonical(node):
    """Type-tagged canonical form; int and float stay distinct."""
    if isinstance(node, dict):
        return ["dict", [[key, canonical(node[key])]
                         for key in sorted(node)]]
    if isinstance(node, list):
        return ["list", [canonical(item) for item in node]]
    if isinstance(node, bool):
        return ["bool", node]
    if isinstance(node, int):
        return ["int", node]
    if isinstance(node, Decimal):
        # dec_str is bounded (scientific outside a sane window), so
        # fingerprinting 1e-999999 cannot expand to ~1M characters.
        return ["float", dec_str(node)]
    if node is None:
        return ["null"]
    return ["str", node]


def canonical_json(node):
    return json.dumps(canonical(node), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)


def _canonical_cidr_form(value):
    """Canonical str(net) for a valid CIDR, so equivalent spellings
    (2001:db8::/32 vs its expanded form, uppercase) fingerprint
    identically. Invalid forms are kept verbatim: they are distinct
    (broken) evidence."""
    net, error = parse_cidr(value)
    return str(net) if net is not None else value


def sort_export_for_fingerprint(data):
    """Order-insensitive copy: rules by id, CIDR/port lists sorted
    with CIDRs canonicalized, waivers sorted, generated_at excluded."""
    import copy
    result = copy.deepcopy(data)
    result.pop("generated_at", None)
    if isinstance(result.get("rules"), list):
        for rule in result["rules"]:
            if isinstance(rule, dict):
                for field in ("source_cidrs", "destination_cidrs"):
                    if isinstance(rule.get(field), list):
                        rule[field] = sorted(
                            (_canonical_cidr_form(x)
                             for x in rule[field]),
                            key=lambda x: str(x))
                if isinstance(rule.get("port_ranges"), list):
                    rule["port_ranges"] = sorted(
                        rule["port_ranges"], key=canonical_json)
        result["rules"] = sorted(
            result["rules"],
            key=lambda item: (str(item.get("id", ""))
                              if isinstance(item, dict) else "",
                              canonical_json(item)))
    if isinstance(result.get("waivers"), list):
        result["waivers"] = sorted(result["waivers"], key=canonical_json)
    policy = result.get("policy")
    if isinstance(policy, dict):
        for field in POLICY_LIST_FIELDS:
            if isinstance(policy.get(field), list):
                values = policy[field]
                if field == "dns_resolver_cidrs":
                    values = [_canonical_cidr_form(x) for x in values]
                policy[field] = sorted(values, key=lambda x: str(x))
    return result


def compute_fingerprint(data, external_policy, masked=False):
    # Minimal export shape is required: fingerprinting {} or a
    # shapeless blob must not exit 0 as if it bound a real export.
    if not isinstance(data, dict):
        raise InputError("export must be a JSON object")
    if parse_timestamp(data.get("generated_at")) is None:
        raise InputError("generated_at is required and must be "
                         "timezone-aware")
    if not isinstance(data.get("rules"), list):
        raise InputError("rules is a required list")
    evaluator = Evaluator(data, external_policy,
                          datetime.now(timezone.utc), masked)
    evaluator.resolve_policy()  # binds effective + attempted policy
    attempted = dict(evaluator.attempted_policy)
    for field in POLICY_LIST_FIELDS:
        if isinstance(attempted.get(field), list):
            values = attempted[field]
            if field == "dns_resolver_cidrs":
                values = [_canonical_cidr_form(x) for x in values]
            attempted[field] = sorted(values, key=lambda x: str(x))
    payload = {
        "export": sort_export_for_fingerprint(data),
        "effective_policy": {k: dec_str(v)
                             for k, v in evaluator.policy.items()},
        "attempted_policy": attempted,
    }
    digest = hashlib.sha256(
        canonical_json(payload).encode("utf-8")).hexdigest()
    if masked:
        salt = secrets.token_hex(16)
        digest = hashlib.sha256(f"{salt}:{digest}".encode()).hexdigest()
    return digest


# -- masking -----------------------------------------------------------------------

PROTECTED_VALUE_KEYS = {
    "verdict", "rule", "severity", "check", "generated_at",
    "evaluated_at", "direction", "action", "protocol", "environment",
    "prod_allow_owner_coverage", "prod_allow_ticket_coverage",
    "deny_logging_coverage", "ipv6_rule_coverage",
    "hit_evidence_coverage",
}


def mask_report(report, sensitive_values, cidr_tokens=None):
    """Pseudonymize sensitive strings in values; structural keys are
    never touched, even when an id equals a structural word. CIDRs map
    to a family+prefix-length class token (e.g. cidr-v4-prefix-24)."""
    cidr_tokens = cidr_tokens or {}
    pseudonyms = {}
    ordered = []
    for value in sensitive_values:
        if isinstance(value, str) and value and value not in pseudonyms:
            pseudonyms[value] = cidr_tokens.get(
                value, f"redacted-{len(pseudonyms) + 1}")
            ordered.append(value)
    ordered.sort(key=len, reverse=True)
    variants = []
    for value in ordered:
        forms = {value, repr(value)[1:-1],
                 json.dumps(value, ensure_ascii=True)[1:-1]}
        for form in forms:
            if form:
                variants.append((form, pseudonyms[value]))
    variants.sort(key=lambda pair: len(pair[0]), reverse=True)
    patterns = [(re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(form) +
                             r"(?![A-Za-z0-9_-])"), pseudo)
                for form, pseudo in variants]

    def scrub(text):
        for pattern, pseudo in patterns:
            text = pattern.sub(pseudo, text)
        return text

    def walk(node, key=None):
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(item, key) for item in node]
        if isinstance(node, str):
            if key in PROTECTED_VALUE_KEYS:
                return node
            if node in pseudonyms:
                return pseudonyms[node]
            return scrub(node)
        return node

    masked = walk(report)
    masked["masked"] = True
    return masked


# -- rendering -----------------------------------------------------------------------

def render_text(report, fingerprint):
    lines = [f"Verdict: {report['verdict']}",
             f"Fingerprint: {fingerprint}"]
    s = report["summary"]
    m = report["metrics"]
    lines.append(
        f"Rules evaluated: {s['rules_evaluated']}/{s['rules_in_export']}  "
        f"Enabled: {s['enabled_rules']}  "
        f"Prod allows: {m.get('prod_allow_rules', 0)}  "
        f"Any-any allows: {m.get('any_any_allow_rules', 0)}  "
        f"Sensitive-public allows: {m.get('sensitive_public_allow_rules', 0)}")
    lines.append(
        f"Owner coverage (prod allows): {m.get('prod_allow_owner_coverage')}  "
        f"Deny logging: {m.get('deny_logging_coverage')}  "
        f"IPv6 rules: {m.get('ipv6_rule_coverage')}")
    lines.append(
        f"Findings: {s['findings_fail']} fail, {s['findings_warn']} warn, "
        f"{s['findings_waived']} waived; skipped checks: {s['skipped_checks']}")
    if report["findings"]:
        lines.append("")
        lines.append("Findings:")
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- [{tag}] {f['rule']}: {f['message']}")
    if report["remediation_plan"]:
        lines.append("")
        lines.append("Remediation plan (severity, then exposure breadth):")
        for i, item in enumerate(report["remediation_plan"], 1):
            lines.append(f"{i}. ({item['rule']}) {item['action']}")
    if report["skipped"]:
        lines.append("")
        lines.append("Skipped checks (not applicable / evidence absent, "
                     "never silently passed):")
        for item in report["skipped"]:
            lines.append(f"- {item['check']} x{item['count']}: {item['reason']}")
    return "\n".join(lines) + "\n"


def render_markdown(report, fingerprint):
    lines = [f"# Firewall Rule Hygiene Guard — {report['verdict']}", ""]
    s, m = report["summary"], report["metrics"]
    lines.append(f"- Fingerprint: `{fingerprint}`")
    lines.append(f"- Rules evaluated {s['rules_evaluated']}/"
                 f"{s['rules_in_export']}; enabled {s['enabled_rules']}; "
                 f"prod allows {m.get('prod_allow_rules', 0)}; any-any "
                 f"{m.get('any_any_allow_rules', 0)}; sensitive-public "
                 f"{m.get('sensitive_public_allow_rules', 0)}")
    lines.append(f"- Findings: {s['findings_fail']} fail, "
                 f"{s['findings_warn']} warn, {s['findings_waived']} "
                 f"waived; skipped checks {s['skipped_checks']}")
    lines.append("")
    lines.append("## Findings")
    lines.append("")
    if report["findings"]:
        for f in report["findings"]:
            tag = "WAIVED" if f["waived"] else f["severity"].upper()
            lines.append(f"- **[{tag}] {f['rule']}**: {f['message']}")
    else:
        lines.append("No findings.")
    lines.append("")
    lines.append("## Remediation plan")
    lines.append("")
    if report["remediation_plan"]:
        for i, item in enumerate(report["remediation_plan"], 1):
            lines.append(f"{i}. ({item['rule']}) {item['action']}")
    else:
        lines.append("Nothing to remediate.")
    lines.append("")
    lines.append("## Skipped checks")
    lines.append("")
    if report["skipped"]:
        for item in report["skipped"]:
            lines.append(f"- {item['check']} x{item['count']}: {item['reason']}")
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


# -- CLI -----------------------------------------------------------------------------

def load_external_policy(path):
    if path is None:
        return None
    policy = load_json_file(path)
    if not isinstance(policy, dict):
        raise InputError("policy file must contain a JSON object")
    unknown = [k for k in policy if k not in POLICY_FIELDS]
    if unknown:
        # Never echo unknown field names (they may be sensitive).
        raise InputError(f"policy file has {len(unknown)} unknown field(s)")
    for key, value in policy.items():
        if key in POLICY_SPEC and not is_number(value):
            raise InputError(f"policy field '{key}' must be a number")
        if key in POLICY_LIST_FIELDS and not isinstance(value, list):
            raise InputError(f"policy field '{key}' must be a list")
    return policy


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="firewall_rule_guard.py",
        description="Offline firewall rule hygiene gate (read-only).")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="evaluate an export")
    check.add_argument("export")
    check.add_argument("--policy")
    check.add_argument("--now", help="evaluation time, ISO with offset")
    check.add_argument("--format", choices=("text", "json", "md"),
                       default="text")
    check.add_argument("--masked", action="store_true")
    finger = sub.add_parser("fingerprint",
                            help="canonical fingerprint of an export")
    finger.add_argument("export")
    finger.add_argument("--policy")
    finger.add_argument("--masked", action="store_true")
    explain = sub.add_parser("explain", help="explain a rule id")
    explain.add_argument("rule")
    args = parser.parse_args(argv)
    try:
        if args.command == "explain":
            rule = RULES.get(args.rule)
            if rule is None:
                print(f"error: unknown rule '{args.rule}'", file=sys.stderr)
                return 2
            severity, integrity, description = rule
            print(f"{args.rule}")
            print(f"default severity: {severity}")
            print(f"integrity (unwaivable): {'yes' if integrity else 'no'}")
            print(description)
            return 0
        data = load_json_file(args.export)
        if not isinstance(data, dict):
            raise InputError("export must be a JSON object")
        external_policy = load_external_policy(args.policy)
        if args.command == "fingerprint":
            print(compute_fingerprint(data, external_policy,
                                      masked=args.masked))
            return 0
        if args.now:
            now = parse_timestamp(args.now)
            if now is None:
                raise InputError("--now must be a timezone-aware ISO timestamp")
        else:
            now = datetime.now(timezone.utc)
        evaluator = Evaluator(data, external_policy, now,
                              masked=args.masked)
        report = evaluator.run()
        fingerprint = compute_fingerprint(data, external_policy,
                                          masked=args.masked)
        if args.masked:
            report = mask_report(report, evaluator.sensitive,
                                 evaluator.cidr_tokens)
        report["fingerprint"] = fingerprint
        if args.format == "json":
            print(json.dumps(report, indent=2, ensure_ascii=False,
                             sort_keys=True))
        elif args.format == "md":
            sys.stdout.write(render_markdown(report, fingerprint))
        else:
            sys.stdout.write(render_text(report, fingerprint))
        return 0 if report["verdict"] == "PASS" else 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    sys.exit(main())
