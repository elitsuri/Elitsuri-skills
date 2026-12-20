# HTTP Security Headers & CSP Guard

Offline, read-only, stdlib-only Python release gate for HTTP response
security headers. Feed it a normalized JSON export of headers per
site/route (schema in `docs/protocol.md`) and it fails the release on
deterministic static analysis — a real CSP parser with directive
fallback resolution, not substring grepping:

- **CSP**: duplicate directives (first wins), fallback chains
  (`worker-src`→`child-src`→`script-src`→`default-src`, non-fetch
  directives never fall back), every effective directive evaluated
  including explicit `script/style-src-elem`/`-attr` (grouped by
  source directive, inheritance never double-counted),
  `unsafe-inline`/`unsafe-eval`/`unsafe-hashes` (nonces do not
  apply to `-attr`), nonce/hash base64 + strength + predictability
  validation (sequential runs, repeated words), `strict-dynamic`
  interplay, wildcards and scheme wildcards (`https:`/`ws:`/`ftp:`
  and `https://*`/`wss://*` match every origin with that scheme),
  `data:`/`blob:` script sources, http sources on https origins,
  `object-src`/`base-uri`/`frame-ancestors`/`form-action`, sandbox
  escape combos, reporting misconfiguration, `trusted-types *`,
  multiple-policy intersection, Report-Only ≠ enforcement;
  scriptable content types (SVG/XML/XHTML) require CSP like HTML
- **HSTS**: strict RFC 6797 grammar (unquoted max-age, no spaces
  around `=`, `includeSubDomains=false` does not count), max-age
  floor, includeSubDomains, preload validity, multiple headers
  (first wins), HSTS over http
- **Framing / referrer / permissions / isolation**: X-Frame-Options
  vs `frame-ancestors` conflicts, Referrer-Policy last-valid-wins,
  Permissions-Policy parser with sensitive-feature grants, legacy
  Feature-Policy, COOP/COEP/CORP enums and consistency (COEP
  `unsafe-none` beside COOP noted), duplicate single-value headers
  credited as no protection (`nosniff, nosniff` ≠ `nosniff`)
- **Cache & cookies**: sensitive responses must be `no-store`
  (`no-store=foo` is not protection; public caching /
  Set-Cookie+public is critical), session-cookie
  Secure/HttpOnly/SameSite rules, `__Host-`/`__Secure-` prefixes,
  CHIPS partitioning, cookie-domain breadth and public suffixes,
  duplicate-name shadowing, raw `Set-Cookie` header parsing
- **Disclosure & CORS**: version banners, `nosniff`, deprecated
  headers, credentialed CORS wildcards
- **Gate integrity**: strict schema (unknown fields, present-but-null,
  booleans ≠ ints, duplicate JSON keys/ids), hostile-input caps
  (clean exit 2, never a traceback), stale/future exports, empty
  export never passes, policy hard floors the export cannot weaken,
  scoped independently-approved expiring waivers (waived ≠ clean
  PASS, hard-floor rules unwaivable), structurally masked shareable
  reports, canonical order-insensitive CI fingerprint, honest
  checks-run/skipped denominators, severity-ordered findings with
  remediation, deterministic 0–100 risk score

## Quick start

```bash
python3 scripts/http_security_headers_csp_guard.py template > export.json
python3 scripts/http_security_headers_csp_guard.py check export.json
# exit 0 PASS
python3 scripts/http_security_headers_csp_guard.py check examples/failing.json \
    --now 2026-12-20T12:00:00Z
# exit 1 FAIL, 34 findings, risk 100/100
python3 scripts/http_security_headers_csp_guard.py check export.json --json --masked
python3 scripts/http_security_headers_csp_guard.py fingerprint export.json
python3 scripts/http_security_headers_csp_guard.py explain csp-unsafe-inline
python3 scripts/http_security_headers_csp_guard.py summary export.json
python3 scripts/http_security_headers_csp_guard.py plan export.json
```

Exit codes: `0` clean PASS only · `1` FAIL / PASS_WITH_WARNINGS /
PASS_WITH_WAIVERS · `2` input/usage error (hostile JSON included,
never a traceback).

## Layout

- `SKILL.md` — agent-facing instructions and the hard gate
- `docs/protocol.md` — export schema, policy, waivers, rule catalog,
  limitations
- `scripts/http_security_headers_csp_guard.py` — the whole tool, one
  file, stdlib only
- `examples/` — healthy + failing exports and a walkthrough
- `templates/` — export/policy templates and a CI workflow
- `tests/` — 301 tests: `python3 -m unittest discover -s tests`
  (also pytest-compatible)

Not a live scanner: no network, no API keys, no writes. Explicit
allowlists are trusted as written — named host sources, embedder/form
origins, Permissions-Policy origin grants and named Trusted Types
policies are graded for breadth only, not for a named third party's
reputation or a policy's implementation. A PASS means "no static
failures found in this export", never "this site is secure". MIT
licensed.
