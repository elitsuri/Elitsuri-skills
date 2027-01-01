---
name: image-media-pipeline-review
description: Review how images and media reach a phone screen. Check responsive sources, format and compression, reserved space, avatar and thumbnail sizing, decode cost, and whether one large original is being served at four different sizes.
---

# Image and Media Pipeline Review

Use before a launch, when the page is heavy but the JavaScript is small, or after a photo-heavy screen was added. This reviews the images themselves. Field metrics and budgets belong to the performance budget review.

1. Inventory the images on the screen: hero, avatars, thumbnails, illustrations, and any image drawn inside a canvas or a 3D scene. Note the source dimensions and the displayed dimensions for each.
2. Check the served size against the displayed size. A 2400-pixel original in a 96-pixel avatar slot is the most common wasted megabyte, and it is invisible in the layout.
3. Check responsive sources: `srcset` with real widths and a `sizes` value that matches the layout, not a guess. A `srcset` without `sizes` lets the browser assume the full viewport.
4. Check the format: AVIF or WebP with a fallback, quality set per image rather than globally, and PNG only where transparency or exact pixels are needed. A photo exported as PNG is four times its necessary size.
5. Check reserved space: width and height or an aspect-ratio on every image and video, so nothing reflows when it loads. This is the cheapest fix for layout shift.
6. Check priority and lazy loading: the first-screen image loads eagerly with a high priority hint, everything below the fold is lazy, and nothing above the fold is lazy-loaded by a default setting.
7. Check the decode and paint cost: decoding a large image on the main thread while the user scrolls, an animated GIF that should be a short video, and a video with no poster frame so the first paint is empty.
8. Return `image or slot | served | displayed | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the viewport and the network profile you measured on.

## Worked checks

- An avatar slot renders at 40 pixels and receives a 1200-pixel photo, so 8 agents on screen cost about 4 MB where 60 KB would do. Serve a resized variant per slot.
- The hero image has no width or height and no aspect ratio, so the whole page jumps about 200 pixels when it loads and the layout shift is the largest on the site. Reserve the box with an aspect ratio.
- The first-screen image is lazy-loaded by a global rule, so it starts loading only after the JavaScript runs and becomes the slowest thing on the page. Load it eagerly with a priority hint.
- An animated GIF of the office plays at 12 MB and runs on the main thread, so scrolling stutters while it is on screen. A muted, looping video with a poster frame is smaller and decodes off the main thread.
