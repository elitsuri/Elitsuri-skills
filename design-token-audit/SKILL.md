---
name: design-token-audit
description: Audit a design system's tokens before a theme, a rebrand or a component-library change. Check where tokens live, whether the scales have a rhythm, the one-off values outside them, naming by role, dark and light parity, and contrast at the token level.
---

# Design Token Audit

Use before adding a theme or a dark mode, when a color or spacing change means searching many files, and when two screens that should match do not. This reviews the token set. The cascade and the component structure belong to a CSS architecture review.

1. Inventory every source of design values: CSS custom properties, a JS theme object, a framework config, and hardcoded values inside components. Two sources for one color is how a theme switch leaves half the app behind.
2. Check each scale for a rhythm: spacing on a 4 or 8 pixel step, a type scale with a consistent ratio, and radius and shadow scales with three to five levels. Thirteen spacing values is not a scale, it is a habit.
3. Find the one-offs: hex values outside the token file, arbitrary pixel values in components, and tokens defined but used once. Each one is a decision nobody made.
4. Check naming by role rather than by value: `surface-raised` and `danger`, not `gray-800` and `red`. A token named after its color cannot survive a theme change.
5. Check dark and light parity: every semantic token has a value in both themes, and the pairs were chosen rather than inverted. A mechanically inverted palette produces the muddy mid-greys that make a dark mode look cheap.
6. Check contrast at the token level: every foreground token against the surfaces it is allowed on, recorded as a small matrix, so a component cannot pick a failing pair by accident.
7. Check the type tokens: size, line height, weight and letter spacing travel together, and no component sets a size without a line height. Hebrew usually needs its own line height and often its own size step.
8. Return `token or value | where | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and count how many components each change would touch before recommending it.

## Worked checks

- The theme file defines `--surface` and `--surface-2`, and eleven components use `#0f172a` directly, so a theme switch leaves eleven cards on the old color.
- The spacing scale runs 2, 3, 5, 6, 7, 9, 10, 12, 14, 18, 20, 24, 30, so no two screens share a rhythm. Four steps at 4, 8, 16 and 24 cover almost everything.
- A token named `--blue-500` drives the primary action and the dark theme remaps it to teal, so the name now lies. `--action-primary` survives the change.
- Line heights are set per component, so the same 14-pixel label is 18 pixels tall in one place and 22 in another. A type token that carries size and line height removes the choice.
