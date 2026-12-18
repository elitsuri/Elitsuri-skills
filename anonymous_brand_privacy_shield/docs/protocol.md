# Protocol — Anonymous Brand Privacy Shield

## Leak vectors

1. **Direct**: personal name/variants, employer, internal systems,
   personal accounts, email, phone, face/voice, signature.
2. **Metadata**: filename, EXIF (device/time/GPS), PNG text chunks,
   PDF author fields, document version history, hidden comments.
3. **Links**: file/form ownership, tracking parameters, token-bearing
   URLs, short links, redirects to personal accounts, tags/mentions.
4. **Image/video**: screenshots (notifications, tabs, profile
   pictures, account IDs), reflections, signs, plates, known
   backgrounds, background voices.
5. **Indirect/combination**: implied location, posting-time routine,
   a unique client or project, a rare event, repeated phrasing.
   Profession + area + timing + client type + one personal detail can
   narrow to one person even when each detail alone is innocent.

## Two gates

- **Fast gate (every publish, ~90 seconds)**: run the scanner on
  caption + files; read caption and first comment; check tags,
  location, bio link; visually scan the image or first/middle/last
  video frames; one decision: publish / fix / stop. Reuse
  pre-approved caption, hashtag and CTA templates so unchanged parts
  are not re-checked from scratch.
- **Deep check (new risk trigger)**: new landing page or bio link,
  screenshot/screen recording/document/proof-of-result, face or
  natural voice, new location, collaboration or external tag, content
  based on a real client/project/event, template/signature/CTA change.
  Weekly deep audit of profile, links and landing page for
  accumulated leakage.

## Rules handling

- Private JSON outside the repo, `chmod 600`, path supplied at runtime.
- Categories in reports, values never. No hashes of short terms.
- Missing/empty/corrupt rules = error, nothing approved.
- Review the list when life changes (new job, new account, new
  client); a stale list is a silent hole. Test it with planted leaks:
  target 100% of assets scanned, zero open blocks at publish,
  ≥95% detection on planted-leak drills, ≤2 minutes per asset.

## Fixing a finding

Remove or generalize (area instead of address, month instead of date,
alias instead of client), export a metadata-free copy under a neutral
filename (never overwrite the original), re-scan, and log category +
action in `templates/redaction-log.he.md` — without the value.

## Incident

Stop further exposure first. Log date/time, place, category, likely
audience and actions taken in a private place only; do not repeat the
value in shared channels or titles. A human decides on removal,
platform contact or public response. Assume copies may exist; the
goal becomes limiting spread, not pretending it never happened.

## Account separation

Never connect personal and brand accounts or share recovery details.
Limit contact/gallery/location sync into brand activity. Algorithm
recommendations may still arise from device/network/behaviour; that
risk is managed by separation habits, not promised away.
