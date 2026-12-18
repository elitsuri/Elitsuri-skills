# System Business Proof Vault

Turn finished work into publishable proof — case studies, testimonials,
results posts — only when it is earned: written consent, verified
metrics, exact-approved quotes, anonymization review.

- Fail-closed gate: one blocker (verbal/expired/revoked consent,
  unsourced metric, unapproved quote text, surviving identifiers,
  banned promise language) means do not publish.
- Every number carries before/after, source and period; one client's
  result is never a promise to the next.
- Anonymous by default (sector alias, no identifiers); naming a client
  needs that exact form in the consent record.
- Student proof describes guidance and progress only — never work done
  for the student.
- Consent expires (default 12 months) and revocation removes the asset
  from every logged channel immediately.
- `scripts/proof_vault.py` validates, scores readiness (≥80 and zero
  blockers to publish) and gates publication. Stdlib only.
- Hebrew explanation: `README.he.md`. Protocol: `docs/protocol.md`.
- Tests: `python3 -m unittest discover -s tests -v`

MIT. See `LICENSE`.
