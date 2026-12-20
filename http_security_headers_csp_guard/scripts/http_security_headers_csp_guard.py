#!/usr/bin/env python3
"""HTTP Security Headers & CSP Guard.

Offline, read-only, stdlib-only release gate over a normalized JSON export
of HTTP response security headers (per site/route). It parses CSP for real
(directive fallback resolution included), HSTS, framing, Referrer-Policy,
Permissions-Policy, COOP/COEP/CORP, Cache-Control, cookie attributes and
information-disclosure headers, then returns a deterministic verdict.

It is NOT a live scanner: it never opens a socket, never resolves DNS and
never fetches a URL. A PASS means "no static failures found in this
export", never "this site is secure".

Exit codes: 0 = clean PASS only; 1 = FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS; 2 = input or usage error (hostile JSON included,
never a traceback).
"""

import argparse
import base64
import binascii
import hashlib
import json
import math
import re
import secrets
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

VERSION = "1.0.1"

# --------------------------------------------------------------------------
# Plausibility caps. Beyond these the input is hostile/broken, not merely
# insecure: clean INPUT_ERROR (exit 2), never a hang or traceback.
# --------------------------------------------------------------------------
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 100
MAX_SITES = 2000
MAX_HEADERS_PER_SITE = 200
MAX_VALUES_PER_HEADER = 50
MAX_HEADER_VALUE_LEN = 16384
HEADER_VALUE_WARN_LEN = 4096
MAX_COOKIES_PER_SITE = 500
MAX_WAIVERS = 500
MAX_ID_LEN = 256
MAX_ORIGIN_LEN = 2048
MAX_STRING_LEN = 1024
MAX_INT = 10 ** 15
FUTURE_SKEW_SECONDS = 300

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}
RISK_WEIGHTS = {"critical": 25, "high": 12, "medium": 5, "low": 2, "info": 0}

SENSITIVITIES = ("public", "authenticated", "admin", "api")
PRODUCTION_ENVIRONMENTS = ("prod", "production")

# --------------------------------------------------------------------------
# Policy defaults and hard floors. Policy (embedded or caller-supplied)
# may tighten these, never weaken them; a weakening attempt is a finding
# and the floor value stays in force.
# --------------------------------------------------------------------------
HARD_HSTS_MIN_MAX_AGE = 15552000          # 180 days
HARD_MAX_EXPORT_AGE_HOURS = 720           # 30 days
HARD_MAX_WAIVER_DAYS = 180
HARD_SESSION_COOKIE_MAX_AGE_DAYS = 90
PRELOAD_MIN_MAX_AGE = 31536000            # 365 days

DEFAULT_POLICY = {
    "expected_environment": None,
    "max_export_age_hours": 72,
    "hsts_min_max_age": HARD_HSTS_MIN_MAX_AGE,
    "hsts_require_include_subdomains": True,
    "require_csp_sensitivities": ["public", "authenticated", "admin"],
    "require_frame_protection_sensitivities": ["authenticated", "admin"],
    "referrer_policy_required_sensitivities": ["authenticated", "admin"],
    "coop_required_sensitivities": ["authenticated", "admin"],
    "coep_required_sensitivities": [],
    "sensitive_cache_mode": "no-store",   # or "private-no-cache"
    "session_cookie_max_age_days": 30,
    "max_waiver_days": 90,
    "permissions_policy_required": False,
    "allow_unsafe_inline_style": False,
    "waivers": [],
}

# Rules that can never be waived (integrity / hard-floor rules).
UNWAIVABLE_RULES = {
    "schema-invalid", "unknown-field", "missing-field", "duplicate-site-id",
    "empty-export", "stale-export", "future-export", "environment-mismatch",
    "policy-weakening", "waiver-invalid", "header-injection",
    "cache-sensitive-public", "cookie-session-insecure",
    "cookie-session-samesite-none", "cors-credentialed-wildcard",
}
# Rules unwaivable only on authenticated/admin sites.
UNWAIVABLE_SENSITIVE_RULES = {"csp-unsafe-eval", "csp-unsafe-inline",
                              "csp-wildcard-script", "csp-scheme-wildcard",
                              "csp-scheme-source",
                              "frame-protection-missing"}

# --------------------------------------------------------------------------
# Rule catalog: id -> (title, remediation, explanation)
# --------------------------------------------------------------------------
RULES = {
    # schema / export integrity
    "schema-invalid": ("Export schema violation",
        "Fix the export to match docs/protocol.md exactly.",
        "A value has the wrong type/shape (booleans are not integers, "
        "present-but-null objects are rejected, enums are closed). "
        "Structurally broken sites are excluded from dependent checks, "
        "which are counted as skipped, never as passed."),
    "unknown-field": ("Unknown field in export",
        "Remove the field or upgrade the exporter; unknown fields are "
        "never silently ignored.",
        "Strict schema: every level has a closed field set so a renamed "
        "or mistyped field cannot quietly disable a check."),
    "missing-field": ("Required field missing",
        "Emit the required field in the export.",
        "Required fields must be present; absence fails closed instead "
        "of being treated as a safe default."),
    "duplicate-site-id": ("Duplicate site id",
        "Give every site/route a unique id.",
        "Duplicate ids make waivers and findings ambiguous; the first "
        "copy is kept and the rest are dropped."),
    "empty-export": ("Export contains no sites",
        "Export at least one site/route; empty proves nothing.",
        "An export with zero valid sites can never earn a clean PASS."),
    "stale-export": ("Export is stale",
        "Re-export headers and re-run the gate.",
        "generated_at is older than policy max_export_age_hours "
        "(hard-capped at 720h). Old headers do not prove current state."),
    "future-export": ("Export timestamp is in the future",
        "Fix the exporter clock; timestamps must be timezone-aware.",
        "generated_at beyond a 5-minute skew allowance indicates a "
        "broken clock or a fabricated export."),
    "environment-mismatch": ("Environment does not match policy pin",
        "Export from the pinned environment, or change the gate policy "
        "deliberately.",
        "Policy expected_environment pins which environment this gate "
        "judges, so staging headers cannot pass a production gate."),
    "policy-weakening": ("Policy tries to weaken a hard floor",
        "Remove the weakening value; tighten instead, or accept the "
        "finding. The floor value stayed in force for this run.",
        "Hard floors (HSTS minimum, export-age cap, waiver-expiry cap, "
        "session-cookie cap, required CSP/frame/referrer/COOP coverage on "
        "authenticated/admin) cannot be lowered by export or caller "
        "policy."),
    "waiver-invalid": ("Waiver is invalid",
        "Fix the waiver: known site+rule, requester != approver, reason, "
        "expiry within the cap and in the future.",
        "Waivers are scoped to one site and one rule, independently "
        "approved, reasoned and expiring. Invalid waivers waive "
        "nothing and are themselves findings. A valid waiver that "
        "matches no finding is stale bookkeeping: reported at info "
        "severity, so the verdict is PASS_WITH_WARNINGS (exit 1) — "
        "never a clean PASS and never PASS_WITH_WAIVERS — because a "
        "dead waiver left in policy could silently cover a future "
        "regression of the same rule."),
    "missing-evidence": ("Critical evidence missing from export",
        "Export the missing evidence so the check can actually run.",
        "A thin export cannot earn a clean PASS: e.g. a Set-Cookie "
        "header with no cookie attributes exported."),
    # header transport hygiene
    "header-injection": ("Control characters / CRLF in header value",
        "Strip CR/LF and control characters at the source; investigate "
        "response-splitting. The raw value is never echoed in reports.",
        "CR/LF or other control characters in a header value are the "
        "signature of HTTP response splitting / header injection."),
    "header-obs-fold": ("Obsolete line folding in header value",
        "Emit the header on one line; obs-fold is rejected or mangled "
        "by modern parsers.",
        "A value starting with SP/HTAB is obsolete folding (RFC 9112); "
        "intermediaries disagree on how to unfold it."),
    "header-name-invalid": ("Invalid header name",
        "Use a valid RFC 9110 token as the header name.",
        "Header names must be tokens; anything else is dropped or "
        "misparsed by servers and intermediaries."),
    "header-value-oversized": ("Oversized header value",
        "Shrink the value; many proxies reject headers over ~4-8 KB.",
        "Very large header values risk truncation (silently dropping "
        "the tail of a CSP) and 431/502 errors at intermediaries."),
    "duplicate-header-case": ("Same header under different cases",
        "Emit each header name once, in one case, with a value list.",
        "Header names are case-insensitive; 'X-Frame-Options' and "
        "'x-frame-options' are one header. Values were merged."),
    "header-empty-values": ("Header present with no values",
        "Emit at least one value or omit the header.",
        "An empty value list is treated as absent, which may not be "
        "what the exporter intended."),
    "duplicate-header-value": ("Single-value header sent more than once",
        "Emit the header exactly once with one value.",
        "Some headers are single-value (Content-Type is the case "
        "reported under this rule; X-Content-Type-Options, "
        "X-Frame-Options and COOP/COEP/CORP report duplicates under "
        "their own rules). A repeated header combines into a "
        "comma-joined value that does not parse as the single token "
        "browsers expect — even when both copies are identical "
        "('nosniff, nosniff' is not 'nosniff') — so the protection "
        "may be ignored entirely. List headers (CSP, "
        "Referrer-Policy, Permissions-Policy, Cache-Control, "
        "Set-Cookie) are exempt: repetition is their grammar."),
    # CSP
    "csp-missing": ("No enforcing Content-Security-Policy",
        "Add an enforcing CSP, starting from default-src 'self' and "
        "tightening per directive.",
        "Report-Only does not enforce. Without CSP, any injected "
        "markup runs with full page privileges. The requirement "
        "applies to scriptable document types — HTML, XHTML, SVG "
        "and XML (image/svg+xml, application/xml, text/xml and "
        "other +xml types can carry script when navigated to) — "
        "not only text/html; only a well-formed non-scriptable "
        "Content-Type (e.g. application/json) downgrades it."),
    "csp-report-only": ("Only Report-Only CSP present",
        "Promote the policy to enforcing once reports are clean.",
        "Content-Security-Policy-Report-Only observes violations but "
        "blocks nothing."),
    "csp-duplicate-directive": ("Duplicate CSP directive",
        "Keep one instance of each directive; merge source lists.",
        "Per spec the first occurrence wins and later ones are ignored "
        "— a permissive second copy does nothing, a strict one does "
        "not protect."),
    "csp-unknown-directive": ("Unknown CSP directive",
        "Remove or correct the directive name; browsers ignore it.",
        "Unknown directives are ignored, so the intended restriction "
        "is not in force."),
    "csp-invalid-source": ("Invalid CSP source expression",
        "Fix the source token; invalid sources are ignored by browsers.",
        "Malformed quoted keywords, hosts or schemes are dropped, "
        "which can silently widen or break the policy."),
    "csp-weak-nonce": ("Weak or malformed CSP nonce/hash",
        "Use a fresh >=128-bit random nonce per response, or a correct "
        "sha256/384/512 hash of the inline block.",
        "Short nonces can be guessed, and so can long but predictable "
        "ones: a cheap entropy heuristic flags all-same-char, very "
        "few distinct characters, a repeating period (in the value "
        "or in its decoded bytes, e.g. base64 of a repeated word), "
        "a dominant character, sequential alphanumeric runs "
        "(including digit/letter wraparound, e.g. 0123456789abc... "
        "or 1234567890123...) and arithmetic-progression decoded "
        "bytes (high severity with "
        "'strict-dynamic', where the nonce is the whole defence). "
        "Malformed hashes never match, so the inline block is "
        "blocked (or unsafe-inline takes over). The heuristic can "
        "only catch blatant patterns; it cannot prove randomness."),
    "csp-unsafe-inline": ("CSP allows unsafe-inline script",
        "Remove 'unsafe-inline' from script sources; use nonces or "
        "hashes with 'strict-dynamic'.",
        "'unsafe-inline' lets any injected inline script execute, "
        "defeating CSP's main XSS defence. It is evaluated for the "
        "effective script-src, script-src-elem and script-src-attr "
        "(explicit elem/attr directives included, inherited ones "
        "deduplicated by source directive). When a nonce/hash is "
        "also present browsers ignore 'unsafe-inline' for script "
        "elements — reported at info level — but nonces/hashes do "
        "not apply to script-src-attr, so 'unsafe-inline' there "
        "(explicit or inherited) still allows inline event "
        "handlers and is critical/high."),
    "csp-unsafe-inline-ignored": ("unsafe-inline present but ignored",
        "Remove 'unsafe-inline' anyway for older browsers.",
        "With a nonce or hash present, modern browsers ignore "
        "'unsafe-inline' for script; legacy browsers do not."),
    "csp-unsafe-inline-style": ("CSP allows unsafe-inline style",
        "Move styles to files or use hashes; inline style enables UI "
        "redress / exfiltration tricks.",
        "'unsafe-inline' in style-src permits injected style elements "
        "and style attributes."),
    "csp-unsafe-eval": ("CSP allows unsafe-eval",
        "Remove 'unsafe-eval'; refactor eval()/new Function() callers. "
        "Use 'wasm-unsafe-eval' if only WebAssembly needs it.",
        "'unsafe-eval' re-opens string-to-code execution, a classic "
        "XSS amplifier."),
    "csp-unsafe-hashes": ("CSP allows unsafe-hashes",
        "Remove 'unsafe-hashes' and inline event handlers.",
        "'unsafe-hashes' permits hashed inline event-handler "
        "attributes, weakening the nonce/hash model."),
    "csp-strict-dynamic": ("strict-dynamic interplay problem",
        "Pair 'strict-dynamic' with a nonce or hash; drop host "
        "allowlists it makes browsers ignore.",
        "With 'strict-dynamic' + nonce/hash, host allowlists are "
        "ignored (info). Without a nonce/hash it can block all "
        "scripts or do nothing, depending on the browser."),
    "csp-wildcard-script": ("Wildcard * in effective script sources",
        "Replace * with explicit origins or nonces.",
        "* in the effective script-src/script-src-elem/"
        "script-src-attr (directly or via fallback) allows script "
        "from any origin. Findings are grouped by the source "
        "directive that supplied the *, listing every effective "
        "directive it poisons, so inheritance is not double-counted."),
    "csp-wildcard": ("Wildcard * in CSP directive",
        "Replace * with explicit origins.",
        "A bare * allows the resource type from any origin; every "
        "effective fetch directive (child/frame/worker/connect/img/"
        "font/media/manifest/prefetch/style and their elem/attr "
        "variants) is checked, grouped by source directive so "
        "fallback inheritance yields one finding at the worst "
        "affected severity, not one per inheriting directive."),
    "csp-wildcard-host": ("Broad wildcard host source",
        "Narrow *.example.com to the exact hosts needed.",
        "Wildcard host sources trust every subdomain, including "
        "forgotten or takeover-prone ones; *.com-style sources trust "
        "effectively everyone."),
    "csp-scheme-source": ("Dangerous scheme source in CSP",
        "Remove data:/blob:/filesystem:/mediastream: from script-like "
        "directives; name explicit origins instead.",
        "Opaque scheme sources (data:/blob:/filesystem:/mediastream:) "
        "bypass origin allowlists: critical in effective script "
        "sources (elem/attr included), high in object-src/base-uri/"
        "form-action, medium in style/worker/frame/child data:, low "
        "in connect-src, info for blob: workers. data:/blob: in "
        "img-src/font-src/media-src (and mediastream: in media-src) "
        "are standard practice and not flagged. Host sources with a "
        "non-http(s) scheme (ftp://, file://, ...) in script-like "
        "directives are flagged here too. Grouped by source "
        "directive like csp-scheme-wildcard."),
    "csp-scheme-wildcard": ("Bare scheme source is a wildcard in CSP",
        "Replace the bare scheme (https:, ws:, ftp:, ...) or "
        "scheme-wildcard host (https://*, wss://*) with explicit "
        "origins or 'self'.",
        "A bare scheme source such as https: — and equally the "
        "host form https://* or wss://* — matches EVERY origin "
        "using that scheme; it is a wildcard, not a restriction. "
        "Severity follows the effective directive, comparable to *: "
        "critical for script-src/-elem/-attr, critical/high for "
        "frame-ancestors, high for form-action/base-uri/object-src/"
        "worker-src/frame-src, medium for connect-src (https:/ws:/"
        "wss: there means any endpoint, an exfiltration channel), "
        "child-src and style-src/-elem/-attr, low for img/font/"
        "media/manifest/prefetch. Non-http(s) schemes (ftp:, "
        "chrome-extension:, ...) in script sources are critical. "
        "Scheme sources in default-src propagate through fallback; "
        "the finding is attributed once to the source directive "
        "and lists the effective directives affected, at the worst "
        "affected severity. Opaque schemes (data:/blob:/filesystem:/"
        "mediastream:) are csp-scheme-source instead."),
    "csp-http-source": ("Plain-http source on an https origin",
        "Use https: sources (or bare hosts, which inherit https) and "
        "add upgrade-insecure-requests.",
        "http: sources on an https page allow network attackers to "
        "supply the resource (mixed-content downgrade)."),
    "csp-no-upgrade-insecure": ("http sources without upgrade-insecure-requests",
        "Add upgrade-insecure-requests or fix the http: sources.",
        "upgrade-insecure-requests rewrites http subresource URLs to "
        "https before fetching."),
    "csp-object-src": ("object-src is not 'none'",
        "Set object-src 'none' unless plugins/embeds are truly needed.",
        "object-src controls <object>/<embed>/<applet>; anything but "
        "'none' (via fallback too) leaves a legacy plugin surface."),
    "csp-base-uri": ("base-uri missing or too broad",
        "Set base-uri 'self' or 'none'.",
        "Without base-uri, injected <base> tags can retarget every "
        "relative URL on the page. base-uri does not fall back to "
        "default-src."),
    "csp-frame-ancestors": ("frame-ancestors missing or too broad",
        "Set frame-ancestors 'none' or 'self' (or explicit embedders).",
        "frame-ancestors is the modern clickjacking defence and does "
        "not fall back to default-src."),
    "csp-form-action": ("form-action missing or too broad",
        "Set form-action 'self' (plus explicit payment/IdP origins).",
        "Without form-action, injected forms can post credentials to "
        "any origin. form-action does not fall back to default-src."),
    "csp-none-combined": ("'none' combined with other sources",
        "Use 'none' alone, or drop it and list the real sources.",
        "Per spec 'none' alongside other sources is ignored — the "
        "directive is more permissive than it looks."),
    "csp-sandbox": ("Dangerous or invalid sandbox tokens",
        "Never combine allow-scripts with allow-same-origin; remove "
        "unknown tokens.",
        "allow-scripts + allow-same-origin lets framed content remove "
        "its own sandbox. Unknown tokens are ignored."),
    "csp-reporting": ("CSP reporting misconfigured",
        "Define the report-to group in Reporting-Endpoints; replace "
        "deprecated report-uri with report-to.",
        "report-to naming an undefined group sends reports nowhere; "
        "report-uri alone is deprecated."),
    "csp-no-default-src": ("No default-src directive",
        "Add default-src 'self' (or 'none') as the fallback floor.",
        "Fetch directives without their own entry fall back to "
        "default-src; without it they are unrestricted."),
    "csp-trusted-types": ("trusted-types allows any policy name",
        "Name the exact Trusted Types policies the page creates "
        "instead of *.",
        "trusted-types * lets any script create a Trusted Types "
        "policy under any name, so require-trusted-types-for "
        "'script' stops guaranteeing that DOM XSS sinks only "
        "receive values from reviewed policies. Info level: the "
        "directive is valid, the allowlist is simply unreviewed. "
        "Named policies, like named host sources, are trusted "
        "as-is — this tool does not judge their implementations."),
    "csp-multiple-policies": ("Multiple CSP headers (intersection)",
        "Prefer one policy; remember browsers enforce the "
        "intersection, so a permissive second policy relaxes nothing.",
        "Each enforced policy was evaluated separately and findings "
        "unioned; the effective policy is the intersection."),
    # HSTS
    "hsts-missing": ("Strict-Transport-Security missing",
        "Add Strict-Transport-Security: max-age=31536000; "
        "includeSubDomains on https responses.",
        "Without HSTS, first visits and downgrade attacks can force "
        "plain http."),
    "hsts-invalid": ("Malformed Strict-Transport-Security",
        "Emit exactly: max-age=<seconds>[; includeSubDomains][; preload].",
        "RFC 6797 grammar is enforced strictly, as browsers do: "
        "max-age must be an unquoted delta-seconds with no spaces "
        "around '=' (quoted max-age=\"31536000\" and max-age = 31536000 "
        "are rejected and do not certify the policy), and "
        "includeSubDomains/preload take no value "
        "(includeSubDomains=false does not count as present). "
        "Ordinary whitespace around ';' separators is fine. "
        "Non-numeric, negative or duplicated max-age also makes "
        "browsers ignore or misread the policy; max-age=0 deletes "
        "it."),
    "hsts-max-age-low": ("HSTS max-age below floor",
        "Raise max-age to at least the policy floor (hard floor "
        "15552000 = 180 days).",
        "Short max-age lets the policy lapse between visits."),
    "hsts-no-include-subdomains": ("HSTS without includeSubDomains",
        "Add includeSubDomains once every subdomain serves https.",
        "Without it, subdomains can still be downgraded and can set "
        "cookies for the parent."),
    "hsts-preload-invalid": ("preload directive without preload requirements",
        "Preload requires max-age>=31536000 and includeSubDomains; "
        "remove preload or meet the requirements.",
        "An invalid preload directive signals intent the browser "
        "preload list will reject."),
    "hsts-over-http": ("HSTS sent over http (ignored)",
        "Serve HSTS only over https; redirect http to https.",
        "Browsers ignore Strict-Transport-Security received over "
        "plain http, by design."),
    "hsts-multiple": ("Multiple HSTS headers",
        "Emit one Strict-Transport-Security header.",
        "Browsers process only the first HSTS header; later ones are "
        "ignored, so the effective policy may not be the intended one."),
    # framing / referrer / permissions / cross-origin isolation
    "frame-protection-missing": ("No clickjacking protection",
        "Add CSP frame-ancestors 'none'/'self' and/or X-Frame-Options: "
        "DENY/SAMEORIGIN.",
        "Authenticated/admin pages without frame protection can be "
        "framed for clickjacking."),
    "xfo-invalid": ("Invalid or obsolete X-Frame-Options",
        "Use DENY or SAMEORIGIN; ALLOW-FROM is obsolete — use CSP "
        "frame-ancestors for named embedders.",
        "Invalid values are ignored by browsers, leaving the page "
        "framable. The header is single-value: sending it twice — "
        "conflicting or identical ('DENY, DENY' combined) — does "
        "not parse as one token and is not counted as frame "
        "protection."),
    "xfo-conflict": ("X-Frame-Options conflicts with frame-ancestors",
        "Align XFO and frame-ancestors; modern browsers follow "
        "frame-ancestors.",
        "When both are present and disagree, the CSP directive wins "
        "in modern browsers — the stricter-looking XFO may be moot."),
    "referrer-policy-missing": ("Referrer-Policy missing",
        "Set Referrer-Policy: strict-origin-when-cross-origin (or "
        "stricter).",
        "Without it, full URLs (with tokens in paths/queries) can "
        "leak to third parties via Referer."),
    "referrer-policy-unsafe": ("Referrer-Policy leaks URLs",
        "Use strict-origin-when-cross-origin, same-origin or "
        "no-referrer.",
        "unsafe-url always sends the full URL; "
        "no-referrer-when-downgrade / origin-when-cross-origin leak "
        "more than modern defaults. The last valid token in the list "
        "wins."),
    "referrer-policy-invalid": ("Invalid Referrer-Policy token",
        "Remove unknown tokens; browsers skip them and use the last "
        "valid one.",
        "Unknown tokens are ignored, so the effective policy is the "
        "last valid token, not necessarily the one you meant."),
    "permissions-policy-missing": ("Permissions-Policy missing",
        "Add a restrictive Permissions-Policy disabling unused "
        "powerful features.",
        "Without it, embedded frames may inherit powerful features "
        "(camera, geolocation, payment...) by default."),
    "permissions-policy-malformed": ("Permissions-Policy malformed",
        "Fix syntax: feature=(self \"https://origin\") or feature=* "
        "or feature=(). Malformed policies are ignored wholesale.",
        "A syntax error makes browsers drop the entire header, so "
        "this fails closed."),
    "permissions-policy-grant": ("Powerful feature granted too broadly",
        "Restrict sensitive features to self or named origins; never "
        "*.",
        "Granting camera/microphone/geolocation/payment/usb/etc. to * "
        "or cross-origin frames hands powerful capabilities to "
        "embedded third parties."),
    "permissions-policy-unknown-feature": ("Unknown Permissions-Policy feature",
        "Remove or correct the feature name.",
        "Unknown features are ignored; the intended restriction is "
        "not in force."),
    "feature-policy-legacy": ("Legacy Feature-Policy header",
        "Migrate to Permissions-Policy syntax.",
        "Feature-Policy is the deprecated predecessor; support is "
        "inconsistent."),
    "coop-invalid": ("Invalid or weak Cross-Origin-Opener-Policy",
        "Use same-origin (or same-origin-allow-popups if popups must "
        "communicate).",
        "COOP isolates the browsing-context group against cross-origin "
        "window attacks (Spectre-class, tabnabbing). unsafe-none on "
        "an authenticated/admin site is at least medium. COOP is "
        "single-value: duplicate headers (conflicting or identical) "
        "combine into an unparseable value and isolate nothing."),
    "coop-missing": ("Cross-Origin-Opener-Policy missing",
        "Add Cross-Origin-Opener-Policy: same-origin.",
        "Policy requires COOP for this sensitivity (authenticated+"
        "admin coverage is a hard floor policy cannot remove); "
        "without it the page shares a browsing-context group with "
        "openers, exactly like unsafe-none."),
    "coep-invalid": ("Invalid Cross-Origin-Embedder-Policy",
        "Use require-corp or credentialless, or omit the header.",
        "Invalid COEP values are ignored, so cross-origin isolation "
        "is not achieved. COEP is single-value: duplicate headers "
        "(conflicting or identical) combine into an unparseable "
        "value and isolate nothing."),
    "coep-missing": ("Cross-Origin-Embedder-Policy missing",
        "Add Cross-Origin-Embedder-Policy: require-corp (with CORP on "
        "subresources).",
        "Policy requires COEP for this sensitivity (e.g. for "
        "SharedArrayBuffer / cross-origin isolation)."),
    "corp-invalid": ("Invalid or weak Cross-Origin-Resource-Policy",
        "Use same-origin or same-site on sensitive responses.",
        "CORP cross-origin lets any site embed the resource; invalid "
        "values are ignored. CORP is single-value: duplicate "
        "headers (conflicting or identical) combine into an "
        "unparseable value and restrict nothing."),
    "cross-origin-isolation": ("COOP/COEP combination is inconsistent",
        "For cross-origin isolation pair COOP same-origin with COEP "
        "require-corp/credentialless.",
        "One half of the isolation pair without the other does not "
        "isolate, but may still break embeds."),
    # cache
    "cache-sensitive-public": ("Sensitive response is publicly cacheable",
        "Send Cache-Control: no-store on authenticated/admin/session "
        "responses; purge shared caches.",
        "public / s-maxage / max-age on a sensitive response lets "
        "shared caches store and replay private data. Set-Cookie "
        "plus public caching is the classic account-leak combo."),
    "cache-sensitive-weak": ("Sensitive response cache policy too weak",
        "Send Cache-Control: no-store (or private + no-cache if "
        "policy allows).",
        "no-cache/private alone still permit storage; only no-store "
        "forbids retaining the response."),
    "cache-control-invalid": ("Malformed Cache-Control",
        "Fix directive values (max-age/s-maxage must be unquoted "
        "non-negative integers; no-store/public/immutable take no "
        "argument).",
        "Malformed directives are ignored by caches, which may then "
        "apply heuristic caching. A protective directive with a "
        "bogus argument (no-store=foo) does not count as "
        "protection; a dangerous one (public=foo) still counts as "
        "danger. Field-selective private=\"...\"/no-cache=\"...\" "
        "protect only the named fields, not the whole response, "
        "and do not satisfy the sensitive-response requirement. "
        "Conflicting duplicate directives are flagged; identical "
        "duplicates are harmless list repetition."),
    "cache-legacy": ("Legacy cache headers only",
        "Use Cache-Control; Pragma/Expires are HTTP/1.0 fallbacks.",
        "Pragma: no-cache / Expires without Cache-Control is "
        "inconsistently honoured."),
    # cookies
    "cookie-session-insecure": ("Session cookie missing Secure/HttpOnly",
        "Set Secure and HttpOnly on every session cookie.",
        "Without Secure the session id travels over http; without "
        "HttpOnly any XSS can exfiltrate it."),
    "cookie-session-samesite-none": ("Session cookie SameSite=None",
        "Use SameSite=Lax or Strict for session cookies.",
        "SameSite=None sends the session cookie on cross-site "
        "requests, removing CSRF defence-in-depth."),
    "cookie-samesite-none-insecure": ("SameSite=None without Secure",
        "Add Secure, or use Lax/Strict.",
        "Browsers reject SameSite=None cookies without Secure."),
    "cookie-samesite-missing": ("Cookie without SameSite",
        "Set SameSite=Lax (or Strict for session cookies).",
        "Relying on browser defaults (Lax in modern Chrome) leaves "
        "older/other browsers unprotected."),
    "cookie-samesite-invalid": ("Invalid SameSite value",
        "Use Lax, Strict or None.",
        "Invalid SameSite values are treated as absent by browsers."),
    "cookie-prefix-violation": ("__Host-/__Secure- prefix requirements violated",
        "__Host- requires Secure, Path=/ and no Domain; __Secure- "
        "requires Secure.",
        "Browsers reject prefix cookies that break the rules, and "
        "the prefix is the guarantee against subdomain cookie "
        "injection."),
    "cookie-partitioned-invalid": ("Partitioned cookie without Secure+SameSite=None",
        "Partitioned (CHIPS) cookies require Secure and SameSite=None.",
        "Browsers reject partitioned cookies that do not meet the "
        "CHIPS requirements."),
    "cookie-domain-broad": ("Cookie Domain broader than origin host",
        "Omit Domain (host-only cookie) unless subdomains truly need "
        "to share it.",
        "A parent-domain cookie is sent to every subdomain and can "
        "be overwritten by any of them (cookie tossing)."),
    "cookie-domain-invalid": ("Cookie Domain does not match origin / is a public suffix",
        "Set Domain to the origin host or a parent of it, never a "
        "public suffix.",
        "Browsers reject cookies for unrelated domains and for "
        "public suffixes; a mismatch means the export or the app is "
        "wrong."),
    "cookie-duplicate-name": ("Duplicate cookie name (shadowing)",
        "Use one cookie per name, or rename; duplicates with "
        "different Path/Domain shadow each other.",
        "Servers often read the first cookie of a name while the app "
        "set the second — a classic session-fixation/shadowing gap."),
    "cookie-max-age": ("Cookie lifetime too long",
        "Shorten session cookie max-age to the policy cap.",
        "Long-lived session cookies widen the theft window; browsers "
        "cap cookie lifetime at 400 days regardless."),
    "cookie-attributes-weak": ("Cookie attributes weak for its role",
        "Add Secure (https) and HttpOnly where the value is not "
        "needed by scripts.",
        "Cookies whose names suggest auth/session/token material get "
        "session-grade scrutiny even if not flagged session_cookie."),
    "cookie-path-invalid": ("Cookie Path invalid",
        "Path must start with '/'; use '/' unless scoping is intended.",
        "A Path not starting with '/' is replaced by the default-path "
        "by browsers."),
    # disclosure / misc headers
    "info-disclosure": ("Version disclosure header",
        "Remove or genericise Server / X-Powered-By / version "
        "headers.",
        "Exact product/version banners help attackers pick exploits; "
        "generic values are info-level only."),
    "xcto-missing": ("X-Content-Type-Options missing or invalid",
        "Send exactly one X-Content-Type-Options: nosniff.",
        "Without nosniff, browsers may MIME-sniff responses into "
        "executable content types. The header is single-value and "
        "browsers compare the combined header-list value against "
        "'nosniff': conflicting duplicates ('nosniff' + garbage) "
        "and even identical duplicates (combined 'nosniff, "
        "nosniff') are not equal to 'nosniff', so sniffing "
        "protection is off and both are flagged at medium."),
    "xss-protection-legacy": ("X-XSS-Protection legacy value",
        "Remove the header or set it to 0; rely on CSP.",
        "The legacy XSS auditor is deprecated and its blocking mode "
        "introduced vulnerabilities of its own."),
    "deprecated-header": ("Deprecated security header present",
        "Remove Expect-CT / Public-Key-Pins; use CT logs and HSTS.",
        "Expect-CT and HPKP are deprecated/removed; HPKP in "
        "particular can lock users out."),
    "cors-credentialed-wildcard": ("CORS wildcard with credentials",
        "Reflect an explicit allowlisted origin instead of * when "
        "credentials are allowed.",
        "Access-Control-Allow-Origin: * with "
        "Access-Control-Allow-Credentials: true is rejected by "
        "browsers and signals a dangerous CORS intent."),
    "cors-wildcard-sensitive": ("CORS wildcard on sensitive route",
        "Restrict Access-Control-Allow-Origin to named origins on "
        "authenticated/admin/api routes.",
        "* lets any website read responses (without credentials); on "
        "sensitive routes that is rarely intended."),
    "cors-invalid": ("Invalid CORS allow-origin",
        "Emit exactly one explicit origin (or * without credentials); "
        "never reflect 'null'.",
        "Multiple ACAO values are rejected by browsers; 'null' trusts "
        "every sandboxed iframe/file origin."),
    "cors-vary-missing": ("CORS response without Vary: Origin",
        "Add Vary: Origin so caches do not replay CORS decisions "
        "across origins.",
        "Without Vary, a shared cache can serve one origin's CORS "
        "response to another."),
}

