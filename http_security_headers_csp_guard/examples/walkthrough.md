# Walkthrough

## 1. Healthy export passes clean

```bash
python3 scripts/http_security_headers_csp_guard.py check examples/healthy.json \
    --now 2026-12-20T12:00:00Z
```

```
Verdict: PASS (exit 0)  risk_score: 0/100
Sites: 2  findings: 0 (...)  waived: 0
Checks: 22 run / 22 eligible (0 skipped)
```

Two routes: an authenticated app (CSP with nonce + `strict-dynamic`,
`frame-ancestors 'none'`, `Cache-Control: no-store`, a `__Host-`
session cookie) and a public site (cacheable, `frame-ancestors
'self'`). Note the example nonce in `healthy.json` is illustrative —
real nonces must be fresh random values per response; `template`
generates a new one each run.

## 2. Failing export

```bash
python3 scripts/http_security_headers_csp_guard.py check examples/failing.json \
    --now 2026-12-20T12:00:00Z
```

Exit 1, `FAIL`, risk 100/100. The admin route combines almost every
classic mistake: `default-src * 'unsafe-inline' 'unsafe-eval' data:
http:` (which, via fallback, poisons script/object/connect sources),
`frame-ancestors *`, publicly cacheable authenticated HTML, a session
cookie with no Secure/HttpOnly and `SameSite=None` on a parent
domain, credentialed CORS wildcard, `camera=*`, version banners, and
no HSTS. The legacy API route is plain http with an ignored HSTS
header and obsolete `ALLOW-FROM` framing.

Findings are severity-ordered with a remediation line each; the
report ends with a prioritized remediation plan (one entry per
rule+site). Use `--json` for machine consumption, `summary` for the
headline, `plan` for just the fix list.

## 3. Shareable masked report

```bash
python3 scripts/http_security_headers_csp_guard.py check examples/failing.json \
    --now 2026-12-20T12:00:00Z --json --masked
```

Site ids, origins, cookie names, nonces and waiver people become
`masked`; rule ids, severities and header/directive names stay
readable, so the report can be attached to a ticket or audit without
leaking internal hostnames.

## 4. Waiving a known issue

Add to the gate policy (prefer `--policy` over embedded policy so the
exporter cannot waive its own findings):

```json
{"waivers": [{
  "site_id": "admin-panel",
  "rule": "hsts-no-include-subdomains",
  "requester": "a.person",
  "approver": "b.person",
  "reason": "legacy subdomain migration finishes 2027-01-15",
  "expires_at": "2027-01-20"
}]}
```

Waived findings are listed separately and the verdict becomes
`PASS_WITH_WAIVERS` (exit 1) — never a clean PASS. Hard-floor rules
(e.g. `csp-unsafe-eval` on admin, session-cookie rules, public
caching of sensitive responses) cannot be waived at all.

## 5. CI fingerprint

```bash
python3 scripts/http_security_headers_csp_guard.py fingerprint export.json
```

Canonical SHA-256 over sites/headers/cookies + effective policy +
waivers, excluding `generated_at`. Reordering sites/cookies or
changing header-name case keeps the fingerprint; header values are
stripped of leading/trailing space/tab only (internal whitespace
and value case are significant), so changing any value's content
changes it. See `templates/ci-workflow.yml`.
