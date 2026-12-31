---
name: spatial-scene-ux-review
description: Review a 3D or isometric scene as an information surface rather than a render. Check orientation on first load, what each object tells the user, hit targets, camera presets, the loading moment, and the flat view that replaces it when 3D fails or is unwanted.
---

# Spatial Scene UX Review

Use on a scene that carries product meaning: an office of agents, a floor plan, a network map, a factory line. This reviews what a person can learn and do in the space. GPU budget, draw calls and context loss belong to the WebGL scene review.

1. Ask what the scene is for: is it a status display, a navigator, or decoration? A scene that only needs to say "four agents are working" does not need a camera the user can lose.
2. Check orientation on first load: is the space readable in one second, is the important thing facing the viewer, and does the user know which way is into the room. An arbitrary default camera puts the back of the office toward the user.
3. Check what each object says: an avatar that means one agent must be identifiable without hovering, with a label or a shape cue at the size it renders on a phone.
4. Check hit targets in screen space, not world space: a small object far from the camera has a hit area of a few pixels. Measure it at the default zoom and again when zoomed out.
5. Check the camera controls against the task: preset views beat free orbit for a status display, a reset control is always reachable, and a zoom level that cannot be recovered is a trap.
6. Check the loading moment: the scene has a real loading state with progress, the canvas does not pop in after the text, and a slow scene does not block the numbers beside it.
7. Check motion comfort: continuous camera drift, bobbing avatars and a moving background at full screen make some people unwell. Offer a still mode and respect reduced motion.
8. Check the flat alternative: a list or table of the same agents with the same states, reachable in one tap and usable by a screen reader. A scene is an interface, not the only interface.

## Worked checks

- The default camera looks at the back wall, so the four working agents are visible only after the user orbits. A preset camera that faces the active area is the fix.
- Agent labels are drawn in world space at a fixed size, so at phone width they render at 6 pixels and overlap each other. Draw labels in screen space with collision handling, or show them on tap.
- A zoomed-out view leaves each agent with a hit area of about 8 pixels, so tapping one selects its neighbor. Grow the hit area with a screen-space minimum rather than the mesh.
- The scene is the only place agent status exists, so a screen reader user gets nothing and a phone user on a slow connection gets a canvas and no status. A one-tap list view with the same states is the fallback.
