---
name: portable-filename-review
description: Review a file bundle before handoff across operating systems, archives or sync tools. Detect name collisions caused by case, Unicode normalization, reserved names and target path limits without renaming the source files.
---

# Portable Filename Review

Use before handing over documentation, media or source files that will be unpacked or synced in a different environment.

1. Identify the actual destination filesystem, archive extractor or sync client. Record verified rules for case handling, Unicode equivalence, reserved names, disallowed characters, and path and component limits. Do not assume all volumes on an operating system behave alike. If the target is unknown, label a broad portability screen as provisional.
2. Build a read-only inventory of relative paths, separately tracking files and directories. Compare siblings under each target's naming rules; collisions in parent directories can also collapse paths below them. Keep the original spelling alongside any comparison key. Never use a comparison key to rename a file. Flag invalid paths, names reserved even with an extension, and path lengths measured in the units the destination actually uses.
3. Inspect references before proposing changes: links, manifests, build inputs and documentation may depend on the original name. For a collision, propose unique names that remain distinct under the target rules. Do not combine entries or silently choose which file wins. For a case-only rename on a case-insensitive volume, plan a distinct intermediate name and recheck references before applying anything.
4. Test a small invented bundle or an authorized scratch copy with the destination tool. Do not use the live shared folder for the test. Compare the source and extracted path lists and file counts; check that each representative file still contains the intended data. Record a failed extraction or overwrite separately from a static warning. Do not infer cloud-sync behavior from a local-only test.
5. Return `target | original path or collision pair | rule and evidence | impact | suggested rename and references | retest`. Label each finding `confirmed`, `possible`, or `not checked`. Leave the source unchanged unless asked to apply the verified plan.

## Worked checks

- `Draft/notes.txt` and `draft/Notes.txt` are distinct on the source volume. On the verified case-insensitive destination, flag both the parent-directory collision and the resulting file collision.
- One filename contains a precomposed e-acute and the other uses an e plus a combining acute accent. If the destination treats those forms as equivalent, treat them as a collision even if their original bytes differ. Verify on the target instead of assuming all volumes normalize names.
- `NUL.txt` is reserved on ordinary Windows paths. Do not clear it merely because it has an extension. Propose a name such as `null-example.txt`, then check any manifests or links that refer to the former name.
