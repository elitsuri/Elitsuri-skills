import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "oauth_guard.py"
sys.path.insert(0, str(ROOT / "scripts"))
import oauth_guard as og  # noqa: E402


def healthy():
    return json.loads((ROOT / "examples" / "oauth-healthy.json").read_text())


def codes(data):
    rep = og.audit(copy.deepcopy(data))
    return rep, {(f.code, f.subject) for f in rep.findings}


def has(data, code):
    _, found = codes(data)
    return any(c == code for c, _ in found)


def client(data, cid="web-app"):
    return next(c for c in data["clients"] if c["id"] == cid)


class HealthyAndExamples(unittest.TestCase):
    def test_healthy_passes_clean(self):
        rep, found = codes(healthy())
        self.assertEqual(rep.verdict, "PASS")
        self.assertEqual(found, set())

    def test_template_passes_clean(self):
        data = json.loads((ROOT / "templates" / "oauth-export-template.json").read_text())
        og.validate(data)
        self.assertEqual(og.audit(data).verdict, "PASS")

    def test_unhealthy_fails_with_key_findings(self):
        data = json.loads((ROOT / "examples" / "oauth-unhealthy.json").read_text())
        rep, found = codes(data)
        self.assertEqual(rep.verdict, "FAIL")
        for code in ("wildcard-redirect-uri", "implicit-flow", "password-grant",
                     "pkce-missing-public-client", "issuer-not-https",
                     "signing-alg-none", "policy-weakening", "waiver-non-waivable",
                     "client-secret-stale", "broad-scope"):
            self.assertTrue(any(c == code for c, _ in found), code)

    def test_summary_denominators(self):
        rep, _ = codes(healthy())
        self.assertEqual(rep.summary["clients_enabled"], 3)
        self.assertEqual(rep.summary["redirect_uris_checked"], 2)
        self.assertEqual(rep.summary["grants_checked"], 5)


class RedirectUris(unittest.TestCase):
    def mutate_uri(self, uri, cid="web-app"):
        data = healthy()
        client(data, cid)["redirect_uris"] = [uri]
        return data

    def test_wildcard_subdomain(self):
        self.assertTrue(has(self.mutate_uri("https://*.example.com/cb"), "wildcard-redirect-uri"))

    def test_http_production(self):
        self.assertTrue(has(self.mutate_uri("http://app.example.com/cb"), "redirect-uri-not-https"))

    def test_fragment(self):
        self.assertTrue(has(self.mutate_uri("https://app.example.com/cb#x"), "redirect-uri-fragment"))

    def test_userinfo(self):
        self.assertTrue(has(self.mutate_uri("https://user@app.example.com/cb"), "uri-userinfo"))

    def test_backslash(self):
        self.assertTrue(has(self.mutate_uri("https://app.example.com\\@evil.example/cb"), "uri-backslash"))

    def test_localhost_web_production(self):
        self.assertTrue(has(self.mutate_uri("http://localhost:3000/cb"),
                            "localhost-redirect-in-production"))

    def test_loopback_native_allowed(self):
        data = self.mutate_uri("http://127.0.0.1:8765/cb", "mobile-app")
        self.assertFalse(has(data, "localhost-redirect-in-production"))
        self.assertFalse(has(data, "redirect-uri-not-https"))

    def test_localhost_non_production_allowed(self):
        data = self.mutate_uri("http://localhost:3000/cb")
        data["environment"] = "development"
        self.assertFalse(has(data, "localhost-redirect-in-production"))

    def test_http_non_production_warns(self):
        data = self.mutate_uri("http://app.example.com/cb")
        data["environment"] = "staging"
        rep, _ = codes(data)
        self.assertTrue(has(data, "uri-http-non-production"))
        self.assertNotEqual(rep.verdict, "FAIL")

    def test_private_ip_production_fails(self):
        self.assertTrue(has(self.mutate_uri("https://192.168.1.10/cb"), "uri-private-ip-host"))

    def test_public_ip_literal_warns(self):
        self.assertTrue(has(self.mutate_uri("https://93.184.216.34/cb"), "uri-ip-literal-host"))

    def test_unspecified_host(self):
        self.assertTrue(has(self.mutate_uri("https://0.0.0.0/cb"), "uri-unspecified-host"))

    def test_query_warns(self):
        self.assertTrue(has(self.mutate_uri("https://app.example.com/cb?next=/x"),
                            "redirect-uri-query"))

    def test_custom_scheme_native_warns(self):
        data = self.mutate_uri("com.example.app:/oauth2redirect", "mobile-app")
        self.assertTrue(has(data, "custom-scheme-redirect"))
        self.assertFalse(has(data, "uri-unsupported-scheme"))

    def test_custom_scheme_web_fails(self):
        self.assertTrue(has(self.mutate_uri("com.example.app:/cb"), "uri-unsupported-scheme"))

    def test_relative_uri_fails(self):
        self.assertTrue(has(self.mutate_uri("/callback"), "uri-unsupported-scheme"))

    def test_non_ascii_host_warns(self):
        self.assertTrue(has(self.mutate_uri("https://münchen.example/cb"), "uri-non-ascii-host"))

    def test_duplicate_normalized(self):
        data = healthy()
        client(data)["redirect_uris"] = ["https://app.example.com/cb",
                                         "https://APP.example.com:443/cb"]
        self.assertTrue(has(data, "duplicate-uri"))

    def test_shared_across_clients(self):
        data = healthy()
        client(data, "mobile-app")["redirect_uris"] = client(data)["redirect_uris"]
        self.assertTrue(has(data, "redirect-uri-shared-across-clients"))

    def test_missing_redirect_for_code_grant(self):
        data = healthy()
        client(data)["redirect_uris"] = []
        self.assertTrue(has(data, "redirect-uri-missing"))

    def test_unused_redirect_warns(self):
        data = healthy()
        client(data, "billing-service")["redirect_uris"] = ["https://svc.example.com/cb"]
        self.assertTrue(has(data, "redirect-uri-unused"))

    def test_post_logout_wildcard(self):
        data = healthy()
        client(data)["post_logout_redirect_uris"] = ["https://*.example.com/out"]
        self.assertTrue(has(data, "wildcard-redirect-uri"))

    def test_web_origin_with_path(self):
        data = healthy()
        client(data)["web_origins"] = ["https://app.example.com/path"]
        self.assertTrue(has(data, "web-origin-not-origin"))

    def test_web_origin_wildcard(self):
        data = healthy()
        client(data)["web_origins"] = ["https://*.example.com"]
        self.assertTrue(has(data, "wildcard-web-origin"))


