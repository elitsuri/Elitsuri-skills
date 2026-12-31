---
name: dom-xss-sink-review
description: Review frontend code for the places user-controlled data reaches the DOM, a URL, or a message handler. Check injection sinks, message origin checks, third-party scripts and where the session token is stored.
---

# DOM XSS Sink Review

Use before a release on any app that renders user content, reads URL parameters, embeds a widget or handles messages from another window. This reviews application code for client-side injection; response headers, CSP directives and cookie attributes belong to the HTTP security headers audit.

1. List the sources of untrusted data: URL parameters and the hash route, server responses, socket messages, pasted text, filenames, and anything an iframe sends. Every sink needs a source that can reach it.
2. Find the HTML sinks: `dangerouslySetInnerHTML`, `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, and template helpers that render raw strings. For each, say where the string comes from and whether it was escaped at the boundary.
3. Find the execution sinks: `eval`, `new Function`, `setTimeout` with a string, `javascript:` hrefs, and a `srcdoc` built from data. These are rare in modern code and total when they exist.
4. Check URL handling: a link whose href comes from user data, an open redirect through a `next=` parameter, and a route parameter rendered before it is validated.
5. Check `postMessage`: a handler without an `origin` check, a `targetOrigin` of `*`, and a message body trusted as a command rather than as data.
6. Check third-party scripts: what each one can reach, whether it loads from a pinned version with integrity, and whether an embed can read the page's DOM or cookies.
7. Check where the session token lives: `localStorage` is readable by any script on the origin, an httpOnly cookie is not. If it is in storage, say what a single injected script would get.
8. Return `file:line | sink | source that reaches it | exploitable? | fix`, label each finding `confirmed`, `possible` or `not checked`, and show the smallest payload that would prove a confirmed one rather than describing it in the abstract.

## Worked checks

- A chat message body is rendered through `dangerouslySetInnerHTML` after a markdown pass that allows raw HTML, so a message containing an image tag with an error handler runs in every reader's browser. Sanitize with an allow-list, or render text.
- A `postMessage` listener accepts any origin and writes the payload into the DOM, so any page that can frame the app can inject markup. Check `event.origin` against an allow-list before touching the payload.
- A deep link takes `?name=` and interpolates it into an `href`, so a crafted link runs script on click. Validate the scheme against http and https and reject everything else.
- The access token is kept in `localStorage` and the app loads four third-party scripts, so any one compromised script reads the token. An httpOnly cookie removes that path.
