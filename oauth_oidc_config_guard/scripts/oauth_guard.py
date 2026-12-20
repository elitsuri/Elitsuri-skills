#!/usr/bin/env python3
"""Offline OAuth2/OIDC client and authorization-server configuration gate.

Audits one JSON export (clients + authorization server + policy + waivers).
Read-only, stdlib only, no network, no API keys, never writes files.
Exit codes: check 0 PASS / 2 PASS_WITH_WARNINGS / 3 FAIL / 1 input error.
report/validate/validate-template/fingerprint: 0 success, 1 input error.
"""
import argparse
import datetime
import hashlib
import ipaddress
import json
import os
import re
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit

MAX_BYTES = 5 * 1024 * 1024
MAX_CLIENTS = 2000
MAX_URIS = 100
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SCOPE_RE = re.compile(r"^[A-Za-z0-9*][A-Za-z0-9._:/\*-]{0,127}$")

GRANT_TYPES = {
    "authorization_code", "refresh_token", "client_credentials", "password",
    "implicit", "urn:ietf:params:oauth:grant-type:device_code",
    "urn:ietf:params:oauth:grant-type:jwt-bearer",
    "urn:ietf:params:oauth:grant-type:token-exchange",
}
RESPONSE_TYPES = {
    "code", "token", "id_token", "code token", "code id_token",
    "token id_token", "code token id_token", "none",
}
AUTH_METHODS = {
    "none", "client_secret_basic", "client_secret_post", "client_secret_jwt",
    "private_key_jwt", "tls_client_auth", "self_signed_tls_client_auth",
}
SECRET_AUTH_METHODS = {"client_secret_basic", "client_secret_post", "client_secret_jwt"}
PKCE_METHODS = {"S256", "plain"}
SIGNING_ALGS = {
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384",
    "ES512", "EdDSA", "HS256", "HS384", "HS512", "none",
}
BROAD_SCOPES = {
    "*", "*:*", "admin", "administrator", "superuser", "root", "all",
    "full_access", "write:all", "manage:all", "admin:all",
}
READ_ALL_SCOPES = {"read:all", "read:*", "*:read"}
SENSITIVE_SCOPES = {"offline_access", "email", "profile", "phone", "address"}
USER_SCOPES = {"openid", "profile", "email", "phone", "address", "offline_access"}
SECRET_KEYS = {
    "client_secret", "password", "private_key", "api_key", "access_token",
    "refresh_token_value", "id_token_value", "secret", "credential",
}
NON_WAIVABLE = {
    "policy-weakening", "policy-incoherent", "wildcard-redirect-uri",
    "issuer-not-https", "signing-alg-none",
    "waiver-expired", "waiver-too-long", "waiver-self-approved",
    "waiver-unused", "waiver-non-waivable",
}
# policy key -> (default, hard limit, kind) kind: cap = value may not exceed,
# floor = value may not go below.
POLICY_SPEC = {
    "max_access_token_lifetime_seconds": (3600, 3600, "cap"),
    "max_refresh_token_lifetime_seconds": (2592000, 7776000, "cap"),
    "max_authorization_code_lifetime_seconds": (600, 600, "cap"),
    "max_id_token_lifetime_seconds": (3600, 86400, "cap"),
    "max_client_secret_age_days": (365, 365, "cap"),
    "min_client_secret_entropy_bits": (128, 80, "floor"),
}
POLICY_BOOLS = {"require_pkce_for_confidential", "allow_localhost_redirect_in_production"}
REMEDIATION = {
    "wildcard-redirect-uri": "Replace the wildcard with exact, pre-registered redirect URIs.",
    "redirect-uri-not-https": "Serve the callback over HTTPS (loopback only for native apps).",
    "implicit-flow": "Migrate to authorization code flow with PKCE; disable implicit response types.",
    "password-grant": "Remove the resource-owner password grant; use authorization code or device flow.",
    "pkce-missing-public-client": "Require PKCE (S256) for this public client.",
    "pkce-plain-method": "Allow only S256; remove the plain PKCE method.",
    "refresh-rotation-missing": "Enable refresh-token rotation with reuse detection.",
    "client-secret-stale": "Rotate the client secret now and schedule rotation inside policy age.",
    "broad-scope": "Replace the broad scope with least-privilege scopes for this client.",
    "signing-alg-none": "Remove 'none' from signing algorithms immediately.",
    "issuer-not-https": "Serve the issuer/discovery endpoints over HTTPS.",
    "policy-weakening": "Restore policy to at most the built-in hard limit.",
}


class InputError(Exception):
    pass


@dataclass
class Finding:
    code: str
    severity: str  # FAIL | WARN
    subject: str
    message: str
    synthetic: bool = False
    waived: bool = False


@dataclass
class Report:
    findings: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    policy: dict = field(default_factory=dict)
    waivers_applied: list = field(default_factory=list)
    waivers_rejected: list = field(default_factory=list)

    def add(self, code, severity, subject, message, synthetic=False):
        self.findings.append(Finding(code, severity, subject, message, synthetic))

    @property
    def verdict(self):
        if any(f.severity == "FAIL" and not f.waived for f in self.findings):
            return "FAIL"
        if self.findings:
            return "PASS_WITH_WARNINGS"
        return "PASS"


# ---------- input loading / validation helpers ----------

def _no_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise InputError(f"duplicate JSON key: {k}")
        obj[k] = v
    return obj


