---
name: svg-iconography-review
description: Review an icon set as a system rather than as decoration. Check stroke and optical size consistency, alignment with text, sprite and inline usage, decorative versus meaningful icons, and which icons must mirror in a right-to-left layout.
---

# SVG Iconography Review

Use when icons were collected from several sources, after adding a new icon pack, and before a visual pass where the interface should feel made rather than assembled. This reviews the icon system. Illustration and brand marks are a different review.

1. Inventory the sources: which icon sets are in use, their stroke width, corner radius and grid size, and how many were hand-drawn or exported from a design file. Two families side by side is the most common tell of an assembled UI.
2. Check the grid and optical size: a 24-pixel grid with 2-pixel strokes, and icons drawn to the same optical weight rather than the same bounding box. A filled icon next to a stroked one reads as a mistake even at the same size.
3. Check size and alignment: icons set in ems next to text so they follow the type scale, aligned on the text's optical center rather than its baseline, and never stretched by a width and height that do not match the viewBox.
4. Check meaning: an icon-only control needs an accessible name, and an icon whose meaning is not obvious to a first-time user needs a label. A magnifier, a bell and a gear are safe; anything else is a guess.
5. Check the accessibility attributes: decorative icons are hidden from assistive technology, meaningful ones carry a title, and the control that holds the icon carries the name rather than the SVG.
6. Check how they ship: one sprite or one component per icon, not forty inline SVGs in a bundle, and currentColor so an icon inherits the text color instead of hardcoding a fill.
7. Check direction in RTL: arrows, chevrons, back and forward, list bullets, progress and text-alignment icons mirror; clocks, media controls, logos, checkmarks and anything with a real-world direction do not.
8. Return `icon or family | problem | where | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach a screenshot of the icon row at phone size where the problems are visible.

## Worked checks

- The app mixes a 24-pixel stroked set with a filled set from a second pack, so the tab bar has five icons of two visual weights. One family, or a matched stroke weight, is the fix.
- The back chevron is drawn once and reused in the RTL layout without mirroring, so it points the wrong way in Hebrew. Mirror the directional icons with a logical transform, not by swapping the asset.
- Forty icons are inlined as SVG in the bundle, so the same magnifier appears three times with different fill colors. One sprite with `currentColor` removes both the weight and the inconsistency.
- An icon-only bell with a count badge has no accessible name, so a screen reader announces "button" and the unread count is lost. Name the control and include the count in it.
