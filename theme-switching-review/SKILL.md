---
name: theme-switching-review
description: Review light, dark and system themes as a mechanism rather than a palette. Check the flash of the wrong theme, the persisted choice, meta theme color, images and 3D surfaces in both themes, and the state that only exists in one of them.
---

# Theme Switching Review

Use when a product adds a dark mode, a brand theme or a system-preference option. This reviews how the theme is chosen, applied and kept; whether the dark theme has real depth, and whether the tokens are consistent, are separate reviews.

1. List the themes that exist and where the choice lives: a user setting, a system preference, a per-workspace default, or none. Write the precedence order, because "follows system until the user chooses" needs a rule for what happens after.
2. Check the first paint: the theme must be applied before the first frame, from a blocking inline script or a server-rendered class. A page that paints light and flips to dark a moment later is the most visible bug a theme can have.
3. Check the persisted choice: stored where it survives a new tab and a browser restart, and honored when the user has never chosen. A choice that resets on reload is a theme nobody keeps.
4. Check the system listener: when the user has not chosen, a change of the OS theme applies live without a reload, and when the user has chosen, the OS change is ignored.
5. Check the browser chrome: `meta name="theme-color"` per theme so the phone's status bar matches, and the `<html>` background so overscroll shows the right color rather than white.
6. Check the assets in both themes: a logo that disappears on light, a screenshot or illustration with a baked background, an embedded chart or 3D scene that keeps a dark canvas, and an iframe that cannot be themed.
7. Check the states that only exist in one theme: a hover or focus color tuned for dark, a disabled state that becomes invisible on light, a shadow that only works on white, and an image placeholder grey.
8. Return `surface | theme | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and say which themes you actually rendered rather than inferred.

## Worked checks

- The theme class is set after hydration, so every load flashes the light theme for about 200 milliseconds before switching. Apply it from an inline script before the first paint.
- The user's choice is stored in memory only, so a reload returns to the system theme and the setting appears broken. Persist it and read it before render.
- The 3D scene keeps its dark background in the light theme, so the canvas reads as a black rectangle pasted on a white page. Give the scene a background token per theme.
- The logo is a white SVG, so on the light theme the header is empty. Provide both variants, or draw the logo with `currentColor`.
