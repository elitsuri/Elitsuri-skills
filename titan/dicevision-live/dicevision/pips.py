"""Pip counting: read the upward face of a stopped (or slow) die.

Strategy: take the die bounding box, threshold it into die-body vs pip
pixels (pips are the minority class inside the box), then count connected
components of pip pixels with a flood fill, discarding specks and blobs
that touch the box border (those are background, not pips).
"""
from __future__ import annotations

from .frames import Frame, MotionRegion


def _components(mask: list[bytearray], w: int, h: int) -> list[dict]:
    seen = [bytearray(w) for _ in range(h)]
    comps = []
    for sy in range(h):
        for sx in range(w):
            if not mask[sy][sx] or seen[sy][sx]:
                continue
            stack = [(sx, sy)]
            seen[sy][sx] = 1
            size = 0
            touches_border = False
            min_x = max_x = sx
            min_y = max_y = sy
            while stack:
                x, y = stack.pop()
                size += 1
                if x == 0 or y == 0 or x == w - 1 or y == h - 1:
                    touches_border = True
                min_x = min(min_x, x); max_x = max(max_x, x)
                min_y = min(min_y, y); max_y = max(max_y, y)
                for nx, ny in ((x+1, y), (x-1, y), (x, y+1), (x, y-1)):
                    if 0 <= nx < w and 0 <= ny < h and mask[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = 1
                        stack.append((nx, ny))
            comps.append({
                "size": size, "touches_border": touches_border,
                "bbox": (min_x, min_y, max_x, max_y),
            })
    return comps


def count_pips(frame: Frame, region: MotionRegion,
               min_pip_area: int = 3, max_pip_fraction: float = 0.35) -> int | None:
    """Count pips inside the die region. Returns 1-6, or None if unreadable."""
    # Inset the box a little so the die edge / shadow is excluded.
    inset_x = max(1, region.width // 12)
    inset_y = max(1, region.height // 12)
    x0, x1 = region.x_min + inset_x, region.x_max - inset_x
    y0, y1 = region.y_min + inset_y, region.y_max - inset_y
    w, h = x1 - x0 + 1, y1 - y0 + 1
    if w < 8 or h < 8:
        return None

    values = [frame.at(x0 + x, y0 + y) for y in range(h) for x in range(w)]
    lo, hi = min(values), max(values)
    if hi - lo < 40:  # not enough contrast to separate pips from body
        return None
    threshold = (lo + hi) / 2.0
    dark = [bytearray(1 if frame.at(x0 + x, y0 + y) < threshold else 0
                      for x in range(w)) for y in range(h)]
    dark_count = sum(sum(row) for row in dark)
    # Pips are the minority class. If dark pixels dominate, the die is dark
    # with light pips: invert the mask.
    if dark_count > (w * h) / 2:
        mask = [bytearray(0 if v else 1 for v in row) for row in dark]
    else:
        mask = dark

    box_area = w * h
    pips = []
    for comp in _components(mask, w, h):
        if comp["touches_border"]:
            continue
        if comp["size"] < min_pip_area:
            continue
        if comp["size"] > box_area * max_pip_fraction:
            continue
        pips.append(comp)
    if not pips:
        return None
    # Discard blobs far smaller than the median pip (noise / print artifacts).
    sizes = sorted(c["size"] for c in pips)
    median = sizes[len(sizes) // 2]
    pips = [c for c in pips if c["size"] >= max(min_pip_area, median * 0.35)]
    count = len(pips)
    return count if 1 <= count <= 6 else None