REMEDIATION = {rule: spec[1] for rule, spec in RULES.items()}

# --------------------------------------------------------------------------
# Input loading: hostile JSON is a clean INPUT_ERROR, never a traceback.
# --------------------------------------------------------------------------
class InputError(Exception):
    pass


def _check_depth(text):
    depth = 0
    in_str = False
    escaped = False
    for ch in text:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise InputError("JSON nesting exceeds %d levels" % MAX_DEPTH)
        elif ch in "]}":
            depth -= 1


def _reject_constant(value):
    raise InputError("non-finite JSON constant %s is not allowed" % value)


def _parse_int(text):
    if len(text.lstrip("-")) > 19:
        raise InputError("integer magnitude beyond plausibility cap")
    value = int(text)
    if abs(value) > MAX_INT:
        raise InputError("integer magnitude beyond plausibility cap")
    return value


def _parse_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise InputError("non-finite number is not allowed")
    return value


def _no_dup_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError("duplicate JSON object key")
        obj[key] = value
    return obj


def _check_surrogates(node):
    if isinstance(node, str):
        for ch in node:
            if 0xD800 <= ord(ch) <= 0xDFFF:
                raise InputError("lone surrogate in JSON string")
    elif isinstance(node, dict):
        for key, value in node.items():
            _check_surrogates(key)
            _check_surrogates(value)
    elif isinstance(node, list):
        for value in node:
            _check_surrogates(value)


def load_json_bytes(raw, label):
    if len(raw) > MAX_FILE_BYTES:
        raise InputError("%s exceeds %d bytes" % (label, MAX_FILE_BYTES))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("%s is not valid UTF-8" % label)
    _check_depth(text)
    try:
        data = json.loads(text, object_pairs_hook=_no_dup_keys,
                          parse_constant=_reject_constant,
                          parse_int=_parse_int, parse_float=_parse_float)
    except InputError:
        raise
    except (ValueError, RecursionError, MemoryError):
        raise InputError("%s is not valid JSON" % label)
    _check_surrogates(data)
    return data


def load_json_file(path, label):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise InputError("cannot read %s file" % label)
    return load_json_bytes(raw, label)


def parse_time(value):
    """Timezone-aware ISO-8601 -> aware datetime, else None.

    Date-only and naive values are rejected (never assumed UTC). A bare
    date is accepted only where the caller explicitly allows it
    (waiver expiry), via parse_time_or_date.
    """
    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    if "T" not in text and " " not in text:
        return None
    candidate = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    if not (2000 <= dt.year <= 2100):
        return None
    return dt.astimezone(timezone.utc)


def parse_time_or_date(value):
    dt = parse_time(value)
    if dt is not None:
        return dt
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        try:
            dt = datetime.strptime(value.strip(), "%Y-%m-%d")
        except ValueError:
            return None
        if 2000 <= dt.year <= 2100:
            return dt.replace(tzinfo=timezone.utc)
    return None


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


# --------------------------------------------------------------------------
# Policy validation + effective policy with hard floors.
# Type/shape errors in policy are INPUT_ERROR (the gate operator wrote
# it); weakening *values* are findings and the floor stays in force.
# --------------------------------------------------------------------------
_POLICY_INT_FIELDS = ("max_export_age_hours", "hsts_min_max_age",
                      "session_cookie_max_age_days", "max_waiver_days")
_POLICY_BOOL_FIELDS = ("hsts_require_include_subdomains",
                       "permissions_policy_required",
                       "allow_unsafe_inline_style")
_POLICY_LIST_FIELDS = ("require_csp_sensitivities",
                       "require_frame_protection_sensitivities",
                       "referrer_policy_required_sensitivities",
                       "coop_required_sensitivities",
                       "coep_required_sensitivities")