class GrantsPkceAuth(unittest.TestCase):
    def test_implicit_response_type(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["grant_types"] = ["implicit"]
        c["response_types"] = ["token"]
        self.assertTrue(has(data, "implicit-flow"))

    def test_hybrid_warns_not_fails_implicit(self):
        data = healthy()
        client(data)["response_types"] = ["code id_token"]
        self.assertTrue(has(data, "hybrid-front-channel-token"))
        self.assertFalse(has(data, "implicit-flow"))

    def test_password_grant(self):
        data = healthy()
        client(data)["grant_types"].append("password")
        self.assertTrue(has(data, "password-grant"))

    def test_client_credentials_public(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["grant_types"] = ["client_credentials"]
        c["response_types"] = []
        c["redirect_uris"] = []
        self.assertTrue(has(data, "client-credentials-public-client"))

    def test_client_credentials_user_scope(self):
        data = healthy()
        client(data, "billing-service")["scopes"] = ["openid"]
        self.assertTrue(has(data, "client-credentials-user-scope"))

    def test_pkce_missing_public(self):
        data = healthy()
        client(data, "mobile-app")["pkce_required"] = False
        self.assertTrue(has(data, "pkce-missing-public-client"))

    def test_pkce_plain(self):
        data = healthy()
        client(data, "mobile-app")["pkce_methods"] = ["S256", "plain"]
        self.assertTrue(has(data, "pkce-plain-method"))

    def test_pkce_confidential_warn_then_policy_fail(self):
        data = healthy()
        del data["policy"]
        client(data)["pkce_required"] = False
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "pkce-not-required-confidential"]
        self.assertEqual(sev, ["WARN"])
        data["policy"] = {"require_pkce_for_confidential": True}
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "pkce-not-required-confidential"]
        self.assertEqual(sev, ["FAIL"])

    def test_spa_confidential(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["application_type"] = "spa"
        c["client_type"] = "confidential"
        c["token_endpoint_auth_method"] = "client_secret_basic"
        c["client_secret_age_days"] = 1
        c["client_secret_entropy_bits"] = 256
        c["web_origins"] = ["https://app.example.com"]
        self.assertTrue(has(data, "spa-confidential-client"))

    def test_public_secret_auth(self):
        data = healthy()
        client(data, "mobile-app")["token_endpoint_auth_method"] = "client_secret_basic"
        client(data, "mobile-app")["client_secret_age_days"] = 1
        client(data, "mobile-app")["client_secret_entropy_bits"] = 256
        self.assertTrue(has(data, "public-client-secret-auth"))

    def test_confidential_no_auth(self):
        data = healthy()
        client(data)["token_endpoint_auth_method"] = "none"
        self.assertTrue(has(data, "confidential-client-no-auth"))

    def test_secret_stale_and_due_soon(self):
        data = healthy()
        client(data, "billing-service")["client_secret_age_days"] = 366
        self.assertTrue(has(data, "client-secret-stale"))
        data = healthy()
        client(data, "billing-service")["client_secret_age_days"] = 300
        self.assertTrue(has(data, "secret-rotation-due-soon"))

    def test_secret_entropy_low(self):
        data = healthy()
        client(data, "billing-service")["client_secret_entropy_bits"] = 64
        self.assertTrue(has(data, "secret-entropy-low"))

    def test_secret_metadata_missing_warns(self):
        data = healthy()
        c = client(data, "billing-service")
        del c["client_secret_age_days"], c["client_secret_entropy_bits"]
        self.assertTrue(has(data, "secret-age-not-declared"))
        self.assertTrue(has(data, "secret-entropy-not-declared"))


class ScopesLifetimesServer(unittest.TestCase):
    def test_broad_scope(self):
        data = healthy()
        client(data, "billing-service")["scopes"] = ["admin"]
        self.assertTrue(has(data, "broad-scope"))

    def test_unknown_scope(self):
        data = healthy()
        client(data, "billing-service")["scopes"] = ["orders:delete"]
        self.assertTrue(has(data, "unknown-scope"))

    def test_consent_third_party(self):
        data = healthy()
        c = client(data)
        c["first_party"] = False
        c["require_consent"] = False
        self.assertTrue(has(data, "consent-not-required"))

    def test_wildcard_audience(self):
        data = healthy()
        client(data, "billing-service")["audiences"] = ["*"]
        self.assertTrue(has(data, "wildcard-audience"))

    def test_access_lifetime_tiers(self):
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        self.assertTrue(has(data, "access-token-long"))
        self.assertFalse(has(data, "access-token-too-long"))
        client(data)["access_token_lifetime_seconds"] = 3601
        self.assertTrue(has(data, "access-token-too-long"))

    def test_refresh_rotation_public_fail_confidential_warn(self):
        data = healthy()
        client(data, "mobile-app")["refresh_token_rotation"] = False
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "refresh-rotation-missing"]
        self.assertEqual(sev, ["FAIL"])
        data = healthy()
        client(data)["refresh_token_rotation"] = False
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "refresh-rotation-missing"]
        self.assertEqual(sev, ["WARN"])

    def test_code_and_id_token_lifetimes(self):
        data = healthy()
        client(data)["authorization_code_lifetime_seconds"] = 601
        client(data)["id_token_lifetime_seconds"] = 3601
        self.assertTrue(has(data, "authorization-code-too-long"))
        self.assertTrue(has(data, "id-token-too-long"))

    def test_missing_lifetimes_warn_not_pass(self):
        data = healthy()
        c = client(data)
        for k in ("access_token_lifetime_seconds", "refresh_token_lifetime_seconds",
                  "authorization_code_lifetime_seconds", "id_token_lifetime_seconds"):
            del c[k]
        rep, _ = codes(data)
        self.assertEqual(rep.verdict, "PASS_WITH_WARNINGS")
        for code in ("access-lifetime-not-declared", "refresh-lifetime-not-declared",
                     "code-lifetime-not-declared", "id-token-lifetime-not-declared"):
            self.assertTrue(has(data, code), code)

    def test_issuer_http_and_query(self):
        data = healthy()
        data["authorization_server"]["issuer"] = "http://auth.example.com"
        self.assertTrue(has(data, "issuer-not-https"))
        data = healthy()
        data["authorization_server"]["issuer"] = "https://auth.example.com?x=1"
        self.assertTrue(has(data, "issuer-malformed"))

    def test_signing_none_and_hs(self):
        data = healthy()
        data["authorization_server"]["id_token_signing_algorithms"] = ["none"]
        self.assertTrue(has(data, "signing-alg-none"))
        data = healthy()
        data["authorization_server"]["id_token_signing_algorithms"] = ["HS256"]
        self.assertTrue(has(data, "hs-signing-shared-secret"))

    def test_hs_single_confidential_warns(self):
        data = healthy()
        data["clients"] = [client(data, "billing-service")]
        data["authorization_server"]["id_token_signing_algorithms"] = ["HS256"]
        self.assertTrue(has(data, "hs-signing-symmetric"))
        self.assertFalse(has(data, "hs-signing-shared-secret"))

    def test_server_pkce_plain_only(self):
        data = healthy()
        data["authorization_server"]["pkce_methods_supported"] = ["plain"]
        self.assertTrue(has(data, "server-pkce-s256-unsupported"))

    def test_disabled_client_skipped_and_empty_export(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["enabled"] = False
        c["redirect_uris"] = ["https://*.example.com/cb"]
        rep, _ = codes(data)
        self.assertFalse(has(data, "wildcard-redirect-uri"))
        self.assertEqual(rep.summary["clients_disabled"], 1)
        data = healthy()
        data["clients"] = []
        rep, _ = codes(data)
        self.assertEqual(rep.verdict, "PASS_WITH_WARNINGS")
        self.assertTrue(has(data, "empty-export"))


class PolicyWaiversValidation(unittest.TestCase):
    def test_policy_weakening_clamped(self):
        data = healthy()
        data["policy"] = {"max_access_token_lifetime_seconds": 86400}
        client(data)["access_token_lifetime_seconds"] = 7200
        rep, _ = codes(data)
        self.assertTrue(has(data, "policy-weakening"))
        self.assertTrue(has(data, "access-token-too-long"))
        self.assertEqual(rep.policy["max_access_token_lifetime_seconds"], 3600)

    def test_policy_floor_weakening(self):
        data = healthy()
        data["policy"] = {"min_client_secret_entropy_bits": 40}
        rep, _ = codes(data)
        self.assertTrue(has(data, "policy-weakening"))
        self.assertEqual(rep.policy["min_client_secret_entropy_bits"], 80)

    def test_policy_incoherent(self):
        data = healthy()
        data["policy"] = {"max_refresh_token_lifetime_seconds": 1800}
        self.assertTrue(has(data, "policy-incoherent"))

    def waiver(self, **over):
        w = {"code": "access-token-long", "subject_id": "web-app",
             "requested_by": "dev-1", "approved_by": "mgr-1",
             "reason_code": "legacy-migration", "expires_on": "2027-02-01"}
        w.update(over)
        return w

    def test_waiver_applies_but_never_clean_pass(self):
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        data["waivers"] = [self.waiver()]
        rep, _ = codes(data)
        self.assertEqual(rep.verdict, "PASS_WITH_WARNINGS")
        self.assertEqual(rep.summary["waived"], 1)

    def test_waiver_self_approved_rejected(self):
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        data["waivers"] = [self.waiver(approved_by="Dev_1")]
        self.assertTrue(has(data, "waiver-self-approved"))

    def test_waiver_expired_and_too_long_and_unused(self):
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        data["waivers"] = [self.waiver(expires_on="2026-12-20")]
        self.assertTrue(has(data, "waiver-expired"))
        data["waivers"] = [self.waiver(expires_on="2027-12-31")]
        self.assertTrue(has(data, "waiver-too-long"))
        data = healthy()
        data["waivers"] = [self.waiver()]
        self.assertTrue(has(data, "waiver-unused"))

    def test_validation_rejects(self):
        bad = []
        d = healthy(); d["clients"][0]["surprise"] = 1; bad.append(d)
        d = healthy(); d["clients"][0]["pkce_required"] = None; bad.append(d)
        d = healthy(); d["clients"][0]["access_token_lifetime_seconds"] = True; bad.append(d)
        d = healthy(); d["clients"][0]["access_token_lifetime_seconds"] = 1.5; bad.append(d)
        d = healthy(); d["clients"][0]["id"] = "someone@example.com"; bad.append(d)
        d = healthy(); d["clients"][1]["id"] = d["clients"][0]["id"]; bad.append(d)
        d = healthy(); d["clients"][0]["grant_types"] = ["magic"]; bad.append(d)
        d = healthy(); d["clients"][0]["client_secret"] = "hunter2"; bad.append(d)
        d = healthy(); d["as_of"] = "20/12/2026"; bad.append(d)
        d = healthy(); d["policy"] = {"unknown_knob": 1}; bad.append(d)
        for i, d in enumerate(bad):
            with self.assertRaises(og.InputError, msg=f"case {i}"):
                og.validate(copy.deepcopy(d)) if i != 7 else og._scan_secret_keys(d, "x")


class CliMaskingFingerprint(unittest.TestCase):
    def run_cli(self, *args, env=None):
        e = dict(os.environ)
        e.pop("OAUTH_GUARD_SALT", None)
        if env:
            e.update(env)
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, env=e)

    def tmp(self, data):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(data, fh)
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_exit_codes(self):
        self.assertEqual(self.run_cli("check", str(ROOT / "examples/oauth-healthy.json")).returncode, 0)
        self.assertEqual(self.run_cli("check", str(ROOT / "examples/oauth-unhealthy.json")).returncode, 3)
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        path = self.tmp(data)
        self.assertEqual(self.run_cli("check", path).returncode, 2)
        self.assertEqual(self.run_cli("report", path).returncode, 0)
        self.assertEqual(self.run_cli("validate", path).returncode, 0)
        self.assertEqual(self.run_cli("bogus", path).returncode, 1)

    def test_masked_hides_ids_and_requires_salt(self):
        data = healthy()
        client(data)["access_token_lifetime_seconds"] = 1800
        path = self.tmp(data)
        r = self.run_cli("check", "--masked", path)
        self.assertEqual(r.returncode, 1)
        r = self.run_cli("check", "--masked", "--salt", "s3cret-salt", path)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("web-app", r.stdout)
        self.assertNotIn("s3cret-salt", r.stdout)
        r = self.run_cli("validate", "--masked", "--salt", "x", path)
        self.assertEqual(r.returncode, 1)

    def test_masked_input_error_scrubbed(self):
        path = self.tmp({"nope": "web-app-secret-name"})
        r = self.run_cli("check", "--masked", "--salt", "x", path)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("web-app-secret-name", r.stderr)

    def test_duplicate_json_key_rejected(self):
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        fh.write('{"schema_version":1,"schema_version":1}')
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        r = self.run_cli("check", fh.name)
        self.assertEqual(r.returncode, 1)
        self.assertIn("duplicate", r.stderr)

    def test_fingerprint_order_insensitive(self):
        a = healthy()
        b = healthy()
        b["clients"] = list(reversed(b["clients"]))
        client(b)["scopes"] = list(reversed(client(b)["scopes"]))
        client(b)["grant_types"] = list(reversed(client(b)["grant_types"]))
        self.assertEqual(og.fingerprint(a), og.fingerprint(b))
        client(b)["access_token_lifetime_seconds"] = 901
        self.assertNotEqual(og.fingerprint(a), og.fingerprint(b))

    def test_json_output_deterministic(self):
        path = str(ROOT / "examples/oauth-unhealthy.json")
        r1 = self.run_cli("check", "--json", path)
        r2 = self.run_cli("check", "--json", path)
        self.assertEqual(r1.stdout, r2.stdout)
        payload = json.loads(r1.stdout)
        self.assertEqual(payload["verdict"], "FAIL")
        self.assertTrue(payload["remediation"])


