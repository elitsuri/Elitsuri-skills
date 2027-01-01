---
name: drag-drop-gesture-review
description: Review dragging, reordering and touch gestures in an interface. Check pointer handling, the conflict with page scroll, long-press discoverability, drop feedback, and the keyboard or button path for anyone who cannot drag.
---

# Drag, Drop and Gesture Review

Use on a board, a sortable list, a canvas editor, a slider or a swipe action. This reviews the gesture itself and the alternatives; motion timing, easing and reduced motion belong to the interaction motion review.

1. Write what the drag accomplishes and what the drop target is. A drag that exists to save one tap is a gesture nobody discovers; a drag that reorganizes a board is worth the complexity.
2. Check the pointer model: pointer events rather than mouse events, `setPointerCapture` so a fast drag does not lose the element, and a `touch-action` value that stops the browser from scrolling instead of dragging.
3. Check the conflict with the page: a drag inside a scrolling page needs a delay or a handle, otherwise the first swipe scrolls and the drag never starts. Say which gesture wins and how the user can tell.
4. Check discoverability: a drag handle, a long-press hint on touch, and a cursor change on desktop. A card that can be dragged looks exactly like a card that cannot.
5. Check drop feedback: the target highlights, the dragged item shows where it will land, an invalid target refuses visibly, and the drop either commits or returns the item to its place.
6. Check the edge cases of the drop: dropping outside the list, dropping on itself, a drop that triggers a save on every pixel, and the undo path after a wrong drop.
7. Check the keyboard and button path: move up and down buttons or a menu action on every draggable item, announced positions, and no feature that exists only as a drag.
8. Return `element | gesture | what breaks | fix`, label each finding `confirmed`, `possible` or `not checked`, and state which devices you tested: touch, mouse and keyboard.

## Worked checks

- A card list uses mouse events only, so on a phone the drag does nothing and the user cannot reorder at all. Pointer events plus `touch-action: none` on the handle make it work on both.
- The whole card is draggable inside a scrolling column, so every attempt to scroll starts a drag and the list jumps. Restrict the drag to a handle.
- A drop on an invalid target silently does nothing, so the user cannot tell whether the drag failed or the app is broken. Refuse the target visibly and return the item.
- Reordering is drag-only, so a keyboard user cannot move an item at all. Add move up and move down actions to the item menu, and announce the new position.
