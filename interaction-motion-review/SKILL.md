---
name: interaction-motion-review
description: Review the motion in an interface as a set of decisions rather than decoration. Check whether each animation earns its place, its duration and easing, whether it can be interrupted, where it grows from, what it costs, and what a reduced-motion user gets instead.
---

# Interaction Motion Review

Use before shipping a component with transitions, a page entrance, a sheet, a popover or a drag, and when a UI feels slow or bouncy without an obvious cause. Adapted from Emil Kowalski's design-engineering skill (github.com/emilkowalski/skill, MIT).

1. Ask whether it should animate at all. Motion that answers an action (open, expand, confirm, dismiss) earns its place; a fade-and-slide on every section at load is the generic default and delays reading.
2. Name the purpose of each animation in one word: orient, confirm, focus or entertain. An animation that cannot name one is decoration, and decoration is where the timing bugs live.
3. Fix a duration scale and hold to it: 100 to 150 milliseconds for press and hover feedback, 150 to 250 for popovers and menus, 250 to 400 for a panel or a route change. Over 400 milliseconds on a phone reads as broken.
4. Match easing to direction: ease-out for something entering, ease-in for something leaving, and a spring only where the element can be interrupted mid-flight, such as a drag or a sheet. A bounce on a menu is a toy.
5. Check interruptibility: CSS transitions rather than keyframes for anything a user can reverse mid-animation, and a drag that follows the finger instead of playing a fixed duration.
6. Check the origin: a popover grows from the control that opened it, not from its own center, and never from `scale(0)`, which reads as appearing out of nothing. Start near 0.95 with the transform origin at the trigger.
7. Check what it costs: transform and opacity only, never layout properties, no blur on a scrolling container, and the loop paused when the tab is hidden.
8. Check the reduced-motion path: `prefers-reduced-motion` keeps the state change and drops the travel, and nothing that exists only as an animation, such as a fading toast, loses its content for that user.

## Worked checks

- A menu opens with `scale(0)` from its own center over 400 milliseconds, so it appears out of nothing and lands late. Start at 0.95, origin at the trigger, 180 milliseconds ease-out.
- Every section fades up with a stagger on load, so the page takes two seconds to become readable. One orchestrated entrance for the hero and a static body is the fix.
- A bottom sheet animates with keyframes, so a half-finished drag snaps back to the start instead of following the finger. A transition or a spring is interruptible; keyframes are not.
- A toast fades in and is the only confirmation that a message was sent. Under `prefers-reduced-motion` the fade is removed and the node never becomes visible, so the confirmation disappears for exactly the users who asked for less motion.
