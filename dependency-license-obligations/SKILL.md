---
name: dependency-license-obligations
description: Map a project's third-party dependencies to the obligations their licenses impose, and flag the combinations that conflict with how the software is distributed. This is an inventory of obligations, not legal advice.
---

# Dependency License Obligations

Use before shipping a release, before adding a dependency with an unfamiliar license, and when a product changes how it is distributed. This maps obligations and flags conflicts. A lawyer decides contested cases.

1. Get the real dependency list from the lockfile or the built artifact, including transitive dependencies and bundled assets, fonts and data files. A review of direct dependencies only misses most of what actually ships.
2. Record each license as the package states it, using the SPDX identifier where there is one and the license file where there is not, and note the version, because a package can change license between versions. An unknown or missing license is a finding, not a permissive default.
3. Classify the obligation rather than the name: permissive (notice and attribution), weak copyleft (changes to that library stay under the same license), strong copyleft (the whole distributed work), network copyleft (use over a network counts as distribution), and public-domain or permissive-equivalent.
4. Establish the distribution model, because the obligations depend on it: a binary shipped to customers, a container image, a hosted service where users never receive the code, an on-premise install, a mobile app, or source published under another license. A copyleft dependency in a hosted service is a different question from the same dependency in a shipped binary.
5. Check the obligations you can verify mechanically: a notices or attribution file that exists, covers every dependency with a notice requirement, and ships with the artifact; a source or modification offer where the license requires one; the project's own license being compatible with what it links.
6. Flag the combinations that need a human decision rather than a check: a strong copyleft library linked into a proprietary binary, a network-copyleft component inside a hosted product, a license that forbids a field of use, a package whose license changed after the version in use, and a dependency with no license at all.
7. Check the process around it: whether a new dependency needs a license check before merge, whether the check covers transitive additions, and whether the notices file is generated or hand-maintained. A hand-maintained file drifts at the first dependency bump.
8. Return `package | version | license as stated | obligation class | distribution model | requirement | status`. Label each finding `confirmed`, `possible` or `not checked`. Say plainly which findings are for a lawyer and which are mechanical gaps you can fix.

## Worked checks

- A permissive library ships inside a binary with no notices file. Nothing about the code is wrong; the attribution obligation is unmet, and the fix is generating the file in the build.
- A strong copyleft library is linked into a proprietary binary that customers download. That combination goes to a human before shipping; it is not a line to add to the notices file.
- The same strong copyleft library inside a hosted service raises a different question, and it becomes the first case the day the product ships an on-premise image.
- A dependency declares no license in its metadata and ships a LICENSE file with custom text. Unknown is a finding: treat it as unusable until someone reads it, rather than assuming permissive.
