---
name: nonprod-data-masking-check
description: Check a staging or test environment that holds production-derived data. Verify what is masked, where the masking happens, whether it can be reversed, and who can reach the copy.
---

# Non-Production Data Masking Check

Use before a staging refresh, when a test environment is opened to more people, and when someone asks whether the copy holds real data. This checks one environment. It does not perform the masking.

1. Establish where the data comes from: a production snapshot, a sanitized export, generated data, or a mix. The source decides the risk, and a staging environment fed from production is a production copy with weaker access control.
2. List the personal and sensitive fields in that data: names, contact details, identifiers, addresses, payment data, health or other special categories, free text containing any of them, and files and attachments.
3. Check where masking happens: at export, at restore, or only in the application's display layer. Masking in the UI leaves the real values in the database, the query console and every backup of the staging environment.
4. Check that masking is irreversible for its purpose: a fake value is fine, a reversible token whose key sits next to the data is not, and a hash of a low-entropy field can be reversed by enumeration.
5. Check referential integrity: the same person has to map to the same fake value across tables, or the copy is inconsistent and the tests built on it are meaningless. Keep the mapping itself protected.
6. Check who can reach the environment: VPN, SSO, a shared password, a public endpoint, and whether a contractor's laptop can reach it. A masked copy with open access still exposes the shape of the data.
7. Check the refresh process: how often the copy is refreshed, who triggers it, whether masking runs automatically, and whether a manual refresh can skip it. The one time someone restores a snapshot by hand is the incident.
8. Return `field or source | where it lives | masking method | reversible | access | refresh path | finding`. Label each finding `confirmed`, `possible` or `not checked`. Never paste real values into the report.

## Worked checks

- Staging is restored weekly from a production snapshot and phone numbers are masked only in the application template. The database, the console and the staging backups all hold the real numbers.
- Customer emails are replaced with a hash of the email. With a customer list of a few thousand addresses the hash can be matched back, so it is pseudonymized rather than anonymized.
- The same customer has a different fake name in the orders table and the support table, so the test that joins them tests nothing. The mapping has to be stable across the copy.
- The refresh is a manual runbook step and the masking is a separate script. On the day someone restores without the script, staging becomes a full copy of production.
