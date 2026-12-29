---
name: dockerfile-hygiene-review
description: Review a Dockerfile and its build context before the image ships. Check the base image, what the build can leak, the runtime user, cache and layer order, and what ends up inside the final stage.
---

# Dockerfile Hygiene Review

Use before a container image is published, when an image grew unexpectedly, and when a security review asks what is inside it. This reads the build definition and the context. It does not build or push the image.

1. Read the whole file and the build context: base images, build arguments, what gets copied, which stage ships, and how the image runs (entrypoint, user, ports). A review of one stage of a multi-stage build misses what actually ships.
2. Check the base image: an unpinned tag or `:latest`, no digest where reproducibility matters, an image from an unverified publisher, and a base that is end of life. Note how the digest gets updated, because a pinned digest that is never refreshed becomes its own risk.
3. Check what the build can leak: secrets in `ARG` or `ENV`, a token used in one `RUN` and deleted in a later one (the earlier layer keeps it), a missing `.dockerignore` so `.env`, `.git` and local caches enter the context, and `ADD` from a remote URL that skips checksum verification.
4. Check the runtime user: no `USER` means root, a `USER` whose files are owned by root means the process cannot write, and privileged ports or added capabilities that nothing needs.
5. Check layering and cache: `COPY . .` before installing dependencies invalidates the cache on every code change, an `apt-get install` without `--no-install-recommends` and without cleaning `/var/lib/apt/lists`, and one `RUN` per package instead of one combined step.
6. Check what ends up in the shipped stage: a build toolchain, package-manager caches, tests and compilers left behind, a full base where a slim one would do, and an `EXPOSE`d debug port.
7. Check runtime behavior: `ENTRYPOINT` and `CMD` in exec form so signals reach the process, a health check where the platform needs one, a fixed non-root `WORKDIR`, and no `ONBUILD` surprises inherited from the base.
8. Return `instruction or stage | finding | why it matters | fix | evidence`. Label each finding `confirmed`, `possible` or `not checked`. Quote the instruction you are judging rather than paraphrasing it.

## Worked checks

- `ARG NPM_TOKEN` is used in a `RUN npm install` and the token is deleted in a later `RUN`. The layer that ran the install still holds the value, so anyone who can pull the image can read it. Use a build secret mount, or copy only the built output into a clean stage.
- `COPY . .` comes before `RUN npm ci`, so every source change reinstalls dependencies. Copy the manifest and lockfile first, install, then copy the source.
- There is no `USER` instruction, so the container runs as root; and the app writes to a directory owned by root, so adding `USER app` without a `chown` breaks it at runtime. Both belong in the same finding.
- The final stage is built from a full base and still contains `gcc`, `git` and the package cache. Move the build into a stage that is not shipped and copy only the artifacts.
