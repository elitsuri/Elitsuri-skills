---
name: object-storage-exposure-review
description: Review object storage before data leaks or disappears. Check the grants, public reachability, encryption, versioning and lifecycle, and the logging that would tell you what happened.
---

# Object Storage Exposure Review

Use before a bucket goes into service, after a policy change, and when a security review asks what is publicly reachable. This reviews one bucket or container. It does not change a policy.

1. List the buckets with their purpose: public assets, private uploads, backups, logs, temporary exports. Purpose decides the expected access, so review each against what it is for.
2. Check the grants: bucket ACLs, object ACLs and the bucket policy. A policy with a wildcard principal and a read action is public regardless of what the console shows.
3. Check the classic exposures: a bucket named like a public asset host that also holds uploads, a listing permission that reveals file names, an uploads prefix served without authentication, and a policy that allows reads on every object when the intent was one prefix.
4. Check encryption: at rest, whether the key is customer-managed, and whether objects written before the policy changed are still unencrypted.
5. Check versioning and deletion protection: versioning where loss matters, object lock or MFA delete where the requirement exists, and a lifecycle rule that deletes versions faster than the retention policy allows.
6. Check logging and monitoring: access logging, object-level events on sensitive buckets, and an alert on a public-access change. Without logging, an exposure is discovered by someone else.
7. Check cross-account and service grants: a partner account with read access, a CDN origin identity, a backup account, and a CI role that can write anywhere. Each one outlives the person who set it up.
8. Return `bucket | purpose | grants | publicly reachable | encryption | versioning and lifecycle | logging | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not change a policy as part of the review.

## Worked checks

- A bucket holds customer uploads and its policy allows reads on every object to any principal. Every uploaded file is public, including the ones the product treats as private.
- The console shows "block public access" enabled while the bucket policy grants a partner account write access. Blocking public access does not remove an explicit account grant, and the partner can still write.
- Versioning is off on a bucket holding the only copy of user documents, and the lifecycle rule expires objects after 30 days. The retention intent and the lifecycle rule disagree, and the lifecycle wins.
- Object-level logging is off on the customer uploads bucket. When a file is found public, there is no record of who read it or when the policy changed.
