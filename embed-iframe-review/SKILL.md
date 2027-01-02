---
name: embed-iframe-review
description: Review a third-party embed before it ships: an iframe, a widget or a script another company owns. Check what it can reach, how it sizes and fails, what it costs the page, and what happens when it never loads.
---

# Embed and Iframe Review

Use before adding a map, a video, a chat widget, a payment form or an analytics script, and after one of them breaks the page. This reviews the embed as a boundary; the page's own images, fonts and media delivery belong to the media pipeline review.

1. Write what the embed does and who owns it: which company, which account, what data it receives and what it sends back. An embed is a third party inside your page, and the review starts with that sentence.
2. Check the isolation: `sandbox` on the iframe with only the permissions it needs, `allow` restricted to the features it actually uses, and `referrerpolicy` set rather than left to the default.
3. Check what the embed can reach: a script tag runs with your page's full authority, an iframe does not. If the same feature can be an iframe, prefer it, and if it must be a script, know what it reads.
4. Check the sizing: a fixed height that clips on a phone, a responsive wrapper with an aspect ratio, a map that needs interaction enabled, and a widget that resizes its own height through a message the page must handle.
5. Check the loading cost: what the embed loads before your content, whether it blocks the first paint, how many requests it adds, and whether it can be deferred or loaded on interaction.
6. Check the failure path: an embed that never loads, a blocked network, an ad blocker, an expired token. Each needs a placeholder with a fallback link, not an empty rectangle.
7. Check the privacy and consent path: a video that sets cookies before the user plays it, a chat widget that loads on every page, and a map that sends the user's location to a third party. Defer until consent where the jurisdiction requires it.
8. Return `embed | what it can reach | how it behaves | fix`, label each finding `confirmed`, `possible` or `not checked`, and name the provider and the version or URL you tested.

## Worked checks

- A support chat loads a 300 KB script on every page before the first paint, and nobody can say who owns the account. Load it on interaction, and name the owner in the code.
- A map iframe has no `loading="lazy"` and a fixed 400-pixel height, so it pushes the real content below the fold on a phone. Lazy-load it and give it an aspect ratio.
- A payment iframe is granted `allow="camera; microphone; geolocation"` because the snippet was copied from the docs, and it needs none of them. Grant only what it uses.
- A video embed loads its player and sets its cookies on page load, before any interaction, and the page has a consent banner. Load the player only after the user plays it.