def validate_policy(raw, label="policy"):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InputError("%s must be a JSON object" % label)
    known = set(DEFAULT_POLICY)
    for key in raw:
        if key not in known:
            raise InputError("%s has unknown field" % label)
    out = {}
    for key, value in raw.items():
        if key in _POLICY_INT_FIELDS:
            if not is_int(value) or value < 0 or value > MAX_INT:
                raise InputError("%s.%s must be a non-negative integer"
                                 % (label, key))
            out[key] = value
        elif key in _POLICY_BOOL_FIELDS:
            if not isinstance(value, bool):
                raise InputError("%s.%s must be a boolean" % (label, key))
            out[key] = value
        elif key in _POLICY_LIST_FIELDS:
            if (not isinstance(value, list) or len(value) > len(SENSITIVITIES)
                    or any(v not in SENSITIVITIES for v in value)
                    or len(set(value)) != len(value)):
                raise InputError(
                    "%s.%s must be a list of sensitivities" % (label, key))
            out[key] = list(value)
        elif key == "expected_environment":
            if value is not None and (not isinstance(value, str)
                                      or not value
                                      or len(value) > MAX_STRING_LEN):
                raise InputError("%s.expected_environment must be a string "
                                 "or null" % label)
            out[key] = value
        elif key == "sensitive_cache_mode":
            if value not in ("no-store", "private-no-cache"):
                raise InputError("%s.sensitive_cache_mode must be "
                                 "'no-store' or 'private-no-cache'" % label)
            out[key] = value
        elif key == "waivers":
            if not isinstance(value, list) or len(value) > MAX_WAIVERS:
                raise InputError("%s.waivers must be a list" % label)
            out[key] = value
    return out


class Auditor:
    """Collects findings, honest check denominators and sensitive strings
    (for structural masking)."""

    def __init__(self):
        self.findings = []
        self._seen = set()
        self.checks_run = 0
        self.skipped = []          # {check, site, reason}
        self.sensitive = set()     # strings masked in --masked reports
        self.site_sensitivity = {}

    def add(self, rule, severity, site, message, evidence=""):
        key = (rule, severity, site, message, evidence)
        if key in self._seen:
            return
        self._seen.add(key)
        self.findings.append({
            "rule": rule,
            "severity": severity,
            "site": site,
            "message": message,
            "evidence": evidence[:300],
            "remediation": REMEDIATION.get(rule, ""),
        })

    def check(self, name, site=None):
        self.checks_run += 1

    def skip(self, name, site, reason):
        self.skipped.append({"check": name, "site": site, "reason": reason})


def effective_policy(merged, aud):
    """Apply hard floors to the merged policy; weakening = finding."""
    pol = dict(DEFAULT_POLICY)
    pol.update(merged)

    def weaken(field, floor_desc):
        aud.add("policy-weakening", "high", None,
                "policy field %s tries to weaken a hard floor (%s); "
                "the floor value stayed in force" % (field, floor_desc),
                evidence=field)

    if pol["hsts_min_max_age"] < HARD_HSTS_MIN_MAX_AGE:
        weaken("hsts_min_max_age", ">= %d" % HARD_HSTS_MIN_MAX_AGE)
        pol["hsts_min_max_age"] = HARD_HSTS_MIN_MAX_AGE
    if pol["max_export_age_hours"] > HARD_MAX_EXPORT_AGE_HOURS:
        weaken("max_export_age_hours", "<= %d" % HARD_MAX_EXPORT_AGE_HOURS)
        pol["max_export_age_hours"] = HARD_MAX_EXPORT_AGE_HOURS
    if pol["max_export_age_hours"] == 0:
        weaken("max_export_age_hours", ">= 1")
        pol["max_export_age_hours"] = 1
    if pol["max_waiver_days"] > HARD_MAX_WAIVER_DAYS:
        weaken("max_waiver_days", "<= %d" % HARD_MAX_WAIVER_DAYS)
        pol["max_waiver_days"] = HARD_MAX_WAIVER_DAYS
    if pol["session_cookie_max_age_days"] > HARD_SESSION_COOKIE_MAX_AGE_DAYS:
        weaken("session_cookie_max_age_days",
               "<= %d" % HARD_SESSION_COOKIE_MAX_AGE_DAYS)
        pol["session_cookie_max_age_days"] = HARD_SESSION_COOKIE_MAX_AGE_DAYS
    if pol["hsts_require_include_subdomains"] is False:
        weaken("hsts_require_include_subdomains", "must stay true")
        pol["hsts_require_include_subdomains"] = True
    for field in ("require_csp_sensitivities",
                  "require_frame_protection_sensitivities",
                  "referrer_policy_required_sensitivities",
                  "coop_required_sensitivities"):
        missing = {"authenticated", "admin"} - set(pol[field])
        if missing:
            weaken(field, "authenticated+admin coverage is a hard floor")
            pol[field] = sorted(set(pol[field]) | {"authenticated", "admin"},
                                key=SENSITIVITIES.index)
    return pol

# --------------------------------------------------------------------------
# Schema validation. Semantic violations are findings (fail closed);
# only hostile magnitudes/counts are INPUT_ERROR.
# --------------------------------------------------------------------------
TOP_FIELDS = {"schema_version", "generated_at", "environment", "sites",
              "policy"}
SITE_FIELDS = {"id", "origin", "sensitivity", "headers", "cookies"}
COOKIE_FIELDS = {"name", "secure", "http_only", "same_site", "domain",
                 "path", "max_age_seconds", "partitioned", "session_cookie"}
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
COOKIE_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def _unknown_fields(aud, obj, allowed, site, where):
    for key in sorted(obj):
        if key not in allowed:
            aud.sensitive.add(key)
            aud.add("unknown-field", "high", site,
                    "unknown field in %s" % where, evidence=key[:80])


def _validate_cookie(aud, raw, site_id):
    if not isinstance(raw, dict):
        aud.add("schema-invalid", "high", site_id,
                "cookie entry is not an object")
        return None
    _unknown_fields(aud, raw, COOKIE_FIELDS, site_id, "cookie")
    ok = True
    for field in ("name", "secure", "http_only", "session_cookie"):
        if field not in raw:
            aud.add("missing-field", "high", site_id,
                    "cookie missing required field", evidence=field)
            ok = False
    name = raw.get("name")
    if not isinstance(name, str) or not name or len(name) > MAX_ID_LEN \
            or not COOKIE_NAME_RE.match(name):
        aud.add("schema-invalid", "high", site_id,
                "cookie name is not a valid token")
        return None
    aud.sensitive.add(name)
    cookie = {"name": name}
    for field in ("secure", "http_only", "session_cookie", "partitioned"):
        value = raw.get(field, False if field == "partitioned" else None)
        if not isinstance(value, bool):
            aud.add("schema-invalid", "high", site_id,
                    "cookie field must be a boolean", evidence=field)
            ok = False
            value = False
        cookie[field] = value
    for field in ("same_site", "domain", "path"):
        value = raw.get(field)
        if value is not None and (not isinstance(value, str)
                                  or len(value) > MAX_STRING_LEN):
            aud.add("schema-invalid", "high", site_id,
                    "cookie field must be a string or null", evidence=field)
            ok = False
            value = None
        cookie[field] = value
    if cookie["domain"]:
        aud.sensitive.add(cookie["domain"])
        aud.sensitive.add(cookie["domain"].lstrip("."))
    max_age = raw.get("max_age_seconds")
    if max_age is not None and not is_int(max_age):
        aud.add("schema-invalid", "high", site_id,
                "cookie max_age_seconds must be an integer or null",
                evidence="max_age_seconds")
        ok = False
        max_age = None
    cookie["max_age_seconds"] = max_age
    return cookie if ok else None


def _normalize_headers(aud, raw_headers, site_id):
    """Case-fold names, merge duplicates, flag transport hygiene issues.
    Returns {lowercase_name: [stripped values]}."""
    headers = {}
    seen_case = {}
    if not isinstance(raw_headers, dict):
        aud.add("schema-invalid", "high", site_id,
                "headers must be an object of name -> [values]")
        return headers
    if len(raw_headers) > MAX_HEADERS_PER_SITE:
        raise InputError("too many headers for one site")
    for name, values in raw_headers.items():
        if not isinstance(name, str) or not HEADER_NAME_RE.match(name):
            aud.add("header-name-invalid", "medium", site_id,
                    "header name is not a valid token (length %d)"
                    % (len(name) if isinstance(name, str) else 0))
            continue
        lower = name.lower()
        if lower in seen_case and seen_case[lower] != name:
            aud.add("duplicate-header-case", "low", site_id,
                    "header supplied under multiple cases; values merged",
                    evidence=lower)
        seen_case.setdefault(lower, name)
        if isinstance(values, str):
            aud.add("schema-invalid", "high", site_id,
                    "header values must be a list of strings",
                    evidence=lower)
            values = [values]
        if not isinstance(values, list):
            aud.add("schema-invalid", "high", site_id,
                    "header values must be a list of strings",
                    evidence=lower)
            continue
        if len(values) > MAX_VALUES_PER_HEADER:
            raise InputError("too many values for one header")
        if not values:
            aud.add("header-empty-values", "low", site_id,
                    "header present with an empty value list",
                    evidence=lower)
            continue
        cleaned = []
        for value in values:
            if not isinstance(value, str):
                aud.add("schema-invalid", "high", site_id,
                        "header value is not a string", evidence=lower)
                continue
            if len(value) > MAX_HEADER_VALUE_LEN:
                raise InputError("header value beyond plausibility cap")
            if any((ord(c) < 32 and c != "\t") or ord(c) == 127
                   for c in value):
                # Never echo the raw value: it is the attack payload.
                aud.add("header-injection", "critical", site_id,
                        "header value contains CR/LF or control "
                        "characters (response splitting)",
                        evidence="%s (length %d)" % (lower, len(value)))
                continue
            if value[:1] in (" ", "\t"):
                aud.add("header-obs-fold", "high", site_id,
                        "header value starts with whitespace "
                        "(obsolete folding)", evidence=lower)
            if len(value) > HEADER_VALUE_WARN_LEN:
                aud.add("header-value-oversized", "medium", site_id,
                        "header value is %d chars" % len(value),
                        evidence=lower)
            cleaned.append(value.strip(" \t"))
        if cleaned:
            headers.setdefault(lower, []).extend(cleaned)
    return headers


def validate_export(aud, export):
    """Returns (meta, [site, ...]) with normalized sites."""
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    if "schema_version" in export and not (
            is_int(export["schema_version"])
            and export["schema_version"] == 1):
        # Exact int type: True == 1 and 1.0 == 1 in Python, but a
        # boolean/float schema_version is a broken exporter, not v1.
        raise InputError("unsupported schema_version")
    _unknown_fields(aud, export, TOP_FIELDS, None, "export")

    meta = {"generated_at": None, "generated_at_raw": None,
            "environment": None}
    if "generated_at" not in export:
        aud.add("missing-field", "high", None,
                "export missing required field", evidence="generated_at")
    else:
        meta["generated_at_raw"] = export["generated_at"]
        meta["generated_at"] = parse_time(export["generated_at"])
        if meta["generated_at"] is None:
            aud.add("schema-invalid", "high", None,
                    "generated_at must be timezone-aware ISO-8601",
                    evidence="generated_at")
    if "environment" not in export:
        aud.add("missing-field", "high", None,
                "export missing required field", evidence="environment")
    elif not isinstance(export["environment"], str) \
            or not export["environment"] \
            or len(export["environment"]) > MAX_STRING_LEN:
        aud.add("schema-invalid", "high", None,
                "environment must be a non-empty string",
                evidence="environment")
    else:
        meta["environment"] = export["environment"]

    raw_sites = export.get("sites")
    if "sites" not in export:
        aud.add("missing-field", "high", None,
                "export missing required field", evidence="sites")
        raw_sites = []
    if not isinstance(raw_sites, list):
        aud.add("schema-invalid", "high", None,
                "sites must be a list", evidence="sites")
        raw_sites = []
    if len(raw_sites) > MAX_SITES:
        raise InputError("too many sites")

    sites = []
    seen_ids = set()
    for raw in raw_sites:
        if not isinstance(raw, dict):
            aud.add("schema-invalid", "high", None,
                    "site entry is not an object")
            continue
        site_id = raw.get("id")
        label = site_id if isinstance(site_id, str) and site_id else None
        _unknown_fields(aud, raw, SITE_FIELDS, label, "site")
        for field in ("id", "origin", "sensitivity", "headers"):
            if field not in raw:
                aud.add("missing-field", "high", label,
                        "site missing required field", evidence=field)
        if not isinstance(site_id, str) or not site_id \
                or len(site_id) > MAX_ID_LEN:
            aud.add("schema-invalid", "high", None,
                    "site id must be a non-empty string")
            continue
        aud.sensitive.add(site_id)
        if site_id in seen_ids:
            aud.add("duplicate-site-id", "high", site_id,
                    "duplicate site id; later copy dropped")
            continue
        seen_ids.add(site_id)
        sensitivity = raw.get("sensitivity")
        if sensitivity not in SENSITIVITIES:
            aud.add("schema-invalid", "high", site_id,
                    "sensitivity must be one of %s"
                    % "|".join(SENSITIVITIES), evidence="sensitivity")
            aud.skip("site-checks", site_id, "invalid sensitivity")
            continue
        origin = raw.get("origin")
        scheme = host = None
        if not isinstance(origin, str) or not origin \
                or len(origin) > MAX_ORIGIN_LEN:
            aud.add("schema-invalid", "high", site_id,
                    "origin must be an https URL string", evidence="origin")
            aud.skip("site-checks", site_id, "invalid origin")
            continue
        aud.sensitive.add(origin)
        try:
            parts = urlsplit(origin)
            scheme = parts.scheme.lower()
            host = parts.hostname.lower() if parts.hostname else None
            _port = parts.port  # raises on invalid port
        except ValueError:
            scheme = host = None
        if scheme not in ("http", "https") or not host:
            aud.add("schema-invalid", "high", site_id,
                    "origin must be an http(s) URL with a host",
                    evidence="origin")
            aud.skip("site-checks", site_id, "unusable origin")
            continue
        aud.sensitive.add(host)
        if parts.username or parts.password:
            aud.add("schema-invalid", "high", site_id,
                    "origin must not contain userinfo", evidence="origin")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            aud.add("schema-invalid", "medium", site_id,
                    "origin must not contain path/query/fragment",
                    evidence="origin")
        headers = _normalize_headers(aud, raw.get("headers"), site_id) \
            if "headers" in raw else {}
        cookies = []
        raw_cookies = raw.get("cookies", [])
        if raw_cookies is None or not isinstance(raw_cookies, list):
            aud.add("schema-invalid", "high", site_id,
                    "cookies must be a list", evidence="cookies")
            raw_cookies = []
        if len(raw_cookies) > MAX_COOKIES_PER_SITE:
            raise InputError("too many cookies for one site")
        for raw_cookie in raw_cookies:
            cookie = _validate_cookie(aud, raw_cookie, site_id)
            if cookie is None:
                aud.skip("cookie-checks", site_id,
                         "structurally invalid cookie")
            else:
                cookies.append(cookie)
        sites.append({
            "id": site_id, "origin": origin, "scheme": scheme,
            "host": host, "sensitivity": sensitivity,
            "headers": headers, "cookies": cookies,
        })
        aud.site_sensitivity[site_id] = sensitivity
    return meta, sites

# --------------------------------------------------------------------------
# CSP: real parser + directive fallback resolution.
# --------------------------------------------------------------------------
CSP_FETCH_FALLBACK = {
    "script-src-elem": ["script-src-elem", "script-src", "default-src"],
    "script-src-attr": ["script-src-attr", "script-src", "default-src"],
    "style-src-elem": ["style-src-elem", "style-src", "default-src"],
    "style-src-attr": ["style-src-attr", "style-src", "default-src"],
    "worker-src": ["worker-src", "child-src", "script-src", "default-src"],
    "frame-src": ["frame-src", "child-src", "default-src"],
    "child-src": ["child-src", "default-src"],
    "connect-src": ["connect-src", "default-src"],
    "img-src": ["img-src", "default-src"],
    "font-src": ["font-src", "default-src"],
    "media-src": ["media-src", "default-src"],
    "object-src": ["object-src", "default-src"],
    "manifest-src": ["manifest-src", "default-src"],
    "prefetch-src": ["prefetch-src", "default-src"],
    "script-src": ["script-src", "default-src"],
    "style-src": ["style-src", "default-src"],
    "default-src": ["default-src"],
}
# Non-fetch directives never fall back to default-src.
CSP_NON_FETCH = {"base-uri", "form-action", "frame-ancestors", "sandbox",
                 "report-uri", "report-to", "upgrade-insecure-requests",
                 "block-all-mixed-content", "require-trusted-types-for",
                 "trusted-types", "navigate-to"}
CSP_KNOWN_DIRECTIVES = set(CSP_FETCH_FALLBACK) | CSP_NON_FETCH
CSP_KEYWORDS = {"'self'", "'none'", "'unsafe-inline'", "'unsafe-eval'",
                "'unsafe-hashes'", "'strict-dynamic'", "'report-sample'",
                "'wasm-unsafe-eval'", "'inline-speculation-rules'",
                "'unsafe-allow-redirects'"}
CSP_SANDBOX_TOKENS = {
    "allow-downloads", "allow-forms", "allow-modals",
    "allow-orientation-lock", "allow-pointer-lock", "allow-popups",
    "allow-popups-to-escape-sandbox", "allow-presentation",
    "allow-same-origin", "allow-scripts", "allow-storage-access-by-user-activation",
    "allow-top-navigation", "allow-top-navigation-by-user-activation",
    "allow-top-navigation-to-custom-protocols",
}
# Small built-in public-suffix sample (not the full PSL; see limitations).
PUBLIC_SUFFIXES = {
    "com", "net", "org", "io", "co", "uk", "de", "fr", "jp", "au", "nz",
    "br", "cn", "in", "il", "co.uk", "org.uk", "com.au", "net.au",
    "co.nz", "com.br", "co.jp", "co.il", "github.io", "gitlab.io",
    "appspot.com", "herokuapp.com", "netlify.app", "vercel.app",
    "s3.amazonaws.com", "azurewebsites.net", "blogspot.com",
    "wordpress.com", "firebaseapp.com", "web.app", "pages.dev",
}
_SCHEME_SOURCE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:$")
# https://* / wss://* (optional port/path): a wildcard host under a
# named scheme — wildcard-equivalent to the bare scheme source.
_SCHEME_WILDCARD_HOST_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9+.\-]*)://\*(?::(?:\d+|\*))?(?:/[^\s]*)?$")
_HOST_SOURCE_RE = re.compile(
    r"^(?:([A-Za-z][A-Za-z0-9+.\-]*)://)?(\*\.)?"
    r"([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*)"
    r"(?::(\d+|\*))?(?:/[^\s]*)?$")
_NONCE_RE = re.compile(r"^'nonce-([A-Za-z0-9+/_\-]+={0,2})'$")
_HASH_RE = re.compile(r"^'(sha256|sha384|sha512)-([A-Za-z0-9+/_\-]+={0,2})'$")
_HASH_BYTES = {"sha256": 32, "sha384": 48, "sha512": 64}


def _b64_decoded_len(text):
    padded = text + "=" * (-len(text) % 4)
    try:
        return len(base64.b64decode(padded, altchars=b"-_", validate=False))
    except (binascii.Error, ValueError):
        return None


def _b64_decoded_bytes(text):
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.b64decode(padded, altchars=b"-_", validate=False)
    except (binascii.Error, ValueError):
        return None


