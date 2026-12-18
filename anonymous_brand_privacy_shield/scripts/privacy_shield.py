#!/usr/bin/env python3
"""Local pre-publish privacy shield for an anonymous brand. No network.

Scans draft text, filenames and basic file metadata against a PRIVATE
rules file that lives outside any public repository. The report never
prints the sensitive value it found -- only its category, location and
count -- so the report itself cannot become the leak.

Fail-closed: missing, empty or corrupt rules stop the check with an
error. A clean result means "nothing this tool can see was found",
never "anonymity guaranteed": it cannot OCR screenshots, recognise
faces/voices/backgrounds, or see inside encrypted/compressed files.
"""
import argparse
import json
import os
import re
import struct
import sys
import unicodedata
import zlib

TEXT_EXTS = {".md", ".txt", ".json", ".html", ".htm", ".csv", ".yaml",
             ".yml", ".xml", ".srt", ".vtt", ".py", ".js", ".css", ".svg"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(
    r"(?:\+972[-\s.]?|\(?0)(?:5\d|[23489])\)?[-\s.]?\d{3}[-\s.]?\d{4}\b")
URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
SENSITIVE_PARAM_RE = re.compile(
    r"[?&#](?:token|access_token|api[_-]?key|secret|password|session|"
    r"auth|signature|sig)=", re.I)
TRACKING_PARAM_RE = re.compile(r"[?&#](?:utm_\w+|fbclid|gclid|msclkid)=", re.I)
PERSONAL_LINK_RE = re.compile(r"(?:wa\.me/|t\.me/|api\.whatsapp\.com/)", re.I)
TOKEN_PATH_RE = re.compile(
    r"/(?:token|secret|api[_-]?key|auth)/[A-Za-z0-9_\-]{8,}", re.I)

FINAL_LETTERS = str.maketrans("ךםןףץ", "כמנפצ")
# Niqqud range, excluding U+05BE (maqaf) which must become a space below.
NIQQUD_RE = re.compile(r"[֑-ֽֿ-ׇ]")
BIDI_RE = re.compile(r"[‎‏‪-‮⁦-⁩]")
ZERO_WIDTH_RE = re.compile(r"[​-‍﻿]")


def normalize(text):
    """Normalize Hebrew/English for comparison only (never for display)."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = NIQQUD_RE.sub("", text)
    text = BIDI_RE.sub("", text)
    text = ZERO_WIDTH_RE.sub("", text)
    text = text.translate(FINAL_LETTERS)
    text = re.sub(r"[^\w]|_", " ", text, flags=re.UNICODE)
    text = re.sub(r"['\"׳״`]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class Rules:
    def __init__(self, data):
        if not isinstance(data, dict):
            raise ValueError("rules file must be a JSON object")
        self.forbidden = self._terms(data.get("forbidden_terms"), "forbidden")
        self.warn = self._terms(data.get("warn_terms"), "warn")
        raw_allowed = data.get("allowed_terms", [])
        if not isinstance(raw_allowed, list) or not all(
                isinstance(t, str) for t in raw_allowed):
            raise ValueError("allowed_terms must be a list of strings")
        self.allowed = [normalize(t) for t in raw_allowed if normalize(t)]
        self.load_warnings = []
        if not self.forbidden:
            raise ValueError(
                "forbidden_terms is empty -- refusing to approve anything "
                "without a private rules list (fail-closed)")
        # An allowed phrase may contain a forbidden term inside a longer
        # approved phrase, but may never equal it or be a piece of it:
        # that would silently switch the gate off.
        for phrase in self.allowed:
            for rule in self.forbidden + self.warn:
                if phrase in rule["norm"]:
                    raise ValueError(
                        "an allowed_term equals or is part of a "
                        "forbidden/warn term -- refusing rules that "
                        "would silently disable the gate")

    @staticmethod
    def _terms(raw, kind):
        if raw is not None and not isinstance(raw, list):
            raise ValueError(f"{kind}_terms must be a list")
        out = []
        for i, item in enumerate(raw or [], 1):
            if isinstance(item, str):
                term, category = item, kind
            elif isinstance(item, dict) and isinstance(item.get("term"), str):
                term = item["term"]
                category = str(item.get("category") or kind)
            else:
                raise ValueError(f"{kind}_terms[{i}] must be a string or "
                                 '{"term": ..., "category": ...}')
            norm = normalize(term)
            if len(norm) < 3:
                raise ValueError(f"{kind}_terms[{i}] is too short after "
                                 "normalization (min 3 chars); short terms "
                                 "cause false alarms and are guessable")
            out.append({"norm": norm, "category": category,
                        "ref": f"{kind}#{i}"})
        return out


def load_rules(path):
    if not path or not os.path.isfile(path):
        raise ValueError("private rules file not found -- check stopped, "
                         "nothing is approved (fail-closed)")
    with open(path, encoding="utf-8") as fh:
        rules = Rules(json.load(fh))
    if os.stat(path).st_mode & 0o077:
        rules.load_warnings.append(_finding(
            "warn", "rules_file_permissions", "<rules>", "file mode",
            "להגביל את קובץ הכללים הפרטי להרשאות 600"))
    return rules


def _mask_allowed(norm_line, allowed):
    for phrase in sorted(allowed, key=len, reverse=True):
        start = 0
        while True:
            idx = norm_line.find(phrase, start)
            if idx < 0:
                break
            norm_line = (norm_line[:idx] + " " * len(phrase)
                         + norm_line[idx + len(phrase):])
            start = idx + len(phrase)
    return norm_line


def _finding(severity, kind, source, location, fix):
    return {"severity": severity, "kind": kind, "source": source,
            "location": location, "fix_he": fix}


def scan_text(text, rules, source):
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        norm = _mask_allowed(normalize(line), rules.allowed)
        for rule in rules.forbidden:
            if rule["norm"] in norm:
                findings.append(_finding(
                    "block", f"forbidden_term:{rule['category']}", source,
                    f"line {lineno}",
                    "להסיר את הפרט המסומן מהטקסט ולסרוק שוב"))
        for rule in rules.warn:
            if rule["norm"] in norm:
                findings.append(_finding(
                    "warn", f"warn_term:{rule['category']}", source,
                    f"line {lineno}",
                    "לבדוק ידנית אם הפרט מצמצם לזהות אחת"))
        if EMAIL_RE.search(line):
            findings.append(_finding(
                "block", "email_address", source, f"line {lineno}",
                "להסיר כתובת דוא\"ל או להחליף בערוץ המותג"))
        if PHONE_RE.search(line):
            findings.append(_finding(
                "block", "phone_number", source, f"line {lineno}",
                "להסיר מספר טלפון אישי"))
        if SENSITIVE_PARAM_RE.search(line):
            findings.append(_finding(
                "block", "url_sensitive_param", source, f"line {lineno}",
                "להסיר טוקן/מפתח מהקישור וליצור קישור נקי"))
        elif TRACKING_PARAM_RE.search(line):
            findings.append(_finding(
                "warn", "url_tracking_param", source, f"line {lineno}",
                "להסיר פרמטרי מעקב מהקישור לפני פרסום"))

        if TOKEN_PATH_RE.search(line):
            findings.append(_finding(
                "block", "url_token_in_path", source, f"line {lineno}",
                "להסיר טוקן מנתיב הקישור וליצור קישור נקי"))
        if PERSONAL_LINK_RE.search(line):
            findings.append(_finding(
                "warn", "personal_messaging_link", source,
                f"line {lineno}",
                "לוודא שהקישור שייך למותג ולא לחשבון אישי"))
    # A term split across lines must not slip through.
    full = _mask_allowed(normalize(text.replace("\n", " ")), rules.allowed)
    found_kinds = {f["kind"] for f in findings}
    for rule, sev in [(r, "block") for r in rules.forbidden] + \
                     [(r, "warn") for r in rules.warn]:
        kind = f"{'forbidden' if sev == 'block' else 'warn'}_term:" \
               f"{rule['category']}"
        full_ns = full.replace(" ", "")
        for phrase in rules.allowed:
            full_ns = full_ns.replace(phrase.replace(" ", ""), " ")
        if (rule["norm"] in full
                or rule["norm"].replace(" ", "") in full_ns) \
                and kind not in found_kinds:
            findings.append(_finding(
                sev, kind, source, "across lines",
                "להסיר את הפרט המסומן מהטקסט ולסרוק שוב"))
    return findings


def scan_filename(name, rules, source):
    findings = scan_text(name, rules, source)
    for f in findings:
        f["location"] = "filename"
    return findings


def _scan_blob(blob, rules, source, location):
    text = blob.decode("utf-8", "ignore") + "\n" + \
        blob.decode("latin-1", "ignore")
    out = scan_text(text, rules, source)
    for f in out:
        f["location"] = location
    # De-duplicate the double decode.
    seen, unique = set(), []
    for f in out:
        key = (f["severity"], f["kind"], f["location"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def _has_gps(blob):
    return (b"GPS" in blob or b"\x25\x88" in blob
            or b"\x88\x25" in blob)


def scan_png(data, rules, source):
    findings, pos = [], 8
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if ctype in (b"tEXt", b"iTXt"):
            findings += _scan_blob(chunk, rules, source,
                                   f"PNG {ctype.decode()} metadata")
            findings.append(_finding(
                "warn", "png_text_metadata", source,
                f"PNG {ctype.decode()} chunk",
                "לייצא עותק בלי מטא־דאטה טקסטואלית ולסרוק שוב"))
        elif ctype == b"zTXt":
            try:
                raw = zlib.decompress(chunk.split(b"\x00", 1)[1][1:])
                findings += _scan_blob(raw, rules, source,
                                       "PNG zTXt metadata")
            except Exception:
                findings.append(_finding(
                    "warn", "png_ztxt_unreadable", source, "PNG zTXt chunk",
                    "מטא־דאטה שלא נקראה — לייצא עותק נקי"))
        elif ctype == b"eXIf":
            sev = "block" if _has_gps(chunk) else "warn"
            findings.append(_finding(
                sev, "png_exif" + ("_gps" if sev == "block" else ""),
                source, "PNG eXIf chunk",
                "לייצא עותק בלי EXIF (כולל מיקום) ולסרוק שוב"))
        elif ctype == b"tIME":
            findings.append(_finding(
                "info", "png_time_metadata", source, "PNG tIME chunk",
                "זמן יצירה במטא־דאטה — לשקול ייצוא נקי"))
        if ctype == b"IEND":
            break
        pos += 12 + length
    return findings


def scan_jpeg(data, rules, source):
    findings, pos = [], 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        segment = data[pos + 4:pos + 2 + length]
        if marker == 0xE1 and segment.startswith(b"Exif"):
            sev = "block" if _has_gps(segment) else "warn"
            findings.append(_finding(
                sev, "jpeg_exif" + ("_gps" if sev == "block" else ""),
                source, "JPEG EXIF segment",
                "לייצא עותק בלי EXIF (מכשיר/זמן/מיקום) ולסרוק שוב"))
            findings += _scan_blob(segment, rules, source, "JPEG EXIF")
        elif marker == 0xE1 and b"xmp" in segment[:40].lower():
            findings += _scan_blob(segment, rules, source, "JPEG XMP")
            findings.append(_finding(
                "warn", "jpeg_xmp_metadata", source, "JPEG XMP segment",
                "לייצא עותק בלי XMP ולסרוק שוב"))
        elif marker == 0xFE:
            findings += _scan_blob(segment, rules, source, "JPEG comment")
        if marker == 0xDA:  # start of scan: compressed data follows
            break
        pos += 2 + length
    return findings


def scan_pdf(data, rules, source):
    findings = []
    for key in (b"/Author", b"/Creator", b"/Title", b"/Producer"):
        if key in data:
            findings.append(_finding(
                "warn", "pdf_metadata_field", source,
                f"PDF {key.decode()} field",
                "לייצא PDF עם מטא־דאטה ניטרלית של המותג בלבד"))
    if b"/ObjStm" in data or b"/FlateDecode" in data:
        findings.append(_finding(
            "warn", "pdf_compressed_metadata_unchecked", source,
            "PDF compressed objects",
            "מטא־דאטה דחוסה שלא נקראה — לייצא PDF נקי ולבדוק ידנית"))
    findings += _scan_blob(data, rules, source, "PDF raw content")
    return findings


def scan_file(path, rules, max_bytes=10 * 1024 * 1024, alias=None):
    # The report must never print a sensitive filename: show the name
    # only when the name itself is clean, else a neutral alias.
    name = os.path.basename(path)
    name_findings = scan_filename(name, rules, alias or "[שם קובץ מוסתר]")
    source = alias or (name if not name_findings else "[שם קובץ מוסתר]")
    for f in name_findings:
        f["source"] = source
    findings = name_findings
    if os.path.getsize(path) > max_bytes:
        findings.append(_finding(
            "warn", "file_too_large_unchecked", source, "whole file",
            "קובץ גדול מהמגבלה — לא נבדק; לבדוק ידנית או להגדיל מגבלה"))
        return findings
    with open(path, "rb") as fh:
        data = fh.read()
    ext = os.path.splitext(path)[1].lower()
    if data.startswith(b"\x89PNG"):
        findings += scan_png(data, rules, source)
    elif data.startswith(b"\xff\xd8"):
        findings += scan_jpeg(data, rules, source)
    elif data.startswith(b"%PDF"):
        findings += scan_pdf(data, rules, source)
    elif ext in TEXT_EXTS:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            findings += scan_text(data.decode("utf-16", "replace"),
                                  rules, source)
        elif b"\x00" in data[:4096]:
            # Likely UTF-16 without BOM or binary in a text costume:
            # try UTF-16, and never call it clean either way.
            findings += scan_text(
                data.decode("utf-16-le", "replace"), rules, source)
            findings.append(_finding(
                "warn", "text_encoding_unverified", source, "whole file",
                "קידוד טקסט לא ודאי (ייתכן UTF-16) — לבדוק ידנית"))
        else:
            try:
                findings += scan_text(data.decode("utf-8"), rules, source)
            except UnicodeDecodeError:
                for enc in ("utf-16-le", "utf-16-be"):
                    findings += scan_text(
                        data.decode(enc, "replace"), rules, source)
                findings.append(_finding(
                    "warn", "text_encoding_unverified", source,
                    "whole file",
                    "קובץ טקסט שאינו UTF-8 תקין — לבדוק ידנית"))
    else:
        findings.append(_finding(
            "warn", "unsupported_file_unchecked", source, "whole file",
            "סוג קובץ שלא נבדק — אינו נקי; בדיקה ידנית חובה "
            "(וידאו/אודיו/צילום מסך: צ'קליסט חזותי)"))
    return findings


def scan_dir(root, rules, recursive=True, max_bytes=10 * 1024 * 1024):
    if not os.path.isdir(root):
        raise ValueError("directory to scan does not exist -- check "
                         "stopped, nothing is approved (fail-closed)")
    findings, checked = [], 0
    # Directory names themselves can leak (e.g. in a public repo push).
    root_name = os.path.basename(os.path.normpath(root))
    if root_name:
        for f in scan_filename(root_name, rules, "[שם תיקייה מוסתר]"):
            f["location"] = "directory name"
            findings.append(f)
    for dirpath, dirnames, filenames in os.walk(root):
        kept = []
        for d in dirnames:
            if os.path.islink(os.path.join(dirpath, d)):
                findings.append(_finding(
                    "warn", "symlink_directory_unchecked",
                    "[תיקיית קישור]", "directory",
                    "תיקיית symlink לא נסרקה — אינה נקייה; לבדוק ידנית"))
            elif d in SKIP_DIRS:
                findings.append(_finding(
                    "warn", "skipped_directory_unchecked",
                    "[תיקייה שדולגה]", "directory",
                    "תיקייה שדולגה לא נבדקה — אינה נקייה; לבדוק ידנית"))
            else:
                for f in scan_filename(d, rules, "[שם תיקייה מוסתר]"):
                    f["location"] = "directory name"
                    findings.append(f)
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            if os.path.islink(os.path.join(dirpath, name)):
                findings.append(_finding(
                    "warn", "symlink_file", "[קובץ קישור]", "file",
                    "קובץ symlink — לוודא שהיעד הוא מה שמתפרסם"))
            checked += 1
            findings += scan_file(
                os.path.join(dirpath, name), rules, max_bytes,
                alias=None if not scan_filename(name, rules, "x")
                else f"[שם קובץ מוסתר #{checked}]")
        if not recursive:
            break
    if checked == 0:
        raise ValueError("no files found to scan -- refusing to approve "
                         "an empty scan (fail-closed)")
    return findings, checked


def summarize(findings):
    counts = {"block": 0, "warn": 0, "info": 0}
    for f in findings:
        counts[f["severity"]] += 1
    decision = ("block" if counts["block"] else
                "warn" if counts["warn"] else "pass")
    return decision, counts


DECISION_HE = {
    "block": "⛔ לא לפרסם עדיין — לתקן את החסימות ולסרוק שוב.",
    "warn": "⚠️ לפרסם רק אחרי בדיקה ידנית של האזהרות (כולל צ'קליסט חזותי).",
    "pass": "✅ לא נמצא דבר שהכלי רואה. עדיין חובה צ'קליסט חזותי "
            "(צילום מסך/רקע/קול) — זו אינה הבטחת אנונימיות.",
}
SEV_HE = {"block": "חסימה", "warn": "אזהרה", "info": "מידע"}


def render_text(findings, decision, counts):
    lines = [f"החלטה: {DECISION_HE[decision]}",
             f"ממצאים: חסימה {counts['block']} · אזהרה {counts['warn']} "
             f"· מידע {counts['info']} (הערכים עצמם מוסתרים בכוונה)"]
    for f in findings:
        lines.append(f"[{SEV_HE[f['severity']]}] {f['source']} · "
                     f"{f['location']} · {f['kind']} — {f['fix_he']}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("scan-text", "scan-file", "scan-dir", "scan-stdin"):
        p = sub.add_parser(name)
        p.add_argument("--rules", required=True,
                       help="private rules JSON (outside any public repo)")
        p.add_argument("--format", choices=("text", "json"), default="text")
        p.add_argument("--fail-on", choices=("block", "warn", "never"),
                       default="warn")
        p.add_argument("--max-file-size", type=int, default=10 * 1024 * 1024)
        if name == "scan-text":
            p.add_argument("--text", required=True)
        elif name == "scan-file":
            p.add_argument("paths", nargs="+")
        elif name == "scan-dir":
            p.add_argument("dir")
            p.add_argument("--no-recursive", action="store_true")
    args = parser.parse_args(argv)
    try:
        rules = load_rules(args.rules)
        if args.command == "scan-text":
            findings = scan_text(args.text, rules, "<text>")
        elif args.command == "scan-stdin":
            findings = scan_text(sys.stdin.read(), rules, "<stdin>")
        elif args.command == "scan-file":
            findings = []
            for path in args.paths:
                findings += scan_file(path, rules, args.max_file_size)
        else:
            findings, _ = scan_dir(args.dir, rules,
                                   not args.no_recursive,
                                   args.max_file_size)
    except json.JSONDecodeError:
        print("שגיאה: rules file is not valid JSON -- check stopped",
              file=sys.stderr)
        return 3
    except OSError:
        # Never echo a path: it may itself contain the sensitive term.
        print("שגיאה: could not read a file -- check stopped, "
              "nothing is approved", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"שגיאה: {exc}", file=sys.stderr)
        return 3
    findings = rules.load_warnings + findings
    decision, counts = summarize(findings)
    if args.format == "json":
        print(json.dumps({"decision": decision, "counts": counts,
                          "findings": findings}, ensure_ascii=False,
                         indent=2))
    else:
        print(render_text(findings, decision, counts))
    if decision == "block" and args.fail_on in ("block", "warn"):
        return 2
    if decision == "warn" and args.fail_on == "warn":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