if __name__ == "__main__":
    unittest.main()


class ReviewerRegressions(unittest.TestCase):
    def uri(self, uri, cid="web-app", field="redirect_uris"):
        data = healthy()
        client(data, cid)[field] = [uri]
        return data

    def test_https_loopback_web_production_fails(self):
        for uri in ("https://localhost/cb", "https://127.0.0.1/cb",
                    "https://localhost./cb", "https://[::1]/cb"):
            self.assertTrue(has(self.uri(uri), "localhost-redirect-in-production"), uri)

    def test_https_loopback_post_logout_and_origin_fail(self):
        self.assertTrue(has(self.uri("https://127.0.0.1/out", field="post_logout_redirect_uris"),
                            "localhost-redirect-in-production"))
        self.assertTrue(has(self.uri("https://localhost", field="web_origins"),
                            "localhost-redirect-in-production"))

    def test_https_loopback_native_allowed(self):
        data = self.uri("https://127.0.0.1:8765/cb", "mobile-app")
        self.assertFalse(has(data, "localhost-redirect-in-production"))

    def test_dangerous_issuers(self):
        for issuer, code in (("https://*.example.com", "issuer-wildcard-host"),
                             ("https://localhost", "issuer-loopback-host"),
                             ("https://192.168.1.1", "issuer-private-ip-host"),
                             ("https://2130706433", "issuer-loopback-host")):
            data = healthy()
            data["authorization_server"]["issuer"] = issuer
            self.assertTrue(has(data, code), issuer)
            self.assertEqual(codes(data)[0].verdict, "FAIL", issuer)

    def test_public_key_auth(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["application_type"] = "spa"
        c["token_endpoint_auth_method"] = "private_key_jwt"
        c["web_origins"] = ["https://app.example.com"]
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "public-client-key-auth"]
        self.assertEqual(sev, ["FAIL"])
        data = healthy()
        client(data, "mobile-app")["token_endpoint_auth_method"] = "tls_client_auth"
        rep, _ = codes(data)
        sev = [f.severity for f in rep.findings if f.code == "public-client-key-auth"]
        self.assertEqual(sev, ["WARN"])

    def test_token_exchange_and_jwt_bearer_public_fail(self):
        for grant in ("urn:ietf:params:oauth:grant-type:token-exchange",
                      "urn:ietf:params:oauth:grant-type:jwt-bearer"):
            data = healthy()
            c = client(data, "mobile-app")
            c["grant_types"] = [grant]
            c["response_types"] = []
            c["redirect_uris"] = []
            c["scopes"] = ["orders:write"]
            c["first_party"] = False
            c["require_consent"] = False
            del c["pkce_methods"], c["audiences"]
            data["authorization_server"]["supported_grant_types"].append(grant)
            self.assertTrue(has(data, "grant-requires-confidential-client"), grant)
            self.assertTrue(has(data, "consent-not-required"), grant)
            self.assertEqual(codes(data)[0].verdict, "FAIL", grant)

    def test_alt_ip_encodings(self):
        for uri in ("https://3232235521/cb", "https://2130706433/cb",
                    "https://0x7f000001/cb", "https://0177.0.0.1/cb",
                    "https://127.1/cb"):
            data = self.uri(uri)
            self.assertTrue(has(data, "uri-alt-ip-encoding"), uri)
            self.assertEqual(codes(data)[0].verdict, "FAIL", uri)
        self.assertTrue(has(self.uri("https://99999999999/cb"),
                            "uri-numeric-host-malformed"))

    def test_scope_heuristics(self):
        for scope in ("ADMIN", "Admin", "admin:write", "delete:all",
                      "full-access", "api.admin", "*", "*:*"):
            data = healthy()
            client(data, "billing-service")["scopes"] = [scope]
            data["authorization_server"]["supported_scopes"].append(scope)
            self.assertTrue(has(data, "broad-scope"), scope)
        for scope in ("write", "manage:users"):
            data = healthy()
            client(data, "billing-service")["scopes"] = [scope]
            data["authorization_server"]["supported_scopes"].append(scope)
            self.assertTrue(has(data, "write-scope"), scope)

    def test_consent_write_and_case_variants(self):
        for scope in ("orders:write", "OFFLINE_ACCESS", "EMAIL"):
            data = healthy()
            c = client(data)
            c["first_party"] = False
            c["require_consent"] = False
            c["scopes"] = [scope]
            data["authorization_server"]["supported_scopes"].append(scope)
            self.assertTrue(has(data, "consent-not-required"), scope)

    def test_audience_wildcard_variants(self):
        for aud in ("https://*", "*.*", "https://*.example.com"):
            data = healthy()
            client(data, "billing-service")["audiences"] = [aud]
            self.assertTrue(has(data, "wildcard-audience"), aud)

    def test_surrogate_and_deep_nesting_clean_input_error(self):
        data = healthy()
        client(data)["redirect_uris"] = ["https://app.example.com/cb\ud800"]
        with self.assertRaises(og.InputError):
            og.validate(copy.deepcopy(data))
        fh = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        fh.write('{"clients":' + "[" * 5000 + "]" * 5000 + "}")
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        with self.assertRaises(og.InputError):
            og.load_export(fh.name)

    def test_undeclared_server_surface_warns(self):
        data = healthy()
        srv = data["authorization_server"]
        del srv["supported_scopes"], srv["supported_grant_types"]
        srv["access_token_signing_algorithms"] = []
        for c in data["clients"]:
            c.pop("response_types", None)
        rep, _ = codes(data)
        self.assertEqual(rep.verdict, "PASS_WITH_WARNINGS")
        for code in ("supported-scopes-not-declared", "supported-grants-not-declared",
                     "access-token-signing-not-declared", "response-types-not-declared"):
            self.assertTrue(has(data, code), code)

    def test_empty_supported_grants_not_silent(self):
        data = healthy()
        data["authorization_server"]["supported_grant_types"] = []
        self.assertTrue(has(data, "client-grant-not-supported"))

    def test_masked_policy_client_label_not_leaked(self):
        data = healthy()
        c = client(data, "mobile-app")
        c["id"] = "policy"
        c["grant_types"] = ["implicit"]
        c["response_types"] = ["token"]
        data["policy"] = {"max_access_token_lifetime_seconds": 86400}
        data["waivers"] = [{"code": "implicit-flow", "subject_id": "policy",
                            "requested_by": "dev-1", "approved_by": "dev-1",
                            "reason_code": "legacy-migration",
                            "expires_on": "2027-02-01"}]
        rep = og.audit(copy.deepcopy(data))
        payload = og.render(rep, data, masked=True, salt="salt")
        blob = json.dumps(payload)
        self.assertNotIn("implicit-flow@policy", blob)
        self.assertIn("policy-weakening", blob)  # synthetic subject still readable

    def test_native_post_logout_custom_scheme_warns(self):
        data = self.uri("com.example.app:/logged-out", "mobile-app",
                        "post_logout_redirect_uris")
        self.assertTrue(has(data, "custom-scheme-redirect"))
        self.assertFalse(has(data, "uri-unsupported-scheme"))

    def test_response_type_order_variant_and_float_schema(self):
        data = healthy()
        client(data)["response_types"] = ["id_token code"]
        og.validate(copy.deepcopy(data))
        self.assertTrue(has(data, "hybrid-front-channel-token"))
        data = healthy()
        data["schema_version"] = 1.0
        with self.assertRaises(og.InputError):
            og.validate(copy.deepcopy(data))

    def test_uri_hygiene(self):
        self.assertTrue(has(self.uri("https://app.example.com /cb"), "uri-whitespace"))
        self.assertTrue(has(self.uri("https://%61pp.example.com/cb"), "uri-encoded-host"))
        self.assertTrue(has(self.uri("https://app.example.com:0/cb"), "uri-port-zero"))
        self.assertTrue(has(self.uri("https://my_app.example.com/cb"), "uri-underscore-host"))

    def test_policy_maximums_not_clean_pass(self):
        data = healthy()
        data["policy"] = {"max_refresh_token_lifetime_seconds": 7776000,
                          "max_id_token_lifetime_seconds": 86400,
                          "min_client_secret_entropy_bits": 80}
        client(data)["refresh_token_lifetime_seconds"] = 7776000
        client(data)["id_token_lifetime_seconds"] = 86400
        client(data, "billing-service")["client_secret_entropy_bits"] = 80
        rep, _ = codes(data)
        self.assertEqual(rep.verdict, "PASS_WITH_WARNINGS")
        for code in ("refresh-token-long", "id-token-long",
                     "secret-entropy-below-recommended"):
            self.assertTrue(has(data, code), code)


