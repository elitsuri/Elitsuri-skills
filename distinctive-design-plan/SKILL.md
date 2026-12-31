---
name: distinctive-design-plan
description: Turn a design brief into a written direction before any code, then hold the build to it. Check the palette and type choices, the layout concept, the template tells to avoid, the one memorable element, and the RTL and Hebrew specifics.
---

# Distinctive Design Plan

Use at the start of a new screen or a redesign, before components are written, and again as the critique after the first render. Adapted from Anthropic's frontend-design skill (github.com/anthropics/skills), which catalogues the looks generated pages converge on.

1. Ground the design in the subject: who uses this, what the product does, and what its world looks like. An office of agents and a finance dashboard must not share a palette, a typeface or a layout rhythm.
2. Write the plan as tokens before code: four to six named colors with hex values, one or two typefaces with their roles, a layout concept with alignment in one sentence and an ASCII wireframe, and three principles for what makes this page itself.
3. Check the plan against the template tells: near-black with one acid accent, cream serif pages, the card kit with one radius and one shadow on everything, a tracked-out caps eyebrow above every heading, meta strings joined with middle dots, an arrow appended to every link. Each is right when the brief asks for it and a default when it does not.
4. Choose the one memorable thing and spend the boldness there, then keep everything around it quiet. Before shipping, remove one accessory.
5. Set the type scale and the line length (under 80 characters), and make sure the scale has a real jump at the top instead of six sizes within four pixels of each other.
6. Check RTL and Hebrew specifically: the typeface needs Hebrew glyphs at matching weight and width, the layout mirrors through logical properties, numbers and mixed Hebrew-Latin identifiers need their own direction, and icon-label order flips.
7. Hold the quality floor without announcing it: usable at 320 pixels, visible focus, reduced motion respected, contrast measured, and no layout shift while fonts load.
8. Critique the rendered result against the plan with phone and desktop screenshots, name every place the build does not match the plan, and revise before calling it done.

## Worked checks

- The plan says "calm instrument panel" and the build arrives as twelve identical rounded cards with one shadow. The code does not express the hierarchy the plan named.
- A Hebrew page sets a Latin-first family whose Hebrew fallback has a different x-height, so Hebrew body text looks smaller than Latin text at the same size. Pick a matched family or size the Hebrew separately.
- Every heading carries a tracked-out caps eyebrow, including the two that are not labels. The eyebrow is a template tell standing in for structure that is not there.
- The hero is the only loud element and the rest is quiet, which is the plan working. When a second element starts competing, one of them has to go.
