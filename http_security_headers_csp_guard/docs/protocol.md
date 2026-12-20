# Protocol: normalized HTTP security-headers export

One JSON object describing the response security headers of every
site/route you want to gate before release. The tool is offline and
read-only: it never fetches a URL, resolves DNS, or opens a socket.
`template` emits a healthy example that passes `check` clean.

## Export

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-20T12:00:00Z",
  "environment": "production",
  "policy": { "...": "optional, see Policy" },
  "sites": [ { "...": "see Site" } ]
}
```

- `schema_version` optional; if present it must be exactly the
  integer `1` — boolean `true` and float `1.0` are rejected too,
  even though they compare equal to `1` in some languages
  (anything else is an input error, exit 2).
- `generated_at` required, timezone-aware ISO-8601. Date-only/naive
  values are findings, never assumed UTC. Older than policy
  `max_export_age_hours` (hard cap 720h) FAILs (`stale-export`); more
  than 5 minutes in the future FAILs (`future-export`).
- `environment` required string. `prod`/`production` enable
  production expectations (e.g. HSTS severity). Policy
  `expected_environment` pins it.
- Unknown fields at any level are FAIL findings (`unknown-field`),
  never silently ignored. Present-but-null objects/lists are rejected;
  only the nullable scalars marked `?` below may be `null`. Booleans
  are not integers. An export with zero valid sites FAILs
  (`empty-export`): empty proves nothing.
- Hostile input is a clean input error (exit 2, no traceback):
  duplicate JSON keys, `NaN`/`Infinity`/non-finite numbers, huge
  integers, nesting over 100 levels, lone surrogates, invalid UTF-8,
  file over 5 MB, more than 2000 sites / 200 headers per site / 50
  values per header / 500 cookies per site / 500 waivers, header
  values over 16384 chars.

### Site

| field | type | notes |
|---|---|---|
| `id` | string, required | unique; duplicates dropped after the first |
| `origin` | string, required | `https://host[:port]` (http accepted and flagged); no userinfo/path/query/fragment |
| `sensitivity` | required | `public` \| `authenticated` \| `admin` \| `api` |
| `headers` | required | object: header name -> **list** of string values |
| `cookies` | optional list | cookie attribute objects, see below |

Header names are case-insensitive: the same header under two cases is
merged and flagged (`duplicate-header-case`). Values containing CR/LF
or control characters are a critical `header-injection` finding and
are never echoed raw; values starting with whitespace are
`header-obs-fold`. Only a well-formed, non-scriptable `Content-Type`
downgrades the CSP requirement for that route (APIs returning JSON do
not need a document CSP). Scriptable document types keep the full
requirement: `text/html`, `application/xhtml+xml`, `image/svg+xml`,
`application/xml`, `text/xml` and any other `+xml` subtype can carry
script when navigated to directly, so they get no non-HTML downgrade.
A missing, empty or malformed `Content-Type` fails closed and is
treated as a document. `Content-Type` is single-value: sending it
twice is `duplicate-header-value` (medium), and if any copy is
scriptable the route is scriptable.

### Cookie

| field | type | notes |
|---|---|---|
| `name` | string, required | valid token |
| `secure` | bool, required | |
| `http_only` | bool, required | |
| `session_cookie` | bool, required | session-grade rules apply |
| `same_site` | string? | `Lax`/`Strict`/`None` (case-insensitive) |
| `domain` | string? | absent/null = host-only |
| `path` | string? | |
| `max_age_seconds` | int? | `<= 0` = deletion cookie |
| `partitioned` | bool, optional | CHIPS |

Raw `Set-Cookie` headers in `headers` are also parsed and checked
(session-grade rules apply when the name looks like auth material).
A `Set-Cookie` header with no exported cookie attributes is
`missing-evidence`.

## Policy

Policy may be embedded (`"policy"` in the export) and/or supplied by
the gate operator with `--policy file`; caller fields override
embedded fields one by one, and the report states `policy_source`
(`defaults` / `embedded` / `caller-supplied` /
`caller-supplied+embedded`). When pinning a gate, pin `"waivers": []`
explicitly too — omitted fields merge in from the embedded policy.

