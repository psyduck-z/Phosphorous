"""After a review screen is saved: reveal the right answer, write it down, move on.

For every question the watcher saves (screenshot first, always):

1. Read which option you picked (the blue dot) from the screenshot.
2. CORRECT: that's the right answer too.
   INCORRECT: click "Show Answer", wait for the page to change, and see which
   option turned blue. If none of the visible ones did, scroll the answer list
   and keep looking (long answer lists), then scroll back.
3. Write Question / Result / My answer / Correct answer to Answers.xlsx.
4. Click the "Next" button (if there is one) and wait for the next question.

Only buttons whose text is read on screen are clicked ("Show Answer", "Next"),
never a fixed position, and the mouse pointer is put back afterwards.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import options as op
from .detector import Box, Detection, OcrItem, group_lines
from .sheet import AnswerSheet

log = logging.getLogger(__name__)

# matched against a button's whole (compacted) label, so question text can't match
SHOW_RE = re.compile(r"^(show|view|reveal)(the)?answ?[e3]?rs?$")
NEXT_RE = re.compile(r"^(?:(?:next(?:question)?|continue)[>›»→]*|[>›»→]+)$")
# "Correct Answer : B" (if the page spells the letter out)
LABEL_RE = re.compile(r"correctansw?[e3]?r?[:;.|]*\(?([a-h])\)?(?![a-z0-9])")

MAX_SCROLLS = 6


@dataclass
class Outcome:
    question: int
    status: str
    mine: str = ""
    correct: str = ""
    revealed: bool = False
    advanced: bool = False
    note: str = ""
    sheet_error: str = ""


def frame_changed(a: np.ndarray, b: np.ndarray, min_pixels: int = 40) -> bool:
    """Did anything visible change? Sensitive enough for a radio dot."""
    if a.shape != b.shape:
        return True
    d = np.abs(a[::2, ::2].astype(np.int16) - b[::2, ::2].astype(np.int16)).max(axis=2)
    return int(np.count_nonzero(d > 24)) >= min_pixels


class Autopilot:
    def __init__(self, cfg, detector, mouse, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 alive: Callable[[], bool] = lambda: True):
        self.cfg = cfg
        self.detector = detector
        self.mouse = mouse
        self.sleep = sleep
        self.clock = clock
        self.alive = alive
        self._sheets: dict[Path, AnswerSheet] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.record_answers or self.cfg.auto_next)

    def sheet(self, folder: Path) -> AnswerSheet:
        folder = Path(folder)
        if folder not in self._sheets:
            self._sheets[folder] = AnswerSheet(folder, self.cfg.sheet_rows)
        return self._sheets[folder]

    def flush(self) -> str | None:
        """Retry answers waiting for Excel to let go. Returns the error, "" if all saved,
        None if nothing was waiting."""
        waiting = [s for s in self._sheets.values() if s.pending]
        if not waiting:
            return None
        for s in waiting:
            s.flush()
        return next((s.error for s in waiting if s.error), "")

    # ---- one question --------------------------------------------------------------
    def handle(self, grabber, mon: dict, frame: np.ndarray, det: Detection,
               folder: Path) -> Outcome:
        out = Outcome(det.question, det.status)
        opts = op.find_options(frame)
        mine = op.selected(frame, opts)
        out.mine = op.letter(mine)
        current = frame
        sheet = self.sheet(folder) if self.cfg.record_answers else None

        if sheet is not None:
            if det.status == "CORRECT":
                out.correct = out.mine
            elif det.status == "INCORRECT":
                if sheet.has_correct(det.question):
                    out.correct = sheet.get(det.question).correct
                    out.note = "answer already in the sheet"
                else:
                    after = self._reveal(grabber, mon, frame)
                    if after is None:
                        out.note = "no Show Answer button found"
                    else:
                        out.revealed, current = True, after
                        idx = self._read_correct(grabber, mon, frame, after, det, mine)
                        out.correct = op.letter(idx) or "?"
                        if idx is None:
                            out.note = "couldn't tell which answer is marked"
                            self._keep_for_diagnosis(after, det)
            result = {"CORRECT": "✓", "INCORRECT": "✗"}.get(det.status, "")
            sheet.record(det.question, result=result, mine=out.mine, correct=out.correct)
            out.sheet_error = sheet.error

        if self.cfg.auto_next and self.alive():
            out.advanced, note = self._advance(grabber, mon, current, det, out.revealed)
            if note:
                out.note = f"{out.note}; {note}" if out.note else note
        log.info("Q%s %s: mine=%s correct=%s%s%s", det.question, det.status, out.mine or "-",
                 out.correct or "-", " (moved on)" if out.advanced else "",
                 f" [{out.note}]" if out.note else "")
        return out

    # ---- steps --------------------------------------------------------------------------
    def _reveal(self, grabber, mon, frame) -> np.ndarray | None:
        btn = self.find_button(frame, SHOW_RE)
        if btn is None:
            return None
        for _ in range(2):  # a click can get lost while the page is busy
            if not self.alive():
                return None
            self._click(mon, btn)
            after = self._wait_change(grabber, mon, frame, timeout=4.0)
            if after is not None:
                return after
        return None

    def _read_correct(self, grabber, mon, before, after, det: Detection,
                      mine: int | None) -> int | None:
        # the page may spell it out: "Correct Answer : B"
        h, w = after.shape[:2]
        regions = det.rois(w, h)[:1] if det.tag_box else None
        if regions:
            for line in group_lines(self._ocr(after, regions)):
                m = LABEL_RE.search(line.compact)
                if m:
                    return op.LETTERS.index(m.group(1).upper())
        opts_a = op.find_options(after)
        opts_b = op.find_options(before)
        if not opts_a:
            return None
        score_a = [op.blueness(after, o) for o in opts_a]
        score_b = [op.blueness(before, o) for o in opts_a] if op.same_layout(opts_a, opts_b) \
            else None
        idx = op.pick_correct(score_a, mine, score_b)
        if idx is not None:
            return idx
        if any(s >= op.FAINT for i, s in enumerate(score_a) if i != mine):
            return None  # something is marked but ambiguous: don't scroll and guess
        return self._scroll_search(grabber, mon, after, opts_a, mine)

    def _scroll_search(self, grabber, mon, frame, opts: list[op.Option],
                       mine: int | None) -> int | None:
        """The marked answer may be below the visible part of a long answer list."""
        ys = [o.y for o in opts]  # option positions in the first frame's coordinates
        r = opts[0].r
        point = (opts[0].x + 4 * r, (opts[0].y + opts[-1].y) / 2)
        cur, cur_opts, offset, notches, found = frame, opts, 0.0, 0, None
        try:
            for _ in range(MAX_SCROLLS):
                if not self.alive():
                    break
                self.mouse.scroll(*self._screen(mon, point), -2)
                notches += 2
                nxt = self._wait_change(grabber, mon, cur, timeout=1.5)
                if nxt is None:
                    break  # the list doesn't move: nothing more below
                shift = op.estimate_shift(cur, nxt, cur_opts)
                if not shift or shift <= 0:
                    break
                offset += shift
                new_opts = op.find_options(nxt)
                for o in new_opts:
                    y = o.y + offset
                    near = [i for i, yy in enumerate(ys) if abs(yy - y) < r]
                    if near:
                        continue
                    if y < ys[-1]:
                        continue  # not below the known ones: can't place it safely
                    ys.append(y)
                    i = len(ys) - 1
                    if i != mine and op.blueness(nxt, o) >= op.FAINT:
                        found = i
                        break
                if found is not None or not new_opts:
                    break
                cur, cur_opts = nxt, new_opts
        finally:
            if notches:
                self.mouse.scroll(*self._screen(mon, point), notches)  # back to the top
                self._wait_change(grabber, mon, cur, timeout=1.0)
        return found

    def _advance(self, grabber, mon, frame, det: Detection, revealed: bool) -> tuple[bool, str]:
        if det.total and det.question >= det.total:
            return False, "last question"
        btn = self.find_button(frame, NEXT_RE)
        if btn is None and not revealed:
            after = self._reveal(grabber, mon, frame)  # Next may only show up after it
            if after is not None:
                frame = after
                btn = self.find_button(frame, NEXT_RE)
        if btn is None:
            return False, "no Next button"
        self._click(mon, btn)
        h, w = frame.shape[:2]
        end = self.clock() + 8.0
        while self.clock() < end and self.alive():
            self.sleep(0.4)
            f = grabber.grab(mon)
            d = (self.detector.detect(f, det.rois(w, h), require_tag=False)
                 or self.detector.detect(f, require_tag=False))
            if d is not None and d.question != det.question:
                return True, ""
        return False, "Next didn't change the question"

    # ---- helpers ------------------------------------------------------------------------
    def find_button(self, frame: np.ndarray, pattern: re.Pattern) -> tuple[float, float] | None:
        """Centre of a button with matching text in the bottom 40% of the screen."""
        h, w = frame.shape[:2]
        items = self._ocr(frame, [(0, int(h * 0.6), w, h)])
        hits = [ln for ln in group_lines(items) if pattern.search(ln.compact.strip(".:|"))]
        if not hits:
            return None
        b = max(hits, key=lambda ln: (ln.box[2], ln.box[3])).box  # right-most, lowest
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    def _ocr(self, frame: np.ndarray, regions: list[Box]) -> list[OcrItem]:
        items: list[OcrItem] = []
        for x0, y0, x1, y1 in regions:
            crop = np.ascontiguousarray(frame[y0:y1, x0:x1])
            if crop.size == 0:
                continue
            for it in self.detector.ocr(crop):
                if it.conf < 0.5:
                    continue
                b = it.box
                items.append(OcrItem(it.text, it.conf, (b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0)))
        return items

    @staticmethod
    def _screen(mon: dict, p: tuple[float, float]) -> tuple[int, int]:
        return int(mon.get("left", 0) + p[0]), int(mon.get("top", 0) + p[1])

    def _click(self, mon, p) -> None:
        x, y = self._screen(mon, p)
        log.info("Click at %s,%s", x, y)
        self.mouse.click(x, y)

    def _wait_change(self, grabber, mon, ref: np.ndarray, timeout: float) -> np.ndarray | None:
        """Wait for the screen to change and settle; the settled frame, or None."""
        end = self.clock() + timeout
        last = None
        while self.clock() < end:
            self.sleep(0.2)
            f = grabber.grab(mon)
            if last is None:
                if frame_changed(ref, f):
                    last = f
                continue
            if not frame_changed(last, f, min_pixels=10):
                return f
            last = f
        return last  # changed but still moving: use the latest

    def _keep_for_diagnosis(self, frame: np.ndarray, det: Detection) -> None:
        """Keep the last few unreadable reveal screens next to the log (local only)."""
        try:
            from .capture import save_png
            from .config import data_dir

            d = data_dir() / "unread"
            d.mkdir(exist_ok=True)
            for old in sorted(d.glob("*.png"))[:-9]:
                old.unlink(missing_ok=True)
            save_png(frame, d / f"{time.strftime('%Y%m%d-%H%M%S')} Q{det.question}.png")
        except Exception:
            log.exception("Could not keep the unread screen")