def load_export(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except OSError as exc:
        raise InputError(f"cannot read input: {exc.strerror or exc}")
    if len(raw) > MAX_BYTES:
        raise InputError("input exceeds 5 MB limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("input is not valid UTF-8")
    try:
        data = json.loads(text, object_pairs_hook=_no_dupes)
    except InputError:
        raise
    except (ValueError, RecursionError):
        raise InputError("input is not valid JSON (or is hostile/oversized)")
    if not isinstance(data, dict):
        raise InputError("top level must be a JSON object")
    try:
        _scan_secret_keys(data, "export")
        validate(data)
    except RecursionError:
        raise InputError("input nesting is too deep")
    return data


def _scan_secret_keys(node, where):
    stack = [(node, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > 100:
            raise InputError("input nesting exceeds 100 levels")
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in SECRET_KEYS:
                    raise InputError(
                        f"secret-like key '{k}' at {where}: export metadata only, never secret values")
                stack.append((v, depth + 1))
        elif isinstance(cur, list):
            stack.extend((item, depth + 1) for item in cur)


def _keys(obj, required, optional, where):
    if not isinstance(obj, dict):
        raise InputError(f"{where} must be an object")
    unknown = set(obj) - set(required) - set(optional)
    if unknown:
        raise InputError(f"{where} has unknown keys: {sorted(unknown)}")
    missing = [k for k in required if k not in obj]
    if missing:
        raise InputError(f"{where} is missing required keys: {missing}")
    for k, v in obj.items():
        if v is None:
            raise InputError(f"{where}.{k} is null; omit the key instead")


def _str(v, where, max_len=2048):
    if not isinstance(v, str) or not v or len(v) > max_len:
        raise InputError(f"{where} must be a non-empty string (<= {max_len} chars)")
    if any(ord(c) < 0x20 or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF for c in v):
        raise InputError(f"{where} contains control characters")
    return v


def _bool(v, where):
    if not isinstance(v, bool):
        raise InputError(f"{where} must be a boolean")
    return v


def _int(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
        raise InputError(f"{where} must be an integer in [{lo}, {hi}]")
    return v


def _enum(v, allowed, where):
    _str(v, where, 256)
    if v not in allowed:
        raise InputError(f"{where} must be one of {sorted(allowed)}")
    return v


def _str_list(v, where, allowed=None, max_items=MAX_URIS, unique=True, pattern=None):
    if not isinstance(v, list) or len(v) > max_items:
        raise InputError(f"{where} must be an array of at most {max_items} strings")
    for item in v:
        _str(item, where)
        if allowed is not None and item not in allowed:
            raise InputError(f"{where} contains unsupported value: {item!r}")
        if pattern is not None and not pattern.match(item):
            raise InputError(f"{where} contains malformed value: {item!r}")
    if unique and len(set(v)) != len(v):
        raise InputError(f"{where} contains duplicates")
    return v


def _date(v, where):
    _str(v, where, 10)
    try:
        d = datetime.date.fromisoformat(v)
    except ValueError:
        raise InputError(f"{where} must be an ISO date (YYYY-MM-DD)")
    if d.isoformat() != v or not (2000 <= d.year <= 2100):
        raise InputError(f"{where} must be an ISO date (YYYY-MM-DD), year 2000-2100")
    return d


def _id(v, where):
    _str(v, where, 128)
    if EMAIL_RE.match(v) or not ID_RE.match(v):
        raise InputError(f"{where} must be an opaque id (letters/digits/._-, no email/spaces)")
    return v


CLIENT_REQUIRED = ["id", "client_type", "application_type", "grant_types",
                   "redirect_uris", "scopes", "token_endpoint_auth_method"]
CLIENT_OPTIONAL = ["enabled", "first_party", "response_types",
                   "post_logout_redirect_uris", "web_origins", "audiences",
                   "pkce_required", "pkce_methods", "require_consent",
                   "access_token_lifetime_seconds", "refresh_token_lifetime_seconds",
                   "refresh_token_rotation", "refresh_token_reuse_detection",
                   "id_token_lifetime_seconds", "authorization_code_lifetime_seconds",
                   "client_secret_age_days", "client_secret_entropy_bits"]
SERVER_REQUIRED = ["issuer", "id_token_signing_algorithms"]
SERVER_OPTIONAL = ["access_token_signing_algorithms", "supported_grant_types",
                   "pkce_methods_supported", "supported_scopes", "tls_required"]
WAIVER_REASONS = {"legacy-migration", "vendor-limitation", "compensating-control",
                  "planned-removal", "risk-accepted"}


def validate(data):
    _keys(data, ["schema_version", "as_of", "environment", "clients",
                 "authorization_server"], ["policy", "waivers"], "export")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise InputError("schema_version must be 1")
    _date(data["as_of"], "as_of")
    _enum(data["environment"], {"production", "staging", "development"}, "environment")
    clients = data["clients"]
    if not isinstance(clients, list) or len(clients) > MAX_CLIENTS:
        raise InputError(f"clients must be an array of at most {MAX_CLIENTS}")
    seen = set()
    for i, c in enumerate(clients):
        where = f"clients[{i}]"
        _keys(c, CLIENT_REQUIRED, CLIENT_OPTIONAL, where)
        _id(c["id"], f"{where}.id")
        if c["id"] in seen:
            raise InputError(f"duplicate client id: {c['id']}")
        seen.add(c["id"])
        _enum(c["client_type"], {"confidential", "public"}, f"{where}.client_type")
        _enum(c["application_type"], {"web", "spa", "native", "service"},
              f"{where}.application_type")
        _str_list(c["grant_types"], f"{where}.grant_types", GRANT_TYPES, 20)
        if not c["grant_types"]:
            raise InputError(f"{where}.grant_types must not be empty")
        _str_list(c["redirect_uris"], f"{where}.redirect_uris", unique=False)
        _str_list(c["scopes"], f"{where}.scopes", max_items=100, pattern=SCOPE_RE)
        _enum(c["token_endpoint_auth_method"], AUTH_METHODS,
              f"{where}.token_endpoint_auth_method")
        for k in ("enabled", "first_party", "pkce_required", "require_consent",
                  "refresh_token_rotation", "refresh_token_reuse_detection"):
            if k in c:
                _bool(c[k], f"{where}.{k}")
        if "response_types" in c:
            _str_list(c["response_types"], f"{where}.response_types", max_items=10)
            for rt in c["response_types"]:
                toks = rt.split()
                if (not toks or len(set(toks)) != len(toks)
                        or not set(toks) <= {"code", "token", "id_token", "none"}
                        or ("none" in toks and len(toks) > 1)):
                    raise InputError(f"{where}.response_types contains unsupported value: {rt!r}")
        for k in ("post_logout_redirect_uris", "web_origins"):
            if k in c:
                _str_list(c[k], f"{where}.{k}", unique=False)
        if "audiences" in c:
            _str_list(c["audiences"], f"{where}.audiences", max_items=50)
        if "pkce_methods" in c:
            _str_list(c["pkce_methods"], f"{where}.pkce_methods", PKCE_METHODS, 5)
        for k, hi in (("access_token_lifetime_seconds", 31536000),
                      ("refresh_token_lifetime_seconds", 315360000),
                      ("id_token_lifetime_seconds", 31536000),
                      ("authorization_code_lifetime_seconds", 86400)):
            if k in c:
                _int(c[k], f"{where}.{k}", 1, hi)
        if "client_secret_age_days" in c:
            _int(c["client_secret_age_days"], f"{where}.client_secret_age_days", 0, 36500)
        if "client_secret_entropy_bits" in c:
            _int(c["client_secret_entropy_bits"], f"{where}.client_secret_entropy_bits", 1, 4096)
    srv = data["authorization_server"]
    _keys(srv, SERVER_REQUIRED, SERVER_OPTIONAL, "authorization_server")
    _str(srv["issuer"], "authorization_server.issuer")
    _str_list(srv["id_token_signing_algorithms"],
              "authorization_server.id_token_signing_algorithms", SIGNING_ALGS, 20)
    if not srv["id_token_signing_algorithms"]:
        raise InputError("authorization_server.id_token_signing_algorithms must not be empty")
    if "access_token_signing_algorithms" in srv:
        _str_list(srv["access_token_signing_algorithms"],
                  "authorization_server.access_token_signing_algorithms", SIGNING_ALGS, 20)
    if "supported_grant_types" in srv:
        _str_list(srv["supported_grant_types"],
                  "authorization_server.supported_grant_types", GRANT_TYPES, 20)
    if "pkce_methods_supported" in srv:
        _str_list(srv["pkce_methods_supported"],
                  "authorization_server.pkce_methods_supported", PKCE_METHODS, 5)
    if "supported_scopes" in srv:
        _str_list(srv["supported_scopes"], "authorization_server.supported_scopes",
                  max_items=500, pattern=SCOPE_RE)
    if "tls_required" in srv:
        _bool(srv["tls_required"], "authorization_server.tls_required")
    policy = data.get("policy", {})
    _keys(policy, [], list(POLICY_SPEC) + sorted(POLICY_BOOLS), "policy")
    for k, v in policy.items():
        if k in POLICY_BOOLS:
            _bool(v, f"policy.{k}")
        else:
            _int(v, f"policy.{k}", 1, 315360000)
    waivers = data.get("waivers", [])
    if not isinstance(waivers, list) or len(waivers) > 500:
        raise InputError("waivers must be an array of at most 500")
    for i, w in enumerate(waivers):
        where = f"waivers[{i}]"
        _keys(w, ["code", "subject_id", "requested_by", "approved_by",
                  "reason_code", "expires_on"], [], where)
        _str(w["code"], f"{where}.code", 128)
        _str(w["subject_id"], f"{where}.subject_id", 512)
        if any(ch.isspace() or ord(ch) < 0x20 for ch in w["subject_id"]):
            raise InputError(f"{where}.subject_id must not contain whitespace/control characters")
        _id(w["requested_by"], f"{where}.requested_by")
        _id(w["approved_by"], f"{where}.approved_by")
        _enum(w["reason_code"], WAIVER_REASONS, f"{where}.reason_code")
        _date(w["expires_on"], f"{where}.expires_on")


# ---------- audit ----------

def _norm_person(v):
    return re.sub(r"[-_.]", "", v.lower())


def effective_policy(data, rep):
    raw = data.get("policy", {})
    eff = {}
    for key, (default, hard, kind) in POLICY_SPEC.items():
        value = raw.get(key, default)
        if kind == "cap" and value > hard:
            rep.add("policy-weakening", "FAIL", "policy",
                    f"policy.{key}={value} exceeds hard cap {hard}; clamped", synthetic=True)
            value = hard
        if kind == "floor" and value < hard:
            rep.add("policy-weakening", "FAIL", "policy",
                    f"policy.{key}={value} is below hard floor {hard}; clamped", synthetic=True)
            value = hard
        eff[key] = value
    eff["require_pkce_for_confidential"] = raw.get("require_pkce_for_confidential", False)
    if raw.get("allow_localhost_redirect_in_production") is True:
        rep.add("policy-weakening", "FAIL", "policy",
                "policy.allow_localhost_redirect_in_production=true weakens the gate; clamped to false",
                synthetic=True)
    eff["allow_localhost_redirect_in_production"] = False
    if eff["max_access_token_lifetime_seconds"] > eff["max_refresh_token_lifetime_seconds"]:
        rep.add("policy-incoherent", "FAIL", "policy",
                "max access-token lifetime exceeds max refresh-token lifetime", synthetic=True)
    rep.policy = eff
    return eff


def _is_loopback(host):
    host = host[:-1] if host.endswith(".") else host
    if host in ("localhost",) or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _ip(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _alt_ip(host):
    """Decode inet_aton-style numeric IPv4 forms browsers resolve but
    ipaddress rejects: single decimal/hex integer, octal parts, short
    forms (127.1). Returns IPv4Address, "malformed" for numeric-looking
    hosts that do not decode, or None for ordinary DNS names."""
    h = host[:-1] if host.endswith(".") else host
    parts = h.split(".")
    def parse_part(s):
        try:
            if s.lower().startswith("0x"):
                return int(s, 16)
            if len(s) > 1 and s.startswith("0") and s.isdigit():
                return int(s, 8)
            if s.isdigit():
                return int(s, 10)
        except ValueError:
            return None
        return None
    values = [parse_part(s) for s in parts]
    if any(v is None for v in values):
        return None
    if len(values) > 4:
        return "malformed"
    limits = {1: [0xFFFFFFFF], 2: [255, 0xFFFFFF], 3: [255, 255, 0xFFFF],
              4: [255, 255, 255, 255]}[len(values)]
    if any(v > lim for v, lim in zip(values, limits)):
        return "malformed"
    addr = values[-1]
    for i, v in enumerate(values[:-1]):
        addr |= v << (24 - 8 * i)
    return ipaddress.IPv4Address(addr)


def check_uri(rep, uri, subject, kind, client, env):
    """kind: redirect | post-logout | origin. Returns normalized form or None."""
    label = {"redirect": "redirect URI", "post-logout": "post-logout redirect URI",
             "origin": "web origin"}[kind]
    if any(ch.isspace() for ch in uri):
        rep.add("uri-whitespace", "FAIL", subject, f"{label} contains whitespace")
        return None
    if "\\" in uri:
        rep.add("uri-backslash", "FAIL", subject,
                f"{label} contains a backslash, which parsers normalize inconsistently")
        return None
    if "*" in uri:
        code = "wildcard-redirect-uri" if kind != "origin" else "wildcard-web-origin"
        rep.add(code, "FAIL", subject, f"{label} contains a wildcard; register exact values only")
        return None
    try:
        parts = urlsplit(uri)
        port = parts.port  # raises on invalid port
    except ValueError:
        rep.add("uri-malformed", "FAIL", subject, f"{label} cannot be parsed as a URL")
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if parts.fragment or "#" in uri:
        code = "redirect-uri-fragment" if kind != "origin" else "web-origin-not-origin"
        rep.add(code, "FAIL", subject, f"{label} must not contain a fragment")
    if parts.username or parts.password:
        rep.add("uri-userinfo", "FAIL", subject, f"{label} must not contain userinfo")
    if scheme not in ("http", "https"):
        if kind in ("redirect", "post-logout") and client["application_type"] == "native" and "." in scheme:
            rep.add("custom-scheme-redirect", "WARN", subject,
                    "native app uses a custom-scheme redirect; prefer claimed HTTPS app links "
                    "or loopback, and ensure the scheme is reverse-domain and app-claimed")
            return uri.lower()
        rep.add("uri-unsupported-scheme", "FAIL", subject,
                f"{label} scheme '{scheme or '(none)'}' is not http/https")
        return None
    if not host:
        rep.add("uri-malformed", "FAIL", subject, f"{label} has no host")
        return None
    if any(ord(c) > 127 for c in host):
        rep.add("uri-non-ascii-host", "WARN", subject,
                f"{label} host is non-ASCII; register the punycode (xn--) form to avoid homograph confusion")
    if "%" in host:
        rep.add("uri-encoded-host", "FAIL", subject,
                f"{label} host is percent-encoded; register the literal host")
    if _ip(host) is None and host and any(
            not label or label.startswith("-") or label.endswith("-")
            for label in host.rstrip(".").split(".")):
        rep.add("uri-invalid-dns-label", "WARN", subject,
                f"{label} host has an empty or hyphen-edged DNS label")
    if "_" in host:
        rep.add("uri-underscore-host", "WARN", subject,
                f"{label} host contains an underscore, which is not a valid DNS label character")
    if port == 0:
        rep.add("uri-port-zero", "FAIL", subject, f"{label} uses port 0")
    ip = _ip(host)
    if ip is None:
        alt = _alt_ip(host)
        if alt == "malformed":
            rep.add("uri-numeric-host-malformed", "FAIL", subject,
                    f"{label} host is a malformed numeric IP form")
        elif alt is not None:
            ip = alt
            rep.add("uri-alt-ip-encoding", "WARN", subject,
                    f"{label} host uses an alternate numeric IP encoding ({alt}); "
                    "register the canonical dotted form")
    loopback = _is_loopback(host) or (ip is not None and ip.is_loopback)
    if loopback and env == "production" and not (
            kind in ("redirect", "post-logout") and client["application_type"] == "native"):
        rep.add("localhost-redirect-in-production", "FAIL", subject,
                f"{label} points at loopback in production for a non-native client")
    if ip is not None and ip.is_unspecified:
        rep.add("uri-unspecified-host", "FAIL", subject,
                f"{label} host is the unspecified address, which routes unpredictably")
    if scheme == "http" and not loopback:
        if env == "production":
            code = "redirect-uri-not-https" if kind != "origin" else "web-origin-not-https"
            rep.add(code, "FAIL", subject, f"{label} uses plain http in production")
        else:
            rep.add("uri-http-non-production", "WARN", subject,
                    f"{label} uses plain http outside production; do not promote as-is")
    if ip is not None and (not ip.is_global or ip.is_multicast) and not loopback:
        sev = "FAIL" if env == "production" else "WARN"
        rep.add("uri-private-ip-host", sev, subject,
                f"{label} host is a private or non-global IP address")
    elif ip is not None and not loopback and env == "production":
        rep.add("uri-ip-literal-host", "WARN", subject,
                f"{label} host is a public IP literal; use a DNS name with a valid certificate")
    if kind == "origin" and (parts.path not in ("", "/") or parts.query):
        rep.add("web-origin-not-origin", "FAIL", subject,
                "web origin must be scheme://host[:port] with no path or query")
    if kind != "origin" and parts.query:
        rep.add("redirect-uri-query", "WARN", subject,
                f"{label} carries a query string; matching must be exact and parameters "
                "must never be reflected into it")
    default_port = 443 if scheme == "https" else 80
    bare_host = host[:-1] if host.endswith(".") else host
    netloc = bare_host if port in (None, default_port) else f"{bare_host}:{port}"
    return f"{scheme}://{netloc}{parts.path}" + (f"?{parts.query}" if parts.query else "")


def audit_client(rep, c, env, policy, srv, shared_redirects):
    cid = c["id"]
    grants = set(c["grant_types"])
    responses = set(c.get("response_types", []))
    scopes = set(c["scopes"])
    public = c["client_type"] == "public"
    app = c["application_type"]

    # application/client type coherence
    if app == "spa" and not public:
        rep.add("spa-confidential-client", "FAIL", cid,
                "a browser SPA cannot keep a client secret; it must be a public client with PKCE")
    if app == "service" and public:
        rep.add("service-public-client", "FAIL", cid,
                "a service (machine) client must be confidential")
    if app == "native" and not public:
        rep.add("native-confidential-client", "WARN", cid,
                "a native app cannot reliably keep an embedded secret; treat it as public with PKCE")

    # grants and response types
    implicit_responses = {r for r in responses if {"token", "id_token"} & set(r.split())}
    pure_implicit = {r for r in responses if "code" not in r.split() and r != "none"}
    if "implicit" in grants or pure_implicit:
        rep.add("implicit-flow", "FAIL", cid,
                "implicit flow exposes tokens in the front channel; use authorization code + PKCE")
    elif implicit_responses:
        rep.add("hybrid-front-channel-token", "WARN", cid,
                "hybrid response type returns tokens in the front channel; prefer plain code")
    if "password" in grants:
        rep.add("password-grant", "FAIL", cid,
                "resource-owner password grant trains users to share credentials and bypasses MFA/consent")
    if "client_credentials" in grants and public:
        rep.add("client-credentials-public-client", "FAIL", cid,
                "client_credentials requires a confidential client; a public client has no credential to present")
    user_scope_hits = sorted(
        s for s in {x.lower() for x in scopes}
        if s in USER_SCOPES or re.split(r"[:._/-]", s)[0] in USER_SCOPES)
    if "client_credentials" in grants and user_scope_hits:
        rep.add("client-credentials-user-scope", "FAIL", cid,
                "client_credentials has no user, yet user scopes are granted: "
                + ", ".join(user_scope_hits))
    if "client_credentials" in grants and "refresh_token" in grants:
        rep.add("client-credentials-refresh-token", "WARN", cid,
                "refresh tokens add no value for client_credentials; request a new token instead")
    if "code" in {t for r in responses for t in r.split()} and "authorization_code" not in grants:
        rep.add("response-type-without-grant", "FAIL", cid,
                "response type includes code but the authorization_code grant is not enabled")
    if "authorization_code" in grants and responses and not any(
            "code" in r.split() for r in responses):
        rep.add("grant-without-response-type", "WARN", cid,
                "authorization_code grant is enabled but no declared response type returns a code")
    for powerful in ("urn:ietf:params:oauth:grant-type:token-exchange",
                     "urn:ietf:params:oauth:grant-type:jwt-bearer"):
        if powerful in grants and public:
            rep.add("grant-requires-confidential-client", "FAIL", cid,
                    f"{powerful.rsplit(':', 1)[-1]} grant on a public client: "
                    "an unauthenticated client must not mint or exchange tokens")
        if powerful in grants and not c.get("audiences"):
            rep.add("audience-not-declared", "WARN", cid,
                    "token-minting grant declares no audience; token target is unverifiable")
    if "authorization_code" in grants and not c.get("response_types"):
        rep.add("response-types-not-declared", "WARN", cid,
                "response_types are not declared for an authorization-code client; "
                "front-channel token exposure is unverifiable")
    device = "urn:ietf:params:oauth:grant-type:device_code"
    if device in grants and app in ("spa", "web"):
        rep.add("device-flow-browser-client", "WARN", cid,
                "device flow is for input-constrained devices, not browser clients")

    # redirect / logout / origin URIs
    for field_name, kind, subject_suffix in (
            ("redirect_uris", "redirect", "redirect-uris"),
            ("post_logout_redirect_uris", "post-logout", "post-logout-redirect-uris"),
            ("web_origins", "origin", "web-origins")):
        uris = c.get(field_name, [])
        subject = f"{cid}/{subject_suffix}"
        normalized = []
        for uri in uris:
            norm = check_uri(rep, uri, subject, kind, c, env)
            if norm:
                normalized.append(norm)
                if kind == "redirect":
                    shared_redirects.setdefault(norm, []).append(cid)
        if len(normalized) != len(set(normalized)):
            rep.add("duplicate-uri", "WARN", subject,
                    f"{field_name} contains duplicates after scheme/host/port normalization")
    if "authorization_code" in grants and not c["redirect_uris"]:
        rep.add("redirect-uri-missing", "FAIL", cid,
                "authorization_code grant with no registered redirect URI invites open-redirect fallbacks")
    if "authorization_code" not in grants and c["redirect_uris"]:
        rep.add("redirect-uri-unused", "WARN", cid,
                "redirect URIs are registered but no redirect-based grant is enabled; remove the attack surface")
    if app == "spa" and not c.get("web_origins"):
        rep.add("web-origin-not-declared", "WARN", cid,
                "SPA declares no web origins; CORS allow-list is unverifiable from this export")

    # PKCE
    if "authorization_code" in grants:
        if public and not c.get("pkce_required"):
            rep.add("pkce-missing-public-client", "FAIL", cid,
                    "public client uses authorization code without required PKCE (code interception risk)")
        elif not public and not c.get("pkce_required"):
            sev = "FAIL" if policy["require_pkce_for_confidential"] else "WARN"
            rep.add("pkce-not-required-confidential", sev, cid,
                    "PKCE is not required for this confidential client; requiring it is defense in depth")
        if "plain" in c.get("pkce_methods", []):
            rep.add("pkce-plain-method", "FAIL", cid,
                    "plain PKCE method offers no protection against code interception; allow S256 only")
        if c.get("pkce_required") and not c.get("pkce_methods"):
            rep.add("pkce-methods-not-declared", "WARN", cid,
                    "PKCE is required but allowed methods are not declared; S256-only is unverifiable")
    elif c.get("pkce_methods"):
        rep.add("pkce-methods-unused", "WARN", cid,
                "PKCE methods are declared but no authorization_code grant is enabled")

    # client authentication and secret hygiene
    method = c["token_endpoint_auth_method"]
    if public and method in SECRET_AUTH_METHODS:
        rep.add("public-client-secret-auth", "FAIL", cid,
                "public client authenticates with a shared secret it cannot keep confidential")
    if public and method in ("private_key_jwt", "tls_client_auth",
                             "self_signed_tls_client_auth"):
        sev = "WARN" if app == "native" else "FAIL"
        rep.add("public-client-key-auth", sev, cid,
                "public client claims key/certificate-based authentication it cannot "
                "protect on an end-user device; treat it as unauthenticated with PKCE")
    if not public and method == "none":
        rep.add("confidential-client-no-auth", "FAIL", cid,
                "confidential client has token_endpoint_auth_method=none")
    if method == "client_secret_post":
        rep.add("client-secret-in-body", "WARN", cid,
                "client_secret_post puts the secret in the request body (logs/proxies); prefer basic or private_key_jwt")
    if method in SECRET_AUTH_METHODS:
        age = c.get("client_secret_age_days")
        if age is None:
            rep.add("secret-age-not-declared", "WARN", cid,
                    "client secret age is not declared; rotation compliance is unverifiable")
        elif age > policy["max_client_secret_age_days"]:
            rep.add("client-secret-stale", "FAIL", cid,
                    f"client secret is {age} days old, beyond policy max "
                    f"{policy['max_client_secret_age_days']} days")
        elif age * 4 >= policy["max_client_secret_age_days"] * 3:
            rep.add("secret-rotation-due-soon", "WARN", cid,
                    f"client secret is {age} days old (policy max "
                    f"{policy['max_client_secret_age_days']}); schedule rotation")
        bits = c.get("client_secret_entropy_bits")
        if bits is None:
            rep.add("secret-entropy-not-declared", "WARN", cid,
                    "client secret entropy is not declared")
        elif bits < 128 and bits >= policy["min_client_secret_entropy_bits"]:
            rep.add("secret-entropy-below-recommended", "WARN", cid,
                    f"client secret entropy {bits} bits is below the recommended 128 bits")
        elif bits < policy["min_client_secret_entropy_bits"]:
            rep.add("secret-entropy-low", "FAIL", cid,
                    f"client secret entropy {bits} bits is below policy minimum "
                    f"{policy['min_client_secret_entropy_bits']} bits")

    # scopes and consent (matched case-insensitively: providers that fold
    # case must not turn ADMIN into a least-privilege scope)
    lower_scopes = {s.lower() for s in scopes}
    def _segments(s):
        return [seg for seg in re.split(r"[:._/-]", s) if seg]
    def _is_broad(s):
        segs = _segments(s)
        if s in BROAD_SCOPES:
            return True
        if "*" in s and s not in READ_ALL_SCOPES:
            return True
        if segs[:2] == ["full", "access"]:
            return True
        if s.endswith(":all") and s not in READ_ALL_SCOPES:
            return True
        if {"sysadmin", "everything", "unrestricted", "readwrite"} & set(segs):
            return True
        if segs[:2] == ["full", "control"]:
            return True
        privileged = {"admin", "administrator", "administrators", "root", "superuser"}
        if privileged & set(segs):
            # admin:read / root-read style scopes warn instead of failing
            return not ({"read", "readonly", "view"} & set(segs)
                        and not {"write", "delete", "manage", "edit", "create",
                                 "update", "destroy", "modify", "remove"} & set(segs))
        if "delete" in segs and (len(segs) == 1 or "all" in segs):
            return True
        return False
    for scope in sorted(s for s in lower_scopes if _is_broad(s)):
        rep.add("broad-scope", "FAIL", cid,
                f"scope '{scope}' is effectively unrestricted; grant least-privilege scopes")
    for scope in sorted(s for s in lower_scopes
                        if s in READ_ALL_SCOPES or _segments(s)[:1] == ["all"]
                        or _segments(s)[-1:] == ["all"] and "read" in _segments(s)):
        if not _is_broad(scope):
            rep.add("read-all-scope", "WARN", cid,
                    f"scope '{scope}' reads everything; narrow it to the resources this client needs")
    for scope in sorted(s for s in lower_scopes if not _is_broad(s) and (
            {"admin", "administrator", "administrators", "root", "superuser"} & set(_segments(s)))):
        rep.add("admin-read-scope", "WARN", cid,
                f"scope '{scope}' grants administrative read access; confirm it is intentional")
    for scope in sorted(s for s in lower_scopes if not _is_broad(s)
                        and "delete" in _segments(s)):
        rep.add("destructive-scope", "WARN", cid,
                f"scope '{scope}' can delete data; confirm it is scoped to the client's own resources")
    for scope in sorted(s for s in lower_scopes
                        if re.match(r"^(write|manage)([:._/-]|$)", s) and not _is_broad(s)):
        rep.add("write-scope", "WARN", cid,
                f"scope '{scope}' grants broad write/manage access; narrow it per resource")
    supported = srv.get("supported_scopes")
    if supported is not None:
        for scope in sorted(scopes - set(supported)):
            rep.add("unknown-scope", "WARN", cid,
                    f"scope '{scope}' is not in the server's supported_scopes")
    if "offline_access" in lower_scopes and "refresh_token" not in grants:
        rep.add("offline-access-without-refresh", "WARN", cid,
                "offline_access is granted but the refresh_token grant is not enabled")
    consent_scopes = {s for s in lower_scopes
                      if s in SENSITIVE_SCOPES
                      or re.search(r"(^|[:._/-])(write|delete|admin|administrator|administrators|root|superuser|manage|edit|create|update|destroy|modify|remove|patch|add|change|impersonate|put|post|insert|refund|transfer|grant|revoke|approve|send|export)([:._/-]|$)", s)
                      or _is_broad(s)}
    if not c.get("first_party") and consent_scopes and not c.get("require_consent"):
        rep.add("consent-not-required", "FAIL", cid,
                "third-party client with sensitive or write scopes does not require user consent")

    # audiences
    audiences = c.get("audiences", [])
    if any("*" in a for a in audiences):
        rep.add("wildcard-audience", "FAIL", cid,
                "wildcard audience lets tokens be replayed at any resource server")
    if any(a.startswith("http://") for a in audiences):
        rep.add("audience-http", "WARN", cid,
                "an audience identifier uses http; prefer an https or urn identifier")
    if "client_credentials" in grants and not audiences:
        rep.add("audience-not-declared", "WARN", cid,
                "machine client declares no audience; token target is unverifiable")

    # dormant settings: dangerous values on unused features warn, like
    # unused redirect URIs, instead of passing silently
    if "refresh_token" not in grants and any(
            k in c for k in ("refresh_token_lifetime_seconds",
                             "refresh_token_rotation",
                             "refresh_token_reuse_detection")):
        rep.add("dormant-refresh-settings", "WARN", cid,
                "refresh-token settings are declared but the refresh_token grant "
                "is not enabled; remove them or enable the grant deliberately")
    if "openid" not in lower_scopes and "id_token_lifetime_seconds" in c:
        rep.add("dormant-id-token-lifetime", "WARN", cid,
                "ID-token lifetime is declared without the openid scope")
    if "authorization_code" not in grants and "authorization_code_lifetime_seconds" in c:
        rep.add("dormant-code-lifetime", "WARN", cid,
                "authorization-code lifetime is declared without the authorization_code grant")
    if method not in SECRET_AUTH_METHODS and any(
            k in c for k in ("client_secret_age_days", "client_secret_entropy_bits")):
        rep.add("dormant-secret-metadata", "WARN", cid,
                "client-secret metadata is declared but the client does not "
                "authenticate with a shared secret; a stale secret may still exist")
    if "authorization_code" not in grants and c.get("pkce_required"):
        rep.add("pkce-required-unused", "WARN", cid,
                "PKCE is required but no authorization_code grant is enabled")

    # lifetimes
    access = c.get("access_token_lifetime_seconds")
    if access is None:
        rep.add("access-lifetime-not-declared", "WARN", cid,
                "access-token lifetime is not declared")
    elif access > policy["max_access_token_lifetime_seconds"]:
        rep.add("access-token-too-long", "FAIL", cid,
                f"access-token lifetime {access}s exceeds policy max "
                f"{policy['max_access_token_lifetime_seconds']}s")
    elif access > 900:
        rep.add("access-token-long", "WARN", cid,
                f"access-token lifetime {access}s is over 15 minutes; shorter limits replay window")
    if "refresh_token" in grants:
        refresh = c.get("refresh_token_lifetime_seconds")
        if refresh is None:
            rep.add("refresh-lifetime-not-declared", "WARN", cid,
                    "refresh-token lifetime is not declared")
        elif refresh > policy["max_refresh_token_lifetime_seconds"]:
            rep.add("refresh-token-too-long", "FAIL", cid,
                    f"refresh-token lifetime {refresh}s exceeds policy max "
                    f"{policy['max_refresh_token_lifetime_seconds']}s")
        elif refresh > 2592000:
            rep.add("refresh-token-long", "WARN", cid,
                    f"refresh-token lifetime {refresh}s is over 30 days")
        if access is not None and refresh is not None and refresh <= access:
            rep.add("refresh-not-longer-than-access", "WARN", cid,
                    "refresh-token lifetime does not exceed access-token lifetime; rotation gains nothing")
        rotation = c.get("refresh_token_rotation")
        reuse = c.get("refresh_token_reuse_detection")
        if not rotation:
            rep.add("refresh-rotation-missing", "FAIL" if public else "WARN", cid,
                    "refresh tokens are not rotated" + (" for a public client" if public else ""))
        if not reuse:
            rep.add("refresh-reuse-detection-missing", "FAIL" if public else "WARN", cid,
                    "refresh-token reuse detection is not enabled"
                    + (" for a public client" if public else ""))
    if "authorization_code" in grants:
        code_ttl = c.get("authorization_code_lifetime_seconds")
        if code_ttl is None:
            rep.add("code-lifetime-not-declared", "WARN", cid,
                    "authorization-code lifetime is not declared")
        elif code_ttl > policy["max_authorization_code_lifetime_seconds"]:
            rep.add("authorization-code-too-long", "FAIL", cid,
                    f"authorization-code lifetime {code_ttl}s exceeds policy max "
                    f"{policy['max_authorization_code_lifetime_seconds']}s")
        elif code_ttl > 300:
            rep.add("authorization-code-long", "WARN", cid,
                    f"authorization-code lifetime {code_ttl}s is over 5 minutes")
    if "openid" in lower_scopes:
        id_ttl = c.get("id_token_lifetime_seconds")
        if id_ttl is None:
            rep.add("id-token-lifetime-not-declared", "WARN", cid,
                    "ID-token lifetime is not declared")
        elif id_ttl > policy["max_id_token_lifetime_seconds"]:
            rep.add("id-token-too-long", "FAIL", cid,
                    f"ID-token lifetime {id_ttl}s exceeds policy max "
                    f"{policy['max_id_token_lifetime_seconds']}s")
        elif id_ttl > 3600:
            rep.add("id-token-long", "WARN", cid,
                    f"ID-token lifetime {id_ttl}s is over 1 hour")


def audit_server(rep, data, env, clients):
    srv = data["authorization_server"]
    subject = "authorization_server"
    issuer = srv["issuer"]
    try:
        parts = urlsplit(issuer)
        host = (parts.hostname or "").lower()
    except ValueError:
        parts, host = None, ""
    if parts is None or not host or parts.scheme.lower() not in ("http", "https"):
        rep.add("issuer-malformed", "FAIL", subject,
                "issuer is not a valid http(s) URL with a host", synthetic=True)
    else:
        if parts.query or parts.fragment or parts.username or parts.password:
            rep.add("issuer-malformed", "FAIL", subject,
                    "issuer must not contain query, fragment, or userinfo", synthetic=True)
        if "*" in host:
            rep.add("issuer-wildcard-host", "FAIL", subject,
                    "issuer host contains a wildcard", synthetic=True)
        try:
            issuer_port = parts.port
        except ValueError:
            issuer_port = -1
        if issuer_port in (0, -1):
            rep.add("issuer-malformed", "FAIL", subject,
                    "issuer port is invalid or zero", synthetic=True)
        if "_" in host:
            rep.add("issuer-underscore-host", "WARN", subject,
                    "issuer host contains an underscore, which is not a valid DNS label character",
                    synthetic=True)
        if any(ch.isspace() for ch in issuer) or "%" in host:
            rep.add("issuer-malformed", "FAIL", subject,
                    "issuer contains whitespace or a percent-encoded host", synthetic=True)
        issuer_ip = _ip(host)
        if issuer_ip is None:
            alt = _alt_ip(host)
            if alt == "malformed":
                rep.add("issuer-malformed", "FAIL", subject,
                        "issuer host is a malformed numeric IP form", synthetic=True)
            elif alt is not None:
                issuer_ip = alt
                rep.add("issuer-alt-ip-encoding", "WARN", subject,
                        f"issuer host uses an alternate numeric IP encoding ({alt})",
                        synthetic=True)
        if _is_loopback(host) or (issuer_ip is not None and issuer_ip.is_loopback):
            if env == "production":
                rep.add("issuer-loopback-host", "FAIL", subject,
                        "issuer host is loopback in production", synthetic=True)
        elif issuer_ip is not None and (not issuer_ip.is_global or issuer_ip.is_multicast):
            sev = "FAIL" if env == "production" else "WARN"
            rep.add("issuer-private-ip-host", sev, subject,
                    "issuer host is a private, non-global, or unspecified IP address",
                    synthetic=True)
        elif issuer_ip is not None and env == "production":
            rep.add("issuer-ip-literal-host", "WARN", subject,
                    "issuer host is a public IP literal; use a DNS name", synthetic=True)
        if parts.scheme.lower() == "http":
            if env != "production" and _is_loopback(host):
                rep.add("issuer-http-loopback", "WARN", subject,
                        "issuer uses http on loopback outside production; do not promote as-is",
                        synthetic=True)
            else:
                rep.add("issuer-not-https", "FAIL", subject,
                        "issuer/discovery must be served over HTTPS", synthetic=True)
    if srv.get("tls_required") is False:
        rep.add("tls-not-required", "FAIL", subject,
                "authorization server does not require TLS", synthetic=True)
    elif "tls_required" not in srv:
        rep.add("tls-requirement-not-declared", "WARN", subject,
                "tls_required is not declared for the authorization server", synthetic=True)
    enabled = [c for c in clients if c.get("enabled", True)]
    public_count = sum(1 for c in enabled if c["client_type"] == "public")
    for field_name, label in (("id_token_signing_algorithms", "ID-token"),
                              ("access_token_signing_algorithms", "access-token")):
        algs = srv.get(field_name, [])
        if "none" in algs:
            rep.add("signing-alg-none", "FAIL", subject,
                    f"{label} signing algorithms include 'none' (unsigned tokens)", synthetic=True)
        hs = [a for a in algs if a.startswith("HS")]
        if hs:
            if public_count or len(enabled) > 1:
                rep.add("hs-signing-shared-secret", "FAIL", subject,
                        f"{label} signing uses symmetric {', '.join(hs)} while "
                        f"{len(enabled)} clients ({public_count} public) exist; any holder of "
                        "the shared secret can forge tokens", synthetic=True)
            else:
                rep.add("hs-signing-symmetric", "WARN", subject,
                        f"{label} signing uses symmetric {', '.join(hs)}; prefer RS256/ES256/EdDSA",
                        synthetic=True)
    if "supported_scopes" not in srv:
        rep.add("supported-scopes-not-declared", "WARN", subject,
                "supported_scopes is not declared; unknown-scope checks cannot run",
                synthetic=True)
    if not srv.get("access_token_signing_algorithms"):
        rep.add("access-token-signing-not-declared", "WARN", subject,
                "access_token_signing_algorithms is missing or empty; "
                "access-token signing is unverifiable", synthetic=True)
    supported_grants = srv.get("supported_grant_types")
    if supported_grants is None:
        rep.add("supported-grants-not-declared", "WARN", subject,
                "supported_grant_types is not declared; grant-support checks cannot run",
                synthetic=True)
    if supported_grants is not None:
        legacy = sorted(set(supported_grants) & {"implicit", "password"})
        if legacy:
            rep.add("server-legacy-grant-supported", "WARN", subject,
                    "server still supports legacy grants: " + ", ".join(legacy), synthetic=True)
        for c in enabled:
            missing = sorted(set(c["grant_types"]) - set(supported_grants))
            if missing:
                rep.add("client-grant-not-supported", "WARN", c["id"],
                        "client enables grants the server does not list as supported: "
                        + ", ".join(missing))
    code_clients = [c for c in enabled if "authorization_code" in c["grant_types"]]
    pkce_supported = srv.get("pkce_methods_supported")
    if code_clients:
        if pkce_supported is None:
            rep.add("server-pkce-not-declared", "WARN", subject,
                    "pkce_methods_supported is not declared while authorization-code clients exist",
                    synthetic=True)
        elif "S256" not in pkce_supported:
            rep.add("server-pkce-s256-unsupported", "FAIL", subject,
                    "server does not support S256 PKCE", synthetic=True)
        if pkce_supported and "plain" in pkce_supported:
            rep.add("server-pkce-plain-supported", "WARN", subject,
                    "server still accepts plain PKCE; disable it once clients use S256",
                    synthetic=True)


def apply_waivers(rep, data):
    as_of = _date(data["as_of"], "as_of")
    for w in data.get("waivers", []):
        label = f"{w['code']}@{w['subject_id']}"
        expires = _date(w["expires_on"], "expires_on")
        problems = []
        if w["code"] in NON_WAIVABLE:
            problems.append(("waiver-non-waivable", f"{w['code']} can never be waived"))
        if expires <= as_of:
            problems.append(("waiver-expired", f"waiver expired {w['expires_on']}"))
        elif (expires - as_of).days > 180:
            problems.append(("waiver-too-long", "waiver expiry is more than 180 days after as_of"))
        if _norm_person(w["requested_by"]) == _norm_person(w["approved_by"]):
            problems.append(("waiver-self-approved", "waiver requester and approver are the same person"))
        matches = [f for f in rep.findings
                   if f.code == w["code"] and f.subject == w["subject_id"] and not f.waived]
        if not matches and not problems:
            problems.append(("waiver-unused", "waiver matches no finding"))
        if problems:
            for code, msg in problems:
                rep.add(code, "WARN", w["subject_id"], f"{label}: {msg}")
            rep.waivers_rejected.append((label, bool(matches) and all(f.synthetic for f in matches)))
        else:
            for f in matches:
                f.waived = True
            rep.waivers_applied.append((label, all(f.synthetic for f in matches)))


def audit(data):
    rep = Report()
    env = data["environment"]
    policy = effective_policy(data, rep)
    clients = data["clients"]
    enabled = [c for c in clients if c.get("enabled", True)]
    if not clients:
        rep.add("empty-export", "WARN", "export",
                "export contains no clients; nothing was audited", synthetic=True)
    elif not enabled:
        rep.add("no-enabled-clients", "WARN", "export",
                "all clients are disabled; enabled-client checks audited nothing", synthetic=True)
    shared = {}
    for c in sorted(enabled, key=lambda x: x["id"]):
        audit_client(rep, c, env, policy, data["authorization_server"], shared)
    for norm, owners in sorted(shared.items()):
        if len(set(owners)) > 1:
            for cid in sorted(set(owners))[1:]:
                rep.add("redirect-uri-shared-across-clients", "WARN", f"{cid}/redirect-uris",
                        "the same redirect URI is registered on multiple clients "
                        f"({', '.join(sorted(set(owners)))}); code/token confusion risk")
    audit_server(rep, data, env, clients)
    apply_waivers(rep, data)
    rep.findings.sort(key=lambda f: (0 if f.severity == "FAIL" and not f.waived else 1,
                                     f.code, f.subject))
    rep.summary = {
        "environment": env,
        "clients_total": len(clients),
        "clients_enabled": len(enabled),
        "clients_disabled": len(clients) - len(enabled),
        "redirect_uris_checked": sum(len(c["redirect_uris"]) for c in enabled),
        "post_logout_redirect_uris_checked": sum(
            len(c.get("post_logout_redirect_uris", [])) for c in enabled),
        "web_origins_checked": sum(len(c.get("web_origins", [])) for c in enabled),
        "grants_checked": sum(len(c["grant_types"]) for c in enabled),
        "scopes_checked": sum(len(c["scopes"]) for c in enabled),
        "findings_total": len(rep.findings),
        "fail_unwaived": sum(1 for f in rep.findings if f.severity == "FAIL" and not f.waived),
        "warnings": sum(1 for f in rep.findings if f.severity == "WARN" and not f.waived),
        "waived": sum(1 for f in rep.findings if f.waived),
        "verdict": rep.verdict,
    }
    return rep


def fingerprint(data):
    canon = json.loads(json.dumps(data))
    for c in canon["clients"]:
        for k in ("grant_types", "response_types", "scopes", "audiences", "pkce_methods",
                  "redirect_uris", "post_logout_redirect_uris", "web_origins"):
            if k in c:
                c[k] = sorted(c[k])
    canon["clients"] = sorted(canon["clients"], key=lambda c: c["id"])
    srv = canon["authorization_server"]
    for k in ("id_token_signing_algorithms", "access_token_signing_algorithms",
              "supported_grant_types", "pkce_methods_supported", "supported_scopes"):
        if k in srv:
            srv[k] = sorted(srv[k])
    if "waivers" in canon:
        canon["waivers"] = sorted(canon["waivers"],
                                   key=lambda w: (w["code"], w["subject_id"], w["expires_on"]))
    blob = json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------- rendering / CLI ----------

def _mask_subject(subject, salt, synthetic):
    if synthetic:
        return subject
    parts = []
    for comp in subject.split("/"):
        digest = hashlib.sha256(f"{salt}\x00{comp}".encode("utf-8")).hexdigest()[:12]
        parts.append(f"id-{digest}")
    return "/".join(parts)


def render(rep, data, masked=False, salt=None):
    findings = []
    for f in rep.findings:
        findings.append({
            "code": f.code,
            "severity": f.severity,
            "subject": _mask_subject(f.subject, salt, f.synthetic) if masked else f.subject,
            "message": f.code if masked else f.message,
            "waived": f.waived,
        })
    remediation = []
    seen = set()
    for f in rep.findings:
        if f.waived or f.code in seen:
            continue
        seen.add(f.code)
        remediation.append({
            "priority": 1 if f.severity == "FAIL" else 2,
            "code": f.code,
            "action": REMEDIATION.get(f.code, "Fix the configuration so this finding no longer triggers, then re-run the gate."),
            "subjects": sorted({
                (_mask_subject(x.subject, salt, x.synthetic) if masked else x.subject)
                for x in rep.findings if x.code == f.code and not x.waived}),
        })
    remediation.sort(key=lambda r: (r["priority"], r["code"]))
    def mask_label(entry):
        label, synthetic = entry
        if not masked:
            return label
        code, _, subject = label.partition("@")
        return f"{code}@{_mask_subject(subject, salt, synthetic)}"
    return {
        "verdict": rep.verdict,
        "as_of": data["as_of"],
        "summary": rep.summary,
        "effective_policy": rep.policy,
        "findings": findings,
        "remediation": remediation,
        "waivers_applied": [mask_label(x) for x in rep.waivers_applied],
        "waivers_rejected": [mask_label(x) for x in rep.waivers_rejected],
        "masked": masked,
    }


def render_text(payload):
    s = payload["summary"]
    lines = [
        f"Verdict: {payload['verdict']} (as_of {payload['as_of']}, {s['environment']})",
        f"Clients: {s['clients_enabled']} enabled / {s['clients_total']} total "
        f"({s['clients_disabled']} disabled); redirect URIs checked "
        f"{s['redirect_uris_checked']}, post-logout {s['post_logout_redirect_uris_checked']}, "
        f"web origins {s['web_origins_checked']}, grants {s['grants_checked']}, "
        f"scopes {s['scopes_checked']}",
        f"Findings: {s['findings_total']} ({s['fail_unwaived']} unwaived FAIL, "
        f"{s['warnings']} warnings, {s['waived']} waived)",
    ]
    for f in payload["findings"]:
        tag = "WAIVED" if f["waived"] else f["severity"]
        lines.append(f"[{tag}] {f['code']} {f['subject']}: {f['message']}")
    if payload["remediation"]:
        lines.append("Remediation (priority order):")
        for r in payload["remediation"]:
            lines.append(f"  P{r['priority']} {r['code']} ({', '.join(r['subjects'])}): {r['action']}")
    if payload["waivers_applied"]:
        lines.append("Waivers applied: " + ", ".join(payload["waivers_applied"]))
    if payload["waivers_rejected"]:
        lines.append("Waivers rejected: " + ", ".join(payload["waivers_rejected"]))
    return "\n".join(lines)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--masked" in sys.argv:
            print("input error: invalid command line", file=sys.stderr)
        else:
            print(f"input error: {message}", file=sys.stderr)
        raise SystemExit(1)


def main(argv=None):
    parser = _Parser(prog="oauth_guard.py")
    parser.add_argument("command", choices=["check", "report", "validate",
                                            "validate-template", "fingerprint"])
    parser.add_argument("path")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--masked", action="store_true")
    parser.add_argument("--salt", default=None)
    args = parser.parse_args(argv)
    masked = args.masked
    try:
        if masked and args.command in ("validate", "validate-template", "fingerprint"):
            raise InputError("--masked is only valid for check/report")
        salt = args.salt or os.environ.get("OAUTH_GUARD_SALT")
        if masked and not salt:
            raise InputError("--masked requires --salt or OAUTH_GUARD_SALT (unsalted masking is refused)")
        data = load_export(args.path)
        if args.command in ("validate", "validate-template"):
            print("valid")
            return 0
        if args.command == "fingerprint":
            print(fingerprint(data))
            return 0
        rep = audit(data)
        payload = render(rep, data, masked=masked, salt=salt)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(render_text(payload))
        if args.command == "report":
            return 0
        return {"PASS": 0, "PASS_WITH_WARNINGS": 2, "FAIL": 3}[rep.verdict]
    except InputError as exc:
        if masked:
            print("input error: invalid input (details suppressed in masked mode)", file=sys.stderr)
        else:
            print(f"input error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
