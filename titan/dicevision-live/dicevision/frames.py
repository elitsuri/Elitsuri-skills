"""Frame primitives: grayscale frames, differencing, motion region extraction.

Frames are plain bytes, row-major, one byte per pixel (0-255 grayscale).
The phone page downscales camera video to a small grayscale raster before
sending, so the whole pipeline runs in pure Python with no dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    pixels: bytes
    timestamp: float = 0.0

    def __post_init__(self):
        if len(self.pixels) != self.width * self.height:
            raise ValueError(
                f"pixel buffer {len(self.pixels)} != {self.width}x{self.height}"
            )

    def at(self, x: int, y: int) -> int:
        return self.pixels[y * self.width + x]

    @classmethod
    def blank(cls, width: int, height: int, value: int = 0, timestamp: float = 0.0):
        return cls(width, height, bytes([value]) * (width * height), timestamp)


@dataclass(frozen=True)
class MotionRegion:
    """Bounding box + centroid of pixels that changed between two frames."""
    x_min: int
    y_min: int
    x_max: int
    y_max: int
    centroid_x: float
    centroid_y: float
    changed_pixels: int
    mean_intensity: float

    @property
    def width(self) -> int:
        return self.x_max - self.x_min + 1

    @property
    def height(self) -> int:
        return self.y_max - self.y_min + 1

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x_min + self.x_max) / 2.0, (self.y_min + self.y_max) / 2.0)


def motion_region(prev: Frame, curr: Frame, threshold: int = 28,
                  min_changed: int = 12) -> MotionRegion | None:
    """Locate the moving object by absolute frame differencing.

    Returns None when too few pixels changed (scene is still).
    """
    if (prev.width, prev.height) != (curr.width, curr.height):
        raise ValueError("frame size mismatch")
    w, h = curr.width, curr.height
    a, b = prev.pixels, curr.pixels
    x_min, y_min, x_max, y_max = w, h, -1, -1
    sum_x = sum_y = 0
    changed = 0
    intensity_sum = 0
    for y in range(h):
        row = y * w
        for x in range(w):
            i = row + x
            if abs(b[i] - a[i]) > threshold:
                changed += 1
                sum_x += x
                sum_y += y
                intensity_sum += b[i]
                if x < x_min:
                    x_min = x
                if x > x_max:
                    x_max = x
                if y < y_min:
                    y_min = y
                if y > y_max:
                    y_max = y
    if changed < min_changed:
        return None
    return MotionRegion(
        x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max,
        centroid_x=sum_x / changed, centroid_y=sum_y / changed,
        changed_pixels=changed, mean_intensity=intensity_sum / changed,
    )


def bright_region(frame: Frame, threshold: int = 150,
                  min_pixels: int = 40) -> MotionRegion | None:
    """Locate the brightest blob (the die body) in a single frame.

    Used to find the die when it has stopped moving and frame differencing
    no longer sees it. Assumes a light die on a darker surface; see
    pips.count_pips for the inverted (dark die) case.
    """
    w, h = frame.width, frame.height
    p = frame.pixels
    x_min, y_min, x_max, y_max = w, h, -1, -1
    sum_x = sum_y = 0
    count = 0
    intensity_sum = 0
    for y in range(h):
        row = y * w
        for x in range(w):
            v = p[row + x]
            if v > threshold:
                count += 1
                sum_x += x
                sum_y += y
                intensity_sum += v
                if x < x_min:
                    x_min = x
                if x > x_max:
                    x_max = x
                if y < y_min:
                    y_min = y
                if y > y_max:
                    y_max = y
    if count < min_pixels or count > 0.6 * w * h:
        # Too little, or the whole scene is bright (white table / exposure
        # blowout): the die cannot be localized, report unreadable.
        return None
    return MotionRegion(
        x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max,
        centroid_x=sum_x / count, centroid_y=sum_y / count,
        changed_pixels=count, mean_intensity=intensity_sum / count,
    )
