---
name: committed-secret-response
description: Respond to a credential that was committed to a repository. Decide the order of rotate, revoke, remove and verify, and what rewriting history can and cannot fix.
---

# Committed Secret Response

Use when a credential is found in a commit, a diff, a log or a build artifact. This is the response for one credential. It does not replace a secret manager rollout, and it never needs the secret's value.

1. Identify the credential exactly: type, scope, where it is used, whether it is still valid, and whether it is production or a test value. A committed test key that was never valid is a smaller finding than a live token with write scope, and the response differs.
2. Treat the secret as compromised from the moment it was pushed, not from when it was found. Every clone, fork, CI cache, backup and search index may already hold it, and deleting the file in a later commit changes none of that.
3. Revoke or rotate first, then clean up. Rotating invalidates the leaked value even while it stays in history; deleting history first leaves a window where the value still works and the rewrite may fail anyway.
4. Check where else it exists: other branches and tags, forks, the CI provider's logs, the registry if a package was published, cached artifacts, mirrors, and pull-request refs. A secret removed from the default branch is still in the pull-request ref that keeps the old commits.
5. Decide about history rewriting with open eyes: it removes the value from your repository's objects but not from anything already cloned or mirrored, it breaks every existing clone and open pull request, and it is a coordination event. With the credential rotated, a rewrite is optional hygiene; when a policy requires removal, plan it explicitly.
6. Measure the exposure window: when it was committed, when it was pushed, when it was rotated, and what the credential could reach in between. That window, not the commit message, is what the incident note has to state.
7. Fix the cause: a pre-commit scan of the diff, a `.gitignore` entry for the file, a secret manager instead of a file, and a CI check that fails on the pattern. A rotation without prevention repeats the incident.
8. Return `secret type and scope | where committed and when | still valid | rotated at | other copies | history decision | prevention | owner`. Label each finding `confirmed`, `possible` or `not checked`. Never paste the value into the report; a short prefix and the commit hash are enough.

## Worked checks

- An API key with write scope is committed in a config file and removed in the next commit. It is compromised from the first push: rotate it, then decide about history. "It was only there for a minute" is the wrong frame.
- The key also appears in a pull-request ref and in the CI log of the build that used it. Removing it from the default branch leaves both, and the log retention is a separate deletion.
- The repository is public and the credential is a database password used by a nightly job. The exposure window starts at the push, and the job's connection log is the evidence of whether anyone else used it.
- The team rewrites history and force-pushes, every developer's clone breaks, and the value still exists in two forks. The rotation was the fix; the rewrite was coordination cost with no security gain.