| field | default | hard floor |
|---|---|---|
| `expected_environment` | `null` | — |
| `max_export_age_hours` | 72 | ≤ 720, ≥ 1 |
| `hsts_min_max_age` | 15552000 | ≥ 15552000 (180 days) |
| `hsts_require_include_subdomains` | `true` | must stay `true` |
| `require_csp_sensitivities` | public, authenticated, admin | authenticated+admin cannot be removed |
| `require_frame_protection_sensitivities` | authenticated, admin | authenticated+admin cannot be removed |
| `referrer_policy_required_sensitivities` | authenticated, admin | authenticated+admin cannot be removed |
| `coop_required_sensitivities` | authenticated, admin | authenticated+admin cannot be removed |
| `coep_required_sensitivities` | (none) | — |
| `sensitive_cache_mode` | `no-store` | or `private-no-cache` |
| `session_cookie_max_age_days` | 30 | ≤ 90 |
| `max_waiver_days` | 90 | ≤ 180 |
| `permissions_policy_required` | `false` | — |
| `allow_unsafe_inline_style` | `false` | — |
| `waivers` | `[]` | see Waivers |

A policy value that tries to weaken a hard floor is a
`policy-weakening` finding and the floor value stays in force; the
report's `effective_policy` shows what actually judged the export.
Malformed policy (unknown field, wrong type) is an input error.

## Waivers

```json
{"site_id": "app-authenticated", "rule": "hsts-no-include-subdomains",
 "requester": "a.person", "approver": "b.person",
 "reason": "subdomain migration finishes 2027-01-15",
 "expires_at": "2027-01-20"}
```

Scoped to one site + one rule; requester ≠ approver (Unicode NFKC
normalization and zero-width-character stripping first — fullwidth
`ＡＬＩＣＥ` is `alice`, and `alice` + U+200B is `alice` — then case,
`. _ -`/space separator variants, email domains and `+tag` suffixes
on the local part are folded, so `a.person` cannot approve
`A_Person`, and `alice@example.com` cannot approve
`alice+review@example.com`; dots are folded as generic separators
for every domain — fail-closed, not Gmail-specific dot handling);
reason required (≥ 8 chars);
expiry required, in the future relative to `generated_at`, and within
`max_waiver_days` (hard cap 180). Unknown site/rule, self-approval,
expired or over-long waivers are `waiver-invalid` findings and waive
nothing. Integrity/hard-floor rules are unwaivable (see `explain`);
`csp-unsafe-eval`, `csp-unsafe-inline`, `csp-wildcard-script`,
`csp-scheme-wildcard`, `csp-scheme-source` and
`frame-protection-missing` are unwaivable on authenticated/admin
sites. Waived findings are listed separately and the verdict is
`PASS_WITH_WAIVERS` — never a clean PASS. A waiver matching no finding
is stale bookkeeping, reported at info severity: the verdict is
`PASS_WITH_WARNINGS` (exit 1), never a clean PASS and never
`PASS_WITH_WAIVERS`, because a dead waiver left in policy could
silently cover a future regression of the same rule. Remove stale
waivers.

## Verdicts, exit codes, risk score

| verdict | exit | meaning |
|---|---|---|
| `PASS` | 0 | no findings at all |
| `PASS_WITH_WARNINGS` | 1 | only low/info findings |
| `PASS_WITH_WAIVERS` | 1 | blocking findings waived, none unwaived |
| `FAIL` | 1 | at least one unwaived critical/high/medium finding |
| `INPUT_ERROR` | 2 | hostile/malformed input or usage error |

Only a clean PASS exits 0, so CI cannot silently green-light waivers
or warnings. Risk score is deterministic: critical 25, high 12,
medium 5, low 2, info 0, summed over unwaived findings plus a quarter
(floor) of waived weights, capped at 100. Per-site scores use unwaived
findings only.

Honest denominators: the report carries `checks_run`,
`checks_skipped` (with per-check reasons) and `checks_eligible`.
Structurally broken sites/cookies are excluded from dependent checks
and counted as skipped, never as passed.

