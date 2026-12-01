"""Screen understanding for Phosphorus.

Runs a local OCR model (PP-OCRv4 via ONNX Runtime, bundled with
``rapidocr_onnxruntime``) over an image and looks for the two things that
identify a CBT review screen:

* the result tag  ``My Answer : CORRECT`` / ``My Answer : INCORRECT``
* the header      ``Question 16 of 35`` (cross-checked with ``Review Sequence 16``)

A screen only counts as a hit when the tag is present AND a question number
can be read. Everything here is platform independent so it can be evaluated
on any OS (see ``tools/evaluate.py``).
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field

import numpy as np

# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #

Box = tuple[int, int, int, int]  # x0, y0, x1, y1

log = logging.getLogger(__name__)


@dataclass
class OcrItem:
    text: str
    conf: float
    box: Box

    @property
    def h(self) -> int:
        return self.box[3] - self.box[1]

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2


@dataclass
class Line:
    items: list[OcrItem] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(i.text for i in sorted(self.items, key=lambda i: i.box[0]))

    @property
    def compact(self) -> str:
        return compact(self.text)

    @property
    def pieces(self) -> str:
        """Like compact, but with the OCR pieces kept apart ("|"), so numbers from
        two pieces can't run together ("sequence27" + "27of35")."""
        return "|".join(compact(i.text) for i in sorted(self.items, key=lambda i: i.box[0]))

    def variants(self) -> list[str]:
        return [self.compact] if len(self.items) == 1 else [self.compact, self.pieces]

    @property
    def conf(self) -> float:
        return min(i.conf for i in self.items)

    @property
    def box(self) -> Box:
        return union([i.box for i in self.items])


@dataclass
class Detection:
    question: int
    total: int | None
    status: str  # canonical upper-case, e.g. "INCORRECT"; "" if no tag on screen
    confidence: float
    tag_box: Box | None
    question_box: Box | None

    def rois(self, width: int, height: int) -> list[Box]:
        """Small padded regions around each anchor, clipped to the image.

        Re-reading only these (instead of the whole screen) is the fast path
        while the review page stays in the same place.
        """
        out: list[Box] = []
        for b in (self.tag_box, self.question_box):
            if b is None:
                continue
            w, h = b[2] - b[0], b[3] - b[1]
            px, py = max(60, int(w * 0.6)), max(40, h * 2)
            out.append((max(0, b[0] - px), max(0, b[1] - py),
                        min(width, b[2] + px), min(height, b[3] + py)))
        return out

    def key(self) -> tuple[int, str]:
        return (self.question, self.status)


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #

def compact(s: str) -> str:
    """Lower-case, unify look-alike punctuation, drop whitespace."""
    s = s.lower()
    s = s.replace("：", ":").replace("﹕", ":").replace("∶", ":")
    return re.sub(r"\s+", "", s)


def union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


STATUS_WORDS = {
    "incorrect": "INCORRECT",
    "correct": "CORRECT",
    "notanswered": "NOT ANSWERED",
    "unanswered": "UNANSWERED",
}

# "My Answer : INCORRECT"  (OCR commonly yields "MyAnsWer:INCORRECT")
# Either the "my" prefix or the colon must be there, so "Show Answer" + a
# stray "correct" word elsewhere on the line cannot fire.
_STATUS_ALT = "incorrect|correct|notanswered|unanswered"
TAG_RE = re.compile(
    rf"(?:my[a-z]?answ?[e3]r[:;.,|!]*|answ?[e3]r[:;.,|!]+)({_STATUS_ALT})(?![a-z])"
)
QUESTION_RE = re.compile(r"(?<!\d)(\d{1,3})of(\d{1,3})(?!\d)")
SEQUENCE_RE = re.compile(r"sequence(\d{1,3})(?!\d)")
SEQ_TEXT_RE = re.compile(r"(review)?sequence\d{1,3}")
QUESTION_WORD_RE = re.compile(r"(ques|uest|stion|tion|ion|on)")


def group_lines(items: list[OcrItem]) -> list[Line]:
    """Join OCR boxes that sit on the same text row and are close together."""
    n = len(items)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        a = items[i]
        for j in range(i + 1, n):
            b = items[j]
            h = max(a.h, b.h, 1)
            if abs(a.cy - b.cy) > 0.5 * h:
                continue
            gap = max(a.box[0], b.box[0]) - min(a.box[2], b.box[2])
            if gap <= 2.5 * h:
                parent[find(i)] = find(j)

    groups: dict[int, Line] = {}
    for i in range(n):
        groups.setdefault(find(i), Line()).items.append(items[i])
    return list(groups.values())


# --------------------------------------------------------------------------- #
# Parsing (pure, unit-testable)
# --------------------------------------------------------------------------- #

