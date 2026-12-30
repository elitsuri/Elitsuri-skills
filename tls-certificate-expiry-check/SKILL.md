---
name: tls-certificate-expiry-check
description: Check every certificate a service depends on before one expires. Inventory what terminates TLS, verify renewal is automatic and monitored, and know what breaks on the day it fails.
---

# TLS Certificate Expiry Check

Use before a renewal cycle, after a hostname or load balancer change, and when a synthetic check reports a TLS error. This reviews certificates. It does not install or reissue them.

1. Build the inventory from the edge inward: load balancers, CDN certificates, API gateways, service mesh, database connections, webhooks you call, and any certificate you pin or trust. A certificate nobody knows about is the one that expires.
2. Record for each: hostnames and SANs it covers, issuer, expiry, key type and size, the chain served, and where it is installed. Check that every hostname in use is covered, including the apex, the `www` variant and the API subdomain.
3. Check renewal: automatic through ACME or the provider, or a manual purchase and install. For manual, name the owner, the reminder and the install path. For automatic, confirm the renewal job succeeded last time instead of assuming it will.
4. Check monitoring: alerts at 30, 14 and 7 days before expiry, and a synthetic check that fails on a chain error or a hostname mismatch, not only on expiry. Expiry is one of several ways TLS breaks.
5. Check what breaks on failure: clients that do not fall back, a pinned certificate in a mobile app, an internal service that verifies the chain strictly, and a webhook provider that rejects an expired endpoint. A renewal can break a pin even when nothing expires.
6. Check the chain: the intermediates served, their order, the trust store of the oldest client you support, and whether the server sends the full chain. A missing intermediate works in a browser that caches it and fails for a new client.
7. Check the process: who can install a certificate, where the private key is stored, whether one certificate is used in several places, and how a compromised key would be revoked and replaced.
8. Return `hostname | issuer and expiry | covers | renewal | monitoring | chain | finding`. Label each finding `confirmed`, `possible` or `not checked`. Report days remaining as of a stated date.

## Worked checks

- The apex and `www` are covered and the API subdomain is not, though the same load balancer serves all three. A browser reports a name mismatch on every API call.
- Renewal is automatic and the renewal job has failed for a month because a redirect rule blocks the ACME challenge path. Expiry monitoring is the only thing that will find it.
- A mobile app pins the leaf certificate, so the next renewal breaks every installed app even though the new certificate is valid. The pin belongs on a CA public key, with a backup pin.
- The server sends the leaf only. Browsers work because they cache the intermediate, while a new client, a curl call and a webhook provider all fail the chain.
