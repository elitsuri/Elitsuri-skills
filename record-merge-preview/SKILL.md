---
name: record-merge-preview
description: Plan and review duplicate-record merges before any write. Compare identity evidence, show field-level changes and relationship moves, flag ambiguous clusters, and define what would be needed to reverse a merge. Does not perform merges.
---

# Record Merge Preview

Use for duplicate contacts, products, organizations or catalog items when a bad merge would erase history or mix people. This is a read-only preview. Do not edit, export to a new audience or merge records on the strength of a preview.

1. Pin the system, dataset/snapshot, record type, identity rule and known unique constraints. Preserve each original ID in the preview. Minimize displayed personal data. Use any identifying evidence only in approved contexts and label evidence whose validity or freshness is unknown.
2. Generate candidate pairs from reliable exact keys and separately from weak hints such as names, shared phones or addresses. Apply authoritative exclusion rules first. A name, household phone, similar typo or transitively connected cluster is not identity proof by itself. For a cluster, verify consistency across all members; hold a cluster that contains contradictory strong IDs.
3. Choose a proposed survivor under explicit rules (e.g., source-of-record ID before the most complete record). Declare each field rule. `null`, blank, explicit opt-out and known zero mean different things. Preserve conflicting verified values for review; do not choose silently by latest timestamp. If privacy or contact preferences conflict, hold any related outreach and preserve the restriction for review.
4. Inventory all dependent objects, including foreign keys, external IDs, history, permissions and billing records. List which references would move, conflict or remain unchanged. Unknown impact is not zero impact. Keep a reversible mapping and a before-state reference; if the system has no workable undo path, label `irreversible or unproven` and do not imply undo is possible.
5. Return `ready for review`, `hold` or `not a duplicate` per pair or cluster, with evidence, proposed changes, expected record and relationship counts, rollback prerequisites and unresolved decisions. Before any later execution, the operator must obtain authorization, re-check current records and rerun the preview if records or policy changed since the snapshot.

Output: `Candidate IDs | supporting and contradictory evidence | proposed survivor | before → after fields | references affected | rollback evidence | disposition`.

See [worked checks](examples/scenarios.md) for a reviewed merge candidate and two false-positive patterns.
