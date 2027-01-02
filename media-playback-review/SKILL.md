---
name: media-playback-review
description: Review video and audio playback in a product: the controls, the autoplay policy, captions, the poster frame, fullscreen on a phone, and the data the first ten seconds cost.
---

# Media Playback Review

Use before shipping a video, a voice note or an audio player, and when playback "works on my laptop" but not on a phone. This reviews the player and the experience around it; compression, formats and delivery belong to the media pipeline review.

1. Write what the media is for: a product demo, a recorded call, a voice message, background ambience. That decides autoplay, controls, captions and whether the file should be a video at all.
2. Check the autoplay policy: browsers block autoplay with sound, so an autoplaying video must be muted and start from a poster or a play overlay. A hero video that never starts looks broken.
3. Check the first seconds: the poster frame, `preload="metadata"` rather than the whole file, and a start that does not wait for the full download. A ten-second wait to see one frame loses the viewer.
4. Check the controls: native controls or a custom set that keeps them, keyboard access to play, pause, seek and volume, and a visible state for playing and paused. A custom player without keyboard support is worse than the native one.
5. Check captions and transcripts: a `<track>` for captions, a transcript for audio, and captions that survive the custom player. Media with speech and no captions excludes deaf users and anyone watching without sound.
6. Check the phone behavior: fullscreen on iOS needs `playsinline` off or a specific attribute set, the player must not hijack the scroll gesture, and picture-in-picture where the platform allows it.
7. Check the data cost: a 1080p file streamed to a phone on cellular, an audio track downloaded for a muted video, and a background loop that keeps playing when the tab is hidden.
8. Return `element | what happens | what the user expects | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the device and browser you played it on.

## Worked checks

- A hero video autoplays with sound, so every modern browser blocks it and the first frame is a black rectangle. Mute it, add a poster, and offer a play control.
- The player has custom controls with no keyboard handler, so a keyboard user can focus the video and do nothing. Use the native controls, or add handlers and focus styles.
- A recorded interview has no captions and no transcript, so a deaf user gets nothing from the main content of the page. Add a caption track and a transcript.
- On an iPhone the video takes over the screen on play because `playsinline` is missing, so the user loses the page behind it. Set `playsinline` and keep the page in view.
