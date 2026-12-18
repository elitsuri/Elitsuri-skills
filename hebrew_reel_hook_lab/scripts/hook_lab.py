#!/usr/bin/env python3
"""Hebrew Reel Hook Lab: score hooks before filming, judge A/B honestly.

Local only, no network, no dependencies. A hook batch is one pain, one
track (business/student), one CTA keyword and a list of candidate hooks.
Banned promises (guaranteed results, doing a student's work) and exact
duplicates block publication. The A/B judge refuses to crown a winner on
a small sample: below the view minimum, or with a tiny lead gap, the
verdict is "inconclusive".
"""
import argparse
import json
import re
import sys
import unicodedata

TRACKS = {"business", "student"}
FORMULAS = {"pain_mistake", "question", "before_after", "myth",
            "checklist", "unstuck", "demo"}
# Promises that must never appear, in either track.
BANNED = ("מובטח", "מובטחת", "100%", "בלי מאמץ", "הכנסה פסיבית",
          "תתעשר", "guaranteed")
# Regexes on normalized text: verb variants for doing a student's work.
BANNED_PATTERNS = (
    re.compile(r"(אעשה|נעשה|לעשות|אפתור|נפתור|לפתור|אכין|נכין|להכין)"
               r"[^.]{0,20}(מטלה|עבודה|מבחן|תרגיל)"),
    re.compile(r"(מטלה|עבודה|מבחן)[^.]{0,12}(במקומך|בשבילך)"),
    re.compile(r"ציון[^.]{0,8}מובטח"),
)
CTA_HINTS = ("כתבו", "שלחו", "שמרו", "הגיבו", "בפרטי", "בתגובות")
PAIN_HINTS = ("ליד", "פני", "ידני", "שעות", "נתקע", "מבחן", "הצעת מחיר",
              "מעקב", "לולאה", "טעות", "איבד", "נופל", "חוזר")
MIN_VIEWS_DEFAULT = 1000


def normalize(text):
    """Normalize Hebrew text for duplicate comparison."""
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[\"'׳״.,!?…:;()\[\]{}#@]", " ", text)
    text = text.translate(str.maketrans("םןףץך", "מנפצכ"))
    return re.sub(r"\s+", " ", text).strip().lower()


def words(text):
    return normalize(text).split() if normalize(text) else []


def similarity(a, b):
    wa, wb = set(words(a)), set(words(b))
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def score_hook(hook, batch, previous):
    """Return (score 0-100, status, issues) for one candidate hook."""
    issues = []
    text = hook.get("text", "") if isinstance(hook, dict) else ""
    if not isinstance(text, str) or not text.strip():
        return 0, "block", ["hook text is empty"]
    checked = normalize(text + " " + str(hook.get("cta", "")))
    for term in BANNED:
        if normalize(term) in checked:
            issues.append(f"banned promise: {term}")
    for pattern in BANNED_PATTERNS:
        if pattern.search(checked):
            issues.append("banned offer: doing a student's work / "
                          "guaranteed grade")
            break
    for prev in previous:
        if normalize(text) and normalize(text) == normalize(prev):
            issues.append("exact duplicate of a previous hook")
        elif similarity(text, prev) >= 0.8:
            issues.append("very similar to a previous hook")
    if any(i.startswith(("banned", "exact duplicate")) for i in issues):
        return 0, "block", issues

    score = 100
    n = len(words(text))
    if n < 3:
        score -= 25; issues.append("hook too short (<3 words): say the pain")
    elif n > 9:
        score -= min(30, 5 * (n - 9))
        issues.append(f"hook too long ({n} words, aim 3-9): shorten")
    if "#" in text:
        score -= 10; issues.append("hashtag inside the hook")
    if text.count("!") > 1 or text.count("?") > 1:
        score -= 5; issues.append("excess punctuation")
    norm_words = words(text)
    has_pain = any(w.startswith(normalize(h)) and w != "לפני"
                   for w in norm_words for h in PAIN_HINTS)
    if not has_pain and "?" not in text:
        score -= 15; issues.append("no visible pain or question")
    if re.search(r"\d", text) and not issues:
        score = min(100, score + 5)  # a concrete number helps clarity
    if isinstance(hook, dict) and hook.get("formula") not in FORMULAS:
        score -= 35
        issues.append(f"unknown formula: {hook.get('formula')!r}")
    if issues:
        score = min(score, 85)
    score = max(0, min(100, score))
    status = "pass" if score >= 70 else "revise"
    return score, status, issues


def validate_batch(batch):
    errors = []
    if not isinstance(batch, dict):
        return ["batch must be a JSON object"]
    if batch.get("track") not in TRACKS:
        errors.append("track must be 'business' or 'student'")
    for field in ("pain", "audience", "cta_keyword"):
        if not isinstance(batch.get(field), str) or not batch[field].strip():
            errors.append(f"missing field: {field}")
    hooks = batch.get("hooks")
    if not isinstance(hooks, list) or not hooks:
        errors.append("hooks must be a non-empty list")
        hooks = []
    if isinstance(hooks, list) and 0 < len(hooks) < 5:
        errors.append("generate at least 5 hooks per pain (aim for 10)")
    keyword_track = {"business": "חונכות", "student": "אוטומציה"}
    wrong = keyword_track.get(batch.get("track"))
    if wrong and wrong in str(batch.get("cta_keyword", "")):
        errors.append("cta_keyword does not match the track")
    pain_checked = normalize(str(batch.get("pain", "")))
    if any(p.search(pain_checked) for p in BANNED_PATTERNS):
        errors.append("pain field contains a banned offer")
    seen = set()
    for h in hooks:
        if not isinstance(h, dict) or not str(h.get("id", "")).strip():
            errors.append("each hook needs a non-empty string id")
            continue
        if h["id"] in seen:
            errors.append(f"duplicate hook id: {h['id']}")
        seen.add(h["id"])
        cta = h.get("cta", "")
        if cta:
            hits = sum(1 for hint in CTA_HINTS if hint in cta)
            if hits == 0:
                errors.append(f"hook {h['id']}: cta has no clear action")
            actions = sum(1 for a in ("כתבו", "שלחו", "הגיבו", "שמרו")
                          if a in cta)
            if actions > 1:
                errors.append(f"hook {h['id']}: more than one CTA action")
    keyword = str(batch.get("cta_keyword", "")).strip()
    if keyword and hooks and not any(
            keyword in str(h.get("cta", "")) for h in hooks
            if isinstance(h, dict)):
        errors.append("no hook cta contains the cta_keyword")
    return errors


