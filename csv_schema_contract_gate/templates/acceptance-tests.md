# Acceptance tests for a CSV contract rollout

- [ ] A known-good file validates PASS (exit 0)
- [ ] A file with a duplicate unique value, bad enum, and ragged row
      FAILs (exit 3) with correct row numbers and masked values
- [ ] A missing file, empty file, duplicate header, and a schema with
      a typo key all exit 1 (fail closed), never 0 or 2
- [ ] `1.0` in an int column and `nan` in a decimal column FAIL
- [ ] `profile` output contains no raw cell values
- [ ] Removing a column or an enum value makes `diff` BREAKING (exit 3);
      adding an optional column is COMPATIBLE
- [ ] The import job loads only on exit 0 and records the fingerprint