class ReviewerRound2Regressions(unittest.TestCase):
    def scoped(self, scope, cid="billing-service"):
        data = healthy()
        client(data, cid)["scopes"] = [scope]
        if scope not in data["authorization_server"]["supported_scopes"]:
            data["authorization_server"]["supported_scopes"].append(scope)
        return data

    def test_adjacent_broad_scopes(self):
        for scope in ("admin*", "root:access", "superuser:access",
                      "full.access", "administrators", "root", "superuser"):
            self.assertTrue(has(self.scoped(scope), "broad-scope"), scope)
        data = self.scoped("all:read")
        self.assertTrue(has(data, "read-all-scope"))
        self.assertNotEqual(codes(data)[0].verdict, "PASS")

    def test_admin_read_and_delete_own_warn_not_fail(self):
        for scope, code in (("admin:read", "admin-read-scope"),
                            ("admin-read", "admin-read-scope"),
                            ("delete:own", "destructive-scope")):
            data = self.scoped(scope)
            self.assertTrue(has(data, code), scope)
            self.assertFalse(has(data, "broad-scope"), scope)

    def test_consent_write_verbs(self):
        for scope in ("orders:edit", "orders:create", "orders:update",
                       "orders:destroy", "orders:modify", "orders:remove"):
            data = healthy()
            c = client(data)
            c["first_party"] = False
            c["require_consent"] = False
            c["scopes"] = [scope]
            data["authorization_server"]["supported_scopes"].append(scope)
            self.assertTrue(has(data, "consent-not-required"), scope)

    def test_dormant_fields_warn(self):
        data = healthy()
        client(data, "billing-service")["refresh_token_lifetime_seconds"] = 315360000
        self.assertTrue(has(data, "dormant-refresh-settings"))
        data = healthy()
        c = client(data, "billing-service")
        c["id_token_lifetime_seconds"] = 31536000
        self.assertTrue(has(data, "dormant-id-token-lifetime"))
        data = healthy()
        client(data, "billing-service")["authorization_code_lifetime_seconds"] = 86400
        self.assertTrue(has(data, "dormant-code-lifetime"))
        data = healthy()
        c = client(data)  # private_key_jwt
        c["client_secret_age_days"] = 9000
        c["client_secret_entropy_bits"] = 8
        self.assertTrue(has(data, "dormant-secret-metadata"))

    def test_client_credentials_user_scope_prefix(self):
        self.assertTrue(has(self.scoped("profile:read"),
                            "client-credentials-user-scope"))

    def test_issuer_port_zero_and_underscore(self):
        data = healthy()
        data["authorization_server"]["issuer"] = "https://auth.example.com:0"
        self.assertTrue(has(data, "issuer-malformed"))
        data = healthy()
        data["authorization_server"]["issuer"] = "https://auth_server.example.com"
        self.assertTrue(has(data, "issuer-underscore-host"))

    def test_trailing_dot_duplicate_and_shared(self):
        data = healthy()
        client(data)["redirect_uris"] = ["https://app.example.com/cb",
                                         "https://app.example.com./cb"]
        self.assertTrue(has(data, "duplicate-uri"))
        data = healthy()
        client(data, "mobile-app")["redirect_uris"] = ["https://app.example.com./oauth/callback"]
        self.assertTrue(has(data, "redirect-uri-shared-across-clients"))


