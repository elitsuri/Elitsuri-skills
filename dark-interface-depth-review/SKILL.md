---
name: dark-interface-depth-review
description: Review a dark interface that reads flat, muddy or like a stack of identical cards. Check the surface ladder, how depth is built without shadows, text contrast per surface, the accent and glow budget, and whether images and 3D blend into the page.
---

# Dark Interface Depth Review

Use when a dark theme looks like one dark rectangle with cards floating on it, or when a premium look is wanted and the current build feels like a template. Adapted from Anthropic's frontend-design skill (github.com/anthropics/skills), which names the near-black background with one acid accent as a generated default rather than a choice.

1. Write down the surface ladder: three to five named surfaces (base, raised, overlay, inset) as tokens with a stated lightness step of two to four percent between them. One card tint repeated everywhere with one shadow is the flat default.
2. Build depth from light, not shadow. On a near-black page a drop shadow is invisible; a lighter surface plus a one-pixel border at low white alpha (roughly 0.06 to 0.12) is what separates a card from the page.
3. Measure contrast per surface, not once for the page. The grey that passes on the base fails on an overlay. State the ratio for body text at 4.5:1 and for large text and icons at 3:1, and check the muted label sizes separately.
4. Budget the accent: one hue for state and action, and one glow reserved for the single live thing on screen. A glow on every card, badge and button means nothing glows.
5. Judge gradients and glass by what they carry. A gradient belongs on a live region or a chart, not as decoration behind a card, and text over a blur is checked in a screenshot at phone width rather than trusted from a token.
6. Use borders and radii as hierarchy: one radius per level, hairline dividers between rows instead of a card per row, and no doubled border where a card meets a divider.
7. Check that images, canvases and 3D blend: the scene's background, the card behind it and the page must sit in one value range, and the canvas edge must not read as a pasted rectangle. Look for the seam.
8. Return `surface or element | problem | measured value | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach phone-width screenshots of the darkest and the busiest state the screen can reach.

## Worked checks

- All cards sit on the same `#0b1220` tint with `rgba(0,0,0,.35)` shadows, which are invisible on a dark page, so the grid reads as one block. A lighter card tint plus a `rgba(255,255,255,.08)` border is the fix.
- The muted label color measures 2.6:1 on the card but 4.1:1 on the page, so the same token passes in one place and fails in the other. Contrast belongs to the surface, not to the token.
- Six elements carry a colored glow and none of them is the live indicator. Keep the glow on the one live element and give the rest a plain border.
- The 3D canvas is `#05070c` against a `#0f172a` card, so the scene reads as a black rectangle pasted onto a lighter card. Matching the scene background to the card, or fading the canvas edges, removes the seam.
