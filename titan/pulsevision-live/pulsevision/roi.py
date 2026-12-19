"""Face / skin region-of-interest detection on raw RGB frames.

No OpenCV, no model files: a classic skin-tone heuristic finds skin-like
pixels, their bounding box approximates the face, and the forehead band
(top of the box, horizontally centred) is the measurement region — it is
usually bare skin with strong blood flow and little facial movement.
Cheeks are the fallback when the forehead band has too few skin pixels.
"""
from __future__ import annotations


def is_skin(r: int, g: int, b: int) -> bool:
    """Skin-tone heuristic (works across a range of skin tones/lighting)."""
    if r < 60 or g < 25 or b < 12:
        return False
    if r <= g or r <= b:
        return False
    if max(r, g, b) - min(r, g, b) < 12:
        return False
    if abs(r - g) < 10:
        return False
    # Reject strongly saturated non-skin colours (e.g. red objects).
    if r > 200 and g < 90:
        return False
    return True


def analyze_frame(width: int, height: int, rgb: bytes) -> dict:
    """Return ROI mean green/red/blue, face box and skin coverage.

    rgb is packed 8-bit RGB, len == width*height*3.
    """
    expected = width * height * 3
    if width <= 0 or height <= 0 or len(rgb) < expected:
        return {"ok": False, "reason": "bad frame size"}
    skin = bytearray(width * height)
    min_x, min_y = width, height
    max_x = max_y = -1
    skin_count = 0
    for y in range(height):
        row = y * width
        for x in range(width):
            i = (row + x) * 3
            if is_skin(rgb[i], rgb[i + 1], rgb[i + 2]):
                skin[row + x] = 1
                skin_count += 1
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    coverage = skin_count / (width * height)
    if skin_count < 80 or coverage < 0.02 or max_x < 0:
        return {"ok": False, "reason": "no face found",
                "skin_coverage": round(coverage, 3)}
    box_w = max_x - min_x + 1
    box_h = max_y - min_y + 1
    if box_w < width * 0.12 or box_h < height * 0.15:
        return {"ok": False, "reason": "face too small",
                "skin_coverage": round(coverage, 3)}

    def roi_mean(x0, x1, y0, y1):
        sr = sg = sb = count = 0
        for y in range(max(0, y0), min(height, y1)):
            row = y * width
            for x in range(max(0, x0), min(width, x1)):
                if skin[row + x]:
                    i = (row + x) * 3
                    sr += rgb[i]
                    sg += rgb[i + 1]
                    sb += rgb[i + 2]
                    count += 1
        if count == 0:
            return None
        return sr / count, sg / count, sb / count, count

    # Forehead: upper band of the face box, horizontally centred.
    fx0 = min_x + int(box_w * 0.30)
    fx1 = min_x + int(box_w * 0.70)
    fy0 = min_y + int(box_h * 0.08)
    fy1 = min_y + int(box_h * 0.30)
    roi = roi_mean(fx0, fx1, fy0, fy1)
    region = "forehead"
    if roi is None or roi[3] < 40:
        # Cheeks: middle band, two side areas combined.
        cy0 = min_y + int(box_h * 0.45)
        cy1 = min_y + int(box_h * 0.70)
        left = roi_mean(min_x + int(box_w * 0.10),
                        min_x + int(box_w * 0.35), cy0, cy1)
        right = roi_mean(min_x + int(box_w * 0.65),
                         min_x + int(box_w * 0.90), cy0, cy1)
        parts = [p for p in (left, right) if p]
        if not parts:
            return {"ok": False, "reason": "no clean skin region",
                    "skin_coverage": round(coverage, 3)}
        total = sum(p[3] for p in parts)
        roi = tuple(sum(p[k] * p[3] for p in parts) / total
                    for k in range(3)) + (total,)
        region = "cheeks"
    return {
        "ok": True,
        "region": region,
        "mean_r": round(roi[0], 2),
        "mean_g": round(roi[1], 2),
        "mean_b": round(roi[2], 2),
        "roi_pixels": roi[3],
        "face_box": [min_x, min_y, max_x, max_y],
        "skin_coverage": round(coverage, 3),
    }


def frame_motion(prev_rgb: bytes | None, rgb: bytes) -> float:
    """Mean absolute green-channel change vs the previous frame (0-255)."""
    if not prev_rgb or len(prev_rgb) != len(rgb) or not rgb:
        return 0.0
    total = 0
    count = 0
    step = 3 * 7  # sample every 7th pixel: fast and representative
    for i in range(1, len(rgb), step):
        total += abs(rgb[i] - prev_rgb[i])
        count += 1
    return total / count if count else 0.0