class ReviewerRound3Minors(unittest.TestCase):
    def scoped(self, scope):
        data = healthy()
        client(data, "billing-service")["scopes"] = [scope]
        data["authorization_server"]["supported_scopes"].append(scope)
        return data

    def test_admin_read_write_is_broad(self):
        for scope in ("admin:read:write", "root:view:delete"):
            self.assertTrue(has(self.scoped(scope), "broad-scope"), scope)

    def test_scope_synonyms(self):
        for scope in ("sysadmin", "full-control", "everything",
                      "unrestricted", "readwrite"):
            self.assertTrue(has(self.scoped(scope), "broad-scope"), scope)

    def test_consent_more_verbs(self):
        for scope in ("orders:patch", "orders:add", "orders:change",
                      "users:impersonate"):
            data = healthy()
            c = client(data)
            c["first_party"] = False
            c["require_consent"] = False
            c["scopes"] = [scope]
            data["authorization_server"]["supported_scopes"].append(scope)
            self.assertTrue(has(data, "consent-not-required"), scope)

    def test_non_global_ip_fails_production(self):
        for uri in ("https://100.64.0.1/cb", "https://224.0.0.1/cb"):
            data = healthy()
            client(data)["redirect_uris"] = [uri]
            self.assertTrue(has(data, "uri-private-ip-host"), uri)

    def test_empty_fragment_and_bad_dns_label(self):
        data = healthy()
        client(data)["redirect_uris"] = ["https://app.example.com/cb#"]
        self.assertTrue(has(data, "redirect-uri-fragment"))
        data = healthy()
        client(data)["redirect_uris"] = ["https://example..com/cb"]
        self.assertTrue(has(data, "uri-invalid-dns-label"))
