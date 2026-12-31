---
name: aria-live-announcement-review
description: Review what a screen reader announces on a screen that updates itself. Check which regions are live, how urgent each announcement is, and whether a feed that changes every few seconds floods the user instead of informing them.
---

# ARIA Live Announcement Review

Use on a live feed, a chat, a job queue, a dashboard counter or any screen where content arrives without a page load. This reviews announcements. It does not review labels, headings or landmarks, which belong to a name and structure review.

1. List every region that changes on its own: the feed, the counters, the status strip, toasts, inline validation, and the empty-to-populated transition of a list.
2. Mark which of them are live today. Read the DOM, not the design: `aria-live`, `role="status"`, `role="alert"` and `role="log"`. A visually obvious update with no live region announces nothing.
3. Choose politeness per region: `polite` for a feed item, a counter or a save confirmation, `assertive` only for something that interrupts a task, such as an error that blocks submission or a session about to expire. An assertive region on a busy feed makes the screen unusable.
4. Check the initial render. A live region that exists before its first content arrives announces the whole backlog on load. Render the region empty, then insert the new item, or set the content before the region becomes live.
5. Check volume: how many updates per minute, whether the whole list or only the newest item is inside the live region, and whether `aria-atomic="true"` makes every update re-read the entire container.
6. Check what the announcement says on its own: a bare number, an icon, or "3" tells the user nothing. The inserted text needs the actor and the change, such as "Shira replied in the comms room".
7. Check the transient surfaces: a toast that disappears after four seconds is gone before a slow reader finishes it, and a live region removed at the same moment as its text may never be announced. Keep the text in the DOM, hide it visually, then clear it.
8. Return `region | what changes | announced now | problem | fix`. Label each finding `confirmed`, `possible` or `not checked`, and say which screen reader and browser you tested, because announcement behavior differs between them.

## Worked checks

- A feed updates every two seconds inside `aria-live="assertive"`, so every message interrupts the reader mid-sentence. Switching the feed to `polite` and the blocking error to `assertive` is the fix.
- The feed container is live and `aria-atomic="true"`, so each new message re-reads all forty earlier ones. Put the live region on the newest item instead.
- The counter goes from 58 to 59 with no live region, so a screen reader user never learns a new call arrived. `role="status"` on the counter is the fix, because it announces the change without stealing focus.
- A toast is removed from the DOM after four seconds, and the removal cancels the announcement before it finishes. Keep the node, empty its text later.
