"""Stitch a long question into one tall screenshot.

The review page has panes (the question on the left, the answers on the
right) that scroll on their own, between a fixed header and a fixed bottom
bar. After each scroll, the part of the screen that moved is the pane; how
far its content moved is found by matching a band of the old picture in the
new one. The new rows at the bottom are added to the pane's tall picture.

Finally the pane is put back into the screenshot at full length: the header
above it, the bottom bar below it, everything else on the page as it was.
Pure image work on RGB arrays, so it's all tested without a screen.
"""

from __future__ import annotations

import numpy as np

Box = tuple[int, int, int, int]  # x0, y0, x1, y1


def _cv2():
    import cv2  # shipped with the OCR engine

    return cv2


def _grey(img: np.ndarray) -> np.ndarray:
    return _cv2().cvtColor(np.ascontiguousarray(img), _cv2().COLOR_RGB2GRAY)


def moved_region(a: np.ndarray, b: np.ndarray, min_size: int = 40) -> Box | None:
    """Bounding box of what changed between two frames (None if nothing did)."""
    if a.shape != b.shape:
        return None
    cv2 = _cv2()
    d = cv2.absdiff(np.ascontiguousarray(a), np.ascontiguousarray(b)).max(axis=2) > 24
    rows = np.flatnonzero(d.sum(axis=1) >= 3)
    cols = np.flatnonzero(d.sum(axis=0) >= 3)
    if len(rows) == 0 or len(cols) == 0:
        return None
    x0, x1, y0, y1 = int(cols[0]), int(cols[-1]) + 1, int(rows[0]), int(rows[-1]) + 1
    if x1 - x0 < min_size or y1 - y0 < min_size:
        return None
    return x0, y0, x1, y1


def crop(img: np.ndarray, box: Box) -> np.ndarray:
    x0, y0, x1, y1 = box
    return img[y0:y1, x0:x1]


def find_shift(a: np.ndarray, b: np.ndarray, min_score: float = 0.9) -> int | None:
    """How many pixels the content moved up from pane picture a to pane picture b.

    A band with something on it (text, a figure) is taken from the lower part of
    a and looked up in b. 0 if it didn't move, None if it can't be told.
    """
    if a.shape != b.shape:
        return None
    h = a.shape[0]
    ga, gb = _grey(a), _grey(b)
    if np.array_equal(ga, gb):
        return 0
    band = max(16, min(90, h // 5))
    cv2 = _cv2()
    # bands from low to high: the lower the band, the more of the page it can follow
    for top in range(h - band - 2, -1, -max(8, band // 2)):
        tmpl = ga[top:top + band]
        if float(tmpl.std()) < 12:  # blank: can't be placed
            continue
        res = cv2.matchTemplate(gb, tmpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score < min_score:
            continue
        shift = top - loc[1]
        if shift < 0:
            continue
        # the same band must not fit equally well somewhere else (repeated lines)
        res[max(0, loc[1] - 3):loc[1] + 4] = -1
        if float(res.max()) > score - 0.02 and float(res.max()) >= min_score:
            continue
        return int(shift)
    return None


class Strip:
    """One pane's tall picture, built up scroll by scroll."""

    def __init__(self, region: Box, first: np.ndarray):
        self.region = region
        self.last = crop(first, region).copy()
        self.parts = [self.last]

    @property
    def height(self) -> int:
        return sum(p.shape[0] for p in self.parts)

    def add(self, frame: np.ndarray) -> int | None:
        """Add the next frame (after a scroll). Returns how far it moved, or None
        if that can't be told (then nothing is added)."""
        cur = crop(frame, self.region).copy()
        s = find_shift(self.last, cur)
        if s is None:
            return None
        if s > 0:
            self.parts.append(cur[cur.shape[0] - s:])
        self.last = cur
        return s

    def image(self) -> np.ndarray:
        return np.concatenate(self.parts, axis=0)


def union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def build(frames: list[np.ndarray]) -> Strip | None:
    """One pane's tall picture from the frames seen while scrolling it down.

    The pane is everything that moved at any step (a wide line further down
    counts too), so nothing at its edges is cut off.
    """
    moves = [m for a, b in zip(frames, frames[1:]) if (m := moved_region(a, b)) is not None]
    if not moves:
        return None
    strip = Strip(union(moves), frames[0])
    for f in frames[1:]:
        if strip.add(f) is None:
            break  # can't follow it from here: keep what's stitched
        # 0: something else changed (a hover), the pane didn't move: the next one may
    return strip


def compose(base: np.ndarray, strips: list[Strip]) -> np.ndarray:
    """The screenshot with each pane at its full length (header above, bar below)."""
    strips = [s for s in strips if s.height > s.region[3] - s.region[1]]
    if not strips:
        return base
    extra = max(s.height - (s.region[3] - s.region[1]) for s in strips)
    y0 = min(s.region[1] for s in strips)
    y1 = max(s.region[3] for s in strips)
    h, w = base.shape[:2]
    out = np.empty((h + extra, w, base.shape[2]), base.dtype)
    out[:y1] = base[:y1]
    out[y1:y1 + extra] = base[y1 - 1]  # the band grows: repeat its last row (background)
    out[y1 + extra:] = base[y1:]       # the bottom bar moves down
    for s in strips:
        x0, ry0, x1, ry1 = s.region
        tall = s.image()
        out[ry0:ry0 + tall.shape[0], x0:x1] = tall
        end = ry0 + tall.shape[0]
        if end < y1 + extra:  # a shorter pane: continue its own background
            out[end:y1 + extra, x0:x1] = tall[-1]
    return out
