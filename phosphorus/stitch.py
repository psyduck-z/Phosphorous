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


def scrollbars(img: np.ndarray) -> list[Box]:
    """Scroll bar thumbs on screen: a pane with more below it than fits.

    A thumb is a narrow, tall, solid bar: two long vertical edges a few pixels
    apart with one plain colour between them. It's only drawn when the pane's
    content is taller than the pane (no bar, nothing to scroll), so a question
    that fits is never scrolled. It runs in a clear lane (its track) a good part
    of the screen tall, and it's on its own: text strokes are too short, the
    page's margins too wide, a bar chart's bars stand side by side on an axis.
    """
    h, w = img.shape[:2]
    if h < 60 or w < 60:
        return []
    if h > 1600:  # 4K: half size is plenty (a thumb is still several pixels wide) and 4x quicker
        return [(x0 * 2, y0 * 2, x1 * 2, y1 * 2) for x0, y0, x1, y1 in scrollbars(img[::2, ::2])]
    cv2 = _cv2()
    s = max(0.5, h / 1080)
    min_len = int(40 * s)  # shorter than that: text strokes (a real thumb is a good part of its pane)
    wmin, wmax = 2, int(30 * s)  # Windows 11's idle thumb is a 2-3 px line in its track
    d = cv2.absdiff(np.ascontiguousarray(img[:, 1:]), np.ascontiguousarray(img[:, :-1]))
    d = np.maximum(np.maximum(d[..., 0], d[..., 1]), d[..., 2])
    edge = (d > 18).view(np.uint8)  # colour jump between x and x+1
    # bridge small gaps (a watermark's letters crossing the edge), then keep only
    # vertical edges at least min_len long
    gap = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, int(8 * s)) | 1))
    edge = cv2.erode(cv2.dilate(edge, gap), gap)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, min_len))
    long = cv2.dilate(cv2.erode(edge, k), k)
    lines = []  # (x, y0, y1) of straight vertical edges, column by column (a thumb's
    for x in np.flatnonzero(long.any(axis=0)):  # side can touch a pane's border line)
        col = np.concatenate(([0], long[:, x], [0])).astype(np.int8)
        d = np.diff(col)
        for y0, y1 in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            if y1 - y0 >= min_len:
                lines.append((int(x), int(y0), int(y1)))
    lines.sort()
    found: list[Box] = []
    for i, (xa, ya0, ya1) in enumerate(lines):
        for xb, yb0, yb1 in lines[i + 1:]:
            if xb - xa > wmax:
                break
            if xb - xa < wmin:
                continue
            y0, y1 = max(ya0, yb0), min(ya1, yb1)
            if y1 - y0 < min_len or y1 - y0 < 0.8 * min(ya1 - ya0, yb1 - yb0):
                continue  # the two sides of one bar start and end together (one side may
                # run on along a pane's border line)
            if y1 - y0 > 0.7 * h:
                continue  # as tall as the screen: a window or page edge, not a thumb in a pane
            thin = xb - xa < max(4, round(3 * s))
            if thin:  # a thin thumb: the same track colour on both sides of it
                left = img[y0 + 2:y1 - 2, xa].astype(np.int16)
                right = img[y0 + 2:y1 - 2, xb + 1].astype(np.int16) if xb + 1 < w else left
                if np.abs(np.median(left, axis=0) - np.median(right, axis=0)).max() > 12:
                    continue
                inner = img[y0 + 2:y1 - 2, xa + 1:xb + 1].reshape(-1, 3)
            else:  # not the (smoothed) edges
                inner = img[y0 + 2:y1 - 2, xa + 2:xb].reshape(-1, 3)
            if inner.size == 0:
                continue
            colour = np.median(inner, axis=0)
            if np.mean(np.abs(inner.astype(np.int16) - colour).max(axis=1) <= 12) < 0.85:
                continue  # things drawn inside (a faint watermark over it is fine): not a bar
            r = (xb - xa) // 2 + 3  # past its rounded (shaded) ends
            c0, c1 = (xa + 1, xb + 1) if thin else (xa + 2, xb)
            ends = [img[y, c0:c1].reshape(-1, 3) for y in (y0 - r, y1 + r - 1) if 0 <= y < h]
            if any(e.std(axis=0).max() <= 8 and np.abs(e.mean(axis=0) - colour).max() < 18
                   for e in ends):
                continue  # runs on into the same plain colour: part of something bigger
            box = (xa + 1, y0, xb + 1, y1)
            if not any(_overlaps(box, b) for b in found):
                found.append(box)
    # a bar chart's bars stand side by side; a pane has one scroll bar
    near = int(80 * s)
    alone = [b for b in found
             if not any(o is not b and abs(o[0] - b[0]) < near and o[1] < b[3] and b[1] < o[3]
                        and (o[2] <= b[0] or b[2] <= o[0])  # another bar beside it
                        and o[2] - o[0] >= max(6, 5 * s)  # (not a sliver of background)
                        for o in found)]
    # one thumb per track: pieces stacked in one column are a broken line (a divider)
    alone = [b for b in alone
             if not any(o is not b and o[0] < b[2] and b[0] < o[2] for o in found)]
    out = []
    for b in alone:
        lane = _lane(img, b)
        thin = b[2] - b[0] < max(4, round(3 * s))
        if lane < (0.5 if thin else 0.4) * h or b[3] - b[1] < lane / 8:
            continue  # no clear track above/below it (a stroke, a chart's bar), or tiny
        out.append(b)  # for its track (a question 8 panes long: no such thing)
    return out


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _clear_rows(img: np.ndarray, bar: Box, ys) -> int:
    """How many rows (in order ys) of the bar's lane are plain track: the same as
    the first one, give or take a faint watermark."""
    x0, _, x1, _ = bar
    lane = img[:, x0 + 1:max(x0 + 2, x1 - 1)].astype(np.int16)
    ref = None
    n = 0
    for y in ys:
        row = lane[y]
        if ref is None:
            ref = np.median(row, axis=0)
        if np.abs(row - ref).max() > 30:
            break
        n += 1
    return n


def _lane(img: np.ndarray, bar: Box) -> int:
    """Length of the clear lane the bar runs in: track above + the bar + track below."""
    x0, y0, x1, y1 = bar
    h = img.shape[0]
    r = (x1 - x0) // 2 + 3  # off the bar's rounded (shaded) ends
    return (_clear_rows(img, bar, range(y0 - r, -1, -1)) + (y1 - y0)
            + _clear_rows(img, bar, range(y1 + r, h)))


def thumb_at_top(img: np.ndarray, bar: Box) -> bool:
    """Is the pane scrolled to the top? (little or no track above the thumb)"""
    s = max(0.5, img.shape[0] / 1080)
    r = (bar[2] - bar[0]) // 2 + 3
    return _clear_rows(img, bar, range(bar[1] - r, -1, -1)) <= 25 * s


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


def build(frames: list[np.ndarray], keep_left_of: int | None = None) -> Strip | None:
    """One pane's tall picture from the frames seen while scrolling it down.

    The pane is everything that moved at any step (a wide line further down
    counts too), so nothing at its edges is cut off. ``keep_left_of``: where
    the pane's scroll bar is; its thumb moves too, but isn't part of the picture.
    """
    moves = [m for a, b in zip(frames, frames[1:]) if (m := moved_region(a, b)) is not None]
    if not moves:
        return None
    x0, y0, x1, y1 = union(moves)
    if keep_left_of is not None and x0 < keep_left_of < x1:
        x1 = keep_left_of
    strip = Strip((x0, y0, x1, y1), frames[0])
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