## CSP evaluation notes

- Real parser: directives, source lists, quoted keywords,
  `nonce-`/`sha256|384|512-` sources (base64-validated; nonces
  under 128 bits, malformed hashes, and predictable nonce/hash
  material — all-same-char, ≤6 distinct characters, a repeating
  period in the value or its decoded bytes (base64 of a repeated
  word), a dominant character, sequential alphanumeric runs with
  wraparound (`0123456789abcdefghijkl`, `1234567890123...`),
  arithmetic-progression decoded nonce bytes — flagged, high
  severity with `'strict-dynamic'`), scheme sources, host sources,
  `*.host` wildcards, bare `*`.
- Duplicate directive: first wins per spec, the rest are flagged.
- Fallback resolution: `script-src-elem`/`-attr` → `script-src` →
  `default-src`; style likewise; `worker-src` → `child-src` →
  `script-src` → `default-src`; `frame-src` → `child-src` →
  `default-src`; other fetch directives → `default-src`.
  `base-uri`, `form-action`, `frame-ancestors`, `sandbox`,
  `report-*` never fall back.
- **Every effective directive is evaluated**, including explicit
  `script-src-elem`/`script-src-attr`/`style-src-elem`/
  `style-src-attr` (a strict `script-src` does not excuse
  `script-src-elem 'unsafe-inline'` or `script-src-elem *`).
  Findings are grouped by the *source* directive that supplied the
  tokens and list the effective directives affected, so fallback
  inheritance is reported once at the worst affected severity,
  never once per inheriting directive.
- `'unsafe-inline'` for script elements is critical/high — except
  when a nonce/hash is present, when modern browsers ignore it
  (info). Nonces/hashes do **not** apply to `-attr` directives:
  `'unsafe-inline'` in effective `script-src-attr` (explicit or
  inherited, nonce or not) allows inline event handlers and is
  critical/high; likewise `style-src-attr`. `'unsafe-eval'`,
  `'unsafe-hashes'` and `'strict-dynamic'` interplay are evaluated
  for the elem/attr variants too; script-only keywords appearing
  in non-script directives are flagged as ignored.
- **Bare scheme sources are wildcards** (`csp-scheme-wildcard`):
  `https:` matches every https origin, and so does the host form
  `https://*` / `wss://*` (optional port/path) — graded identically,
  never as a medium invalid source. Severity follows the
  effective directive, comparable to `*` — critical for
  script-src/-elem/-attr (including non-http(s) schemes like
  `ftp:`), critical/high for `frame-ancestors`, high for
  `form-action`/`base-uri`/`object-src`/`worker-src`/`frame-src`,
  medium for `connect-src` (`https:`/`ws:`/`wss:` there is any
  endpoint), `child-src` and style-src/-elem/-attr, low for
  img/font/media/manifest/prefetch. A scheme source in
  `default-src` propagates through fallback and is attributed
  once to `default-src`, listing the effective directives it
  still governs (directives that override it are not counted).
  The same grouping applies to bare `*` (`csp-wildcard` /
  `csp-wildcard-script`) across child/frame/worker/connect/img/
  font/media/manifest/prefetch/style and the elem/attr variants.
- Opaque schemes (`data:`/`blob:`/`filesystem:`/`mediastream:`)
  are `csp-scheme-source`: critical in effective script sources,
  high in object/base/form, medium for style/worker/frame/child
  `data:`, low in `connect-src`, info for `blob:` workers.
  `data:`/`blob:` in img/font/media (and `mediastream:` in media)
  are standard practice and not flagged. Host sources with a
  non-http(s) scheme (`ftp://…`, `file://…`) in script-like
  directives are flagged too.
- Multiple CSP headers are an intersection: each policy is evaluated
  and findings unioned, so a permissive second policy relaxes
  nothing. Report-Only alone is not enforcement.
- `'none'` combined with other sources is ignored per spec and
  flagged. `sandbox allow-scripts + allow-same-origin` is flagged.
  `report-to` groups must be defined in `Reporting-Endpoints` (or
  legacy `Report-To`); `report-uri` alone is deprecated.
