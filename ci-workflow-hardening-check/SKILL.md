---
name: ci-workflow-hardening-check
description: Review a CI workflow before it runs on untrusted code. Check the trigger, the token scope, how actions are pinned, what secrets a fork can reach, the cache, and the runner.
---

# CI Workflow Hardening Check

Use before a repository accepts outside pull requests, after adding a third-party action, and when a workflow gains a secret. This reviews one workflow file. It does not change permissions for you.

1. Read the triggers first: `pull_request`, `pull_request_target`, `workflow_run`, a schedule and a manual dispatch. `pull_request_target` runs with the base repository's secrets and permissions, so any step that checks out and runs fork code there is a compromise path.
2. Check the token: the default `GITHUB_TOKEN` scope, any `permissions:` block, and whether the workflow needs write access at all. A default write-all token in a workflow that only runs tests is an unnecessary key.
3. Check third-party actions: pinned to a commit SHA rather than a tag or branch, from a publisher you trust, with only the inputs they need. A tag can be moved; a SHA cannot.
4. Check secrets: which ones the workflow can read, whether they are exposed to fork pull requests, whether a step echoes them, and whether an action gets more than it needs. A secret in an environment variable reaches every step in the job, including a dependency's install script.
5. Check the cache: the key includes the lockfile, the cache is not shared between trusted and untrusted runs, and restoring a poisoned cache cannot execute code. A cache written by a fork and restored by a release job is a supply-chain path.
6. Check the runner and artifacts: a self-hosted runner for public pull requests, an artifact name derived from untrusted input, and a path traversal in an artifact download.
7. Check the operational parts: a timeout on every job, a concurrency group so a push cancels the previous run, required checks that actually block a merge, and a failure that notifies someone.
8. Return `trigger or step | what it can reach | risk | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not change permissions without knowing which jobs need them.

## Worked checks

- A `pull_request_target` workflow checks out the pull request head and runs `npm install` while holding repository secrets. Any fork can run code with them. Use `pull_request` for untrusted code, or check out the base branch only.
- Actions are pinned by tag and one is a minor-version tag from a small publisher. The tag can be moved to different code at any time; pin the commit SHA.
- The default token is write-all because a repository setting was never changed. The test job needs no write access, so a compromised dependency in the test step can push to the repository.
- The dependency cache key is the OS plus a static string, so a cache written on one branch is restored by another. A malicious entry is then used by the release job.
