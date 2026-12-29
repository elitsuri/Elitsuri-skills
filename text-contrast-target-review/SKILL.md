---
name: text-contrast-target-review
description: Check text and control contrast, target size and focus visibility in a rendered interface against a stated accessibility level. Compute the ratios from the actual colors and states instead of trusting the design tokens.
---

# Text Contrast and Target Review

Use before shipping an interface, after a design-system or theme change, and when someone reports that text is hard to read. This measures what the browser actually renders. It is not a full accessibility audit: keyboard order, semantics and screen-reader output belong to a separate review.

1. State the target: the level being claimed (AA or AAA), the text sizes in play, and any stated requirement the product has to meet. Without a level, "low contrast" is an opinion rather than a finding.
2. Read the rendered colors, not the token names: the computed text color and the effective background behind it, including overlays, gradients, images and semi-transparent layers. A gray that passes on white fails on a tinted panel.
3. Compute the ratio from relative luminance: convert each sRGB channel to linear, weight the channels 0.2126, 0.7152 and 0.0722, then use `(L1 + 0.05) / (L2 + 0.05)` with the lighter color first. Compare against the threshold: 4.5:1 for normal text at AA, 3:1 for large text (18pt, or 14pt bold), 3:1 for interface components and graphical objects, 7:1 and 4.5:1 for AAA.
4. Check the states, not only the resting one: hover, focus, disabled, placeholder, error text, text on a selected row, and text over a modal scrim. Disabled controls are exempt from the text minimum but still have to be distinguishable; placeholder text is read by people and has to meet the same minimum as the text it stands in for.
5. Check what the ratio does not cover: text inside an image or chart, icons that carry meaning without a text alternative, a focus ring that is drawn but invisible against the surface behind it, and link text distinguished only by color.
6. Check target size and spacing: the actual hit area, not the icon inside it, and whether adjacent targets are far enough apart that a thumb cannot land on the wrong one. A 24-pixel icon in a 44-pixel button is a 44-pixel target; the same icon with no padding is a 24-pixel target.
7. Verify in the rendered interface at the sizes and zoom levels people use, including 200 percent zoom and a forced-colors or high-contrast mode. A ratio computed from tokens is not what a reader sees when the operating system overrides colors.
8. Return `element | foreground and background as measured | ratio and threshold | target size | state checked | finding`. Label each finding `confirmed`, `possible` or `not checked`. Report the measured colors so the fix can be reproduced.

## Worked checks

- #767676 on #FFFFFF computes to 4.54:1, which passes AA for normal text by a hair, and the same gray on #F7F7F7 computes to 4.24:1, which fails. Report the pair, not the token.
- White on #1A73E8 computes to 4.51:1 and passes AA for normal text, but the same button drawn at 40 percent opacity over a white page puts white text at about 1.7:1. Disabled text is exempt from the minimum, yet the control still has to be distinguishable from the page.
- A 12-pixel icon inside a 44-pixel button is a 44-pixel target; a 24-pixel icon with no padding is a 24-pixel target and is too small for touch. Measure the hit area, not the artwork.
- Text over a photograph passes when sampled against the darkest pixel and fails against the lightest. Add a scrim that makes the worst case pass, or move the text off the image.
