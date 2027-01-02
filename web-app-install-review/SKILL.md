---
name: web-app-install-review
description: Review a web app that people install to a phone home screen. Check the manifest, the icons, the standalone launch, the splash and theme colors, the update path, and what breaks when it opens without a browser chrome.
---

# Web App Install Review

Use when a product offers install, add to home screen, or ships a manifest, and when an installed copy behaves differently from the browser tab. This reviews the installed app as its own surface; version skew inside an open tab belongs to the chunk load and deploy skew review.

1. Check whether install is offered at all, and whether it should be. A dashboard someone opens daily benefits; a marketing page does not need a home screen icon.
2. Check the manifest: name and short name that fit under an icon, `start_url` that opens the right screen, `scope`, `display: standalone`, `background_color` and `theme_color` that match the app rather than the defaults.
3. Check the icons: 192 and 512 pixel PNGs, a maskable variant for Android's adaptive shape, an apple touch icon, and no icon that renders as a white square or a scaled logo with a border.
4. Check the launch: no browser chrome, the status bar color matching the app, a splash screen that is not a white flash, and the first screen reachable without a back button.
5. Check the installed-only problems: no way to refresh when the app is stuck, no address bar to copy a link, external links opening inside the app with no way back, and deep links from a chat opening in the browser instead of the installed app.
6. Check the update path: a new deploy that the installed app picks up on next launch rather than serving a stale shell for days, and a version shown somewhere so support can ask for it.
7. Check the uninstall path: what a user loses, whether their data is server-side, and whether clearing the installed app signs them out unexpectedly.
8. Return `item | what happens when installed | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and state which platform you installed it on.

## Worked checks

- The manifest has no `start_url`, so the installed icon opens the app's default route and a user who lives on the comms screen lands on the dashboard every time. Point it at the screen they actually use.
- The icon is a 1024-pixel square logo with white padding, so Android's adaptive mask crops it into a tiny mark on a white tile. Ship a maskable icon drawn for the safe zone.
- The installed app launches with a white splash before a dark interface, so every cold start flashes white. Set the manifest background color to the app's base surface.
- A link to a room shared in a chat opens in the browser even for a user who installed the app, because the manifest scope excludes the route. Widen the scope or handle the route in the app.