def _has_repeating_period(seq, max_period=16):
    """True if seq is (a prefix of) a period-<=16 repetition, with
    at least two full periods present. An exact repetition in a
    random value is astronomically unlikely, so the period cap can
    cover repeated words ('hello-world' is period 11/12) safely."""
    for period in range(1, max_period + 1):
        if len(seq) >= 2 * period and all(
                seq[i] == seq[i % period] for i in range(len(seq))):
            return True
    return False


def _has_sequential_run(core, min_run=10):
    """True on a sequential alphanumeric run of >= min_run, in
    either direction, with wraparound: digits (1234567890123...),
    letters (abcdefghij..., zyx...), and the combined base36 order
    (0123456789abcdefghijkl). Case is folded, so aBcDe... counts.
    A random base64 value hits a specific successor character with
    probability ~2/64 per step; a run of 10 is not a false-positive
    risk at nonce lengths."""
    lowered = core.lower()
    for alphabet in ("0123456789",
                     "abcdefghijklmnopqrstuvwxyz",
                     "0123456789abcdefghijklmnopqrstuvwxyz"):
        position = {ch: i for i, ch in enumerate(alphabet)}
        run = 1
        direction = 0
        for i in range(1, len(lowered)):
            prev, cur = lowered[i - 1], lowered[i]
            if prev not in position or cur not in position:
                run, direction = 1, 0
                continue
            step = (position[cur] - position[prev]) % len(alphabet)
            step_dir = 1 if step == 1 else \
                -1 if step == len(alphabet) - 1 else 0
            if step_dir and step_dir == direction:
                run += 1
            elif step_dir:
                run, direction = 2, step_dir
            else:
                run, direction = 1, 0
            if run >= min_run:
                return True
    # Raw ASCII runs spanning punctuation (e.g. ...XYZ[\\]^_...).
    run = 1
    for i in range(1, len(core)):
        if abs(ord(core[i]) - ord(core[i - 1])) == 1 and (
                i < 2 or ord(core[i]) - ord(core[i - 1])
                == ord(core[i - 1]) - ord(core[i - 2])):
            run += 1
            if run >= 12:
                return True
        else:
            run = 1
    return False


def _low_entropy(value, check_decoded):
    """Cheap predictability heuristic for nonce/hash material.

    Flags only blatant patterns a real random value essentially
    never shows: <=6 distinct characters, one character over 40% of
    the value, a repeating period of <=16 characters, a sequential
    alphanumeric run of >=10 (wraparound included), and (nonces
    only) decoded bytes forming an arithmetic progression or a
    repeating period of <=16 bytes — the latter catches base64 of
    a repeated word, whose period is invisible in the encoded
    text. It cannot prove randomness; it only catches values like
    'aaaa...', 'abcabcabc...', a counter, or a repeated phrase.
    """
    core = value.rstrip("=")
    if len(core) < 16:
        return False
    if len(set(core)) <= 6:
        return True
    if max(core.count(ch) for ch in set(core)) > 0.4 * len(core):
        return True
    if _has_repeating_period(core):
        return True
    if _has_sequential_run(core):
        return True
    if check_decoded:
        raw = _b64_decoded_bytes(value)
        if raw is not None and len(raw) >= 16:
            diffs = {raw[i] - raw[i - 1] for i in range(1, len(raw))}
            if len(diffs) == 1:
                return True
            if _has_repeating_period(raw):
                return True
    return False


def classify_source(token):
    """-> (kind, detail). kind: keyword|nonce|hash|scheme|host|wildcard|
    invalid. detail carries scheme/host/weakness info."""
    low = token.lower()
    if token == "*":
        return "wildcard", {}
    if low in CSP_KEYWORDS:
        return "keyword", {"keyword": low}
    m = _NONCE_RE.match(token)
    if m:
        decoded = _b64_decoded_len(m.group(1))
        low_entropy = _low_entropy(m.group(1), check_decoded=True)
        return "nonce", {"decoded_len": decoded,
                         "low_entropy": low_entropy,
                         "weak": decoded is None or decoded < 16
                         or low_entropy}
    m = _HASH_RE.match(token)
    if m:
        decoded = _b64_decoded_len(m.group(2))
        low_entropy = _low_entropy(m.group(2), check_decoded=False)
        return "hash", {"algo": m.group(1), "decoded_len": decoded,
                        "low_entropy": low_entropy,
                        "weak": decoded != _HASH_BYTES[m.group(1)]
                        or low_entropy}
    if token.startswith("'"):
        return "invalid", {"hint": "unknown quoted keyword"}
    if low in {k.strip("'") for k in CSP_KEYWORDS}:
        # Classic mistake: keywords must be quoted; unquoted they are
        # parsed as host names and grant nothing the author intended.
        return "invalid", {"hint": "keyword must be quoted"}
    if _SCHEME_SOURCE_RE.match(token):
        return "scheme", {"scheme": low[:-1], "host_wildcard": False}
    m = _SCHEME_WILDCARD_HOST_RE.match(token)
    if m:
        return "scheme", {"scheme": m.group(1).lower(),
                          "host_wildcard": True}
    m = _HOST_SOURCE_RE.match(token)
    if m:
        return "host", {"scheme": m.group(1).lower() if m.group(1) else None,
                        "wildcard_host": bool(m.group(2)),
                        "host": m.group(3).lower()}
    return "invalid", {"hint": "unrecognised source expression"}


def parse_csp(value):
    """-> (directives {name: [tokens]} first-wins, duplicate names)."""
    directives = {}
    duplicates = []
    for chunk in value.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split()
        name = parts[0].lower()
        tokens = parts[1:]
        if name in directives:
            duplicates.append(name)
            continue
        directives[name] = tokens
    return directives, duplicates


def csp_effective(directives, name):
    """Fallback resolution -> (tokens, source_directive) or (None, None)."""
    chain = CSP_FETCH_FALLBACK.get(name, [name])
    for candidate in chain:
        if candidate in directives:
            return directives[candidate], candidate
    return None, None


def _reporting_groups(aud, headers):
    groups = set()
    for value in headers.get("reporting-endpoints", []):
        for name, url in re.findall(r'([A-Za-z0-9\-_]+)\s*=\s*"([^"]*)"',
                                    value):
            groups.add(name)
            aud.sensitive.add(url)
            aud.sensitive.add(name)
    for value in headers.get("report-to", []):
        try:
            parsed = json.loads(value)
        except ValueError:
            continue
        entries = parsed if isinstance(parsed, list) else [parsed]
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("group"), str):
                groups.add(entry["group"])
                aud.sensitive.add(entry["group"])
            if isinstance(entry, dict):
                for ep in entry.get("endpoints", []) or []:
                    if isinstance(ep, dict) and isinstance(ep.get("url"), str):
                        aud.sensitive.add(ep["url"])
    return groups


def _csp_syntax_findings(aud, site, directives, duplicates):
    sid = site["id"]
    for name in duplicates:
        aud.add("csp-duplicate-directive", "medium", sid,
                "duplicate CSP directive ignored (first wins)",
                evidence=name)
    for name, tokens in directives.items():
        if name not in CSP_KNOWN_DIRECTIVES:
            aud.sensitive.add(name)
            aud.add("csp-unknown-directive", "low", sid,
                    "unknown CSP directive is ignored by browsers",
                    evidence=name)
            continue
        if name in ("sandbox", "report-uri", "report-to",
                    "upgrade-insecure-requests", "block-all-mixed-content",
                    "require-trusted-types-for", "trusted-types"):
            continue
        lowered = [t.lower() for t in tokens]
        if "'none'" in lowered and len(tokens) > 1:
            aud.add("csp-none-combined", "medium", sid,
                    "'none' combined with other sources is ignored",
                    evidence=name)
        for token in tokens:
            kind, detail = classify_source(token)
            if kind == "invalid":
                aud.sensitive.add(token)
                aud.add("csp-invalid-source", "medium", sid,
                        "invalid CSP source expression is ignored (%s)"
                        % detail.get("hint", ""), evidence=name)
            elif kind in ("nonce", "hash"):
                # Never echo the nonce/hash value itself.
                aud.sensitive.add(token)
                if detail["weak"]:
                    strict = "'strict-dynamic'" in lowered and name in (
                        "script-src", "script-src-elem",
                        "script-src-attr", "default-src")
                    aud.add(
                        "csp-weak-nonce",
                        "high" if strict else "medium", sid,
                        "CSP %s is %s%s" % (
                            kind,
                            "predictable (very low entropy: repeated/"
                            "sequential pattern)"
                            if detail.get("low_entropy") else
                            "malformed or below 128-bit strength",
                            "; with 'strict-dynamic' the nonce is the "
                            "whole script defence" if strict else ""),
                        evidence=name)
            elif kind == "host":
                aud.sensitive.add(token)
                aud.sensitive.add(detail["host"])


# Severity of a bare * / bare scheme source per effective directive.
# A bare scheme (https:, ws:, ftp:, ...) matches every origin using
# that scheme, so it is graded like the wildcard it is.
def _broad_source_severity(name, sensitive):
    if name in ("script-src", "script-src-elem", "script-src-attr"):
        return "critical"
    if name == "frame-ancestors":
        return "critical" if sensitive else "high"
    if name in ("form-action", "base-uri", "object-src", "worker-src",
                "frame-src"):
        return "high"
    if name in ("connect-src", "child-src", "style-src",
                "style-src-elem", "style-src-attr", "navigate-to",
                "default-src"):
        return "medium"
    return "low"  # img/font/media/manifest/prefetch


CSP_OPAQUE_SCHEMES = {"data", "blob", "filesystem", "mediastream"}


def _opaque_scheme_severity(name, scheme):
    """Severity for data:/blob:/filesystem:/mediastream: in an
    effective directive, or None where it is standard practice."""
    if name in ("script-src", "script-src-elem", "script-src-attr"):
        return "critical"
    if name in ("object-src", "base-uri", "form-action"):
        return "high"
    if name == "frame-ancestors":
        return "medium"
    if name in ("style-src", "style-src-elem", "style-src-attr"):
        return "medium" if scheme == "data" else "low"
    if name == "worker-src":
        if scheme in ("data", "filesystem"):
            return "medium"
        return "info" if scheme == "blob" else "low"
    if name in ("frame-src", "child-src"):
        return "medium" if scheme in ("data", "filesystem") else "low"
    if name == "connect-src":
        return "low"
    if name in ("img-src", "font-src", "media-src"):
        if scheme in ("data", "blob"):
            return None
        if name == "media-src" and scheme == "mediastream":
            return None
        return "low"
    if name in ("manifest-src", "prefetch-src"):
        return "low"
    return "medium"  # navigate-to, default-src standalone


def _worst(severities):
    return min(severities, key=lambda sev: SEVERITY_RANK[sev])


def _csp_semantic_checks(aud, site, pol, directives, reporting_groups,
                         xfo_present):
    sid = site["id"]
    sens = site["sensitivity"]
    sensitive = sens in ("authenticated", "admin")
    aud.check("csp-semantics", sid)

    def eff(name):
        return csp_effective(directives, name)

    def keywords(tokens):
        return {t.lower() for t in tokens or []}

    def family_groups(members):
        """Group effective members by the source directive that
        supplied their tokens, so inherited directives are evaluated
        once (attributed to the source, members listed) instead of
        once per inheriting directive. Returns (groups, missing)
        where groups maps source -> [member, ...]."""
        groups = {}
        missing = []
        for member in members:
            _tokens, src = eff(member)
            if src is None:
                missing.append(member)
            else:
                groups.setdefault(src, []).append(member)
        return groups, missing

    # --- script family: script-src / -elem / -attr ---
    script_members = ["script-src", "script-src-elem", "script-src-attr"]
    groups, missing = family_groups(script_members)
    if missing:
        aud.add("csp-unsafe-inline",
                "critical" if sensitive else "high", sid,
                "no script-src/default-src for effective %s: inline "
                "and external script unrestricted"
                % ", ".join(missing), evidence=missing[0])
    for src, members in groups.items():
        tokens = directives[src]
        kw = keywords(tokens)
        has_nonce_hash = any(classify_source(t)[0] in ("nonce", "hash")
                             for t in tokens)
        if "'unsafe-inline'" in kw:
            # Nonces/hashes make browsers ignore 'unsafe-inline' for
            # script elements, but they do not apply to
            # script-src-attr: inherited or explicit, 'unsafe-inline'
            # there still allows inline event handlers.
            ignored = [m for m in members
                       if m != "script-src-attr" and has_nonce_hash]
            active = [m for m in members if m not in ignored]
            if ignored:
                aud.add("csp-unsafe-inline-ignored", "info", sid,
                        "'unsafe-inline' in %s is ignored by modern "
                        "browsers for effective %s because a "
                        "nonce/hash is present"
                        % (src, ", ".join(ignored)), evidence=src)
            if active:
                aud.add("csp-unsafe-inline",
                        "critical" if sensitive else "high", sid,
                        "effective %s allow(s) 'unsafe-inline'%s"
                        % (", ".join(active),
                           " (inline event handlers; nonces/hashes do "
                           "not apply to script-src-attr)"
                           if "script-src-attr" in active else ""),
                        evidence=src)
        if "'unsafe-eval'" in kw:
            aud.add("csp-unsafe-eval",
                    "critical" if sens == "admin" else "high", sid,
                    "effective %s allow(s) 'unsafe-eval'"
                    % ", ".join(members), evidence=src)
        if "'wasm-unsafe-eval'" in kw:
            aud.add("csp-unsafe-eval", "info", sid,
                    "'wasm-unsafe-eval' present in %s (WebAssembly "
                    "compilation allowed, string eval still blocked)"
                    % src, evidence=src)
        if "'unsafe-hashes'" in kw:
            aud.add("csp-unsafe-hashes",
                    "medium" if has_nonce_hash else "low", sid,
                    "'unsafe-hashes' in %s allows hashed inline event "
                    "handlers (effective %s)"
                    % (src, ", ".join(members)), evidence=src)
        if "'strict-dynamic'" in kw:
            # Meaningful for script elements, not attributes.
            elem_members = [m for m in members
                            if m != "script-src-attr"]
            if elem_members:
                host_sources = [t for t in tokens
                                if classify_source(t)[0] in
                                ("host", "scheme", "wildcard")]
                if not has_nonce_hash:
                    aud.add("csp-strict-dynamic", "medium", sid,
                            "'strict-dynamic' in %s without a "
                            "nonce/hash: host allowlist is ignored "
                            "and scripts may all block (effective %s)"
                            % (src, ", ".join(elem_members)),
                            evidence=src)
                elif host_sources:
                    aud.add("csp-strict-dynamic", "info", sid,
                            "'strict-dynamic' with nonce/hash in %s: "
                            "host allowlist entries are ignored by "
                            "supporting browsers (effective %s)"
                            % (src, ", ".join(elem_members)),
                            evidence=src)

    # --- style family: style-src / -elem / -attr ---
    style_groups, _style_missing = family_groups(
        ["style-src", "style-src-elem", "style-src-attr"])
    for src, members in style_groups.items():
        tokens = directives[src]
        if "'unsafe-inline'" not in keywords(tokens):
            continue
        has_nonce_hash = any(classify_source(t)[0] in ("nonce", "hash")
                             for t in tokens)
        if pol["allow_unsafe_inline_style"]:
            aud.add("csp-unsafe-inline-style", "info", sid,
                    "'unsafe-inline' in %s (effective %s) allowed "
                    "by policy" % (src, ", ".join(members)),
                    evidence=src)
            continue
        # As with script, a nonce/hash suppresses 'unsafe-inline'
        # for style elements but not for style attributes.
        ignored = [m for m in members
                   if m != "style-src-attr" and has_nonce_hash]
        active = [m for m in members if m not in ignored]
        if ignored:
            aud.add("csp-unsafe-inline-style", "info", sid,
                    "'unsafe-inline' in %s is ignored for effective "
                    "%s because a nonce/hash is present"
                    % (src, ", ".join(ignored)), evidence=src)
        if active:
            aud.add("csp-unsafe-inline-style", "low", sid,
                    "effective %s allow(s) 'unsafe-inline'"
                    % ", ".join(active), evidence=src)

    # --- broad sources (*, bare schemes, opaque schemes) across
    # every effective directive, grouped by source directive ---
    # Map each source directive to the effective directives it
    # supplies (via fallback), so e.g. default-src https: is one
    # finding at the worst affected severity listing what it
    # poisons, and an explicit script-src-elem * is caught even
    # when script-src itself is strict.
    affected_by_source = {}
    for name in list(CSP_FETCH_FALLBACK) + [
            "frame-ancestors", "form-action", "base-uri",
            "navigate-to"]:
        if name == "default-src":
            continue
        if name in CSP_NON_FETCH:
            src = name if name in directives else None
        else:
            _tokens, src = eff(name)
        if src is not None:
            affected_by_source.setdefault(src, []).append(name)
    if "default-src" in directives \
            and "default-src" not in affected_by_source:
        # Every fetch directive overrides it: latent risk only.
        affected_by_source["default-src"] = ["default-src"]

    dedicated_wildcard = {"object-src", "base-uri", "frame-ancestors",
                          "form-action"}
    for src, members in affected_by_source.items():
        tokens = directives[src]
        if "*" in tokens:
            covered = [m for m in members
                       if m not in dedicated_wildcard]
            if covered:
                severity = _worst([_broad_source_severity(m, sensitive)
                                   for m in covered])
                script_covered = [m for m in covered
                                  if m in script_members]
                aud.add("csp-wildcard-script" if script_covered
                        else "csp-wildcard", severity, sid,
                        "wildcard * in %s allows any origin for "
                        "effective %s" % (src, ", ".join(covered)),
                        evidence=src)
        scheme_forms = {}
        for token in tokens:
            kind, detail = classify_source(token)
            if kind == "scheme":
                form = detail["scheme"] + ("://*"
                                           if detail["host_wildcard"]
                                           else ":")
                scheme_forms.setdefault(detail["scheme"],
                                        set()).add(form)
        schemes = sorted(scheme_forms)
        bare = [s for s in schemes if s not in CSP_OPAQUE_SCHEMES]
        if bare:
            severity = _worst([_broad_source_severity(m, sensitive)
                               for m in members])
            aud.add("csp-scheme-wildcard", severity, sid,
                    "scheme wildcard source(s) %s in %s match every "
                    "origin using that scheme (wildcard-equivalent) "
                    "for effective %s"
                    % (", ".join(sorted(
                        form for s in bare
                        for form in scheme_forms[s])), src,
                       ", ".join(members)), evidence=src)
        for scheme in schemes:
            if scheme not in CSP_OPAQUE_SCHEMES:
                continue
            graded = {m: _opaque_scheme_severity(m, scheme)
                      for m in members}
            graded = {m: sev for m, sev in graded.items()
                      if sev is not None}
            if graded:
                aud.add("csp-scheme-source",
                        _worst(list(graded.values())), sid,
                        "%s: allowed in %s for effective %s"
                        % (scheme, src, ", ".join(graded)),
                        evidence=src)

    # --- scheme / host breadth across explicit directives ---
    has_http_source = False
    for name, tokens in directives.items():
        if name in ("sandbox", "report-uri", "report-to",
                    "upgrade-insecure-requests", "block-all-mixed-content",
                    "require-trusted-types-for", "trusted-types"):
            continue
        for token in tokens:
            kind, detail = classify_source(token)
            if site["scheme"] == "https" and (
                    (kind == "scheme" and detail["scheme"] == "http")
                    or (kind == "host" and detail["scheme"] == "http")):
                has_http_source = True
                aud.sensitive.add(token)
                aud.add("csp-http-source",
                        "info" if "upgrade-insecure-requests" in directives
                        else "medium",
                        sid, "plain-http source on https origin",
                        evidence="%s %s" % (name, token))
            if kind == "keyword":
                keyword = detail["keyword"]
                script_only = ("'unsafe-eval'", "'wasm-unsafe-eval'",
                               "'unsafe-hashes'", "'strict-dynamic'")
                if keyword in script_only and name not in (
                        "script-src", "script-src-elem",
                        "script-src-attr", "default-src"):
                    aud.add("csp-invalid-source", "low", sid,
                            "%s in %s is ignored (only meaningful "
                            "for script sources)" % (keyword, name),
                            evidence=name)
                elif keyword == "'unsafe-inline'" and name not in (
                        "script-src", "script-src-elem",
                        "script-src-attr", "style-src",
                        "style-src-elem", "style-src-attr",
                        "default-src"):
                    aud.add("csp-invalid-source", "low", sid,
                            "'unsafe-inline' in %s is ignored (only "
                            "meaningful for script/style sources)"
                            % name, evidence=name)
            if kind == "host" and detail["scheme"] and \
                    detail["scheme"] not in ("http", "https"):
                aud.sensitive.add(token)
                if detail["scheme"] in ("ws", "wss"):
                    if name not in ("connect-src", "default-src"):
                        aud.add("csp-scheme-source", "medium", sid,
                                "%s:// host source in %s (websocket "
                                "scheme outside connect-src)"
                                % (detail["scheme"], name),
                                evidence=name)
                else:
                    aud.add("csp-scheme-source",
                            "critical" if name in script_members
                            else "high" if name == "default-src"
                            else "medium", sid,
                            "%s:// host source in %s is not an "
                            "http(s) origin"
                            % (detail["scheme"], name), evidence=name)
            if kind == "host" and detail["wildcard_host"]:
                suffix = detail["host"]
                if suffix in PUBLIC_SUFFIXES or "." not in suffix:
                    aud.add("csp-wildcard-host", "high", sid,
                            "wildcard host source spans a public suffix",
                            evidence=name)
                elif name in ("script-src", "script-src-elem",
                              "script-src-attr", "connect-src",
                              "default-src", "worker-src", "frame-src",
                              "child-src", "form-action",
                              "frame-ancestors", "object-src",
                              "base-uri"):
                    aud.add("csp-wildcard-host", "medium", sid,
                            "wildcard host source trusts every subdomain",
                            evidence=name)
                else:
                    aud.add("csp-wildcard-host", "low", sid,
                            "wildcard host source trusts every subdomain",
                            evidence=name)
    if has_http_source and "upgrade-insecure-requests" not in directives:
        aud.add("csp-no-upgrade-insecure", "low", sid,
                "http sources present without upgrade-insecure-requests",
                evidence="upgrade-insecure-requests")
    if "upgrade-insecure-requests" in directives \
            and "block-all-mixed-content" in directives:
        aud.add("csp-no-upgrade-insecure", "info", sid,
                "block-all-mixed-content is redundant with "
                "upgrade-insecure-requests",
                evidence="block-all-mixed-content")

    # --- object-src / base-uri / frame-ancestors / form-action ---
    # Bare/opaque scheme sources in these are already graded by
    # csp-scheme-wildcard / csp-scheme-source above; the dedicated
    # rules cover * and missing/broader-than-self, without
    # double-counting the same token.
    def _has_scheme_source(tokens):
        return any(classify_source(t)[0] == "scheme" for t in tokens)

    obj, obj_src = eff("object-src")
    if obj is None:
        aud.add("csp-object-src", "medium", sid,
                "no object-src/default-src: plugins unrestricted",
                evidence="object-src")
    elif [t.lower() for t in obj] != ["'none'"]:
        if "*" in obj:
            aud.add("csp-object-src", "high", sid,
                    "effective object-src is not 'none'",
                    evidence=obj_src or "object-src")
        elif not _has_scheme_source(obj):
            aud.add("csp-object-src", "medium", sid,
                    "effective object-src is not 'none'",
                    evidence=obj_src or "object-src")

    base = directives.get("base-uri")
    if base is None:
        aud.add("csp-base-uri", "medium" if sensitive else "low", sid,
                "base-uri missing (does not fall back to default-src)",
                evidence="base-uri")
    elif "*" in base:
        aud.add("csp-base-uri", "high", sid,
                "base-uri allows wildcard sources",
                evidence="base-uri")
    elif _has_scheme_source(base):
        pass  # graded by csp-scheme-wildcard / csp-scheme-source
    elif not {t.lower() for t in base} <= {"'none'", "'self'"}:
        aud.add("csp-base-uri", "low", sid,
                "base-uri broader than 'self'/'none'", evidence="base-uri")

    ancestors = directives.get("frame-ancestors")
    if ancestors is None:
        if sensitive:
            aud.add("csp-frame-ancestors",
                    "low" if xfo_present else "medium", sid,
                    "frame-ancestors missing on %s site%s"
                    % (sens, " (X-Frame-Options present)" if xfo_present
                       else ""), evidence="frame-ancestors")
    elif "*" in ancestors:
        aud.add("csp-frame-ancestors",
                "critical" if sensitive else "high", sid,
                "frame-ancestors * allows framing by any origin",
                evidence="frame-ancestors")
    # bare scheme sources graded by csp-scheme-wildcard above

    form = directives.get("form-action")
    if form is None:
        aud.add("csp-form-action", "medium" if sensitive else "low", sid,
                "form-action missing (does not fall back to default-src)",
                evidence="form-action")
    elif "*" in form:
        aud.add("csp-form-action", "high", sid,
                "form-action * allows posting forms anywhere",
                evidence="form-action")
    # bare scheme sources graded by csp-scheme-wildcard above

    if "default-src" not in directives:
        aud.add("csp-no-default-src", "low", sid,
                "no default-src fallback floor", evidence="default-src")

    # --- sandbox ---
    if "sandbox" in directives:
        tokens = [t.lower() for t in directives["sandbox"]]
        for token in tokens:
            if token not in CSP_SANDBOX_TOKENS:
                aud.sensitive.add(token)
                aud.add("csp-sandbox", "low", sid,
                        "unknown sandbox token is ignored",
                        evidence="sandbox")
        if "allow-scripts" in tokens and "allow-same-origin" in tokens:
            aud.add("csp-sandbox", "high", sid,
                    "sandbox allow-scripts + allow-same-origin lets "
                    "framed content remove its own sandbox",
                    evidence="sandbox")
        elif "allow-top-navigation" in tokens:
            aud.add("csp-sandbox", "medium", sid,
                    "sandbox allow-top-navigation permits forced "
                    "navigation", evidence="sandbox")

    # --- reporting ---
    if "report-uri" in directives:
        for token in directives["report-uri"]:
            aud.sensitive.add(token)
        if "report-to" not in directives:
            aud.add("csp-reporting", "low", sid,
                    "report-uri is deprecated and no report-to is set",
                    evidence="report-uri")
    if "report-to" in directives:
        groups = directives["report-to"]
        for group in groups:
            aud.sensitive.add(group)
            if group not in reporting_groups:
                aud.add("csp-reporting", "medium", sid,
                        "report-to group is not defined in "
                        "Reporting-Endpoints/Report-To",
                        evidence="report-to")

    # --- trusted types ---
    if "require-trusted-types-for" in directives:
        values = [t.lower() for t in directives["require-trusted-types-for"]]
        if values != ["'script'"]:
            aud.add("csp-invalid-source", "low", sid,
                    "require-trusted-types-for value is not 'script'",
                    evidence="require-trusted-types-for")
    if "trusted-types" in directives:
        for token in directives["trusted-types"]:
            if token != "*":
                aud.sensitive.add(token)
        if "*" in directives["trusted-types"]:
            aud.add("csp-trusted-types", "info", sid,
                    "trusted-types * allows creating a Trusted Types "
                    "policy under any name; named policies are "
                    "trusted as-is and are not reviewed",
                    evidence="trusted-types")


