---
name: realtime-feed-rendering-review
description: Review how a client renders a live feed that updates while the user reads it. Check item identity, batching, ordering on reconnect, scroll anchoring, memory growth and the render cost of each item.
---

# Realtime Feed Rendering Review

Use on an activity feed, log, chat or queue that receives items over a socket, a stream or polling. This reviews how the client renders the stream. What the feed announces to a screen reader is a separate review.

1. Count the update sources: socket, server-sent events, polling, and the optimistic write the user's own action makes. Two sources for the same item is where duplicates and double renders come from.
2. Check item identity: a stable key from the server and never the array index, plus what happens when the same message arrives twice. A feed keyed by index re-renders every row on each insert and loses focus and drafts.
3. Check batching: whether each message triggers its own state update and render. Ten messages in a second should be one commit, not ten.
4. Check ordering and late arrivals: an out-of-order message, a reconnect that replays the backlog, and a clock difference between client and server timestamps.
5. Check the reader's position: a new item at the top that pushes the scroll, and whether the feed anchors what the user is reading or jumps. Pinning the newest item only when the user is already at the top is the usual answer.
6. Check memory: an unbounded list, images retained after leaving the viewport, and a subscription that is never torn down on route change.
7. Check the reconnect path: backoff, a visible reconnecting state, a gap marker where items were missed, and a refresh that does not duplicate the backlog.
8. Check the cost of one item: a relative timestamp that runs its own timer per row, a date formatted again on every render, and an avatar request per row instead of one cached image.

## Worked checks

- The feed keys rows by array index, so a message inserted at the top remounts every row and the open reply box loses its draft. A server id as the key fixes both.
- Each socket message calls the state setter directly, so a burst of 30 messages in one second produces 30 renders and a visible stutter. Buffer for a frame or 100 milliseconds and commit once.
- A reconnect replays the last fifty messages and the feed appends them, so every message appears twice. Deduplicate on the message id and render a gap marker instead.
- The list grows without limit and every row starts a timer for its relative timestamp, so after an hour the page runs four hundred timers. One shared clock tick and a capped list.
