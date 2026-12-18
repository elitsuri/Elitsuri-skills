# Anonymous Brand Privacy Shield

Use this skill as a **mandatory gate before anything is published** under
an anonymous brand: post, reel, story, landing page, proposal, case
study, screenshot, or a push to a public repository. Other skills decide
*what* to publish and *how often*; this one decides whether publishing
it could connect the brand to a private identity. Identity leaks are
nearly irreversible, so the gate is fail-closed: no private rules list,
no approval.

## The private rules list never leaves the machine

- Forbidden terms (personal name and variants, employer, internal
  systems, personal accounts, family/client names) live in a JSON file
  **outside** any public repo, permissions `600`, loaded at runtime.
  See `templates/private-rules-setup.he.md`. Never commit it, never
  paste it into a chat, log, issue or report — not even hashed (short
  names are guessable from an unsalted hash).
- The report shows only **category + location + count**, never the
  matched value, so the report itself cannot become the leak.

## Run the gate (fast, every publish)

```bash
python3 scripts/privacy_shield.py scan-text  --rules <private.json> --text "<caption>"
python3 scripts/privacy_shield.py scan-file  --rules <private.json> draft.md cover.png
python3 scripts/privacy_shield.py scan-dir   --rules <private.json> ./content
```

The scanner normalizes Hebrew/English (niqqud, maqaf/hyphens, final
letters, case, bidi marks), masks approved phrases (`allowed_terms`)
before matching, and flags emails, Israeli phone numbers, URLs with
sensitive or tracking parameters, personal messaging links, suspicious
filenames, PNG text/EXIF chunks, JPEG EXIF/XMP/comments and raw PDF
metadata. Exit codes: `0` pass, `1` warn (the default `--fail-on warn`,
so a pipeline never publishes unchecked content silently),
`2` block, `3` error/no rules.

Decision language, always one of three:

- **⛔ לא לפרסם עדיין** — a block finding exists. Fix, re-scan, only
  then publish. Zero open blocks at publish time, no exceptions.
- **⚠️ לפרסם רק אחרי בדיקה ידנית** — warnings or unchecked files
  (video/audio/unknown binary are *unchecked*, never "clean").
- **✅ לא נמצא דבר שהכלי רואה** — still requires the visual checklist.

## The visual checklist the tool cannot do

The scanner cannot OCR a screenshot or recognize faces, voices or
backgrounds. Before publishing media, a human checks
`templates/pre-publish-checklist.he.md`: notifications, open tabs,
profile pictures, name tags, reflections, signs, license plates,
first/middle/last video frames, background voices, tags, location,
bio link destination, first comment. Deep check whenever there is a
new risk trigger (screenshot, screen recording, real client, new
location, collaboration, landing-page change); a 90-second fast gate
otherwise, reusing pre-approved caption/CTA templates.

## Indirect leaks

Combinations identify people: profession + area + timing + client type
+ one personal detail can narrow to one person. Treat `warn_terms` as
combination hints, generalize locations and dates, label demos as
illustrative, and never publish a unique client/project detail that
only one party could recognize without their explicit approval.

## Boundaries — never promise

- No absolute anonymity, no platform-evasion, no "deleting traces"
  already copied by others. This skill reduces risk; it does not
  guarantee invisibility, and algorithm recommendations (device,
  network, contact sync) are outside its control.
- Do not connect personal and brand accounts, share recovery details,
  or sync contacts/gallery/location into brand activity.
- On a suspected leak: stop further exposure, log privately with
  `templates/incident-response.he.md` (category and place, never the
  value in shared channels), and let a human decide on removal or
  contacting the platform. Nothing is auto-deleted or auto-posted.
- Students are offered tutoring/guidance only; client material is used
  only with approval and anonymized. No fabricated results.
