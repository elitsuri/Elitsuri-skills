---
name: multi-tab-sync-review
description: Review what happens when the same app is open in two tabs. Check duplicated connections, conflicting writes, logout and session changes, stale data in the hidden tab, and which tab wins when both edit the same thing.
---

# Multi Tab Sync Review

Use on a dashboard, a chat or an editor that people open in more than one tab, and after a report of "it says two different things". This reviews two tabs of the same app; one tab left open for hours, its memory growth and its reconnect behavior, belong to the long running session review.

1. Open the app in two tabs side by side and do the ordinary things: read the same list, send a message, change a setting, sign out in one. Note what the other tab shows after each.
2. Check the connections: does each tab hold its own socket and its own polling interval, doubling the server load and the update rate. Consider one leader tab, or a shared channel between tabs.
3. Check the duplicate work: two tabs polling the same endpoint, two intervals for relative timestamps, and two subscriptions that each replay the backlog.
4. Check conflicting writes: the same record edited in both tabs, a setting toggled in each, and a delete in one while the other still shows the row. State the rule, last write wins or a conflict message, and make sure the rule is the same everywhere.
5. Check the session events: signing out in one tab must sign out the other, a refreshed token must not leave the second tab on an expired one, and a forced logout must not be visible only in the tab that caused it.
6. Check the hidden tab: it keeps its last render, so on focus it must refetch or reconcile rather than show yesterday. A tab restored from the back-forward cache needs the same treatment.
7. Check the storage events: a preference changed in one tab, a draft saved in another, and a queue of unsent messages. Each needs a broadcast or a storage listener, not a reload prompt.
8. Return `action | tab A | tab B | expected | fix`, label each finding `confirmed`, `possible` or `not checked`, and say which browsers you tested the broadcast in.

## Worked checks

- Each tab opens its own socket, so the server sees two connections per user and the feed renders twice as many updates across the machine. Elect one leader tab and relay through a broadcast channel.
- Signing out in one tab leaves the other fully usable with a valid-looking screen, because the token removal is never broadcast. Broadcast the logout and clear both tabs.
- A setting toggled in one tab stays stale in the other until a reload, and the user changes it again, ending in a state neither tab shows. Broadcast the change and re-read on focus.
- Two tabs edit the same record and the later save silently overwrites the earlier one, so a colleague's edit disappears with no warning. Send a version with the write and reject the stale one visibly.