- `trusted-types *` is info (`csp-trusted-types`): any script may
  create a policy under any name. Named policies are trusted as-is
  (see Limitations).

## HSTS evaluation notes

RFC 6797 grammar is enforced as browsers enforce it: whitespace is
allowed around `;` separators only; `max-age` must be an unquoted
delta-seconds with no spaces around `=` (`max-age="31536000"` and
`max-age = 31536000` are rejected and certify nothing);
`includeSubDomains` and `preload` take no value
(`includeSubDomains=false` does not count as present). Malformed
known directives are dropped and flagged `hsts-invalid` (high),
never repaired into a passing policy.

## Other header evaluation notes

- **Single-value headers sent twice do not parse.** Browsers read
  the combined header-list value, so conflicting duplicates — and
  identical ones (`nosniff, nosniff` is not `nosniff`; `DENY, DENY`
  is not `DENY`) — may be ignored entirely. `X-Content-Type-Options`
  duplicates are `xcto-missing` (medium, protection off),
  `X-Frame-Options` duplicates are `xfo-invalid` (medium, not
  counted as frame protection), COOP/COEP/CORP duplicates are
  `coop/coep/corp-invalid` (medium, isolate/restrict nothing),
  `Content-Type` duplicates are `duplicate-header-value` (medium),
  duplicate/invalid `Access-Control-Allow-Credentials` is
  `cors-invalid`, and duplicate `X-XSS-Protection` is low. List
  headers are exempt because repetition is their grammar: CSP
  (intersection), `Referrer-Policy` (last valid wins),
  `Permissions-Policy` (duplicate features flagged), `Cache-Control`
  (identical duplicates harmless, conflicting ones flagged),
  `Set-Cookie`, and HSTS (first header wins, `hsts-multiple`).
- **COEP `unsafe-none`** with an isolating COOP is a low
  `cross-origin-isolation` note (one half of the pair set, the
  other explicitly not), mirroring COEP-without-COOP. If policy
  requires COEP for the sensitivity it is `coep-missing` (medium)
  instead, with no double note.
- **Cache-Control arguments.** `no-store`, `public`, `immutable`,
  `must-revalidate`, `proxy-revalidate`, `only-if-cached` and
  `no-transform` take no argument. `no-store=foo` is
  `cache-control-invalid` (medium) and does **not** count as
  protection; `public=foo`/`immutable=foo` are invalid too but
  still count as danger. `max-age`/`s-maxage` must be unquoted
  non-negative integers. Field-selective `private="..."` /
  `no-cache="..."` are legal but protect only the named fields, so
  they do not satisfy the sensitive-response requirement (bare
  `private` + `no-cache` only, and only in `private-no-cache`
  policy mode).

## Masked reports

`--masked` structurally masks site ids, origins/hosts, cookie
names/domains, nonce/hash values, report endpoints/groups, waiver
requesters/approvers/reasons, unknown field/directive/feature names,
and replaces the fingerprint with `masked` — including
repr/JSON-escaped forms of those strings in free-text fields.
Position-aware: structural words (rule ids, severities, header and
directive names in evidence position, catalog remediation text) stay
readable even if a site id equals one. Input-error messages never
echo file content or paths.

## Fingerprint

`fingerprint` prints a canonical SHA-256 over the export plus the
*effective* policy and waivers. Canonicalization is exact:
sites are sorted by `id`; header names are case-folded (the same
header under two cases merges, in encounter order); header values
keep their order and are stripped of leading/trailing space/tab
only — the same normalization the audit itself applies — while
internal whitespace and value case are significant; cookies are
projected onto the known cookie fields (missing = `null`) and
sorted; `environment`, site `id`/`origin`/`sensitivity` are taken
as-is; waivers are sorted by their canonical JSON. `generated_at`
and `schema_version` are excluded. So reordering
sites/headers/cookies, changing header-name case, or adding
padding around a header value does not change the fingerprint;
changing any header value's content, cookie attribute, policy
value or waiver does.

## Limitations