def parse(items: list[OcrItem], statuses: set[str] | None = None,
          min_conf: float = 0.5, require_tag: bool = True) -> Detection | None:
    """Turn raw OCR items into a Detection, or None if this is not a hit.

    ``require_tag=False`` (manual Ctrl+F3 capture): only the question number is
    needed; the CORRECT/INCORRECT tag is reported if visible but optional.
    """
    statuses = statuses or {"CORRECT", "INCORRECT"}
    if not require_tag:
        statuses = set(STATUS_WORDS.values())
    items = [i for i in items if i.conf >= min_conf and i.text.strip()]
    if not items:
        return None
    lines = group_lines(items)

    # ---- result tag -------------------------------------------------------
    tag: tuple[float, Line, str] | None = None
    for line in lines:
        # the whole row, and each OCR piece on its own: a word right after the tag
        # ("INCORRECT Flag") would otherwise run into it. Not the pieces joined with
        # "|": that would let "Show Answer" + "Correct" pass as a tag.
        texts = [line.compact] + ([compact(i.text) for i in line.items] if len(line.items) > 1
                                  else [])
        m = next(filter(None, (TAG_RE.search(t) for t in texts)), None)
        if not m:
            continue
        status = STATUS_WORDS[m.group(1)]
        if status not in statuses:
            continue
        if tag is None or line.conf > tag[0]:
            tag = (line.conf, line, status)
    if tag is None:
        if require_tag:
            return None
        tag_conf, status, tag_box = 1.0, "", None
    else:
        tag_conf, tag_line, status = tag
        tag_box = tag_line.box

    # ---- "Review Sequence N" (secondary evidence) -------------------------
    sequences: list[int] = []
    for line in lines:
        found = [SEQUENCE_RE.findall(v) for v in line.variants()]
        # same count: the pieces win ("Sequence 27" + "2" is 27, not 272)
        sequences += [int(x) for x in max(reversed(found), key=len)]

    # ---- "Question N of M" ------------------------------------------------
    best: tuple[float, int, int | None, Line] | None = None
    for line, c in ((ln, v) for ln in lines for v in ln.variants()):
        for m in QUESTION_RE.finditer(c):
            q, tot = int(m.group(1)), int(m.group(2))
            if q < 1:
                continue
            score = line.conf
            near_word = bool(QUESTION_WORD_RE.search(c[max(0, m.start() - 10): m.start()]))
            if near_word:
                score += 2.0
            if tot < q:
                # Total partly hidden (cursor/overlay): "35 of 3". Only trust it
                # when the word "Question" sits right before the number.
                if not near_word:
                    continue
                tot = None
                score -= 0.5
            if q in sequences:
                score += 2.0
            a = c.rfind("|", 0, m.start()) + 1
            b = c.find("|", m.end())
            # long sentence: "fall by 2 of 3 parts..." ("Review Sequence 11" beside it doesn't count)
            if len(SEQ_TEXT_RE.sub("", c[a:b if b >= 0 else len(c)])) > 24:
                score -= 3.0
            if m.start() >= 2 and c[m.start() - 1] == "|" and c[m.start() - 2].isdigit():
                score -= 2.0  # the number may be cut in two ("Question 1" | "1 of 35")
            if tag_box and line.box[1] < tag_box[1]:  # header sits above the tag
                score += 0.5
            if best is None or score > best[0]:
                best = (score, q, tot, line)

    if best is not None and best[0] >= 1.0:
        _, q, tot, qline = best
        return Detection(q, tot, status, min(tag_conf, qline.conf), tag_box, qline.box)

    if sequences:  # header unreadable but "Review Sequence N" is
        seq_line = next(ln for ln in lines if any(SEQUENCE_RE.search(v) for v in ln.variants()))
        return Detection(sequences[0], None, status, min(tag_conf, seq_line.conf),
                         tag_box, seq_line.box)
    return None


# --------------------------------------------------------------------------- #
# OCR engine
# --------------------------------------------------------------------------- #

