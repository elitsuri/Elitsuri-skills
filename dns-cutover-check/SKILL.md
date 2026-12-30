---
name: dns-cutover-check
description: Check a DNS change before it goes live. Verify the TTL plan, record conflicts, the other records that share the name, the verification step and the rollback.
---

# DNS Cutover Check

Use before moving a host, changing an apex record, delegating a subdomain or touching a mail-related record. This reviews one change in one zone. It does not edit a production zone.

1. Write down what is changing and why: a host moving to a new provider, an apex change, a nameserver move, a mail record, or a subdomain delegation. The record type and the level in the zone decide the risk.
2. Check the TTLs before the change, not on the day: a 24-hour TTL means a rollback takes a day to reach everyone, so lower the TTL at least one old-TTL period before the cutover.
3. Check for conflicts: a CNAME at a name that already holds another record, a CNAME at the apex (which also needs MX and NS), duplicate A records for one host, and a wildcard that shadows a specific name.
4. Check what else lives on the name: mail records, domain-verification TXT records, SPF, DKIM selectors, and certificate validation records. A cutover that drops a TXT record breaks something unrelated a week later.
5. Write the sequence: lower the TTL, wait, change the record, verify from several resolvers, wait, raise the TTL. Name who runs each step and what the rollback value is.
6. Verify properly: query the authoritative nameservers rather than a cached resolver, check from more than one network, and confirm the certificate and the application answer on the new target before the old one is removed.
7. Plan the old target's shutdown: keep it serving until the old TTL has passed everywhere, then remove it. Removing it at cutover strands every client that cached the old answer.
8. Return `record | current value and TTL | planned value | risk | verification step | rollback | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not change a production zone without the rollback written down first.

## Worked checks

- The zone has a 24-hour TTL and the cutover is planned for tonight. A rollback would take a day to reach resolvers, so lower the TTL a day earlier or state the window explicitly.
- A CNAME is added at the apex, which already holds MX and NS records. The apex cannot carry a CNAME alongside those, so mail and delegation break together.
- The cutover replaces the record set and drops the TXT record used for domain verification with a third party. The service de-verifies the domain and the integration stops a week later.
- The old server is shut down at the moment of the change. Clients that cached the previous answer keep calling an address that no longer answers until their TTL expires.
