---
name: web-performance-budget-review
description: Review a page against a stated performance budget before shipping. Check the metric definition, the measurement conditions, the elements that block rendering and interaction, and whether the budget actually gates a release.
---

# Web Performance Budget Review

Use before a launch, after a regression report, and when a page feels slow but nobody has a number. This reviews one route against a budget. It does not optimize the page for you and it does not replace a real device test.

1. Fix the budget and the conditions: which metric (LCP, INP, CLS, TTFB), which percentile (field p75 or a lab run), which device class and network, and whether it applies to the landing page or every route. A budget without a percentile and a device is a wish.
2. Measure where the users are, not where the laptop is: field data where it exists, and a throttled lab run that matches the slowest supported device. Record the tool, the throttling profile and the date with the number.
3. Check what blocks the first paint: render-blocking CSS and synchronous scripts in the head, web fonts without `font-display`, an above-the-fold image that is lazy-loaded, and a server response that waits on a third party.
4. Check the largest element: whether the LCP image is preloaded, correctly sized for the viewport, served in a modern format, and not pushed later by client-side rendering that could have been server-rendered.
5. Check layout stability: images and embeds without width and height, banners and cookie bars injected above content, and fonts that swap with different metrics.
6. Check interactivity: long tasks from third-party tags, hydration of a whole page for one widget, and handlers that block the main thread. Count the third-party scripts and name the ones nobody can justify.
7. Check that the budget gates something: whether a regression fails a build, what the baseline is, and whether the budget covers the routes people use. A budget checked only on the marketing page misses the application.
8. Return `route | metric | budget | measured | conditions | cause | fix`. Label each finding `confirmed`, `possible` or `not checked`. Report the measurement conditions next to the number, never the number alone.

## Worked checks

- LCP is 4.1 s at field p75 on a mid-range Android over 4G against a 2.5 s budget, and the LCP element is a 2400-pixel JPEG hero image with no `srcset`. The number and the cause belong in one finding.
- CLS is 0.24 because a cookie banner and a promo bar are injected above the article after first paint. Reserving the space or rendering the banner server-side is the fix; the metric is not a design opinion.
- INP is 480 ms and three of five third-party tags load before the first interaction, one of them a chat widget nobody uses. Name the tags and their owners.
- A page passes in the lab on a fast connection and fails in the field at p75 on mobile. Field and lab measure different things, so the budget has to say which one it means before either number counts.