- Static export only — not a live scanner. It cannot see headers set
  by intermediaries after export, `<meta>` CSP, per-response nonce
  freshness/reuse across responses, or whether a nonce in the export
  is actually random per response (only its length/encoding and
  blatant predictability patterns).
- The built-in public-suffix list is a small sample, not the full
  Public Suffix List; exotic suffixes (e.g. some `*.k12.*.us`) are
  not recognised.
- **Explicit allowlists are trusted as written.** A named host
  source (`script-src https://cdn.example.com`), a named
  `frame-ancestors`/`form-action` origin, a Permissions-Policy
  origin grant, and a named Trusted Types policy are taken at face
  value: the tool grades breadth (wildcards, schemes, `*`) but does
  not judge whether a named third party is reputable, compromised,
  takeover-prone, or serving what you expect, and it does not review
  Trusted Types policy implementations. `trusted-types *` is the
  one exception reported (info), because it allowlists every name.
  Reviewing named third parties is on you.
- PASS means "no static failures found in this export", never "this
  site is secure". Pair it with a live scanner and code review.

## Rule catalog

Run `explain <rule-id>` for the full text of any rule. Summary:

| rule | title | waivable |
|---|---|---|
| `cache-control-invalid` | Malformed Cache-Control | yes |
| `cache-legacy` | Legacy cache headers only | yes |
| `cache-sensitive-public` | Sensitive response is publicly cacheable | never |
| `cache-sensitive-weak` | Sensitive response cache policy too weak | yes |
| `coep-invalid` | Invalid Cross-Origin-Embedder-Policy | yes |
| `coep-missing` | Cross-Origin-Embedder-Policy missing | yes |
| `cookie-attributes-weak` | Cookie attributes weak for its role | yes |
| `cookie-domain-broad` | Cookie Domain broader than origin host | yes |
| `cookie-domain-invalid` | Cookie Domain does not match origin / is a public suffix | yes |
| `cookie-duplicate-name` | Duplicate cookie name (shadowing) | yes |
| `cookie-max-age` | Cookie lifetime too long | yes |
| `cookie-partitioned-invalid` | Partitioned cookie without Secure+SameSite=None | yes |
| `cookie-path-invalid` | Cookie Path invalid | yes |
| `cookie-prefix-violation` | __Host-/__Secure- prefix requirements violated | yes |
| `cookie-samesite-invalid` | Invalid SameSite value | yes |
| `cookie-samesite-missing` | Cookie without SameSite | yes |
| `cookie-samesite-none-insecure` | SameSite=None without Secure | yes |
| `cookie-session-insecure` | Session cookie missing Secure/HttpOnly | never |
| `cookie-session-samesite-none` | Session cookie SameSite=None | never |
| `coop-invalid` | Invalid or weak Cross-Origin-Opener-Policy | yes |
| `coop-missing` | Cross-Origin-Opener-Policy missing | yes |
| `corp-invalid` | Invalid or weak Cross-Origin-Resource-Policy | yes |
| `cors-credentialed-wildcard` | CORS wildcard with credentials | never |
| `cors-invalid` | Invalid CORS allow-origin | yes |
| `cors-vary-missing` | CORS response without Vary: Origin | yes |
| `cors-wildcard-sensitive` | CORS wildcard on sensitive route | yes |
| `cross-origin-isolation` | COOP/COEP combination is inconsistent | yes |
| `csp-base-uri` | base-uri missing or too broad | yes |
| `csp-duplicate-directive` | Duplicate CSP directive | yes |
| `csp-form-action` | form-action missing or too broad | yes |
| `csp-frame-ancestors` | frame-ancestors missing or too broad | yes |
| `csp-http-source` | Plain-http source on an https origin | yes |
| `csp-invalid-source` | Invalid CSP source expression | yes |
| `csp-missing` | No enforcing Content-Security-Policy | yes |
| `csp-multiple-policies` | Multiple CSP headers (intersection) | yes |
| `csp-no-default-src` | No default-src directive | yes |
| `csp-no-upgrade-insecure` | http sources without upgrade-insecure-requests | yes |
| `csp-none-combined` | 'none' combined with other sources | yes |
| `csp-object-src` | object-src is not 'none' | yes |
| `csp-report-only` | Only Report-Only CSP present | yes |
| `csp-reporting` | CSP reporting misconfigured | yes |
| `csp-sandbox` | Dangerous or invalid sandbox tokens | yes |
| `csp-scheme-source` | Dangerous scheme source in CSP | not on authenticated/admin |
| `csp-scheme-wildcard` | Bare scheme source is a wildcard in CSP | not on authenticated/admin |
| `csp-strict-dynamic` | strict-dynamic interplay problem | yes |
| `csp-trusted-types` | trusted-types allows any policy name | yes |
| `csp-unknown-directive` | Unknown CSP directive | yes |
| `csp-unsafe-eval` | CSP allows unsafe-eval | not on authenticated/admin |
| `csp-unsafe-hashes` | CSP allows unsafe-hashes | yes |
| `csp-unsafe-inline` | CSP allows unsafe-inline script | not on authenticated/admin |
| `csp-unsafe-inline-ignored` | unsafe-inline present but ignored | yes |
| `csp-unsafe-inline-style` | CSP allows unsafe-inline style | yes |
| `csp-weak-nonce` | Weak or malformed CSP nonce/hash | yes |
| `csp-wildcard` | Wildcard * in CSP directive | yes |
| `csp-wildcard-host` | Broad wildcard host source | yes |
| `csp-wildcard-script` | Wildcard * in effective script sources | not on authenticated/admin |
| `deprecated-header` | Deprecated security header present | yes |
| `duplicate-header-case` | Same header under different cases | yes |
| `duplicate-header-value` | Single-value header sent more than once | yes |
| `duplicate-site-id` | Duplicate site id | never |
| `empty-export` | Export contains no sites | never |
| `environment-mismatch` | Environment does not match policy pin | never |
| `feature-policy-legacy` | Legacy Feature-Policy header | yes |
| `frame-protection-missing` | No clickjacking protection | not on authenticated/admin |
| `future-export` | Export timestamp is in the future | never |
| `header-empty-values` | Header present with no values | yes |
| `header-injection` | Control characters / CRLF in header value | never |
| `header-name-invalid` | Invalid header name | yes |
| `header-obs-fold` | Obsolete line folding in header value | yes |
| `header-value-oversized` | Oversized header value | yes |
| `hsts-invalid` | Malformed Strict-Transport-Security | yes |
| `hsts-max-age-low` | HSTS max-age below floor | yes |
| `hsts-missing` | Strict-Transport-Security missing | yes |
| `hsts-multiple` | Multiple HSTS headers | yes |
| `hsts-no-include-subdomains` | HSTS without includeSubDomains | yes |
| `hsts-over-http` | HSTS sent over http (ignored) | yes |
| `hsts-preload-invalid` | preload directive without preload requirements | yes |
| `info-disclosure` | Version disclosure header | yes |
| `missing-evidence` | Critical evidence missing from export | yes |
| `missing-field` | Required field missing | never |
| `permissions-policy-grant` | Powerful feature granted too broadly | yes |
| `permissions-policy-malformed` | Permissions-Policy malformed | yes |
| `permissions-policy-missing` | Permissions-Policy missing | yes |
| `permissions-policy-unknown-feature` | Unknown Permissions-Policy feature | yes |
| `policy-weakening` | Policy tries to weaken a hard floor | never |
| `referrer-policy-invalid` | Invalid Referrer-Policy token | yes |
| `referrer-policy-missing` | Referrer-Policy missing | yes |
| `referrer-policy-unsafe` | Referrer-Policy leaks URLs | yes |
| `schema-invalid` | Export schema violation | never |
| `stale-export` | Export is stale | never |
| `unknown-field` | Unknown field in export | never |
| `waiver-invalid` | Waiver is invalid | never |
| `xcto-missing` | X-Content-Type-Options missing or invalid | yes |
| `xfo-conflict` | X-Frame-Options conflicts with frame-ancestors | yes |
| `xfo-invalid` | Invalid or obsolete X-Frame-Options | yes |
| `xss-protection-legacy` | X-XSS-Protection legacy value | yes |
