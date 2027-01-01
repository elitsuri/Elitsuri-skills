---
name: time-display-review
description: Review how an interface shows time. Check relative and absolute timestamps, whether they tick, day boundaries, timezone labeling, durations, and the dates that are stored formatted or shown in the wrong zone.
---

# Time Display Review

Use on a feed, an activity log, a schedule, an audit trail or any screen with timestamps. This reviews what time the interface shows and how it stays true; locale formatting of dates and numbers belongs to the i18n architecture review.

1. List every place a time appears: message timestamps, "last updated", deadlines, durations, relative labels and the audit trail. Note what each one is for: when it happened, how long ago, or when it will happen.
2. Check the format rule: an absolute time for something the user may need to reference ("14:32" or a full date), a relative time for recent activity ("לפני 3 דקות"), and a tooltip or a second line that gives the exact value.
3. Check whether relative time ticks: "just now" that stays on screen for an hour is worse than no label. Tick on a shared timer, not one per row, and refresh the labels when the tab becomes visible again.
4. Check the day boundaries: "today" and "yesterday" computed in the user's timezone, not the server's, and a date header inserted when a feed crosses midnight rather than a timestamp on every row.
5. Check the timezone: a time shown without a zone for a user in another zone, a server that stores local time, and a deadline that says "18:00" to someone who will read it in a different country.
6. Check durations and intervals: a duration formatted as minutes when it is hours, an elapsed timer that recomputes from a start timestamp rather than counting ticks, and a negative duration when the clocks disagree.
7. Check the dates that were formatted too early: a date stored as a string in the database, a date formatted on the server in the server's locale, and a cached page whose "today" is yesterday.
8. Return `location | what it shows | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the timezone you tested from.

## Worked checks

- Every feed row says "now" for the first minute and then keeps saying "now" until the page is reloaded, because the labels render once. One shared ticker updating every thirty seconds fixes all rows.
- The feed inserts "היום" for anything from the last 24 hours, so a message from 23:50 yesterday is labeled today. Compute the boundary from local midnight, not from a 24-hour window.
- A deadline renders as "18:00" with no zone, and the person reading it is two hours away from the server. Show the zone or convert to the reader's zone explicitly.
- The elapsed timer counts its own ticks and drifts after a phone sleeps, so it shows four minutes for a six-minute task. Compute from the start timestamp on each render.
