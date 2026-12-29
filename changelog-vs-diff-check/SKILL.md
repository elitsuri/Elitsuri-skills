---
name: changelog-vs-diff-check
description: Check release notes against the changes that actually shipped before publishing them. Find user-visible changes that are missing, claims with no matching change, breaking changes left unflagged, and versions or dates that disagree.
---

# Changelog Against Diff Check

Use before publishing release notes, after a release that produced support questions, and when a changelog is maintained by hand. This compares the notes with the shipped range. It does not write the marketing copy.

1. Fix the range: the previous released version or tag up to the one being published, on the branch that actually shipped. A range taken from the default branch includes work that never went out and misses a hotfix that did.
2. Build the change list from the diff and the merged pull requests, not from memory: commit messages, changed public interfaces, migrations, configuration and default changes, and dependency bumps that change behavior.
3. Classify each change by who can see it: user-visible, API-visible, operator-visible (configuration, deployment, permissions), internal-only, and dependency-only. Notes are for the first three; a list of refactors hides the line that matters.
4. Check both directions: every user-visible change has a line, and every line has a change behind it. A line with no change is a claim, and a change with no line is a surprise.
5. Check the breaking-change section against the diff: a removed or renamed field, a changed default, a stricter validation rule, a dropped browser or runtime version, and a migration that needs a manual step. These break callers whether or not someone labeled them that way.
6. Check the facts in the notes: version numbers, dates, issue and pull-request links, the upgrade command, and feature names. A wrong version or a dead link in a release note becomes a support ticket.
7. Check promises about the future ("coming soon", "will be removed in") against a plan with a date, and remove the promise when there is no plan.
8. Return `change or claim | source in the range | classification | in the notes | finding | suggested wording`. Label each finding `confirmed`, `possible` or `not checked`. Do not edit the notes without saying which change each edit is based on.

## Worked checks

- A pull request removes a query parameter that callers used, and the notes list it under "improvements". It is a breaking change for API callers and belongs in the breaking section with its replacement.
- The notes announce a feature that sits behind a flag that is off in the release build. The change exists and the user cannot reach it, so the line has to say it is limited or come out.
- Two internal refactors and a dependency bump are in the range, and the notes spend three lines on them while saying nothing about the new permission required for an existing admin screen. The operator-visible change is the one that matters.
- The notes say version 2.4.0, the tag says 2.4.1, and the upgrade command names the previous version. All three are checkable facts and two of them are wrong.
