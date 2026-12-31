---
name: webgl-3d-scene-review
description: Review a WebGL or three.js scene before it ships to phones. Check draw calls, texture and pixel budget, the render loop lifecycle, the no-WebGL fallback, touch controls and reduced motion.
---

# WebGL 3D Scene Review

Use before a 3D scene ships, when a phone gets hot or drops frames, and after a model or texture change. This reviews the scene's cost and behavior. It is not a shader or art review.

1. Fix the target device and the budget: a mid-range phone GPU, 16ms per frame for 60fps or 33ms for 30fps, and the memory the scene may use. A scene that runs on a laptop says nothing about a phone.
2. Check draw calls and materials: how many meshes, how many share a material, and whether repeated objects use instancing. A hundred small meshes with separate materials is the usual cause of a slow phone scene.
3. Check the texture and geometry budget: texture dimensions and formats, mipmaps and compression, and whether the models were authored for a phone. A 4K texture is memory the browser reclaims under pressure, and the scene degrades at the worst moment.
4. Check the device pixel ratio: rendering at 3x on a phone multiplies the pixels for a scene that does not need them. Clamp the ratio, and let CSS keep the interface crisp.
5. Check the lifecycle: the render loop paused when the tab is hidden, when the scene is off screen and on battery saver; context lost and restored handlers; and disposal when the view unmounts.
6. Check the fallback: what renders when WebGL is unavailable or the context is lost, and whether the app still works without the 3D office. A blank canvas with a spinner is not a fallback.
7. Check interaction and motion: how the camera moves on a touch screen, whether the controls are discoverable, whether the scene respects `prefers-reduced-motion`, and whether anything flashes more than three times a second.
8. Return `item | measured or observed | budget | risk | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not judge a frame rate from a desktop browser window.

## Worked checks

- The office has 180 separate meshes with 40 materials, so a phone issues hundreds of draw calls per frame. Merging by material and instancing the repeated furniture is the fix.
- The renderer runs at a device pixel ratio of 3 on a full-screen phone canvas, which is nine times the pixels of a 1x render for a scene of mostly large flat surfaces.
- The animation loop keeps running while the tab is hidden, so a backgrounded phone tab drains battery and the scene is hot when the person comes back.
- WebGL is unavailable on an older device and the app shows an empty canvas with no message, while the feed and roster behind it still work. A static image with a note keeps the app usable.
