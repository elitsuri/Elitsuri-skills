---
name: kubernetes-manifest-review
description: Review a Kubernetes workload before it deploys. Check resources, probes, the security context, image pinning, availability and how configuration and secrets reach the pod.
---

# Kubernetes Manifest Review

Use before a workload first deploys, after a resource or probe change, and when a namespace is opened to another team. This reviews one workload's manifests. It does not apply anything to a cluster.

1. Read the workload as it deploys: the pod template, the container spec, the service, the ingress, the config maps and secrets it references, and the namespace policies around it. A manifest reviewed without its namespace's network and admission policies is half a review.
2. Check resources: every container has requests and limits, memory limits are set because memory is incompressible, and requests are large enough to schedule and small enough not to waste a node. A pod without limits is the first to take its node down.
3. Check the probes: a readiness probe that fails when the app cannot serve, a liveness probe that only restarts a truly stuck process, and a startup probe for a slow start. A liveness probe pointed at a dependency check restarts every pod during that dependency's outage.
4. Check the security context: run as non-root, a read-only root filesystem where possible, dropped capabilities, no privileged mode, no host paths, no host network, and a seccomp profile. A privileged pod with a host path is one step from a node compromise.
5. Check the image reference: a digest or a specific tag instead of `latest`, an image pull policy that matches it, and a registry the cluster can trust.
6. Check availability: replicas against the disruption budget, anti-affinity so replicas do not share a node, a rolling update with a sane surge, and a pod disruption budget for anything that must survive a node drain.
7. Check configuration and secrets: mounted rather than baked into the image, a checksum annotation so a config change rolls the pods, and no secret value in a plain config map or in an environment variable that leaks into a crash dump.
8. Return `field | current value | risk | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not apply a manifest to a cluster as part of the review.

## Worked checks

- The container has no memory limit on a 16 GB node. One leak later the kernel kills the pod, or worse, it starves its neighbours first.
- The liveness probe calls `/health`, which checks the database, so a database blip restarts every pod at once and turns a slowdown into an outage. Liveness checks the process; readiness checks the dependencies.
- The deployment has three replicas, no pod anti-affinity, and the scheduler puts all three on one node. A node drain or failure takes the whole service.
- The image tag is `latest` with `imagePullPolicy: Always`. Two pods of one deployment can run different code, and a rollback has nothing to return to.
