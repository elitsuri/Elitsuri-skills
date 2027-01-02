---
name: component-api-review
description: Review the interface a design-system component exposes to the app that uses it. Check prop names and variants, defaults that hide decisions, controlled versus uncontrolled state, slots, and what happens when someone needs the one case the API forgot.
---

# Component API Review

Use when a component is about to be used in ten places, when every use needs an override, and before a design-system release. This reviews the interface the component exposes; the styles inside it belong to the CSS architecture review, and the values it uses to the token audit.

1. List the component's props and variants, and for each one the use it serves. A prop that exists for a single screen is a sign the component is two components.
2. Check the names: props describe intent rather than appearance, so `tone="danger"` beats `color="red"` and `size="sm"` beats `height={28}`. Appearance props freeze a design decision into every call site.
3. Check the variants: a small closed set that covers the real cases, with a default that is the common case. Four boolean props that combine into sixteen states the design never reviewed is a bug factory.
4. Check the defaults: a default that hides a decision the caller should make, such as a submit button that defaults to type button in a form, or a table that defaults to no empty state.
5. Check controlled versus uncontrolled: a component that owns its state and cannot be controlled, or one that requires a controlled parent for a simple case. Offer both where both are needed, and say which one the docs recommend.
6. Check the escape hatches: a slot for content, a className or style pass-through, and a way to render a different element. A component with no escape hatch forces every exception into the component itself.
7. Check the composition: whether the parts are exported so a caller can build a variant the library did not anticipate, and whether a nested part can be styled without reaching into internals.
8. Return `prop or variant | use it serves | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and count the call sites each change would touch.

## Worked checks

- A card takes seven boolean props that combine into layout states nobody designed, and three of them are used once. Replace them with three named variants.
- The button takes a `color` prop, so every call site passes a hex value and the palette drifts across the app. A `tone` prop with named values keeps the tokens in one place.
- A select component requires a controlled value and an onChange, so a caller with a static list writes state for nothing. Offer an uncontrolled default with the controlled path as the option.
- A modal exports only the wrapper, with the header and footer hardcoded, so a caller who needs a form in the footer copies the component into the app. Export the parts.
