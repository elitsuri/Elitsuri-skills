---
name: cookie-consent-review
description: Review a cookie or tracking consent banner as an interface: what loads before a choice, whether refusing is as easy as accepting, what the banner remembers, and whether the page is usable with it open.
---

# Cookie and Consent Review

Use before launching a public site in a jurisdiction that requires consent, and after a report that the banner blocks the app. This reviews the banner and the scripts it gates; what the product collects, how long it keeps it and who it shares it with is a privacy review.

1. List every script, pixel and embed that sets a cookie or reads storage, and mark which ones run before the user makes a choice. A consent banner that appears after three trackers have already fired is decoration.
2. Check the first paint: the page must load with only strictly necessary storage. Analytics, ads and third-party embeds wait for a choice, and the site must still render without them.
3. Check the symmetry: refusing is as easy as accepting, in the same number of taps and the same visual weight. A large accept button and a small "manage preferences" link is not consent in most jurisdictions.
4. Check the granularity: categories the user can understand and choose separately, with a plain description of what each one does, and no preselected optional category.
5. Check what the banner remembers: the choice persists across pages and visits, the version of the policy is stored with it, and a change to the policy asks again rather than silently reusing an old answer.
6. Check the page under the banner: the banner does not cover the primary action, does not lock scrolling, and does not reappear on every route change. A modal that blocks the whole app until accepted is a dark pattern and a usability failure.
7. Check how the choice can change: a persistent way to reopen preferences, an easy withdrawal, and a visible effect when the user withdraws rather than a stored flag that changes nothing.
8. Return `element | what happens | requirement or risk | fix`, label each finding `confirmed`, `possible` or `not checked`, and state which jurisdiction's rule you are applying rather than assuming one.

## Worked checks

- An analytics script loads in the page head before the banner appears, so the visit is already tracked when the user clicks refuse. Load it only after consent.
- The banner's accept button is full width and the refuse option is a text link on a second screen, so consent takes one tap and refusal takes three. Make both a single tap of equal weight.
- The consent modal locks scrolling and covers the app until accepted, with no way to read the page first. The banner belongs at the bottom, non-blocking, with the app usable behind it.
- The stored choice is a bare boolean with no policy version, so a new policy cannot ask again and the old answer is reused forever. Store the version with the choice.
