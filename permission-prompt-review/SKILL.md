---
name: permission-prompt-review
description: Review when an app asks for camera, microphone, location, notifications or clipboard access, and what happens when the person says no. Check the ask, the context, the denial path, and the browser-level state you cannot ask twice.
---

# Permission Prompt Review

Use before shipping anything that requests a browser permission, and after a report that a feature "does not work" for one user. This reviews the ask and its refusal; cookie consent and data retention are a privacy review.

1. List every permission the app can request: notifications, camera, microphone, geolocation, clipboard write, and any third-party embed that asks for its own. Note the exact moment each prompt appears.
2. Check the context of the ask: a prompt that fires on page load is refused by default, and one that fires when the user presses "start recording" is usually granted. Ask at the moment of intent, after the user has chosen the feature.
3. Check the pre-ask: a short explanation in the interface before the browser prompt, saying what will be captured, for how long and who sees it. The browser prompt is the second ask, not the first.
4. Check the denial path: what the user sees when they refuse, whether the feature degrades to something usable, and how they can try again later. A refused permission that leaves a dead button with no explanation is the usual failure.
5. Check the permanent state: after a browser-level block, the app cannot prompt again, so the message must say where to change it in the browser settings, and the app must detect the blocked state rather than re-asking silently.
6. Check the clipboard: a write that requires a user gesture, a copy button that reports success or failure, and no silent copy on page load.
7. Check the notification path: asking before the user has any reason to want notifications, a permission request that appears before the first useful event, and what the app does when notifications are blocked.
8. Return `permission | when it is asked | what happens on deny | fix`, label each finding `confirmed`, `possible` or `not checked`, and say which browser and platform you tested the blocked state in.

## Worked checks

- The app asks for notification permission on first load, before the user has seen a single message, so the prompt is dismissed and never granted again. Ask after the first meaningful event, with a pre-ask explaining what will arrive.
- Denying the microphone leaves a record button that does nothing and no message, so the user reports the app as broken. Show a blocked state with the browser settings path.
- The copy button writes to the clipboard without a user gesture and reports success regardless, so the user pastes nothing. Write on the click and check the promise result.
- The location prompt fires from a timer rather than a tap, so the browser blocks it as an unsolicited request. Ask from the click that needs the location.