# Document types that can carry script when navigated to directly:
# HTML, XHTML, SVG and XML. An SVG/XML response without CSP is a
# scriptable document on the origin, not a passive asset, so it
# gets no non-HTML downgrade of the CSP requirement. Any +xml
# subtype counts (it can embed XHTML/SVG namespaces and XSLT).
SCRIPTABLE_CONTENT_TYPES = {
    "text/html", "application/xhtml+xml", "image/svg+xml",
    "application/xml", "text/xml",
}
_MEDIA_TYPE_RE = re.compile(
    r"^[a-z0-9!#$&^_.+\-]+/[a-z0-9!#$&^_.+\-]+$")


def _content_type_assessment(values):
    """-> (scriptable, duplicate) for Content-Type header values.

    Scriptable unless every value is a well-formed, non-scriptable
    media type: a missing, empty or malformed Content-Type fails
    closed (treated as a document), because sniffing may still
    render it as one. Duplicate values are reported by the caller;
    if any copy is scriptable the route is scriptable."""
    if not values:
        return True, False
    media_types = []
    scriptable = False
    for value in values:
        media_type = value.split(";", 1)[0].strip().lower()
        media_types.append(media_type)
        if not _MEDIA_TYPE_RE.match(media_type) \
                or media_type in SCRIPTABLE_CONTENT_TYPES \
                or media_type.endswith("+xml"):
            scriptable = True
    return scriptable, len(values) > 1


def check_csp(aud, site, pol):
    sid = site["id"]
    headers = site["headers"]
    aud.check("csp-presence", sid)
    htmlish, duplicate_ct = _content_type_assessment(
        headers.get("content-type", []))
    if duplicate_ct:
        aud.add("duplicate-header-value", "medium", sid,
                "multiple Content-Type values; the header is "
                "single-value and the combined value does not "
                "parse as one media type",
                evidence="content-type")
    required = site["sensitivity"] in pol["require_csp_sensitivities"] \
        and htmlish
    enforced = headers.get("content-security-policy", [])
    report_only = headers.get("content-security-policy-report-only", [])
    xfo_present = bool(headers.get("x-frame-options"))
    reporting_groups = _reporting_groups(aud, headers)

    if not enforced:
        if required:
            aud.add("csp-missing",
                    "high" if site["sensitivity"] in
                    ("authenticated", "admin") else "medium",
                    sid, "no enforcing Content-Security-Policy header",
                    evidence="content-security-policy")
        elif htmlish:
            aud.add("csp-missing", "info", sid,
                    "no Content-Security-Policy (not required for this "
                    "sensitivity by policy)",
                    evidence="content-security-policy")
        else:
            aud.skip("csp-semantics", sid,
                     "non-scriptable content type and no CSP")
        if report_only:
            aud.add("csp-report-only", "medium" if required else "low",
                    sid, "only Report-Only CSP present; nothing is "
                    "enforced",
                    evidence="content-security-policy-report-only")
    if len(enforced) > 1:
        aud.add("csp-multiple-policies", "info", sid,
                "%d CSP headers: browsers enforce the intersection; "
                "each was evaluated and findings unioned" % len(enforced),
                evidence="content-security-policy")
    for value in enforced:
        directives, duplicates = parse_csp(value)
        _csp_syntax_findings(aud, site, directives, duplicates)
        _csp_semantic_checks(aud, site, pol, directives,
                             reporting_groups, xfo_present)
    for value in report_only:
        directives, duplicates = parse_csp(value)
        _csp_syntax_findings(aud, site, directives, duplicates)
    return {"enforced": enforced, "report_only": report_only,
            "htmlish": htmlish}

# --------------------------------------------------------------------------
# HSTS
# --------------------------------------------------------------------------
def check_hsts(aud, site, pol, environment):
    sid = site["id"]
    headers = site["headers"]
    aud.check("hsts", sid)
    values = headers.get("strict-transport-security", [])
    production = (environment or "").lower() in PRODUCTION_ENVIRONMENTS
    if site["scheme"] == "http":
        if values:
            aud.add("hsts-over-http", "medium", sid,
                    "HSTS sent over http is ignored by browsers",
                    evidence="strict-transport-security")
        else:
            aud.add("hsts-missing",
                    "high" if production else "medium", sid,
                    "origin is plain http; HSTS cannot protect it",
                    evidence="strict-transport-security")
        return
    if not values:
        if production:
            severity = "high" if site["sensitivity"] in (
                "authenticated", "admin") else "medium"
        else:
            severity = "low"
        aud.add("hsts-missing", severity, sid,
                "no Strict-Transport-Security on https origin",
                evidence="strict-transport-security")
        return
    if len(values) > 1:
        aud.add("hsts-multiple", "medium", sid,
                "%d HSTS headers; browsers process only the first"
                % len(values), evidence="strict-transport-security")
    # RFC 6797 grammar, enforced as browsers enforce it: whitespace
    # is allowed around ';' separators only. max-age is an unquoted
    # delta-seconds with no spaces around '=' (max-age="31536000"
    # and max-age = 31536000 are rejected and certify nothing), and
    # includeSubDomains/preload take no value at all
    # (includeSubDomains=false does not count as present). A
    # malformed known directive is dropped, never repaired.
    directives = {}
    duplicates = []
    malformed = []  # (name-or-None, reason)
    for chunk in values[0].split(";"):
        chunk = chunk.strip(" \t")
        if not chunk:
            continue
        match = re.fullmatch(
            r'([!#$%&\'*+\-.^_`|~0-9A-Za-z]+)(?:=([^\s;"]+))?', chunk)
        if match is None:
            name = re.split(r"[\s=]", chunk, 1)[0].lower()
            malformed.append((
                name if name in ("max-age", "includesubdomains",
                                 "preload") else None,
                "directive does not match RFC 6797 grammar "
                "(unquoted value, no spaces around '=')"))
            continue
        name = match.group(1).lower()
        val = match.group(2)
        if name in ("includesubdomains", "preload") and val is not None:
            malformed.append((name, "%s takes no value" % name))
            continue
        if name in directives:
            duplicates.append(name)
            continue
        directives[name] = val
    for name, reason in malformed:
        aud.add("hsts-invalid", "high", sid,
                "malformed HSTS directive is ignored by browsers: "
                + reason,
                evidence=name or "strict-transport-security")
    for name in duplicates:
        aud.add("hsts-invalid", "medium", sid,
                "duplicate HSTS directive (first wins)", evidence=name)
    for name in directives:
        if name not in ("max-age", "includesubdomains", "preload"):
            aud.sensitive.add(name)
            aud.add("hsts-invalid", "low", sid,
                    "unknown HSTS directive is ignored", evidence=name)
    raw_max_age = directives.get("max-age")
    max_age = None
    if "max-age" not in directives:
        if not any(name == "max-age" for name, _reason in malformed):
            aud.add("hsts-invalid", "high", sid,
                    "HSTS without max-age is ignored",
                    evidence="strict-transport-security")
    elif raw_max_age is None or not re.fullmatch(r"\d{1,15}",
                                                 raw_max_age):
        aud.add("hsts-invalid", "high", sid,
                "HSTS max-age is not a non-negative integer",
                evidence="max-age")
    else:
        max_age = int(raw_max_age)
    if max_age is not None:
        if max_age == 0:
            aud.add("hsts-invalid", "high", sid,
                    "HSTS max-age=0 deletes the policy", evidence="max-age")
        elif max_age < pol["hsts_min_max_age"]:
            aud.add("hsts-max-age-low", "high", sid,
                    "HSTS max-age %d is below the floor %d"
                    % (max_age, pol["hsts_min_max_age"]),
                    evidence="max-age")
    include_sub = "includesubdomains" in directives
    if not include_sub and pol["hsts_require_include_subdomains"]:
        aud.add("hsts-no-include-subdomains", "medium", sid,
                "HSTS without includeSubDomains",
                evidence="strict-transport-security")
    if "preload" in directives:
        if max_age is None or max_age < PRELOAD_MIN_MAX_AGE \
                or not include_sub:
            aud.add("hsts-preload-invalid", "medium", sid,
                    "preload requires max-age>=%d and includeSubDomains"
                    % PRELOAD_MIN_MAX_AGE,
                    evidence="strict-transport-security")
        else:
            aud.add("hsts-preload-invalid", "info", sid,
                    "preload directive present and requirements met "
                    "(submission to the preload list is a separate, "
                    "hard-to-reverse step)",
                    evidence="strict-transport-security")


# --------------------------------------------------------------------------
# Framing (X-Frame-Options vs frame-ancestors)
# --------------------------------------------------------------------------
def check_framing(aud, site, pol):
    sid = site["id"]
    headers = site["headers"]
    aud.check("framing", sid)
    xfo_values = headers.get("x-frame-options", [])
    xfo = None
    if xfo_values:
        normalized = [v.strip().upper() for v in xfo_values]
        if len(xfo_values) > 1:
            # Single-value header: the combined list value
            # ('DENY, DENY' included) does not parse as one token,
            # so it is not counted as frame protection.
            aud.add("xfo-invalid", "medium", sid,
                    "%s X-Frame-Options values; the header is "
                    "single-value and the combined value may be "
                    "ignored" % ("conflicting"
                                 if len(set(normalized)) > 1
                                 else "duplicate"),
                    evidence="x-frame-options")
        value = normalized[0]
        if len(xfo_values) > 1:
            xfo = None
        elif value in ("DENY", "SAMEORIGIN"):
            xfo = value
        elif value.startswith("ALLOW-FROM"):
            aud.add("xfo-invalid", "medium", sid,
                    "X-Frame-Options ALLOW-FROM is obsolete; use CSP "
                    "frame-ancestors", evidence="x-frame-options")
        else:
            aud.sensitive.add(xfo_values[0])
            aud.add("xfo-invalid", "medium", sid,
                    "invalid X-Frame-Options value is ignored",
                    evidence="x-frame-options")
    ancestors = None
    for value in headers.get("content-security-policy", []):
        directives, _ = parse_csp(value)
        if "frame-ancestors" in directives:
            ancestors = [t.lower() for t in directives["frame-ancestors"]]
            break
    # A scheme-wildcard frame-ancestors (https:, https://*) allows
    # framing by every origin with that scheme: not protection.
    ancestors_broad = ancestors is not None and any(
        token == "*" or classify_source(token)[0] == "scheme"
        for token in ancestors)
    frame_protected = xfo is not None or (
        ancestors is not None and not ancestors_broad)
    if site["sensitivity"] in pol["require_frame_protection_sensitivities"] \
            and not frame_protected:
        aud.add("frame-protection-missing", "high", sid,
                "no effective frame protection (frame-ancestors or "
                "valid X-Frame-Options) on %s site" % site["sensitivity"],
                evidence="x-frame-options")
    if xfo in ("DENY", "SAMEORIGIN") and ancestors is not None:
        if ancestors_broad:
            aud.add("xfo-conflict", "high", sid,
                    "X-Frame-Options %s but frame-ancestors allows "
                    "any origin (wildcard/scheme source; CSP wins "
                    "in modern browsers)" % xfo,
                    evidence="frame-ancestors")
        elif xfo == "SAMEORIGIN" and ancestors == ["'none'"]:
            aud.add("xfo-conflict", "info", sid,
                    "frame-ancestors 'none' is stricter than "
                    "X-Frame-Options SAMEORIGIN",
                    evidence="frame-ancestors")
        elif xfo == "DENY" and "'self'" in ancestors:
            aud.add("xfo-conflict", "low", sid,
                    "X-Frame-Options DENY but frame-ancestors allows "
                    "'self' (CSP wins in modern browsers)",
                    evidence="frame-ancestors")


