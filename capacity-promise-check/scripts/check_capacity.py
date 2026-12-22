#!/usr/bin/env python3
"""Check minute allocations in planned buckets. No network or writes."""
import argparse
import json
from pathlib import Path


def exact_keys(value, keys, label):
    if not isinstance(value, dict) or value.keys() != set(keys.split()):
        raise ValueError(f"{label}: expected exactly these fields: {keys}")


def identity(value, label):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be nonempty text without surrounding whitespace")
    return value


def minutes(value):
    if type(value) is not int or value < 0:
        raise ValueError("Minutes must be nonnegative integers")
    return value


def check_capacity(data):
    exact_keys(data, "deadline ordering_verified exclusive_buckets_verified buckets work", "Input")
    deadline = identity(data["deadline"], "Deadline")
    if any(type(data[key]) is not bool for key in ("ordering_verified", "exclusive_buckets_verified")):
        raise ValueError("Verification flags must be true or false")
    if any(not isinstance(data[key], list) or not data[key] for key in ("buckets", "work")):
        raise ValueError("Buckets and work must be nonempty lists")
    rows = {}
    for bucket in data["buckets"]:
        exact_keys(bucket, "id total_minutes booked_minutes reserve_minutes", "Bucket")
        key = identity(bucket["id"], "Bucket ID")
        if key in rows:
            raise ValueError("Duplicate bucket ID")
        total, booked, reserve = (minutes(bucket[k]) for k in ("total_minutes", "booked_minutes", "reserve_minutes"))
        rows[key] = {"id": key, "available_minutes": max(0, total - booked - reserve),
                     "prior_shortfall_minutes": max(0, booked + reserve - total),
                     "base_minutes": 0, "high_minutes": 0}
    seen = set()
    for task in data["work"]:
        exact_keys(task, "id bucket base_minutes high_minutes", "Work item")
        task_id = identity(task["id"], "Work ID")
        if task_id in seen:
            raise ValueError("Duplicate work ID")
        seen.add(task_id)
        bucket = identity(task["bucket"], "Work bucket ID")
        if bucket not in rows:
            raise ValueError("Work references an unknown bucket")
        base, high = (minutes(task[k]) for k in ("base_minutes", "high_minutes"))
        if high < base:
            raise ValueError("High estimate may not be below the base estimate")
        rows[bucket]["base_minutes"] += base
        rows[bucket]["high_minutes"] += high
    report = sorted(rows.values(), key=lambda row: row["id"])
    for row in report:
        for estimate in ("base", "high"):
            row[f"{estimate}_shortfall_minutes"] = max(0, row[f"{estimate}_minutes"] - row["available_minutes"])
    blockers = []
    if not data["ordering_verified"]:
        blockers.append("Stage ordering or dependency timing is not confirmed")
    if not data["exclusive_buckets_verified"]:
        blockers.append("Independent staffing or nonoverlapping buckets are not confirmed")
    if any(row["prior_shortfall_minutes"] for row in report):
        blockers.append("At least one bucket is already over its booked-plus-reserve capacity")
    if any(row["base_shortfall_minutes"] for row in report):
        verdict = "does not fit base"
    elif blockers:
        verdict = "unverified"
    elif any(row["high_shortfall_minutes"] for row in report):
        verdict = "fits base only"
    else:
        verdict = "fits high estimate"
    return {"deadline": deadline, "verdict": verdict, "blockers": blockers, "buckets": report}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        result = check_capacity(json.loads(args.input.read_text(encoding="utf-8"), object_pairs_hook=unique_object))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Invalid input: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
