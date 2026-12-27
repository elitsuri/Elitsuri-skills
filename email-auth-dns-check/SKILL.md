---
name: email-auth-dns-check
description: Review the SPF, DKIM and DMARC setup of a sending domain before changing senders, adding an email provider or investigating deliverability. Check the DNS records that decide whether receivers accept the mail.
---

# Email Authentication DNS Check

Use before a sender or email provider change, after a domain or subdomain move, and when mail from a domain lands in spam or is rejected. This reviews DNS authentication records. It does not fix reputation, content filtering or blocklist problems, and it does not send mail.

1. List every sender for the domain first: the application, the marketing tool, the helpdesk, the transactional provider, and any person sending from a desktop client. For each, record the envelope (return-path) domain, the From domain and the provider's current published setup. A domain with several senders fails on the one that was forgotten.
2. Read SPF as one record. More than one `v=spf1` TXT record on a name is a permanent error for receivers, not something they merge. A record split across several character-strings with a missing space between them is a common paste error. Record the raw value with its quotes.
3. Count the DNS lookups the SPF record costs, not the mechanisms it lists. The evaluation limit is ten lookups per check, and the mechanisms that trigger further lookups are `include`, `a`, `mx`, `ptr`, `exists` and `redirect`; `ip4`, `ip6` and `all` cost nothing. Includes nested inside includes count against the same budget, so keep headroom for a provider that adds one later. The `ptr` mechanism is deprecated and expensive; never add one to solve a problem.
4. Check what happens when the record runs out: `-all` rejects, `~all` marks as suspicious, `?all` claims nothing. Record which one is published and whether that matches the stated intent of the domain owner. Check for `+all`, and for mechanisms placed after `all`, which never run.
5. Check DKIM at the selector each sender actually signs with: `selector._domainkey.<domain>` must publish a key, the key size must meet the provider's current requirement, and the selector must not be one the provider retired. Rotation needs the new selector published before the sender switches, and the old one kept until mail signed with it has left the queues.
6. Check DMARC at `_dmarc.<domain>`: policy (`none`, `quarantine`, `reject`), subdomain policy, percentage, the alignment mode for SPF and for DKIM, and the reporting addresses. DMARC passes on alignment, not on authentication alone: the From domain has to align with the domain that passed SPF or with the `d=` domain that passed DKIM. A strict policy in front of a provider that aligns neither fails every message from it.
7. Plan the change as an overlap, not a swap. Add the new provider's records alongside the old ones, verify with a real send from each sender to a mailbox you control, read the received headers for both the SPF and the DKIM result, and only then remove the old records. Removing first breaks mail that is still in flight.
8. Return `record | name and type | raw value | finding | receiver effect | change and evidence`. Label each finding `confirmed`, `possible` or `not checked`. Do not report a record as fixed until you have quoted it back from a resolver after the change.

## Worked checks

- The zone has two TXT records starting with `v=spf1`, one left from an old provider. Receivers return a permanent error for the domain, so every message fails SPF whichever record is correct. Merge them into one record, then recount the lookups.
- An include chain reaches nine lookups after a new provider is added, leaving one. A provider that adds an include of its own pushes the domain over the limit, and receivers treat that as a permanent error. Report the count with the chain that produced it, not only the total.
- A domain publishes `p=reject` and sends through a provider that signs with its own domain in `d=` and uses its own return-path. Neither mechanism aligns with the From domain, so a correct reject policy quarantines legitimate mail. The fix is the provider's aligned setup, not a weaker policy.
- The SPF record ends with `~all` and the DKIM selector resolves to a key the provider retired last year. Neither aligned mechanism passes, but nothing is rejected outright while the DMARC policy is `p=none`, so the only symptom is spam placement. Report both records separately.