def score_batch(batch):
    previous = batch.get("previous_hooks") or []
    if not isinstance(previous, list):
        previous = []
    results = []
    earlier = []
    for hook in batch.get("hooks", []):
        score, status, issues = score_hook(
            hook, batch, list(previous) + earlier)
        if isinstance(hook, dict) and hook.get("text"):
            earlier.append(hook["text"])
        results.append({"id": hook.get("id"), "text": hook.get("text"),
                        "score": score, "status": status,
                        "issues": issues})
    return sorted(results, key=lambda r: -r["score"])


def judge_ab(variants, min_views=MIN_VIEWS_DEFAULT, hours_elapsed=None,
             changed_variable=None):
    """Judge A/B variants by qualified leads per 1,000 views.

    Refuses a winner on small samples: every variant needs min_views,
    and the leader must beat the runner-up by at least 2 qualified leads
    and 25% in lead rate. Otherwise: inconclusive.
    """
    if not isinstance(variants, list) or len(variants) < 2:
        return {"verdict": "inconclusive",
                "reason": "need at least two variants"}
    min_views = max(500, min_views or 0)  # hard floor, cannot disable
    if hours_elapsed is not None and hours_elapsed < 48:
        return {"verdict": "inconclusive",
                "reason": "wait 48-72 hours before judging"}
    if isinstance(changed_variable, list) and len(changed_variable) > 1:
        return {"verdict": "inconclusive",
                "reason": "more than one variable changed; not an A/B test"}
    rows = []
    for v in variants:
        if not isinstance(v, dict):
            return {"verdict": "inconclusive", "reason": "bad variant"}
        views = v.get("views", 0)
        leads = v.get("qualified_leads", 0)
        if (not isinstance(views, int) or isinstance(views, bool)
                or views < 0 or not isinstance(leads, int)
                or isinstance(leads, bool) or not 0 <= leads <= views):
            return {"verdict": "inconclusive",
                    "reason": "views/leads must be integers with "
                              "0 <= qualified_leads <= views"}
        rate = (1000.0 * leads / views) if views else 0.0
        rows.append({"id": v.get("id"), "views": views,
                     "qualified_leads": leads,
                     "leads_per_1000": round(rate, 2)})
    rows.sort(key=lambda r: -r["leads_per_1000"])
    if any(r["views"] < min_views for r in rows):
        return {"verdict": "inconclusive", "variants": rows,
                "reason": f"below {min_views} views per variant; "
                          "keep collecting, do not crown a winner"}
    top, second = rows[0], rows[1]
    lead_gap = top["qualified_leads"] - second["qualified_leads"]
    rate_gap_ok = (second["leads_per_1000"] == 0
                   or top["leads_per_1000"] >= 1.25 * second["leads_per_1000"])
    if top["qualified_leads"] < 5 or lead_gap < 3 or not rate_gap_ok:
        return {"verdict": "inconclusive", "variants": rows,
                "reason": "too few qualified leads to call (need winner "
                          ">=5 leads and a gap >=3; 3 vs 2 and 2 vs 0 "
                          "are not wins); re-test or keep both"}
    return {"verdict": "winner", "winner": top["id"], "variants": rows,
            "reason": "leads per 1,000 views with a real gap; "
                      "re-test once before making it a formula"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["validate", "score", "ab"])
    parser.add_argument("batch_file")
    parser.add_argument("--min-views", type=int,
                        default=MIN_VIEWS_DEFAULT)
    args = parser.parse_args(argv)
    try:
        with open(args.batch_file, encoding="utf-8") as fh:
            batch = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}")
        return 2
    if args.command == "ab":
        result = judge_ab(batch.get("variants") if isinstance(batch, dict)
                          else None, min_views=args.min_views,
                          hours_elapsed=batch.get("hours_elapsed")
                          if isinstance(batch, dict) else None,
                          changed_variable=batch.get("changed_variable")
                          if isinstance(batch, dict) else None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    errors = validate_batch(batch)
    if args.command == "validate":
        if errors:
            print("\n".join(errors))
            return 2
        print("valid")
        return 0
    if errors:
        print("\n".join(errors))
        return 2
    results = score_batch(batch)
    for r in results:
        print(f"{r['score']:3d} {r['status']:6s} [{r['id']}] {r['text']}")
        for issue in r["issues"]:
            print(f"      - {issue}")
    if any(r["status"] == "block" for r in results):
        print("BLOCKED: fix banned/duplicate hooks before filming")
        return 2
    if not any(r["status"] == "pass" for r in results):
        print("No hook passes yet: rewrite, do not film")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
