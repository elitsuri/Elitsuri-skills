#!/usr/bin/env python3
"""Check a local manifest of paginated export coverage without printing aliases."""

import argparse
from collections import Counter
import json
import sys


TOP_FIELDS = {"stable_snapshot_verified", "comparable_total_verified", "expected_total", "pages"}
PAGE_FIELDS = {"request", "next", "ids"}


class ManifestError(ValueError):
    """A validation failure with a fixed message that can be printed."""


def unique_object(pairs):
    result = {}
    for field, value in pairs:
        if field in result:
            raise ManifestError("duplicate JSON object field")
        result[field] = value
    return result


def is_alias(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def inspect_manifest(data):
    if not isinstance(data, dict) or data.keys() != TOP_FIELDS:
        raise ManifestError("manifest must contain exactly the documented fields")
    stable = data["stable_snapshot_verified"]
    comparable = data["comparable_total_verified"]
    expected = data["expected_total"]
    pages = data["pages"]
    if type(stable) is not bool or type(comparable) is not bool:
        raise ManifestError("verification fields must be booleans")
    if expected is not None and (type(expected) is not int or expected < 0):
        raise ManifestError("expected_total must be null or a nonnegative integer")
    if comparable and (not stable or expected is None):
        raise ManifestError("a verified comparable total requires a verified snapshot and a total")
    if not isinstance(pages, list) or not pages:
        raise ManifestError("pages must be a nonempty array")

    by_request = {}
    request_counts = Counter()
    record_counts = Counter()
    for page in pages:
        if not isinstance(page, dict) or page.keys() != PAGE_FIELDS:
            raise ManifestError("each page must contain exactly the documented fields")
        request = page["request"]
        following = page["next"]
        ids = page["ids"]
        if (request is not None and not is_alias(request)) or (
            following is not None and not is_alias(following)
        ):
            raise ManifestError("page markers must be null or nonempty aliases")
        if not isinstance(ids, list) or not all(is_alias(value) for value in ids):
            raise ManifestError("ids must be an array of nonempty aliases")
        request_counts[request] += 1
        by_request[request] = following
        record_counts.update(ids)

    failures = []
    gaps = []
    if any(count > 1 for count in request_counts.values()):
        failures.append("REPEATED_REQUEST_MARKER")
    seen = set()
    marker = None
    has_terminal = False
    while True:
        if marker in seen:
            failures.append("PAGE_CHAIN_CYCLE")
            break
        count = request_counts[marker]
        if count == 0:
            failures.append("MISSING_INITIAL_PAGE" if marker is None else "MISSING_LINKED_PAGE")
            break
        if count > 1:
            failures.append("PAGE_CHAIN_AMBIGUOUS")
            break
        seen.add(marker)
        marker = by_request[marker]
        if marker is None:
            has_terminal = True
            break
    if not has_terminal:
        failures.append("NO_REACHABLE_TERMINAL")
    if len(seen) < len(by_request):
        failures.append("PAGES_OUTSIDE_VERIFIED_CHAIN")
    duplicate_ids = sum(count > 1 for count in record_counts.values())
    if duplicate_ids:
        failures.append("DUPLICATE_RECORD_IDS")
    if not stable:
        gaps.append("STABLE_SNAPSHOT_UNVERIFIED")
    if not comparable:
        gaps.append("COMPARABLE_TOTAL_UNVERIFIED")
    elif len(record_counts) != expected:
        failures.append("SUPPLIED_UNIQUE_TOTAL_MISMATCH")
    verdict = "failed checks" if failures else "unverified" if gaps else "passed supplied checks"
    return {
        "verdict": verdict,
        "pages_supplied": len(pages),
        "pages_visited": len(seen),
        "terminal_reached": has_terminal,
        "record_ids_supplied": sum(record_counts.values()),
        "unique_record_ids_supplied": len(record_counts),
        "repeated_record_ids": duplicate_ids,
        "comparable_expected_total": expected if comparable else None,
        "failures": failures,
        "verification_gaps": gaps,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", help="path to a UTF-8 JSON manifest")
    args = parser.parse_args()
    try:
        with open(args.manifest, encoding="utf-8") as source:
            report = inspect_manifest(json.load(source, object_pairs_hook=unique_object))
    except OSError:
        print("input error: unable to read the manifest", file=sys.stderr)
        return 2
    except (json.JSONDecodeError, UnicodeError, RecursionError):
        print("input error: invalid UTF-8 JSON manifest", file=sys.stderr)
        return 2
    except ValueError as error:
        # Print only controlled messages from local validation, never input fragments.
        message = error.args[0] if isinstance(error, ManifestError) else "invalid manifest fields"
        print(f"input error: {message}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["verdict"] == "passed supplied checks" else 1


if __name__ == "__main__":
    sys.exit(main())
