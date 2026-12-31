---
name: web-font-loading-review
description: Review how a web font loads for a Hebrew and Latin interface. Check subsetting, the swap behavior, preload and priority, fallback metric matching, the number of weights, and the layout shift the font causes when it arrives.
---

# Web Font Loading Review

Use before a launch, when text visibly reflows as the page loads, or when a Hebrew page looks heavier than its Latin original. This reviews font delivery. Choosing the typeface is a design decision, not this review.

1. List every font file the page can request: family, weights, styles, subset and format. Four weights of one family across two subsets is eight files, and most products use two of them.
2. Check subsetting: a Hebrew page needs a Hebrew subset and a Latin subset separately, so a Hebrew reader does not download the whole Latin set and vice versa. `unicode-range` decides this, not the family name.
3. Check the swap behavior: `font-display: swap` for body text so content is readable immediately, `optional` or `block` for a display face where a flash of the fallback would be worse than a missing font, and never a silent third of a second where the text is invisible.
4. Check preload and priority: preload only the one or two files needed for the first screen, with the right `crossorigin` and `as="font"`, and do not preload a weight that only appears below the fold.
5. Check fallback metric matching: a fallback with a different x-height or width makes the swap shift every line. `size-adjust`, `ascent-override` and `descent-override` on a local fallback cut that shift to near zero.
6. Check the Hebrew and Latin pairing: at the same font size, Hebrew and Latin glyphs from different families sit at different visual weights and heights. Measure both in a screenshot and correct with a size or weight rule rather than eyeballing it.
7. Check variable fonts: one variable file can replace four static weights, but a variable font with a wide axis range is a bigger download than two static files, and an unused axis is paid for by everyone.
8. Return `file or rule | problem | measured | fix`, label each finding `confirmed`, `possible` or `not checked`, and report the file sizes and the font-swap shift you measured on a throttled connection.

## Worked checks

- The page requests five weights of one family in two subsets, ten files totalling 620 KB, and uses three of them on the first screen. Two weights plus a Hebrew subset is about 90 KB.
- Hebrew text is served from a Latin-first family whose fallback has a different x-height, so every Hebrew line reflows when the font arrives. A `size-adjust` fallback removes most of the shift.
- The display font uses `font-display: block` for 3 seconds, so the headline is invisible on a slow phone while the rest of the page is readable. `swap` with a matched fallback is the fix.
- All four font files are preloaded, including a 300 weight used only in the footer, so the preloads compete with the first screen's image. Preload only what the first screen renders.