class Detector:
    """Thread-safe wrapper around the local OCR model."""

    def __init__(self, det_limit_side_len: int = 2048, statuses: set[str] | None = None,
                 min_conf: float = 0.5):
        self._limit = det_limit_side_len
        self._engine = None
        self._lock = threading.Lock()
        self.statuses = statuses or {"CORRECT", "INCORRECT"}
        self.min_conf = min_conf

    def _get_engine(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR(det_limit_type="max", det_limit_side_len=self._limit,
                                    use_cls=False)
        return self._engine

    def warm_up(self) -> None:
        with self._lock:
            self._get_engine()

    def ocr(self, img: np.ndarray) -> list[OcrItem]:
        """All the text in img (HxWx3 RGB uint8)."""
        try:
            crops, rects = self._boxes(img)
            return [OcrItem(t, c, r) for r, (t, c) in zip(rects, self._rec(crops) if crops else [])
                    if c >= 0.5]
        except Exception:  # OCR engine internals changed: its own way
            log.exception("Quick read failed; reading the plain way")
        with self._lock:
            result, _ = self._get_engine()(img, use_cls=False)
        items: list[OcrItem] = []
        for pts, text, conf in result or []:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            items.append(OcrItem(str(text), float(conf),
                                 (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))))
        return items

    def detect(self, img: np.ndarray, regions: list[Box] | None = None,
               require_tag: bool = True, hint: list[Box] | None = None) -> Detection | None:
        """Detect on the whole image, or only inside ``regions`` (image coords).

        ``hint``: where the header and tag were last time. In ``regions`` only text
        right there is read; on the whole image, text near them is read first, then the rest from the top down, and it
        stops as soon as the review header is read - most of the page's text is
        never read at all.
        """
        if not regions:
            try:
                return self._detect_progressive(img, require_tag, hint)
            except Exception:  # OCR engine internals changed: read everything
                log.exception("Quick full-screen read failed; reading everything")
                return parse(self.ocr(img), self.statuses, self.min_conf, require_tag)
        try:
            return self._detect_regions(img, regions, require_tag, hint)
        except Exception:
            log.exception("Quick region read failed; reading the regions whole")
        items: list[OcrItem] = []
        for x0, y0, x1, y1 in regions:
            crop = np.ascontiguousarray(img[y0:y1, x0:x1])
            if crop.size == 0:
                continue
            for it in self.ocr(crop):
                b = it.box
                items.append(OcrItem(it.text, it.conf, (b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0)))
        return parse(items, self.statuses, self.min_conf, require_tag)

    DET_SIDE = 1280  # where text is looked for in a whole-screen read (then read at full size)
    BATCH = 6  # text boxes read per step (the recogniser's own batch size)
    REGION_LIMIT = 6  # text boxes read in the small regions before giving up on them (one batch)

    def _boxes(self, img: np.ndarray, side: int | None = None):
        """Where the text is (no reading yet): crops ready to read, and their boxes.
        ``side``: look on a copy this big (fast), crops are still taken full size."""
        with self._lock:
            eng = self._get_engine()
            h, w = img.shape[:2]
            f = min(1.0, side / max(h, w)) if side else 1.0
            small = img if f >= 1.0 else _resize(img, f)
            pre, rh, rw = eng.preprocess(small)
            record = {"preprocess": {"ratio_h": rh / f, "ratio_w": rw / f}}
            pre, record = eng.maybe_add_letterbox(pre, record)
            boxes, _ = eng.auto_text_det(pre)
            if boxes is None:
                return [], []
            pts = eng._get_origin_points(boxes, record, h, w)
            crops = eng.get_crop_img_list(img, [p.astype(np.float32) for p in pts])
        rects = [(int(p[:, 0].min()), int(p[:, 1].min()), int(p[:, 0].max()), int(p[:, 1].max()))
                 for p in pts]
        return crops, rects

    def _read_until(self, crops, rects, order, require_tag: bool,
                    limit: int | None = None, first: tuple[int, ...] = ()) -> Detection | None:
        """Read the boxes in this order, a few at a time, until the page is recognised.

        ``first``: how many to read in each of the first steps (the boxes right
        where the header and tag were: usually all that's needed)."""
        order = order[:limit] if limit else order
        items: list[OcrItem] = []
        steps, k = [], 0
        for n in first:
            steps.append(order[k:k + n])
            k += n
        rest = order[k:]
        steps += [rest[k:k + self.BATCH] for k in range(0, len(rest), self.BATCH)]
        for idx in steps:
            if not idx:
                continue
            for i, r in zip(idx, self._rec([crops[i] for i in idx])):
                items.append(OcrItem(str(r[0]), float(r[1]), rects[i]))
            det = parse(items, self.statuses, self.min_conf, require_tag)
            if det is not None:
                return det
        return None

    REC_RATIO = 320 / 48  # the recogniser's narrowest input (width / height)

    def _rec(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        """Read these text crops. The recogniser pads every crop in a call to the
        widest one, so one long sentence would make short labels as slow as it:
        crops of very different widths are read in separate calls."""
        eng = self._get_engine()
        ratio = [max(self.REC_RATIO, c.shape[1] / max(1, c.shape[0])) for c in crops]
        out: list[tuple[str, float] | None] = [None] * len(crops)
        group: list[int] = []
        for i in sorted(range(len(crops)), key=lambda i: ratio[i]) + [-1]:
            if group and (i < 0 or ratio[i] > 1.5 * ratio[group[0]]):
                with self._lock:
                    res, _ = eng.text_rec([crops[j] for j in group], False)
                for j, r in zip(group, res):
                    out[j] = (str(r[0]), float(r[1]))
                group = []
            if i >= 0:
                group.append(i)
        return out  # type: ignore[return-value]

    def _detect_regions(self, img: np.ndarray, regions: list[Box], require_tag: bool,
                        anchors: list[Box] | None) -> Detection | None:
        """The small regions around where the header and tag were (``anchors``).

        Only text right where they were is read (body lines are slow to read): if
        they're not there, they moved, and that's known in a fraction of a second.
        """
        anchors = [a for a in (anchors or []) if a is not None]
        near = [(a[0] - (a[2] - a[0]) * 0.5, a[1] - (a[3] - a[1]), a[2] + (a[2] - a[0]) * 0.5,
                 a[3] + (a[3] - a[1])) for a in anchors]
        crops, rects, dist = [], [], []
        for x0, y0, x1, y1 in regions:
            crop = np.ascontiguousarray(img[y0:y1, x0:x1])
            if crop.size == 0:
                continue
            centres = [((a[0] + a[2]) / 2, (a[1] + a[3]) / 2) for a in anchors] or \
                [((x0 + x1) / 2, (y0 + y1) / 2)]
            c, r = self._boxes(crop)
            for cc, (a, b, c2, d) in zip(c, r):
                rect = (a + x0, b + y0, c2 + x0, d + y0)
                if near and not any(rect[0] < n[2] and rect[2] > n[0] and rect[1] < n[3]
                                    and rect[3] > n[1] for n in near):
                    continue  # not where the header or the tag was
                mx, my = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
                crops.append(cc)
                rects.append(rect)
                dist.append(min(abs(mx - cx) + abs(my - cy) for cx, cy in centres))
        order = sorted(range(len(rects)), key=lambda i: dist[i])
        # the text sitting exactly where the header and tag were goes first: if the
        # page only changed question, those few short reads are all it takes
        best, more = _at(anchors, rects)
        order = best + more + [i for i in order if i not in best + more]
        return self._read_until(crops, rects, order, require_tag, self.REGION_LIMIT,
                                first=(len(best), len(more)))

    def _detect_progressive(self, img: np.ndarray, require_tag: bool,
                            hint: list[Box] | None) -> Detection | None:
        h, w = img.shape[:2]
        crops, rects = self._boxes(img, self.DET_SIDE)
        hint = [b for b in (hint or []) if b is not None]
        near = _grow(hint, w, h) if hint else []

        def first(i: int):
            x0, y0, x1, y1 = rects[i]
            inside = any(x0 < b[2] and x1 > b[0] and y0 < b[3] and y1 > b[1] for b in near)
            return (0 if inside else 1, y0, x0)

        order = sorted(range(len(rects)), key=first)
        # text exactly where the header and tag were is read first (a new question in
        # the same layout); then everything near there, then the rest top-down
        best, more = _at(hint, rects)
        order = best + more + [i for i in order if i not in best + more]
        return self._read_until(crops, rects, order, require_tag, first=(len(best), len(more)))


def _resize(img: np.ndarray, f: float) -> np.ndarray:
    import cv2  # shipped with the OCR engine

    h, w = img.shape[:2]
    return cv2.resize(img, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)


def _at(anchors: list[Box], rects: list[Box], most: int = 6) -> tuple[list[int], list[int]]:
    """The text boxes where the anchors (header, tag) were: the one matching each
    best, then any other pieces lying inside one (a header split by the cursor)."""
    best: list[int] = []
    for a in anchors:
        fits = [(_iou(a, r), i) for i, r in enumerate(rects) if i not in best]
        if fits and max(fits)[0] >= 0.3:
            best.append(max(fits)[1])
    more = [i for i, r in enumerate(rects)
            if i not in best and any(_inside(r, a) >= 0.6 for a in anchors)]
    return best, more[:max(0, most - len(best))]


def _inside(r: Box, a: Box) -> float:
    """How much of box r lies inside box a (0..1)."""
    ix = max(0, min(a[2], r[2]) - max(a[0], r[0]))
    iy = max(0, min(a[3], r[3]) - max(a[1], r[1]))
    area = (r[2] - r[0]) * (r[3] - r[1])
    return ix * iy / area if area > 0 else 0.0


def _iou(a: Box, b: Box) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area > 0 else 0.0


def _grow(boxes: list[Box], w: int, h: int) -> list[Box]:
    """The regions around last time's header and tag, generously enlarged
    (the next page can put them a bit elsewhere)."""
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes)
    y1 = max(b[3] for b in boxes)
    return [(max(0, x0 - 600), max(0, y0 - 150), min(w, x1 + 600), min(h, y1 + 150))]
