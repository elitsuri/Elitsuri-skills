---
name: http-security-headers-csp-guard
description: Gate a release offline by auditing a JSON export of HTTP response security headers per site/route — a real CSP parser with directive fallback resolution (script/style/worker/frame chains, non-fetch directives never fall back, duplicate directives first-wins, nonce/hash base64+strength+predictability validation, unsafe-inline/eval/hashes evaluated for effective script/style -elem/-attr variants too (nonces do not apply to -attr), strict-dynamic interplay, wildcards and bare-scheme wildcards (https:/ws:/ftp: and https://*/wss://* match every origin with that scheme) across every effective fetch directive grouped by source directive, data:/blob: script sources, http sources on https, object-src/base-uri/frame-ancestors/form-action, sandbox escape combos, report-to/Reporting-Endpoints, multiple-policy intersection, Report-Only is not enforcement), HSTS (strict RFC 6797 grammar — unquoted max-age, no spaces around '=', includeSubDomains/preload take no value — max-age floor, preload validity, first-header-wins, ignored over http), framing (X-Frame-Options vs frame-ancestors conflicts), Referrer-Policy last-valid-wins, Permissions-Policy parser (sensitive features granted to * or cross-origin, malformed fails closed, legacy Feature-Policy), COOP/COEP/CORP enums and isolation consistency, Cache-Control on sensitive responses (public/s-maxage/Set-Cookie+public critical), cookie attributes (session Secure/HttpOnly/SameSite, __Host-/__Secure- prefixes, CHIPS partitioning, domain breadth/public suffixes, duplicate-name shadowing, raw Set-Cookie parsing), version-disclosure headers, CORS wildcards, duplicate single-value headers (combined 'nosniff, nosniff' is not nosniff), and scriptable content types (SVG/XML/XHTML require CSP like HTML) — with strict schema (unknown fields, present-but-null, booleans are not ints, duplicate JSON keys and site ids, CRLF/header-injection never echoed, hostile magnitudes as clean input errors, stale/future/empty exports never clean-PASS), policy hard floors the export cannot weaken (policy_source reported, gate policy via --policy), scoped independently-approved expiring waivers that never yield a clean PASS and cannot waive hard-floor rules, a structurally masked shareable report (ids/origins/cookie names/nonces/waiver people masked position-aware), a canonical order-insensitive CI fingerprint, honest checks-run/skipped denominators, severity-ordered findings with remediation, a prioritized plan and a deterministic 0-100 risk score. Offline, read-only, no API keys, no network; not a live scanner and PASS is not proof of security.
version: 1.0.1
---

# HTTP Security Headers & CSP Guard

Use this skill before a release, after a framework/proxy/CDN change,
or during a security review: given a normalized JSON export of
response headers per site/route (schema in `docs/protocol.md`), it
decides whether the header posture meets the gate policy — using a
real CSP parser with fallback resolution, not substring grepping. It
never fetches a URL, resolves DNS, or writes a file. `template` emits
a healthy example that passes `check` clean.

## The hard gate: what is never done

- **No verdict on hostile or malformed input.** Exit `0` is a clean
  PASS only; `1` is any findings verdict (FAIL, PASS_WITH_WARNINGS,
  PASS_WITH_WAIVERS); `2` is an input/usage error: invalid JSON,
  duplicate keys, NaN/Infinity/non-finite numbers, huge integers,
  nesting over 100 levels, lone surrogates, invalid UTF-8, input over
  5 MB, counts/lengths beyond plausibility caps, malformed policy —
  all as a clean error with no traceback and no echoed file content.
- **Unknown/missing data fails closed.** An unknown field anywhere, a
  missing required field, a wrong type (booleans are not integers),
  or a present-but-null object/list is a FAIL finding, never silently
  ignored; only named nullable scalars may be `null`. Structurally
  broken sites/cookies are excluded from dependent checks and those
  checks count as skipped (with reasons), never as passed. Duplicate
  site ids keep the first copy only. Zero valid sites FAILs
  (`empty-export`): empty proves nothing.
- **Header injection is critical and never echoed.** CR/LF or control
  characters in a value are `header-injection`; the raw value never
  appears in any report, masked or not. Obs-fold, invalid header
  names, case-duplicated headers and oversized values are flagged.
- **CSP is parsed, with fallback.** Effective sources are resolved
  through the real fallback chains (worker→child→script→default;
  frame→child→default; elem/attr→base→default; other fetch→default).
  `base-uri`, `form-action`, `frame-ancestors`, `sandbox` and
  `report-*` do **not** fall back — a strict `default-src` does not
  cover them. Duplicate directives: first wins, rest flagged.
  Multiple CSP headers are an intersection: each is evaluated and
  findings unioned, so a permissive second policy relaxes nothing.
  Report-Only alone is not enforcement. Every effective directive
  is evaluated — explicit `script-src-elem`/`-attr` and
  `style-src-elem`/`-attr` included — with findings grouped by the
  source directive that supplied the tokens, so fallback
  inheritance is reported once, listing the effective directives
  affected. `'unsafe-inline'` script is critical/high unless a
  nonce/hash makes browsers ignore it for script elements (info);
  nonces/hashes do not apply to `-attr`, so `'unsafe-inline'` in
  effective `script-src-attr` is the inline-event-handler vector
  (critical/high). A bare scheme source (`https:`, `ws:`, `ftp:`)
  — and equally the host form `https://*` / `wss://*` — is a
  wildcard matching every origin with that scheme
  (`csp-scheme-wildcard`, severity per effective directive,
  comparable to `*`, `frame-ancestors` included; `default-src
  https:` propagates through fallback and is attributed once).
  The CSP requirement covers scriptable document types (HTML,
  XHTML, SVG, XML/`+xml`); only a well-formed non-scriptable
  Content-Type downgrades it, and malformed/missing Content-Type
  fails closed. Opaque schemes
  (`data:`/`blob:`/`filesystem:`/`mediastream:`) are graded per
  directive, with `data:`/`blob:` in img/font/media allowed.
  `'strict-dynamic'` host-allowlist interplay is modelled.
  Nonce/hash values are base64-, strength- and
  predictability-validated (repeated patterns — including base64
  of a repeated word — and sequential alphanumeric runs with
  wraparound flagged, high with `'strict-dynamic'`) and never
  printed. `trusted-types *` is info; named policies are trusted
  as-is.
- **Sensitive responses are never publicly cacheable.** Authenticated/
  admin routes, session cookies, and api routes with cookies require
  `Cache-Control: no-store` (or bare `private`+`no-cache` only if
  policy explicitly selects that mode; field-selective
  `private="..."` does not count). `no-store=foo` is malformed and
  is not protection, while `public=foo` still counts as danger.
  `public`/`s-maxage`/`immutable`, and any Set-Cookie + `public`
  combination, are critical and unwaivable.
- **Single-value headers sent twice do not parse.** Conflicting or
  identical duplicates of `X-Content-Type-Options` (combined
  `nosniff, nosniff` ≠ `nosniff`), `X-Frame-Options`, COOP/COEP/CORP
  and `Content-Type` are flagged and credited as no protection.
  List headers (CSP, Referrer-Policy, Permissions-Policy,
  Cache-Control, Set-Cookie) are exempt — repetition is their
  grammar. COEP `unsafe-none` beside an isolating COOP is a low
  isolation note.
- **Session cookies get session-grade rules.** Secure + HttpOnly +
  SameSite Lax/Strict; `SameSite=None` on a session cookie is
  critical and unwaivable. `__Host-`/`__Secure-` prefix rules, CHIPS
  `Partitioned` requirements, cookie-domain breadth/public-suffix
  checks and duplicate-name shadowing are enforced. Raw `Set-Cookie`
  headers are parsed too; a Set-Cookie header with no exported
  attributes is `missing-evidence`.
- **Policy cannot weaken hard floors.** HSTS max-age floor 15552000,
  export-age cap 720h, waiver-expiry cap 180 days, session-cookie
  lifetime cap 90 days, `includeSubDomains` required, and CSP/frame/
  referrer/COOP coverage on authenticated+admin cannot be lowered by
  embedded or caller policy; a weakening attempt is a finding and the
  floor stays in force. The report shows `policy_source` and the
  `effective_policy` that actually judged the export. Prefer
  `--policy` (operator-pinned) over embedded policy, and pin
  `"waivers": []` explicitly — omitted fields merge in from the
  embedded policy.
- **Waivers never produce a clean PASS.** Scoped to one site + one
  rule, requester ≠ approver (NFKC normalization, zero-width
  stripping and separator/case/email-domain/`+tag` variants folded,
  so fullwidth `ＡＬＩＣＥ`, `alice`+U+200B and `alice@x` cannot
  approve `alice+review@x`),
  reason required, expiry required and within the cap. Invalid
  waivers waive nothing and are findings. Integrity and hard-floor
  rules are unwaivable; `csp-unsafe-eval`, `csp-unsafe-inline`,
  `csp-wildcard-script`, `csp-scheme-wildcard`, `csp-scheme-source`
  and `frame-protection-missing` are unwaivable on
  authenticated/admin.
  Waived findings are listed separately; verdict
  `PASS_WITH_WAIVERS` exits 1. A waiver matching no finding is
  stale: info severity, verdict `PASS_WITH_WARNINGS` — never a
  clean PASS, never `PASS_WITH_WAIVERS`.
- **Masked reports leak nothing.** `--masked` structurally masks site
  ids, origins/hosts, cookie names/domains, nonce/hash values, report
  endpoints, waiver people/reasons and the fingerprint — including
  repr/JSON-escaped forms — while structural words (rule ids, header
  and directive names) stay readable even if a site id equals one.

## Workflow

1. Export headers per route into the schema (`docs/protocol.md`);
   `template` shows a passing shape. Mark each route's sensitivity
   honestly — `admin`/`authenticated` get the strict rules.
2. Pin the gate policy in a file the exporter cannot edit; pass it
   with `--policy`. Set `expected_environment` so staging headers
   cannot pass a production gate.
3. Run `check` in CI (see `templates/ci-workflow.yml`). Only exit 0
   is green. Attach `--json --masked` output to tickets/audits.
4. Fix by the prioritized remediation plan (severity-ordered,
   deduplicated per rule+site). `explain <rule-id>` gives the full
   rationale and remediation for any rule.
5. Waive only with an independent approver, a concrete reason and a
   short expiry; revisit before expiry. Track posture drift with
   `fingerprint` (canonical: site/cookie order and header-name case
   normalized, header values stripped of leading/trailing
   space/tab only, internal whitespace and value case significant;
   `generated_at`/`schema_version` excluded).

## Commands

```bash
python3 scripts/http_security_headers_csp_guard.py template > export.json
python3 scripts/http_security_headers_csp_guard.py check export.json --policy gate-policy.json
python3 scripts/http_security_headers_csp_guard.py check export.json --json --masked
python3 scripts/http_security_headers_csp_guard.py summary export.json
python3 scripts/http_security_headers_csp_guard.py plan export.json
python3 scripts/http_security_headers_csp_guard.py fingerprint export.json
python3 scripts/http_security_headers_csp_guard.py explain csp-unsafe-inline
```

`--now <ISO-8601>` pins the reference time for deterministic tests.
Text output is the default; `--json` (or `--format json`) emits the
full machine-readable report: verdict, exit code, risk score,
effective policy, fingerprint, honest check denominators, skipped
checks with reasons, per-site summaries, severity-ordered findings,
waived findings and the remediation plan.

## Interpreting results

- Risk score: critical 25 / high 12 / medium 5 / low 2 / info 0,
  waived findings at quarter weight, capped at 100. It ranks
  remediation; it is not a probability of compromise.
- `checks_skipped` tells you what the export could not prove. A PASS
  with skipped checks is impossible by construction (skips come with
  schema findings), but a thin export can still hide routes you never
  exported — coverage of the route inventory is on you.
- Info findings (e.g. generic `Server` banner, `blob:` workers,
  report-only COOP) make the verdict `PASS_WITH_WARNINGS` (exit 1):
  visible, deliberate, never silently green.

## Limitations

Static export only — not a live scanner. It cannot see headers added
by intermediaries after export, `<meta>` CSP, nonce reuse across
responses, or whether an exported nonce is truly random per response
(only length/encoding and blatant predictability patterns).
Explicit allowlists are trusted as written: named host sources,
named embedder/form origins, Permissions-Policy origin grants and
named Trusted Types policies are graded for breadth only — the tool
does not judge a named third party's reputation or a policy's
implementation (`trusted-types *` is reported at info). HSTS
grammar is strict RFC 6797: quoted `max-age`, spaces around `=`, and
`includeSubDomains=false`-style values are rejected, not repaired. The public-suffix list is a small built-in
sample, not the full PSL. PASS means "no static failures found in
this export", never "this site is secure"; pair it with a live
scanner and code review.