# --------------------------------------------------------------------------
# Referrer-Policy (last valid token wins)
# --------------------------------------------------------------------------
REFERRER_POLICIES = {"no-referrer", "no-referrer-when-downgrade", "origin",
                     "origin-when-cross-origin", "same-origin",
                     "strict-origin", "strict-origin-when-cross-origin",
                     "unsafe-url"}


def check_referrer(aud, site, pol):
    sid = site["id"]
    aud.check("referrer-policy", sid)
    values = site["headers"].get("referrer-policy", [])
    tokens = []
    for value in values:
        tokens.extend(t.strip().lower()
                      for t in re.split(r"[,\s]+", value) if t.strip())
    if not tokens:
        severity = "medium" if site["sensitivity"] in \
            pol["referrer_policy_required_sensitivities"] else "low"
        aud.add("referrer-policy-missing", severity, sid,
                "no Referrer-Policy header", evidence="referrer-policy")
        return
    effective = None
    for token in tokens:
        if token in REFERRER_POLICIES:
            effective = token  # last valid wins
        else:
            aud.sensitive.add(token)
            aud.add("referrer-policy-invalid", "low", sid,
                    "invalid Referrer-Policy token is skipped",
                    evidence="referrer-policy")
    if effective is None:
        aud.add("referrer-policy-missing", "medium", sid,
                "Referrer-Policy has no valid token",
                evidence="referrer-policy")
        return
    sensitive = site["sensitivity"] in ("authenticated", "admin")
    if effective == "unsafe-url":
        aud.add("referrer-policy-unsafe", "high", sid,
                "effective Referrer-Policy is unsafe-url (full URL "
                "always sent)", evidence="referrer-policy")
    elif effective == "no-referrer-when-downgrade":
        aud.add("referrer-policy-unsafe",
                "medium" if sensitive else "low", sid,
                "effective Referrer-Policy is "
                "no-referrer-when-downgrade (full URL to https "
                "third parties)", evidence="referrer-policy")
    elif effective == "origin-when-cross-origin":
        aud.add("referrer-policy-unsafe", "low", sid,
                "effective Referrer-Policy is origin-when-cross-origin",
                evidence="referrer-policy")


# --------------------------------------------------------------------------
# Permissions-Policy
# --------------------------------------------------------------------------
PP_KNOWN_FEATURES = {
    "accelerometer", "ambient-light-sensor", "attribution-reporting",
    "autoplay", "bluetooth", "browsing-topics", "camera",
    "captured-surface-control", "ch-ua", "ch-ua-arch", "ch-ua-bitness",
    "ch-ua-full-version", "ch-ua-full-version-list", "ch-ua-mobile",
    "ch-ua-model", "ch-ua-platform", "ch-ua-platform-version",
    "clipboard-read", "clipboard-write", "compute-pressure",
    "cross-origin-isolated", "deferred-fetch", "deferred-fetch-minimal",
    "display-capture", "document-domain", "encrypted-media",
    "execution-while-not-rendered", "execution-while-out-of-viewport",
    "fullscreen", "gamepad", "geolocation", "gyroscope", "hid",
    "identity-credentials-get", "idle-detection", "interest-cohort",
    "keyboard-map", "local-fonts", "magnetometer", "microphone", "midi",
    "navigation-override", "otp-credentials", "payment",
    "picture-in-picture", "publickey-credentials-create",
    "publickey-credentials-get", "screen-wake-lock", "serial",
    "shared-autofill", "speaker-selection", "storage-access",
    "sync-xhr", "unload", "usb", "web-share", "window-management",
    "xr-spatial-tracking",
}
PP_SENSITIVE_FEATURES = {
    "camera", "microphone", "geolocation", "payment", "usb", "serial",
    "bluetooth", "display-capture", "clipboard-read", "clipboard-write",
    "hid", "idle-detection", "local-fonts", "window-management",
    "screen-wake-lock", "xr-spatial-tracking", "publickey-credentials-get",
    "otp-credentials", "identity-credentials-get", "storage-access",
    "captured-surface-control",
}
PP_MODERATE_FEATURES = {
    "accelerometer", "gyroscope", "magnetometer", "ambient-light-sensor",
    "midi", "gamepad", "keyboard-map", "speaker-selection",
    "publickey-credentials-create", "compute-pressure",
}


def _split_top_level(value):
    parts, depth, in_quote, current = [], 0, False, []
    for ch in value:
        if in_quote:
            current.append(ch)
            if ch == '"':
                in_quote = False
            continue
        if ch == '"':
            in_quote = True
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts, depth, in_quote


def parse_permissions_policy(value):
    """-> list of (feature, allowlist) or None if malformed.
    allowlist: '*' or list of items ('self'|'src'|origin-string)."""
    parts, depth, in_quote = _split_top_level(value)
    if depth != 0 or in_quote:
        return None
    directives = []
    for part in parts:
        part = part.strip()
        if not part:
            return None
        m = re.fullmatch(r"([a-z0-9\-]+)\s*=\s*(.+)", part, re.DOTALL)
        if not m:
            return None
        feature, raw = m.group(1), m.group(2).strip()
        if raw == "*":
            directives.append((feature, "*"))
        elif raw in ("self", "src"):
            directives.append((feature, [raw]))
        elif raw.startswith("(") and raw.endswith(")"):
            inner = raw[1:-1].strip()
            items = []
            if inner:
                for item in inner.split():
                    if item in ("self", "src"):
                        items.append(item)
                    elif re.fullmatch(r'"https?://[^"\s]+"', item):
                        items.append(item[1:-1])
                    else:
                        return None
            directives.append((feature, items))
        else:
            return None
    return directives


def check_permissions_policy(aud, site, pol):
    sid = site["id"]
    headers = site["headers"]
    aud.check("permissions-policy", sid)
    if "feature-policy" in headers:
        aud.add("feature-policy-legacy", "low", sid,
                "legacy Feature-Policy header present",
                evidence="feature-policy")
    values = headers.get("permissions-policy", [])
    if not values:
        if pol["permissions_policy_required"]:
            aud.add("permissions-policy-missing", "medium", sid,
                    "no Permissions-Policy header (required by policy)",
                    evidence="permissions-policy")
        elif site["sensitivity"] in ("authenticated", "admin"):
            aud.add("permissions-policy-missing", "low", sid,
                    "no Permissions-Policy header",
                    evidence="permissions-policy")
        return
    seen_features = set()
    for value in values:
        directives = parse_permissions_policy(value)
        if directives is None:
            aud.add("permissions-policy-malformed", "high", sid,
                    "Permissions-Policy syntax error; browsers drop "
                    "the whole header", evidence="permissions-policy")
            continue
        for feature, allowlist in directives:
            if feature in seen_features:
                aud.add("permissions-policy-malformed", "medium", sid,
                        "duplicate Permissions-Policy feature; most "
                        "permissive grant evaluated", evidence=feature)
            seen_features.add(feature)
            if feature not in PP_KNOWN_FEATURES:
                aud.sensitive.add(feature)
                aud.add("permissions-policy-unknown-feature", "low", sid,
                        "unknown Permissions-Policy feature is ignored",
                        evidence="permissions-policy")
                continue
            sensitive_feature = feature in PP_SENSITIVE_FEATURES
            moderate = feature in PP_MODERATE_FEATURES
            if allowlist == "*":
                if sensitive_feature:
                    severity = "critical" if site["sensitivity"] in (
                        "authenticated", "admin") else "high"
                elif moderate:
                    severity = "medium"
                else:
                    severity = "low"
                aud.add("permissions-policy-grant", severity, sid,
                        "feature granted to * (any origin/frame)",
                        evidence=feature)
            else:
                for item in allowlist:
                    if item in ("self", "src"):
                        continue
                    aud.sensitive.add(item)
                    try:
                        item_host = urlsplit(item).hostname
                    except ValueError:
                        item_host = None
                    if item_host and item_host.lower() == site["host"]:
                        continue
                    if sensitive_feature:
                        severity = "medium"
                    elif moderate:
                        severity = "low"
                    else:
                        continue
                    aud.add("permissions-policy-grant", severity, sid,
                            "sensitive feature granted to a cross-origin "
                            "frame", evidence=feature)


# --------------------------------------------------------------------------
# COOP / COEP / CORP
# --------------------------------------------------------------------------
def _enum_header(aud, site, name, valid):
    """Single-value enum header -> None | ("ok"|"invalid"|"duplicate",
    token). Duplicates (conflicting or identical) combine into a
    value that does not parse as one token, so they isolate/restrict
    nothing and are never credited as the first value."""
    values = site["headers"].get(name, [])
    if not values:
        return None
    tokens = [v.split(";")[0].strip().lower() for v in values]
    if len(values) > 1:
        rule = {"cross-origin-opener-policy": "coop-invalid",
                "cross-origin-embedder-policy": "coep-invalid",
                "cross-origin-resource-policy": "corp-invalid"}[name]
        aud.add(rule, "medium", site["id"],
                "%s %s values; the header is single-value and the "
                "combined value is ignored"
                % ("conflicting" if len(set(tokens)) > 1
                   else "duplicate", name), evidence=name)
        return ("duplicate", tokens[0])
    token = tokens[0]
    if token not in valid:
        aud.sensitive.add(values[0])
        return ("invalid", token)
    return ("ok", token)


def check_cross_origin(aud, site, pol):
    sid = site["id"]
    aud.check("cross-origin-isolation", sid)
    coop = _enum_header(aud, site, "cross-origin-opener-policy",
                        {"unsafe-none", "same-origin-allow-popups",
                         "same-origin", "noopener-allow-popups"})
    coep = _enum_header(aud, site, "cross-origin-embedder-policy",
                        {"unsafe-none", "require-corp", "credentialless"})
    corp = _enum_header(aud, site, "cross-origin-resource-policy",
                        {"same-site", "same-origin", "cross-origin"})
    for name in ("cross-origin-opener-policy-report-only",
                 "cross-origin-embedder-policy-report-only"):
        if name in site["headers"]:
            aud.add("cross-origin-isolation", "info", sid,
                    "report-only variant present; not enforcing",
                    evidence=name)
    if coop is None:
        if site["sensitivity"] in pol["coop_required_sensitivities"]:
            aud.add("coop-missing",
                    "medium" if site["sensitivity"] in
                    ("authenticated", "admin") else "low",
                    sid, "no Cross-Origin-Opener-Policy (required by "
                    "policy for this sensitivity)",
                    evidence="cross-origin-opener-policy")
    elif coop[0] == "invalid":
        aud.add("coop-invalid", "medium", sid,
                "invalid Cross-Origin-Opener-Policy value is ignored",
                evidence="cross-origin-opener-policy")
    elif coop[0] == "ok" and coop[1] == "unsafe-none" \
            and site["sensitivity"] in ("authenticated", "admin"):
        aud.add("coop-invalid", "medium", sid,
                "Cross-Origin-Opener-Policy is unsafe-none on a "
                "sensitive site", evidence="cross-origin-opener-policy")
    if coep is None:
        if site["sensitivity"] in pol["coep_required_sensitivities"]:
            aud.add("coep-missing", "medium", sid,
                    "no Cross-Origin-Embedder-Policy (required by "
                    "policy for this sensitivity)",
                    evidence="cross-origin-embedder-policy")
    elif coep[0] == "invalid":
        aud.add("coep-invalid", "medium", sid,
                "invalid Cross-Origin-Embedder-Policy value is ignored",
                evidence="cross-origin-embedder-policy")
    elif coep[0] == "ok" and coep[1] == "unsafe-none" \
            and site["sensitivity"] in \
            pol["coep_required_sensitivities"]:
        aud.add("coep-missing", "medium", sid,
                "Cross-Origin-Embedder-Policy is unsafe-none but "
                "policy requires isolation",
                evidence="cross-origin-embedder-policy")
    elif coep[0] == "ok" and coep[1] == "unsafe-none" \
            and coop is not None and coop[0] == "ok" \
            and coop[1] != "unsafe-none":
        # Mirror of the COEP-without-COOP note below: one half of
        # the isolation pair is set, the other explicitly is not.
        aud.add("cross-origin-isolation", "low", sid,
                "COOP is set but Cross-Origin-Embedder-Policy is "
                "unsafe-none; cross-origin isolation is not "
                "achieved", evidence="cross-origin-embedder-policy")
    if corp is not None:
        if corp[0] == "invalid":
            aud.add("corp-invalid", "medium", sid,
                    "invalid Cross-Origin-Resource-Policy value is "
                    "ignored", evidence="cross-origin-resource-policy")
        elif corp[0] == "ok" and corp[1] == "cross-origin" \
                and site["sensitivity"] in (
                    "authenticated", "admin", "api"):
            aud.add("corp-invalid", "medium", sid,
                    "Cross-Origin-Resource-Policy cross-origin on a "
                    "sensitive route",
                    evidence="cross-origin-resource-policy")
    if coep is not None and coep[0] == "ok" and coep[1] in (
            "require-corp", "credentialless"):
        if coop is None or coop[0] != "ok" or coop[1] == "unsafe-none":
            aud.add("cross-origin-isolation", "low", sid,
                    "COEP set without an isolating COOP; cross-origin "
                    "isolation is not achieved",
                    evidence="cross-origin-embedder-policy")
        if coep[1] == "require-corp" and corp is not None \
                and corp[0] == "ok" and corp[1] == "cross-origin":
            aud.add("cross-origin-isolation", "low", sid,
                    "COEP require-corp with CORP cross-origin on the "
                    "same response is contradictory",
                    evidence="cross-origin-resource-policy")

# --------------------------------------------------------------------------
# Cache-Control
# --------------------------------------------------------------------------
# Directives that take no argument (RFC 9111). An argument makes
# the directive malformed: a protective one (no-store) then does
# not count as protection, a dangerous one (public, immutable)
# still counts as danger — caches disagree, so fail closed both
# ways. private/no-cache may legally carry a field-name argument,
# but then they protect only those fields, not the whole response.
_CC_NO_ARGUMENT = {"no-store", "public", "immutable",
                   "must-revalidate", "proxy-revalidate",
                   "only-if-cached", "no-transform"}
_CC_DANGEROUS = {"public", "immutable"}


def parse_cache_control(values):
    """-> (directives, problems). Directive values are True for a
    bare directive or the raw argument string. Conflicting
    duplicate directives are problems (identical repetition is
    harmless list grammar); the first occurrence wins, except a
    dangerous directive present in any copy stays present."""
    directives = {}
    problems = []
    for value in values:
        for chunk in value.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "=" in chunk:
                name, _, val = chunk.partition("=")
                name, val = name.strip().lower(), val.strip()
            else:
                name, val = chunk.lower(), True
            if name in _CC_NO_ARGUMENT and val is not True:
                problems.append(
                    "Cache-Control %s takes no argument; %s"
                    % (name, "counted as present anyway"
                       if name in _CC_DANGEROUS
                       else "not counted as protection"))
                if name not in _CC_DANGEROUS:
                    continue
                val = True
            if name in directives:
                if directives[name] != val:
                    problems.append(
                        "conflicting duplicate Cache-Control "
                        "directive %s" % name)
                continue
            directives[name] = val
    return directives, problems


def _cc_seconds(aud, site, directives, name):
    if name not in directives:
        return None
    raw = directives[name]
    if raw is True or not re.fullmatch(r"\d{1,15}", str(raw)):
        aud.add("cache-control-invalid", "medium", site["id"],
                "Cache-Control %s is not a non-negative integer" % name,
                evidence="cache-control")
        return None
    return int(raw)


def check_cache(aud, site, pol, now):
    sid = site["id"]
    headers = site["headers"]
    aud.check("cache-control", sid)
    has_session_cookie = any(c["session_cookie"] for c in site["cookies"])
    has_cookies = bool(site["cookies"]) or "set-cookie" in headers
    sensitive = site["sensitivity"] in ("authenticated", "admin") \
        or has_session_cookie \
        or (site["sensitivity"] == "api" and has_cookies)
    values = headers.get("cache-control", [])
    directives, cc_problems = parse_cache_control(values)
    for problem in sorted(set(cc_problems)):
        aud.add("cache-control-invalid", "medium", sid, problem,
                evidence="cache-control")
    # Field-selective private="..."/no-cache="..." protect only the
    # named fields; only the bare directives protect the response.
    full_private = directives.get("private") is True
    full_no_cache = directives.get("no-cache") is True
    max_age = _cc_seconds(aud, site, directives, "max-age")
    s_maxage = _cc_seconds(aud, site, directives, "s-maxage")
    publicly_cacheable = "public" in directives \
        or (s_maxage is not None and s_maxage > 0) \
        or ("immutable" in directives and max_age not in (None, 0))
    if "public" in directives and "no-store" in directives:
        aud.add("cache-control-invalid", "medium", sid,
                "Cache-Control contains both public and no-store",
                evidence="cache-control")
    if has_cookies and "public" in directives:
        aud.add("cache-sensitive-public", "critical", sid,
                "Set-Cookie/cookies combined with Cache-Control: "
                "public (shared caches may replay the response)",
                evidence="cache-control")
    elif sensitive and publicly_cacheable and "no-store" not in directives:
        aud.add("cache-sensitive-public", "critical", sid,
                "sensitive response is publicly cacheable "
                "(public/s-maxage/immutable)",
                evidence="cache-control")
    if sensitive:
        if "no-store" in directives:
            pass
        elif not values:
            aud.add("cache-sensitive-weak", "high", sid,
                    "no Cache-Control on a sensitive response "
                    "(heuristic caching may store it)",
                    evidence="cache-control")
        elif pol["sensitive_cache_mode"] == "private-no-cache" \
                and full_private and full_no_cache \
                and not publicly_cacheable:
            pass
        elif full_private and full_no_cache:
            aud.add("cache-sensitive-weak", "medium", sid,
                    "sensitive response uses private+no-cache; policy "
                    "requires no-store", evidence="cache-control")
        elif "immutable" in directives:
            aud.add("cache-sensitive-weak", "high", sid,
                    "immutable on a sensitive response",
                    evidence="cache-control")
        else:
            aud.add("cache-sensitive-weak", "medium", sid,
                    "sensitive response lacks Cache-Control: no-store",
                    evidence="cache-control")
    elif site["sensitivity"] == "api" and not values:
        aud.add("cache-sensitive-weak", "low", sid,
                "no Cache-Control on an api response",
                evidence="cache-control")
    pragma = " ".join(headers.get("pragma", [])).lower()
    if "no-cache" in pragma and not values:
        aud.add("cache-legacy", "low", sid,
                "Pragma: no-cache without Cache-Control",
                evidence="pragma")
    expires = headers.get("expires", [])
    if expires and "public" in directives:
        from email.utils import parsedate_to_datetime
        try:
            expires_dt = parsedate_to_datetime(expires[0])
        except (TypeError, ValueError):
            expires_dt = None
        if expires_dt is None:
            aud.add("cache-legacy", "low", sid,
                    "Expires header is not a valid HTTP date",
                    evidence="expires")
        elif expires_dt.tzinfo is not None and expires_dt < now:
            aud.add("cache-legacy", "low", sid,
                    "Expires is in the past while Cache-Control says "
                    "public", evidence="expires")


