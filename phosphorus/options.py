"""Find the answer options (the round radio buttons) and read which one is blue.

The review page draws each option as a light-grey disc with a darker rim. The
chosen option has a blue dot in it; after "Show Answer" the correct option is
marked blue too. If it's marked some other way (green, a tick, a highlighted
row), the option whose row changed when the answer was shown is used instead.
Everything here works on plain RGB arrays so it can be tested
anywhere (see tests/test_autopilot.py).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

LETTERS = "ABCDEFGH"


@dataclass
class Option:
    x: float  # centre, image pixels
    y: float
    r: float  # radius

    def box(self, pad: float = 0.0) -> tuple[int, int, int, int]:
        p = self.r * (1 + pad)
        return int(self.x - p), int(self.y - p), int(self.x + p) + 1, int(self.y + p) + 1


def _cv2():
    import cv2  # shipped with the OCR engine

    return cv2


MAX_SIDE = 1280      # search on a downscaled copy: fast, still precise enough
MATCH = 0.75         # normalised match score a disc must reach
_hint: dict[int, tuple[float, float]] = {}  # image width -> (radius, column x) last time


def _template(r: float) -> tuple[np.ndarray, np.ndarray]:
    """A radio button of radius r: white page, darker rim, light-grey fill.

    The middle is masked out, so a disc with a dot in it matches as well.
    """
    s = int(np.ceil(r * 1.35)) * 2 + 1
    c = s // 2
    yy, xx = np.mgrid[:s, :s]
    d = np.hypot(xx - c, yy - c)
    t = np.full((s, s), 250, np.uint8)
    t[d <= r + 0.5] = 170
    t[d <= r - 1.2] = 220
    return t, (d >= 0.7 * r).astype(np.uint8)


def _discs(grey: np.ndarray, radii) -> list[tuple[float, float, float, float]]:
    cv2 = _cv2()
    hits = []
    for r in radii:
        t, m = _template(r)
        if t.shape[0] >= min(grey.shape):
            continue
        res = cv2.matchTemplate(grey, t, cv2.TM_CCOEFF_NORMED, mask=m)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        ys, xs = np.nonzero(res > MATCH)
        c = t.shape[0] // 2
        hits += [(float(res[y, x]), x + c, y + c, float(r)) for y, x in zip(ys, xs)]
    hits.sort(reverse=True)
    keep: list[tuple[float, float, float, float]] = []
    for h in hits:  # non-maximum suppression
        if all((h[1] - k[1]) ** 2 + (h[2] - k[2]) ** 2 > k[3] ** 2 for k in keep):
            keep.append(h)
    return keep


def find_options(img: np.ndarray) -> list[Option]:
    """Radio buttons of the answer list, top to bottom ([] if none found).

    Discs are found by template matching, then only the biggest group lined up
    in one column with the same size is kept, so diagrams, icons and watermark
    letters don't count.
    """
    cv2 = _cv2()
    h, w = img.shape[:2]
    grey = cv2.cvtColor(np.ascontiguousarray(img), cv2.COLOR_RGB2GRAY)
    f = min(1.0, MAX_SIDE / max(h, w))
    if f < 1.0:
        grey = cv2.resize(grey, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA)
    hint = _hint.get(w)
    tries = []
    if hint:
        r, cx = hint
        near = [r * 0.93, r, r * 1.07]
        x0 = int(max(0, cx - 4 * r))
        tries.append((near, x0, int(min(grey.shape[1], cx + 4 * r))))  # same column as last time
        tries.append((near, 0, grey.shape[1]))
    tries.append((np.geomspace(6, 34, 20), 0, grey.shape[1]))
    found: list[Option] = []
    for radii, x0, x1 in tries:
        blobs = [Option((x + x0) / f, y / f, r / f)
                 for _, x, y, r in _discs(np.ascontiguousarray(grey[:, x0:x1]), radii)]
        found = _best_column(blobs)
        if found:
            _hint[w] = (found[0].r * f, found[0].x * f)
            break
    return found


def _best_column(blobs: list[Option]) -> list[Option]:
    best: list[Option] = []
    for seed in blobs:
        col = [o for o in blobs
               if abs(o.x - seed.x) <= 0.35 * seed.r and abs(o.r - seed.r) <= 0.25 * seed.r]
        col.sort(key=lambda o: o.y)
        # drop overlaps (same disc found twice) and keep evenly spaced runs
        dedup: list[Option] = []
        for o in col:
            if dedup and o.y - dedup[-1].y < 1.5 * seed.r:
                continue
            dedup.append(o)
        if len(dedup) < 2:
            continue
        gaps = np.diff([o.y for o in dedup])
        if gaps.max() > 6 * seed.r:  # too far apart to be one answer list
            dedup = _longest_run(dedup, 6 * seed.r)
        if len(dedup) > len(best) or (len(dedup) == len(best) and dedup and best
                                       and dedup[0].x > best[0].x):
            best = dedup
    return best if len(best) >= 2 else []


def _longest_run(col: list[Option], max_gap: float) -> list[Option]:
    runs, cur = [], [col[0]]
    for a, b in zip(col, col[1:]):
        if b.y - a.y > max_gap:
            runs.append(cur)
            cur = []
        cur.append(b)
    runs.append(cur)
    return max(runs, key=len)


def blueness(img: np.ndarray, opt: Option) -> float:
    """How blue the inside of a radio button is: 0 (grey) .. ~1 (solid blue)."""
    h, w = img.shape[:2]
    x0, y0, x1, y1 = opt.box(-0.25)  # inside the rim only
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    a = img[y0:y1, x0:x1].astype(np.float32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    blue = np.clip(b - (r + g) / 2.0, 0, None)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    inside = (xx - opt.x) ** 2 + (yy - opt.y) ** 2 <= (opt.r * 0.75) ** 2
    if not inside.any():
        return 0.0
    return float(blue[inside].mean() / 120.0)


SELECTED = 0.12  # a chosen option's dot scores ~0.3-0.5, a plain disc ~0


def selected(img: np.ndarray, opts: list[Option]) -> int | None:
    """Index of the option with the blue dot (the answer that was picked)."""
    scores = [blueness(img, o) for o in opts]
    if not scores:
        return None
    i = int(np.argmax(scores))
    if scores[i] < SELECTED:
        return None
    others = sorted(scores)[-2] if len(scores) > 1 else 0.0
    return i if scores[i] > 2 * others + 0.03 else None


def letter(i: int | None) -> str:
    return LETTERS[i] if i is not None and 0 <= i < len(LETTERS) else ""


FAINT = 0.05  # the lightest blue that still counts as "marked"


def pick_correct(after: list[float], mine: int | None,
                 before: list[float] | None = None) -> int | None:
    """Which option did "Show Answer" mark? (None if it can't be told apart.)

    ``after``/``before`` are blueness scores per option after and before the
    click; ``mine`` is the (wrong) answer that was picked, which can't be it.
    The option that turned blue wins, even if the picked one stays blue too.
    """
    n = len(after)
    if before is not None and len(before) != n:
        before = None
    gain = [a - (before[i] if before else 0.0) for i, a in enumerate(after)]
    cands = [i for i in range(n) if i != mine and after[i] >= FAINT]
    if not cands:
        return None
    key = (lambda i: gain[i]) if before else (lambda i: after[i])
    cands.sort(key=key, reverse=True)
    if len(cands) > 1 and key(cands[1]) > 0.7 * key(cands[0]):
        return None  # two look marked: don't guess
    if before and gain[cands[0]] < FAINT / 2:
        return None  # nothing new turned blue
    return cands[0]


def split_shown(after: list[float], mine: int | None) -> tuple[int | None, int | None]:
    """(mine, correct) from a page where the answer is already showing (no "before").

    If the picked one can't be told on its own, two marks where one is clearly
    stronger are read as: strong = picked, faint = correct.
    """
    if mine is not None:
        return mine, pick_correct(after, mine)
    marked = sorted((i for i, s in enumerate(after) if s >= FAINT),
                    key=lambda i: after[i], reverse=True)
    if len(marked) == 2 and after[marked[0]] > 1.3 * after[marked[1]]:
        return marked[0], marked[1]
    return None, None


def row_change(before: np.ndarray, after: np.ndarray, opts: list[Option]) -> list[float]:
    """Share of pixels that changed along each option's row (disc + text), 0..1."""
    h, w = after.shape[:2]
    if before.shape != after.shape:
        return [0.0] * len(opts)
    ys = [o.y for o in opts]
    spacing = min(np.diff(ys)) if len(ys) > 1 else 4 * opts[0].r if opts else 0
    out = []
    for o in opts:
        half = min(1.2 * o.r, 0.45 * spacing)
        x0, x1 = int(max(0, o.x - 1.5 * o.r)), int(min(w, o.x + 30 * o.r))
        y0, y1 = int(max(0, o.y - half)), int(min(h, o.y + half))
        if x1 <= x0 or y1 <= y0:
            out.append(0.0)
            continue
        d = np.abs(after[y0:y1, x0:x1].astype(np.int16)
                   - before[y0:y1, x0:x1].astype(np.int16)).max(axis=2)
        out.append(float(np.count_nonzero(d > 24)) / d.size)
    return out


ROW_MIN = 0.004  # a faint dot alone changes ~1% of its row


def pick_changed(change: list[float], mine: int | None) -> int | None:
    """The one option (not the picked one) whose row clearly changed the most."""
    cands = sorted((i for i, c in enumerate(change) if i != mine and c >= ROW_MIN),
                   key=lambda i: change[i], reverse=True)
    if not cands:
        return None
    if len(cands) > 1 and change[cands[1]] > 0.5 * change[cands[0]]:
        return None  # several rows changed: don't guess
    return cands[0]


def same_layout(a: list[Option], b: list[Option]) -> bool:
    return len(a) == len(b) and all(abs(p.x - q.x) < p.r * 0.5 and abs(p.y - q.y) < p.r * 0.5
                                    for p, q in zip(a, b))


def estimate_shift(a: np.ndarray, b: np.ndarray, opts: list[Option]) -> float | None:
    """How many pixels the answer list moved up between frames a and b (scrolling).

    The strip around the last visible option (its disc plus its text) is looked
    up in the new frame. None if it can't be found reliably.
    """
    if not opts:
        return None
    cv2 = _cv2()
    h, w = a.shape[:2]
    last, r = opts[-1], opts[-1].r
    x0, x1 = int(max(0, last.x - 2 * r)), int(min(w, last.x + 30 * r))
    y0, y1 = int(max(0, last.y - 1.4 * r)), int(min(h, last.y + 1.4 * r))
    if x1 - x0 < 4 * r or y1 - y0 < 2 * r:
        return None
    ga = cv2.cvtColor(np.ascontiguousarray(a[:, x0:x1]), cv2.COLOR_RGB2GRAY)
    gb = cv2.cvtColor(np.ascontiguousarray(b[:, x0:x1]), cv2.COLOR_RGB2GRAY)
    tmpl = ga[y0:y1]
    if float(tmpl.std()) < 2.0:
        return None
    res = cv2.matchTemplate(gb, tmpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(res)
    if score < 0.6:
        return None
    return float(y0 - loc[1])
