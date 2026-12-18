# Anonymous Brand Privacy Shield

A mandatory pre-publish gate for an anonymous brand: scan draft text,
filenames, links and basic file metadata against a **private** local
rules list, block identity leaks, and report in Hebrew without ever
printing the sensitive value found.

## Why

Content, lead, pricing, delivery and collection skills all assume the
brand stays anonymous — none of them check that a given post, reel,
screenshot, landing page or public-repo push doesn't connect the brand
to a private identity. That leak is nearly irreversible, and
high-frequency publishing raises its odds. This skill is the gate:
no private rules list, no approval (fail-closed).

## What it does

- Private rules JSON outside any repo (forbidden / warn / allowed
  terms, categories only in reports, never committed or hashed).
- Hebrew/English normalization: niqqud, maqaf, final letters, case and
  bidi marks cannot hide a forbidden term; approved phrases mask only
  their own occurrence.
- Identifier patterns: email, Israeli phone, token-bearing URLs
  (block), tracking parameters and personal messaging links (warn).
- Files: suspicious filenames, PNG text/EXIF chunks, JPEG
  EXIF/XMP/comments, raw PDF metadata; GPS metadata blocks;
  unsupported files are "unchecked", never "clean".
- One of three decisions (stop / manual check / nothing the tool can
  see), exit codes 0/1/2/3 for publishing pipelines, plus a human
  visual checklist for screenshots, backgrounds, faces and voices.

## Honest limits

No absolute-anonymity promise, no platform evasion, no OCR or
face/voice/background recognition, nothing inside encrypted files.
A clean scan means "nothing this tool can see", not "safe for sure".

## Quick start

```bash
cp examples/rules.example.json /private/path/rules.private.json  # edit privately
python3 scripts/privacy_shield.py scan-file --rules /private/path/rules.private.json draft.md cover.png
python3 -m unittest discover -s tests
```

MIT. See `LICENSE`. Hebrew guide: `README.he.md`.