# --------------------------------------------------------------------------
# Cookies (exported attributes + raw Set-Cookie headers)
# --------------------------------------------------------------------------
SENSITIVE_COOKIE_NAME_RE = re.compile(
    r"(session|auth|token|jwt|sid|login|credential|secret)", re.IGNORECASE)


def _check_one_cookie(aud, site, pol, cookie, source):
    sid = site["id"]
    name = cookie["name"]
    aud.sensitive.add(name)
    max_age = cookie.get("max_age_seconds")
    if max_age is not None and max_age <= 0:
        aud.add("cookie-max-age", "info", sid,
                "deletion cookie (max-age<=0); attribute checks skipped",
                evidence=name)
        return
    same_site_raw = cookie.get("same_site")
    same_site = same_site_raw.strip().lower() \
        if isinstance(same_site_raw, str) else None
    if same_site is not None and same_site not in ("lax", "strict", "none"):
        aud.add("cookie-samesite-invalid", "medium", sid,
                "invalid SameSite value is treated as absent",
                evidence=name)
        same_site = None
    session = cookie["session_cookie"]
    sensitive_name = bool(SENSITIVE_COOKIE_NAME_RE.search(name))
    if session:
        if not cookie["secure"] or not cookie["http_only"]:
            missing = [f for f in ("secure", "http_only")
                       if not cookie[f]]
            aud.add("cookie-session-insecure", "critical", sid,
                    "session cookie missing %s" % "+".join(missing),
                    evidence=name)
        if same_site == "none":
            aud.add("cookie-session-samesite-none", "critical", sid,
                    "session cookie has SameSite=None", evidence=name)
        elif same_site is None:
            aud.add("cookie-samesite-missing", "high", sid,
                    "session cookie has no SameSite", evidence=name)
        if max_age is not None and max_age > \
                pol["session_cookie_max_age_days"] * 86400:
            aud.add("cookie-max-age", "medium", sid,
                    "session cookie max-age exceeds policy cap of %d "
                    "days" % pol["session_cookie_max_age_days"],
                    evidence=name)
    else:
        if same_site is None:
            aud.add("cookie-samesite-missing",
                    "medium" if sensitive_name else "low", sid,
                    "cookie has no SameSite", evidence=name)
        if site["scheme"] == "https" and not cookie["secure"]:
            aud.add("cookie-attributes-weak",
                    "high" if sensitive_name else "medium", sid,
                    "cookie without Secure on an https origin",
                    evidence=name)
        if not cookie["http_only"] and sensitive_name:
            aud.add("cookie-attributes-weak", "medium", sid,
                    "auth-like cookie without HttpOnly", evidence=name)
    if same_site == "none" and not cookie["secure"]:
        aud.add("cookie-samesite-none-insecure", "high", sid,
                "SameSite=None without Secure (browsers reject it)",
                evidence=name)
    lower_name = name.lower()
    if lower_name.startswith("__host-"):
        problems = []
        if not cookie["secure"]:
            problems.append("not Secure")
        if cookie.get("path") != "/":
            problems.append("Path is not /")
        if cookie.get("domain"):
            problems.append("Domain present")
        if problems:
            aud.add("cookie-prefix-violation", "high", sid,
                    "__Host- cookie violates prefix rules: %s"
                    % ", ".join(problems), evidence=name)
    elif lower_name.startswith("__secure-") and not cookie["secure"]:
        aud.add("cookie-prefix-violation", "high", sid,
                "__Secure- cookie without Secure", evidence=name)
    if cookie.get("partitioned") and not (
            cookie["secure"] and same_site == "none"):
        aud.add("cookie-partitioned-invalid", "high", sid,
                "Partitioned cookie requires Secure + SameSite=None",
                evidence=name)
    domain = cookie.get("domain")
    if domain:
        bare = domain.lstrip(".").lower()
        aud.sensitive.add(bare)
        host = site["host"]
        if bare in PUBLIC_SUFFIXES or "." not in bare:
            aud.add("cookie-domain-invalid", "critical", sid,
                    "cookie Domain is a public suffix / single label",
                    evidence=name)
        elif host != bare and not host.endswith("." + bare):
            aud.add("cookie-domain-invalid", "high", sid,
                    "cookie Domain does not match the origin host",
                    evidence=name)
        elif host != bare:
            aud.add("cookie-domain-broad", "medium", sid,
                    "cookie Domain is a parent of the origin host "
                    "(shared with all subdomains)", evidence=name)
    path = cookie.get("path")
    if path is not None and not path.startswith("/"):
        aud.add("cookie-path-invalid", "low", sid,
                "cookie Path does not start with '/'", evidence=name)
    if max_age is not None and max_age > 400 * 86400:
        aud.add("cookie-max-age", "low", sid,
                "cookie max-age exceeds the 400-day browser cap",
                evidence=name)


def _parse_set_cookie(value):
    parts = [p.strip() for p in value.split(";")]
    if not parts or "=" not in parts[0]:
        return None
    name = parts[0].split("=", 1)[0].strip()
    if not name or not COOKIE_NAME_RE.match(name):
        return None
    cookie = {"name": name, "secure": False, "http_only": False,
              "same_site": None, "domain": None, "path": None,
              "max_age_seconds": None, "partitioned": False,
              "session_cookie": bool(SENSITIVE_COOKIE_NAME_RE.search(name))}
    for attr in parts[1:]:
        if "=" in attr:
            key, _, val = attr.partition("=")
            key, val = key.strip().lower(), val.strip()
        else:
            key, val = attr.lower(), None
        if key == "secure":
            cookie["secure"] = True
        elif key == "httponly":
            cookie["http_only"] = True
        elif key == "partitioned":
            cookie["partitioned"] = True
        elif key == "samesite":
            cookie["same_site"] = val
        elif key == "domain":
            cookie["domain"] = val
        elif key == "path":
            cookie["path"] = val
        elif key == "max-age":
            if val is not None and re.fullmatch(r"-?\d{1,15}", val):
                cookie["max_age_seconds"] = int(val)
    return cookie


def check_cookies(aud, site, pol):
    sid = site["id"]
    aud.check("cookies", sid)
    cookies = list(site["cookies"])
    set_cookie_values = site["headers"].get("set-cookie", [])
    if set_cookie_values and not cookies:
        aud.add("missing-evidence", "low", sid,
                "Set-Cookie header present but no cookie attributes "
                "exported; attributes were parsed from the header",
                evidence="set-cookie")
    for value in set_cookie_values:
        cookie = _parse_set_cookie(value)
        if cookie is None:
            aud.add("schema-invalid", "medium", sid,
                    "unparseable Set-Cookie header value",
                    evidence="set-cookie")
        else:
            cookies.append(cookie)
    for cookie in cookies:
        _check_one_cookie(aud, site, pol, cookie, "export")
    by_name = {}
    for cookie in cookies:
        by_name.setdefault(cookie["name"], []).append(cookie)
    for name, group in by_name.items():
        if len(group) < 2:
            continue
        scopes = {(c.get("path"), (c.get("domain") or "").lower())
                  for c in group}
        if len(scopes) > 1:
            aud.add("cookie-duplicate-name", "medium", sid,
                    "duplicate cookie name with different Path/Domain "
                    "(shadowing)", evidence=name)
        else:
            aud.add("cookie-duplicate-name", "low", sid,
                    "duplicate cookie name with identical Path/Domain",
                    evidence=name)


# --------------------------------------------------------------------------
# Disclosure / misc / CORS
# --------------------------------------------------------------------------
DISCLOSURE_HEADERS = ("server", "x-powered-by", "x-aspnet-version",
                      "x-aspnetmvc-version", "x-generator", "x-runtime",
                      "x-version", "x-drupal-cache", "x-varnish")
_VERSION_RE = re.compile(r"\d+\.\d+")


def check_misc(aud, site, pol, htmlish):
    sid = site["id"]
    headers = site["headers"]
    aud.check("disclosure-and-misc", sid)
    for name in DISCLOSURE_HEADERS:
        for value in headers.get(name, []):
            aud.sensitive.add(value)
            if _VERSION_RE.search(value):
                aud.add("info-disclosure",
                        "medium" if name.startswith("x-aspnet") else "low",
                        sid, "%s discloses a product version" % name,
                        evidence=name)
            elif name in ("server", "x-powered-by", "x-generator"):
                aud.add("info-disclosure", "info", sid,
                        "%s discloses the product (no version)" % name,
                        evidence=name)
    if "via" in headers:
        aud.add("info-disclosure", "info", sid,
                "Via header discloses proxy chain", evidence="via")
    xcto = headers.get("x-content-type-options", [])
    if not xcto:
        aud.add("xcto-missing", "medium" if htmlish else "low", sid,
                "no X-Content-Type-Options: nosniff",
                evidence="x-content-type-options")
    elif len(xcto) > 1:
        # Single-value header: browsers compare the combined
        # header-list value with 'nosniff', so conflicting copies
        # and identical copies ('nosniff, nosniff') both fail the
        # comparison and sniffing protection is off.
        normalized = [v.strip().lower() for v in xcto]
        aud.add("xcto-missing", "medium", sid,
                "%s X-Content-Type-Options values; the combined "
                "value is not 'nosniff', so MIME-sniffing "
                "protection is off"
                % ("conflicting" if len(set(normalized)) > 1
                   else "duplicate"),
                evidence="x-content-type-options")
    elif xcto[0].strip().lower() != "nosniff":
        aud.add("xcto-missing", "medium", sid,
                "X-Content-Type-Options value is not nosniff",
                evidence="x-content-type-options")
    xss = headers.get("x-xss-protection", [])
    if xss:
        normalized = [v.strip().lower() for v in xss]
        if any(v.startswith("1") for v in normalized):
            aud.add("xss-protection-legacy", "low", sid,
                    "X-XSS-Protection blocking mode is deprecated; "
                    "remove it or set 0", evidence="x-xss-protection")
        elif len(xss) > 1 or not normalized[0].startswith("0"):
            aud.add("xss-protection-legacy", "low", sid,
                    "invalid or duplicate X-XSS-Protection value",
                    evidence="x-xss-protection")
    if "expect-ct" in headers:
        aud.add("deprecated-header", "low", sid,
                "Expect-CT is deprecated", evidence="expect-ct")
    if "public-key-pins" in headers or \
            "public-key-pins-report-only" in headers:
        aud.add("deprecated-header", "medium", sid,
                "Public-Key-Pins (HPKP) is deprecated and can lock "
                "users out", evidence="public-key-pins")
    # CORS
    acao = headers.get("access-control-allow-origin", [])
    if acao:
        aud.check("cors", sid)
        acac = [v.strip().lower() for v in headers.get(
            "access-control-allow-credentials", [])]
        # Single-value header: duplicates/invalid values are
        # rejected by browsers, but a 'true' copy still signals
        # credentialed intent for the wildcard check below.
        credentials = "true" in acac
        if len(acac) > 1 or any(v not in ("true", "false")
                                for v in acac):
            aud.add("cors-invalid", "medium", sid,
                    "duplicate or invalid "
                    "Access-Control-Allow-Credentials value",
                    evidence="access-control-allow-credentials")
        joined = ", ".join(acao)
        for value in acao:
            aud.sensitive.add(value)
        if len(acao) > 1 or "," in joined:
            aud.add("cors-invalid", "medium", sid,
                    "multiple Access-Control-Allow-Origin values are "
                    "invalid", evidence="access-control-allow-origin")
        value = acao[0].strip()
        if value == "*":
            if credentials:
                aud.add("cors-credentialed-wildcard", "critical", sid,
                        "Access-Control-Allow-Origin * with credentials "
                        "allowed", evidence="access-control-allow-origin")
            elif site["sensitivity"] in ("authenticated", "admin", "api"):
                aud.add("cors-wildcard-sensitive", "medium", sid,
                        "Access-Control-Allow-Origin * on a %s route"
                        % site["sensitivity"],
                        evidence="access-control-allow-origin")
        elif value == "null":
            aud.add("cors-invalid", "medium", sid,
                    "Access-Control-Allow-Origin null trusts sandboxed "
                    "origins", evidence="access-control-allow-origin")
        else:
            vary = " ".join(headers.get("vary", [])).lower()
            if "origin" not in vary and "*" not in vary:
                aud.add("cors-vary-missing", "low", sid,
                        "CORS response without Vary: Origin",
                        evidence="vary")

# --------------------------------------------------------------------------
# Waivers
# --------------------------------------------------------------------------
WAIVER_FIELDS = {"site_id", "rule", "requester", "approver", "reason",
                 "expires_at"}


# Zero-width / invisible format characters that must not let an
# identity hide: ZWSP, ZWNJ, ZWJ, word joiner, BOM, soft hyphen.
_ZERO_WIDTH_RE = re.compile(
    "[\\u200b\\u200c\\u200d\\u2060\\ufeff\\u00ad]")


def _normalize_identity(value):
    """Fold identity variants so self-approval cannot hide behind
    spelling: Unicode NFKC normalization (fullwidth ＡＬＩＣＥ is
    ALICE, fullwidth ＠/＋/． become @/+/.) and zero-width
    characters are stripped first; then case, separators
    (. _ - space) and the email domain are ignored, and a +tag
    suffix on the local part is stripped (alice+review@example.com
    is alice). Dots are folded as generic separators for every
    domain (fail-closed; not Gmail-specific dot handling), which
    can only make two similar names collide, never let a
    self-approval through."""
    text = unicodedata.normalize("NFKC", value)
    text = _ZERO_WIDTH_RE.sub("", text).strip().casefold()
    if "@" in text:
        text = text.split("@", 1)[0]
    text = text.split("+", 1)[0]
    return re.sub(r"[\s._\-]+", "", text)


def apply_waivers(aud, waivers, pol, reference_time, site_ids):
    """Returns (waived_findings, remaining_findings). Invalid waivers
    become findings and waive nothing."""
    valid = []  # (site_id, rule, waiver_dict)
    for waiver in waivers:
        problems = []
        if not isinstance(waiver, dict):
            aud.add("waiver-invalid", "high", None,
                    "waiver entry is not an object")
            continue
        for key in waiver:
            if key not in WAIVER_FIELDS:
                aud.sensitive.add(key)
                problems.append("unknown field")
        site_id = waiver.get("site_id")
        rule = waiver.get("rule")
        requester = waiver.get("requester")
        approver = waiver.get("approver")
        reason = waiver.get("reason")
        expires_raw = waiver.get("expires_at")
        for person in (requester, approver, reason):
            if isinstance(person, str) and person:
                aud.sensitive.add(person)
        if not isinstance(site_id, str) or site_id not in site_ids:
            problems.append("unknown site")
        if not isinstance(rule, str) or rule not in RULES:
            problems.append("unknown rule")
        if not isinstance(requester, str) \
                or not _normalize_identity(requester):
            problems.append("missing requester")
        if not isinstance(approver, str) \
                or not _normalize_identity(approver):
            problems.append("missing approver")
        if isinstance(requester, str) and isinstance(approver, str) \
                and _normalize_identity(requester) \
                and _normalize_identity(requester) == \
                _normalize_identity(approver):
            problems.append("requester and approver are the same person")
        if not isinstance(reason, str) or len(reason.strip()) < 8:
            problems.append("reason missing or too short")
        expires = parse_time_or_date(expires_raw)
        if expires is None:
            problems.append("expires_at missing or not a date/datetime")
        elif reference_time is not None:
            if expires <= reference_time:
                problems.append("waiver already expired")
            elif expires - reference_time > timedelta(
                    days=pol["max_waiver_days"]):
                problems.append(
                    "waiver expiry exceeds %d-day cap"
                    % pol["max_waiver_days"])
        if problems:
            aud.add("waiver-invalid", "high",
                    site_id if isinstance(site_id, str)
                    and site_id in site_ids else None,
                    "invalid waiver: %s" % "; ".join(sorted(set(problems))),
                    evidence=rule if isinstance(rule, str)
                    and rule in RULES else "waiver")
            continue
        valid.append((site_id, rule, waiver))

    waived, remaining = [], []
    used = set()
    for finding in aud.findings:
        match = None
        for index, (site_id, rule, waiver) in enumerate(valid):
            if finding["site"] == site_id and finding["rule"] == rule:
                match = index
                break
        if match is None:
            remaining.append(finding)
            continue
        rule = finding["rule"]
        sensitivity = aud.site_sensitivity.get(finding["site"])
        if rule in UNWAIVABLE_RULES or (
                rule in UNWAIVABLE_SENSITIVE_RULES
                and sensitivity in ("authenticated", "admin")):
            remaining.append(finding)
            aud.add("waiver-invalid", "high", finding["site"],
                    "rule %s is unwaivable%s" % (
                        rule, " on authenticated/admin sites"
                        if rule in UNWAIVABLE_SENSITIVE_RULES else ""),
                    evidence=rule)
            # The waiver-invalid finding itself must not be waived.
            remaining.append(aud.findings.pop())
            continue
        used.add(match)
        entry = dict(finding)
        waiver = valid[match][2]
        entry["waiver"] = {
            "requester": waiver["requester"],
            "approver": waiver["approver"],
            "reason": waiver["reason"],
            "expires_at": waiver["expires_at"],
        }
        waived.append(entry)
    for index, (site_id, rule, waiver) in enumerate(valid):
        if index not in used:
            # A waiver matching nothing is stale bookkeeping, not a
            # failure — but it must be visible: info severity makes
            # the verdict PASS_WITH_WARNINGS (exit 1), never a clean
            # PASS and never PASS_WITH_WAIVERS. A dead waiver left
            # in policy could silently cover a future regression.
            remaining.append({
                "rule": "waiver-invalid", "severity": "info",
                "site": site_id,
                "message": "waiver matches no finding (stale waiver)",
                "evidence": rule,
                "remediation": REMEDIATION["waiver-invalid"],
            })
    return waived, remaining


# --------------------------------------------------------------------------
# Fingerprint: canonical, order-insensitive, value-sensitive.
# --------------------------------------------------------------------------
def _canonical_site(site):
    headers = {}
    for name, values in site.get("headers", {}).items() \
            if isinstance(site.get("headers"), dict) else []:
        if isinstance(values, list):
            headers.setdefault(str(name).lower(), []).extend(
                str(v).strip(" \t") for v in values)
    cookies = []
    for cookie in site.get("cookies", []) or []:
        if isinstance(cookie, dict):
            cookies.append({k: cookie.get(k) for k in sorted(COOKIE_FIELDS)})
    cookies.sort(key=lambda c: json.dumps(c, sort_keys=True, default=str))
    return {"id": site.get("id"), "origin": site.get("origin"),
            "sensitivity": site.get("sensitivity"),
            "headers": headers, "cookies": cookies}


