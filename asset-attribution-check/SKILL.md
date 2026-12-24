---
name: asset-attribution-check
description: Review images, icons, typefaces, audio and other third-party assets before handing off or publishing a release. Map the exact files and variants to evidence of permission and check that required credit travels with each delivery format.
---

# Asset Attribution Check

1. Define the release and where assets appear: app bundle, website, downloadable document, screenshots or marketing export. Distinguish internal review, public display, bundled redistribution and modification. Check the files that actually ship, not just a design board. Include assets copied into generated output and derivatives such as edited illustrations or subset fonts.
2. For each external asset, record its package or file, version or other stable identity, creator as credited by the source, original source URL and the license or permission evidence for that exact version. Do not infer permission from a search result, a download button, a repository-wide license when the asset has separate terms, or a statement that an asset is 'free'. If records conflict, mark the asset unresolved and preserve both references.
3. Compare the documented terms with the intended use. Record any credit text, links, license notices, change indications or other conditions that apply. Escalate ambiguous or consequential rights questions to the release owner or legal reviewer. Do not give a legal clearance opinion, and do not contact the creator or publish on behalf of the owner.
4. Inspect the actual export or bundle that the audience receives. A credit in a design file or source repo is not evidence it made it into the delivered version. Verify the placement and exact content of any required credit. Preserve private receipts and licenses in the approved location; cite their existence without publishing them.
5. Report `asset and version | release surface | permission source | condition | delivered evidence | status`. Use `matched evidence`, `missing credit`, `unresolved rights`, or `not shipped`. Keep the release on hold for affected assets until their status is resolved or an approved replacement is verified.

## Worked checks

- A font's desktop license is documented, but the exact subset is bundled for download by the browser. Desktop-use evidence does not settle web redistribution: mark unresolved and send the owner the missing question.
- The verified terms for an edited icon require credit and a change notice. Both appear in the editable source, but neither is in the distributed PDF: record the missing credit and check the next actual export.
- A temporary stock photo is visible only in a scratch design. Inspection confirms neither it nor a derivative appears in the shipped files: mark not shipped. Do not use this result to clear a later export.
