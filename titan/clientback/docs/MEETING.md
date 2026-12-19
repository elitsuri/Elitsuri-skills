# ClientBack — Design Decisions Log

## Context

TITAN Software Labs product line: small, local, standard-library-only
tools for small businesses, each with a CLI, a Hebrew RTL web UI, CSV
portability, and an extensive test suite. ClientBack applies the
pattern to client retention for hair salons, cosmeticians, and nail
studios: a daily win-back list driven by each client's own visit
rhythm, with ready-to-send personal message text.

All code and copy are original. The concept (invite back clients who
disappeared, using warm personal messages) is a general business
practice; no external text was copied.

## Decisions

1. **Personal rhythm over fixed thresholds.** A global "60 days"
   rule misfires in both directions across treatments. Median gap
   per client is simple, explainable ("she usually comes every
   21 days"), and robust to outliers.
2. **Never auto-send.** Generated text only; the owner sends from
   her own WhatsApp and marks it sent. Avoids spam, platform-rule
   violations, credential handling, and impersonal automation —
   and the mark-sent log becomes the measurement instrument.
3. **One cooldown rule.** The due list hides recently messaged
   clients and mark-sent refuses duplicates using the same
   30-day rule, so the two can never disagree.
4. **Return = visit within 30 days of a message.** Honest,
   denominator-visible statistics; no attribution claims beyond
   the window.
5. **Hebrew message templates, English documentation.** The owner
   and her clients speak Hebrew; product documentation follows the
   TITAN English-only standard. Templates rotate deterministically
   so repeat invitations do not read identically.
6. **Relative-date fictional seed.** Demo always demonstrates
   4 due clients, 3 birthdays, 1 proven return; refuses to run on
   a non-empty database.
7. **Sibling security pattern for the web UI.** Mandatory env
   token, session cookie + CSRF HMAC, host allowlist, security
   headers, no request logging — identical posture to BookDesk Pro
   and the other TITAN local tools.
8. **Integer cents, ISO dates, parameterized SQL.** Boring choices
   that remove whole bug classes.

## Alternatives considered

- **Mean interval:** rejected; one long break inflates the rhythm
  and delays the invitation past the point of recovery.
- **WhatsApp API sending:** rejected (see decision 2); also adds
  cost, approval processes, and account-ban risk for the owner.
- **Cloud/multi-user:** rejected; the target user values privacy
  and zero subscription over sync.

## Open questions for v1.1

- Editable templates with salon name and signature.
- "Due soon" view to fill near-term appointment gaps.
- Default interval per treatment so single-visit clients can be
  flagged gently after a long absence.
- Gentle data-quality nudges when visits stop being logged.