def fingerprint(export, effective):
    sites = []
    if isinstance(export, dict) and isinstance(export.get("sites"), list):
        sites = [_canonical_site(s) for s in export["sites"]
                 if isinstance(s, dict)]
    sites.sort(key=lambda s: str(s.get("id")))
    policy = {k: v for k, v in effective.items() if k != "waivers"}
    waivers = sorted(
        (json.dumps(w, sort_keys=True, default=str)
         for w in effective.get("waivers", []) if isinstance(w, dict)))
    canonical = {
        "environment": export.get("environment")
        if isinstance(export, dict) else None,
        "sites": sites,
        "policy": policy,
        "waivers": [json.loads(w) for w in waivers],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------------------
# Audit orchestration + report
# --------------------------------------------------------------------------
def audit(export, merged_policy, now):
    aud = Auditor()
    pol = effective_policy(merged_policy, aud)
    meta, sites = validate_export(aud, export)

    aud.check("export-freshness")
    generated = meta["generated_at"]
    if generated is None:
        aud.skip("export-freshness", None, "generated_at invalid/missing")
    else:
        if generated > now + timedelta(seconds=FUTURE_SKEW_SECONDS):
            aud.add("future-export", "high", None,
                    "generated_at is in the future",
                    evidence="generated_at")
        elif now - generated > timedelta(hours=pol["max_export_age_hours"]):
            aud.add("stale-export", "high", None,
                    "export is older than %d hours"
                    % pol["max_export_age_hours"], evidence="generated_at")
    if pol["expected_environment"] is not None:
        aud.check("environment-pin")
        if meta["environment"] != pol["expected_environment"]:
            aud.add("environment-mismatch", "high", None,
                    "environment does not match the policy pin",
                    evidence="environment")
    if not sites:
        aud.add("empty-export", "high", None,
                "export contains no valid sites", evidence="sites")

    for site in sites:
        csp_info = check_csp(aud, site, pol)
        check_hsts(aud, site, pol, meta["environment"])
        check_framing(aud, site, pol)
        check_referrer(aud, site, pol)
        check_permissions_policy(aud, site, pol)
        check_cross_origin(aud, site, pol)
        check_cache(aud, site, pol, now)
        check_cookies(aud, site, pol)
        check_misc(aud, site, pol, csp_info["htmlish"])

    reference = generated or now
    waived, remaining = apply_waivers(
        aud, pol.get("waivers", []), pol, reference,
        {s["id"] for s in sites})

    def sort_key(f):
        return (SEVERITY_RANK[f["severity"]], f["rule"],
                 f["site"] or "", f["message"], f["evidence"])

    remaining.sort(key=sort_key)
    waived.sort(key=sort_key)

    blocking = [f for f in remaining
                if f["severity"] in ("critical", "high", "medium")]
    warnings = [f for f in remaining if f["severity"] in ("low", "info")]
    if blocking:
        verdict = "FAIL"
    elif waived:
        verdict = "PASS_WITH_WAIVERS"
    elif warnings:
        verdict = "PASS_WITH_WARNINGS"
    else:
        verdict = "PASS"

    risk = min(100, sum(RISK_WEIGHTS[f["severity"]] for f in remaining)
               + sum(RISK_WEIGHTS[f["severity"]] // 4 for f in waived))

    site_summaries = []
    for site in sites:
        site_findings = [f for f in remaining if f["site"] == site["id"]]
        counts = {sev: sum(1 for f in site_findings
                           if f["severity"] == sev) for sev in SEVERITIES}
        site_summaries.append({
            "id": site["id"], "origin": site["origin"],
            "sensitivity": site["sensitivity"],
            "risk_score": min(100, sum(
                RISK_WEIGHTS[f["severity"]] for f in site_findings)),
            "finding_counts": counts,
        })

    plan = []
    seen_plan = set()
    for finding in remaining:
        if finding["severity"] == "info":
            continue
        key = (finding["rule"], finding["site"])
        if key in seen_plan:
            continue
        seen_plan.add(key)
        plan.append({
            "priority": len(plan) + 1,
            "rule": finding["rule"],
            "severity": finding["severity"],
            "site": finding["site"],
            "action": finding["remediation"],
        })

    report = {
        "tool": "http-security-headers-csp-guard",
        "version": VERSION,
        "verdict": verdict,
        "exit_code": 0 if verdict == "PASS" else 1,
        "risk_score": risk,
        "generated_at": meta["generated_at_raw"],
        "environment": meta["environment"],
        "policy_source": None,  # filled by caller
        "effective_policy": {k: v for k, v in pol.items()
                             if k != "waivers"},
        "waiver_count": len(pol.get("waivers", [])),
        "fingerprint": fingerprint(export, pol),
        "counts": {
            "sites": len(sites),
            "findings": len(remaining),
            "waived_findings": len(waived),
            "findings_by_severity": {
                sev: sum(1 for f in remaining if f["severity"] == sev)
                for sev in SEVERITIES},
            "checks_run": aud.checks_run,
            "checks_skipped": len(aud.skipped),
            "checks_eligible": aud.checks_run + len(aud.skipped),
        },
        "skipped_checks": aud.skipped,
        "sites": site_summaries,
        "findings": remaining,
        "waived_findings": waived,
        "remediation_plan": plan,
    }
    return report, aud


# --------------------------------------------------------------------------
# Structural masking. Position-aware: structural fields (rule ids,
# severities, verdict, header/directive names in evidence position for
# known rules) stay readable even if a site id equals one; sensitive
# values are replaced wherever they appear in free-text fields,
# including repr/JSON-escaped forms.
# --------------------------------------------------------------------------
_STRUCTURAL_KEYS = {"rule", "severity", "verdict", "tool", "version",
                    "sensitivity", "environment", "policy_source",
                    "generated_at", "exit_code", "risk_score",
                    "waiver_count", "priority", "check", "counts",
                    "findings_by_severity", "finding_counts",
                    "effective_policy", "expires_at", "remediation",
                    "action"}
_POSITION_MASKED_KEYS = {"site", "id", "origin", "requester", "approver",
                         "reason", "fingerprint"}


def _masked_variants(sensitive):
    variants = set()
    for value in sensitive:
        if not isinstance(value, str) or len(value) < 2:
            continue
        variants.add(value)
        variants.add(json.dumps(value, ensure_ascii=False)[1:-1])
        variants.add(repr(value)[1:-1])
    # Longest first so longer secrets win over their substrings.
    return sorted(variants, key=len, reverse=True)


def _mask_text(text, variants):
    for variant in variants:
        if variant in text:
            text = text.replace(variant, "masked")
    return text


STRUCTURAL_TOKENS = (
    set(RULES) | CSP_KNOWN_DIRECTIVES | PP_KNOWN_FEATURES
    | set(SEVERITIES) | set(SENSITIVITIES)
    | {"content-security-policy", "content-security-policy-report-only",
       "strict-transport-security", "x-frame-options", "referrer-policy",
       "permissions-policy", "feature-policy",
       "cross-origin-opener-policy", "cross-origin-embedder-policy",
       "cross-origin-resource-policy", "cache-control", "set-cookie",
       "x-content-type-options", "x-xss-protection", "expect-ct",
       "public-key-pins", "access-control-allow-origin", "vary",
       "content-type", "access-control-allow-credentials",
       "pragma", "expires", "via", "max-age", "generated_at",
       "environment", "sites", "origin", "sensitivity", "headers",
       "cookies", "waiver", "report-uri", "report-to", "sandbox",
       "upgrade-insecure-requests", "block-all-mixed-content",
       "require-trusted-types-for", "cross-origin-opener-policy-report-only",
       "cross-origin-embedder-policy-report-only"})


def mask_report(report, aud):
    variants = _masked_variants(aud.sensitive)

    def walk(node, key=None):
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                # Evidence that is exactly a structural token (header /
                # directive / rule name) stays readable even if a site
                # id equals it — except for cookie/unknown-field rules
                # whose evidence is a user-chosen name.
                if k == "evidence" and isinstance(v, str) \
                        and v in STRUCTURAL_TOKENS \
                        and not str(node.get("rule", "")).startswith(
                            "cookie-") \
                        and node.get("rule") not in (
                            "unknown-field", "waiver-invalid"):
                    out[k] = v
                elif k == "reason" and "check" in node:
                    out[k] = v  # skipped-check reason: generic text
                else:
                    out[k] = walk(v, k)
            return out
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if isinstance(node, str):
            if key in _POSITION_MASKED_KEYS:
                return "masked"
            if key in _STRUCTURAL_KEYS:
                return node
            return _mask_text(node, variants)
        return node

    masked = walk(report)
    # Effective policy can contain the pinned environment name only;
    # waiver people/reasons live under position-masked keys already.
    return masked

# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def render_text(report, mode="check"):
    lines = []
    counts = report["counts"]
    lines.append("Verdict: %s (exit %d)  risk_score: %d/100"
                 % (report["verdict"], report["exit_code"],
                    report["risk_score"]))
    lines.append("Environment: %s  generated_at: %s  policy_source: %s"
                 % (report["environment"], report["generated_at"],
                    report["policy_source"]))
    lines.append("Sites: %d  findings: %d (critical %d, high %d, "
                 "medium %d, low %d, info %d)  waived: %d"
                 % (counts["sites"], counts["findings"],
                    counts["findings_by_severity"]["critical"],
                    counts["findings_by_severity"]["high"],
                    counts["findings_by_severity"]["medium"],
                    counts["findings_by_severity"]["low"],
                    counts["findings_by_severity"]["info"],
                    counts["waived_findings"]))
    lines.append("Checks: %d run / %d eligible (%d skipped)"
                 % (counts["checks_run"], counts["checks_eligible"],
                    counts["checks_skipped"]))
    lines.append("Fingerprint: %s" % report["fingerprint"])
    if mode == "summary":
        return "\n".join(lines) + "\n"
    if report["findings"] and mode != "plan":
        lines.append("")
        lines.append("Findings (severity order):")
        for f in report["findings"]:
            lines.append("- [%s] %s site=%s: %s%s"
                         % (f["severity"], f["rule"], f["site"],
                            f["message"],
                            " (%s)" % f["evidence"] if f["evidence"]
                            else ""))
            lines.append("    fix: %s" % f["remediation"])
    if report["waived_findings"] and mode != "plan":
        lines.append("")
        lines.append("Waived findings (never a clean PASS):")
        for f in report["waived_findings"]:
            w = f["waiver"]
            lines.append("- [%s] %s site=%s: %s (waived by %s, expires "
                         "%s)" % (f["severity"], f["rule"], f["site"],
                                  f["message"], w["approver"],
                                  w["expires_at"]))
    if report["skipped_checks"] and mode != "plan":
        lines.append("")
        lines.append("Skipped checks:")
        for s in report["skipped_checks"]:
            lines.append("- %s site=%s: %s"
                         % (s["check"], s["site"], s["reason"]))
    if report["remediation_plan"]:
        lines.append("")
        lines.append("Remediation plan (priority order):")
        for item in report["remediation_plan"]:
            lines.append("%d. [%s] %s site=%s: %s"
                         % (item["priority"], item["severity"],
                            item["rule"], item["site"], item["action"]))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Template (must PASS clean) and explain
# --------------------------------------------------------------------------
def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _healthy_headers(nonce, frame_ancestors, xfo, cache):
    return {
        "Content-Type": ["text/html; charset=utf-8"],
        "Content-Security-Policy": [
            "default-src 'self'; "
            "script-src 'nonce-%s' 'strict-dynamic'; "
            "style-src 'self'; img-src 'self' data:; font-src 'self'; "
            "connect-src 'self'; media-src 'self'; worker-src 'self'; "
            "manifest-src 'self'; object-src 'none'; base-uri 'self'; "
            "frame-ancestors %s; form-action 'self'; "
            "upgrade-insecure-requests" % (nonce, frame_ancestors)],
        "Strict-Transport-Security": [
            "max-age=31536000; includeSubDomains"],
        "X-Frame-Options": [xfo],
        "X-Content-Type-Options": ["nosniff"],
        "Referrer-Policy": ["strict-origin-when-cross-origin"],
        "Permissions-Policy": [
            "camera=(), microphone=(), geolocation=(), payment=(self), "
            "usb=(), serial=(), bluetooth=(), display-capture=(), "
            "clipboard-read=(self), clipboard-write=(self), "
            "fullscreen=(self), autoplay=(self)"],
        "Cross-Origin-Opener-Policy": ["same-origin"],
        "Cross-Origin-Embedder-Policy": ["require-corp"],
        "Cross-Origin-Resource-Policy": ["same-origin"],
        "Cache-Control": [cache],
    }


def template_export(now):
    nonce = base64.b64encode(secrets.token_bytes(18)).decode("ascii")
    return {
        "schema_version": 1,
        "generated_at": _iso(now),
        "environment": "production",
        "policy": template_policy(),
        "sites": [
            {
                "id": "app-authenticated",
                "origin": "https://app.example.com",
                "sensitivity": "authenticated",
                "headers": _healthy_headers(
                    nonce, "'none'", "DENY", "no-store"),
                "cookies": [{
                    "name": "__Host-session",
                    "secure": True, "http_only": True,
                    "same_site": "Strict", "domain": None, "path": "/",
                    "max_age_seconds": 86400, "partitioned": False,
                    "session_cookie": True,
                }],
            },
            {
                "id": "www-public",
                "origin": "https://www.example.com",
                "sensitivity": "public",
                "headers": _healthy_headers(
                    nonce, "'self'", "SAMEORIGIN",
                    "public, max-age=3600"),
                "cookies": [],
            },
        ],
    }


def template_policy():
    return {
        "expected_environment": "production",
        "max_export_age_hours": 72,
        "hsts_min_max_age": 31536000,
        "hsts_require_include_subdomains": True,
        "require_csp_sensitivities": ["public", "authenticated", "admin"],
        "require_frame_protection_sensitivities": ["authenticated",
                                                   "admin"],
        "referrer_policy_required_sensitivities": ["authenticated",
                                                   "admin"],
        "coop_required_sensitivities": ["authenticated", "admin"],
        "coep_required_sensitivities": [],
        "sensitive_cache_mode": "no-store",
        "session_cookie_max_age_days": 30,
        "max_waiver_days": 90,
        "permissions_policy_required": False,
        "allow_unsafe_inline_style": False,
        "waivers": [],
    }


def explain(rule):
    if rule is None:
        lines = ["Known rules (%d):" % len(RULES)]
        for name in sorted(RULES):
            marker = " [unwaivable]" if name in UNWAIVABLE_RULES else ""
            lines.append("- %s: %s%s" % (name, RULES[name][0], marker))
        return "\n".join(lines) + "\n"
    if rule not in RULES:
        raise InputError("unknown rule id")
    title, remediation, explanation = RULES[rule]
    lines = ["%s: %s" % (rule, title), "", explanation, "",
             "Remediation: %s" % remediation]
    if rule in UNWAIVABLE_RULES:
        lines.append("Waivers: never waivable (hard floor / integrity).")
    elif rule in UNWAIVABLE_SENSITIVE_RULES:
        lines.append("Waivers: unwaivable on authenticated/admin sites; "
                     "waivable elsewhere with independent approval.")
    else:
        lines.append("Waivers: scoped site+rule waiver with independent "
                     "approver, reason and expiry within the cap.")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("error: %s\n" % message)
        raise SystemExit(2)


def build_parser():
    parser = _Parser(prog="http_security_headers_csp_guard")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("export", help="normalized export JSON")
        p.add_argument("--policy",
                       help="policy JSON (overrides embedded fields)")
        p.add_argument("--json", action="store_true",
                       help="emit the JSON report instead of text")
        p.add_argument("--format", choices=("text", "json"),
                       default=None)
        p.add_argument("--masked", action="store_true",
                       help="structurally mask ids/origins/cookie names/"
                            "nonces/waiver people in the report")
        p.add_argument("--now", "--as-of", dest="now",
                       help="ISO-8601 reference time (deterministic "
                            "tests)")

    common(sub.add_parser(
        "check", help="audit an export; exit 0 PASS, 1 findings, "
                      "2 input error"))
    common(sub.add_parser("summary", help="verdict + counts only"))
    common(sub.add_parser("plan", help="prioritized remediation plan"))
    fp = sub.add_parser("fingerprint",
                        help="print canonical fingerprint; exit 0, "
                             "2 on input error")
    fp.add_argument("export")
    fp.add_argument("--policy")
    tpl = sub.add_parser("template",
                         help="print a healthy example export "
                              "(passes check)")
    tpl.add_argument("--policy", action="store_true",
                     help="print the template policy instead")
    tpl.add_argument("--now", "--as-of", dest="now")
    exp = sub.add_parser("explain",
                         help="explain one rule id (or list all)")
    exp.add_argument("rule", nargs="?")
    return parser


def _resolve_now(value):
    if value is None:
        return datetime.now(timezone.utc)
    parsed = parse_time(value)
    if parsed is None:
        raise InputError("--now must be timezone-aware ISO-8601")
    return parsed


def _load_export_and_policy(args):
    export = load_json_file(args.export, "export")
    if not isinstance(export, dict):
        raise InputError("export must be a JSON object")
    embedded = {}
    if "policy" in export:
        if export["policy"] is None:
            raise InputError("embedded policy must be an object")
        embedded = validate_policy(export["policy"], "embedded policy")
    caller = {}
    if getattr(args, "policy", None):
        raw = load_json_file(args.policy, "policy")
        if raw is None:
            raise InputError("policy must be a JSON object")
        caller = validate_policy(raw, "policy")
    merged = dict(embedded)
    merged.update(caller)
    if caller and embedded:
        source = "caller-supplied+embedded"
    elif caller:
        source = "caller-supplied"
    elif embedded:
        source = "embedded"
    else:
        source = "defaults"
    return export, merged, source


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_usage(sys.stderr)
        return 2
    try:
        if args.command == "template":
            now = _resolve_now(args.now)
            payload = template_policy() if args.policy \
                else template_export(now)
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            return 0
        if args.command == "explain":
            sys.stdout.write(explain(args.rule))
            return 0
        export, merged, source = _load_export_and_policy(args)
        if args.command == "fingerprint":
            pol = effective_policy(merged, Auditor())
            sys.stdout.write(fingerprint(export, pol) + "\n")
            return 0
        now = _resolve_now(args.now)
        report, aud = audit(export, merged, now)
        report["policy_source"] = source
        if args.masked:
            report = mask_report(report, aud)
        if args.json or args.format == "json":
            sys.stdout.write(json.dumps(report, indent=2,
                                        ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(render_text(report, mode=args.command))
        return report["exit_code"]
    except InputError as exc:
        wants_json = getattr(args, "json", False) \
            or getattr(args, "format", None) == "json"
        if wants_json:
            sys.stdout.write(json.dumps({
                "tool": "http-security-headers-csp-guard",
                "version": VERSION,
                "verdict": "INPUT_ERROR",
                "exit_code": 2,
                "error": str(exc),
            }, indent=2) + "\n")
        else:
            sys.stderr.write("INPUT_ERROR: %s\n" % exc)
        return 2
    except BrokenPipeError:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
