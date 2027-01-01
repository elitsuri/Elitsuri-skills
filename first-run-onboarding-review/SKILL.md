---
name: first-run-onboarding-review
description: Review the first five minutes of a product: what a new user sees with no data, what the product asks before it gives anything, and how fast they reach a first useful result.
---

# First Run and Onboarding Review

Use before a launch and after the first "I did not know what to do" report. This reviews the empty product and the path to a first result. Empty and error states inside an existing screen belong to the UI state coverage review.

1. Open the product with a clean account and time it: how long until something on screen is useful, and how many decisions stand between sign-in and that moment. Write the number down, because nobody on the team remembers the first run.
2. Check the first screen with no data: it names what will appear here, why it is empty, and the single next action. A dashboard of zeros and empty cards teaches nothing.
3. Check what the product asks before it gives: a setup wizard with six steps before any value, a tour that blocks the interface, and fields that could be defaults. Ask for the minimum, and only for what changes the first result.
4. Check sample data: a demo workspace or a seeded example lets the user see the shape of the product before they own any data. If you seed, say clearly what is sample and how to clear it.
5. Check the guidance: one pointer at the one next action, dismissible, that does not return after dismissal. Three tooltips, a checklist and a modal at once is not guidance, it is noise.
6. Check the path when the user already has data or an invite: joining an existing workspace, accepting an invitation, or importing from a file. A first-run flow that assumes an empty account blocks the most common real case.
7. Check the returning user after a partial first run: they come back mid-setup, and the product resumes rather than starting over or silently dropping the progress.
8. Return `step | what the user sees | where they stop | fix`, label each finding `confirmed`, `possible` or `not checked`, and record the number of steps and the time to first value you measured.

## Worked checks

- A new account lands on a dashboard of six zeroed cards and an empty feed, with no explanation and no next action. One sentence naming what will appear plus a single primary action is the fix.
- The product requires a company name, a timezone, a team size and an industry before showing anything, and the industry field changes nothing the user can see. Drop the fields that do not change the first result.
- The welcome tour is a modal over the interface with five slides, so a user who wants to explore must dismiss it before touching the product. Replace it with one inline pointer at the first action.
- An invited user is pushed into the new-workspace flow because the app assumes an empty account, so they create a second workspace instead of joining the one they were invited to. Detect the invitation and route to it.
