"""After a review screen is saved: reveal the right answer and write it down.

For every question the watcher saves (screenshot first, always):

1. Read which option you picked (the blue dot) from the screenshot.
2. CORRECT: that's the right answer too. Nothing is clicked.
   INCORRECT (or NOT ANSWERED): click "Show Answer", wait for the page to change, and see which
   option got marked (blue; otherwise the one whose row changed). If none of
   the visible ones did, scroll the answer list and keep looking (long answer
   lists), then scroll back. Then click the same button again (it now says
   "Hide Answer") so the page is back as it was.
   If you opened the answer yourself, it's read as it is and left open.
3. Write Question / Result / My answer / Correct answer to Answers.xlsx.
   Something that couldn't be read is written as "?", never left blank.

Moving to the next question is up to you, and you win: before every click the
page is checked to still be the same question, and nothing is clicked while
you're holding a mouse button. If you moved on, the question is done again
when you come back to it. Only buttons whose text is read on screen ("Show
Answer", "Hide Answer") are ever clicked, and the pointer is put back afterwards.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import options as op
from . import stitch
from .detector import Box, Detection, OcrItem, group_lines
from .sheet import AnswerSheet

log = logging.getLogger(__name__)

# matched against a button's whole (compacted) label, so question text can't match
SHOW_RE = re.compile(r"^(show|view|reveal)(the)?answ?[e3]?rs?$")
HIDE_RE = re.compile(r"^(hide|close)(the)?answ?[e3]?rs?$")
# "Correct Answer : B" (if the page spells the letter out)
NOT_ANSWERED = ("NOT ANSWERED", "UNANSWERED")
NONE = "-"  # "My answer" of a question you didn't answer
RESULT = {"CORRECT": "Correct", "INCORRECT": "Incorrect",
          "NOT ANSWERED": "Not answered", "UNANSWERED": "Not answered"}
LABEL_RE = re.compile(r"correctansw?[e3]?r?[:;.|]*\(?([a-h])\)?(?![a-z0-9])")

MAX_SCROLLS = 6
PAGE_STEP = 3        # wheel notches per step when capturing a long question
MAX_PAGE_STEPS = 25  # ~ a dozen screens: enough for any question
PAGE_MEMORY = 300_000_000  # bytes of screenshots kept while scrolling one pane
IDLE_WAIT = 0.8  # how long to wait for you to let go of the mouse (then: later, watching goes on)
SCROLL_POLL = 0.05  # s between looks while scrolling (a scrolled pane settles fast)


@dataclass
class Outcome:
    question: int
    status: str
    mine: str = ""
    correct: str = ""
    revealed: bool = False
    hidden: bool = False  # "Hide Answer" clicked afterwards
    retry: bool = False   # the page moved on half-way: do it again when it's back
    later: bool = False   # nothing was clicked yet (you were using the mouse): just try again
    note: str = ""
    sheet_error: str = ""


def frame_changed(a: np.ndarray, b: np.ndarray, min_pixels: int = 40) -> bool:
    """Did anything visible change? Sensitive enough for a radio dot."""
    if a.shape != b.shape:
        return True
    cv2 = op._cv2()
    d = cv2.absdiff(np.ascontiguousarray(a[::2, ::2]), np.ascontiguousarray(b[::2, ::2]))
    d = cv2.threshold(d, 24, 255, cv2.THRESH_BINARY)[1]
    return int(np.count_nonzero(d.reshape(-1, 3).max(axis=1))) >= min_pixels


def _overlap(a, b) -> float:
    """Share of the smaller box covered by the other."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return w * h / max(1, small)


def _similar(a: np.ndarray, b: np.ndarray, limit: float = 3.0) -> bool:
    """Roughly the same screen (a page change moves the thumbnail much more)."""
    if a.shape != b.shape:
        return False
    h, w = a.shape[:2]
    sy, sx = max(1, h // 54), max(1, w // 96)
    ta = a[::sy, ::sx].mean(axis=2, dtype=np.float32)
    tb = b[::sy, ::sx].mean(axis=2, dtype=np.float32)
    return float(np.abs(ta - tb).mean()) <= limit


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
        self._button: dict[tuple[int, int], Box] = {}  # screen size -> where the button was
        self._read: dict = {}  # area -> OCR items, for the frame being looked at
        self._read_frame = None
        self._opts: tuple[np.ndarray | None, list] = (None, [])
        self._gave_up = -1e9  # when waiting for the mouse last ran out
        self.deferred = ""  # why full_page last said "not now": "mouse" or "page"
        # the "second mouse" (messages to the window) unless the page turned out to need
        # your pointer; and whether the page was seen to take it
        self._pointer = {"wheel": False, "click": False}
        self._posted = {"wheel": False, "click": False}
        self.reacted = 0.0  # s the screen took to start changing, in the last wait
        self._end_wait = 0.6  # s without movement that means a pane is at its end
        self._mouse_lock = threading.RLock()  # watcher and capture-now never scroll at once

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.record_answers)

    def sheet(self, folder: Path) -> AnswerSheet:
        folder = Path(folder)
        if folder not in self._sheets:
            self._sheets[folder] = AnswerSheet(folder, self.cfg.sheet_rows)
        return self._sheets[folder]

    def flush(self) -> str | None:
        """Retry answers waiting for Excel to let go. Returns the error, "" if all saved,
        None if nothing was waiting."""
        with self._mouse_lock:  # never while a question is being written (capture-now)
            waiting = [s for s in self._sheets.values() if s.pending]
            if not waiting:
                return None
            for s in waiting:
                s.flush()
            return next((s.error for s in waiting if s.error), "")

    def close(self, timeout: float = 5.0) -> list[Path]:
        """Quitting: write the answers still waiting for Excel; those that still can't
        be written are kept in a file of their own (merged in next time). Its paths."""
        if not self._mouse_lock.acquire(timeout=timeout):
            return []
        try:
            kept = []
            for s in self._sheets.values():
                if s.pending and not s.flush():
                    p = s.save_aside()
                    if p is not None:
                        kept.append(p)
            return kept
        finally:
            self._mouse_lock.release()

    # ---- one question --------------------------------------------------------------
    def handle(self, grabber, mon: dict, frame: np.ndarray, det: Detection,
               folder: Path, alive: Callable[[], bool] | None = None) -> Outcome:
        """``alive``: keep going while this is true (default: while watching is on)."""
        with self._mouse_lock:
            saved_alive = self.alive
            if alive is not None:
                self.alive = alive
            try:
                return self._handle(grabber, mon, frame, det, folder)
            finally:
                self.alive = saved_alive

    def _handle(self, grabber, mon, frame, det: Detection, folder: Path) -> Outcome:
        out = Outcome(det.question, det.status)
        opts = self._options(frame)
        mine = op.selected(frame, opts)
        out.mine = op.letter(mine)
        sheet = self.sheet(folder)
        before = sheet.get(det.question)

        unanswered = det.status in NOT_ANSWERED
        if unanswered:
            out.mine = NONE
        elif not out.mine:  # couldn't see which one is picked: what was read last time, or "?"
            out.mine = before.mine if before.mine not in ("", "?", NONE) else "?"
        if det.status == "CORRECT":
            out.correct = out.mine  # nothing to click
        elif det.status == "INCORRECT" or unanswered:
            if sheet.has_correct(det.question):
                out.correct = sheet.get(det.question).correct
                out.note = "answer already in the sheet"
            else:
                self._wrong(grabber, mon, frame, det, opts, mine, out)
                if not out.correct and not out.retry and not out.later:
                    out.correct = "?"  # tried and couldn't: marked, so it's never silently blank
        result = RESULT.get(det.status, "")
        if det.total:
            sheet.rows = max(sheet.rows, det.total)  # every question of this test has a row
        # still to do (put off / interrupted): "?" for now, never a blank cell
        sheet.record(det.question, result=result, mine=out.mine, correct=out.correct or "?")
        out.sheet_error = sheet.error
        self._read_frame, self._read = None, {}
        log.info("Q%s %s: mine=%s correct=%s%s", det.question, det.status, out.mine or "-",
                 out.correct or "-", f" [{out.note}]" if out.note else "")
        return out

    # ---- long questions: one tall screenshot ---------------------------------------------
    def full_page(self, grabber, mon: dict, frame: np.ndarray, det: Detection,
                  alive: Callable[[], bool] | None = None) -> np.ndarray | None:
        """The screenshot with every scrolling pane at full length.

        One quick try first: each pane is turned down a little. If nothing moves,
        the question fits on the screen and ``frame`` is returned as it is. If a
        pane moves, it's scrolled to the end, picture by picture, stitched, and
        scrolled back to where it was. ``alive``: keep going while this is true
        (default: while watching is on).

        None: not now (you're using the mouse, or the page is changing) - nothing
        was scrolled; try again when the question is on screen and you're not.
        """
        with self._mouse_lock:
            saved_alive = self.alive
            if alive is not None:
                self.alive = alive
            try:
                return self._full_page(grabber, mon, frame, det)
            finally:
                self.alive = saved_alive

    def _full_page(self, grabber, mon, frame, det) -> np.ndarray:
        bars = stitch.scrollbars(frame)
        if not bars:
            return frame  # no scroll bar: everything is on screen, nothing is scrolled
        log.info("Scroll bar(s) at %s: this question goes on below", bars)
        if not self.alive() or not self._wait_idle():
            self.deferred = "mouse"
            return None
        now = grabber.grab(mon)
        if frame_changed(frame, now):
            self.deferred = "page"
            return None  # the page is already moving on: keep the screenshot, finish it later
        strips: list[stitch.Strip] = []
        for bar in bars:
            s = self._scroll_pane(grabber, mon, frame, bar, [x.region for x in strips])
            if s is not None:
                strips.append(s)
        tall = stitch.compose(frame, strips)
        if tall is not frame:
            log.info("Long question: stitched %d pane(s), %d -> %d px tall", len(strips),
                     frame.shape[0], tall.shape[0])
        return tall

    def _scroll_pane(self, grabber, mon, frame, bar, done: list) -> stitch.Strip | None:
        """Scroll the pane of this scroll bar to its end, picture by picture, and back."""
        x0, y0, x1, y1 = bar
        point = (max(0, x0 - max(24, 2 * (x1 - x0))), (y0 + y1) / 2)  # inside the pane, beside it
        at = self._screen(mon, point)
        real = self._pointer["wheel"]
        cur = grabber.grab(mon)
        up = 0
        notches = 0
        frames = [cur]
        try:
            if not stitch.thumb_at_top(frame, bar):  # you'd scrolled down: from the top, and
                for _ in range(MAX_PAGE_STEPS):     # back to where you were afterwards
                    if not self.alive():
                        return None
                    self.mouse.scroll(*at, PAGE_STEP, real=real)
                    nxt = self._wait_change(grabber, mon, cur, timeout=self._end_wait,
                                            poll=SCROLL_POLL)
                    if nxt is None:
                        break
                    up += PAGE_STEP
                    cur = nxt
                frames = [cur]
            # pictures are kept until the end (the pane's edges are only known then)
            limit = max(4, min(MAX_PAGE_STEPS, int(PAGE_MEMORY / max(1, cur.nbytes))))
            for _ in range(limit):
                if not self.alive():
                    break
                if len(frames) == 1:  # the first turn: does the page take the "second mouse"?
                    nxt, how = self._turn(grabber, mon, at, -PAGE_STEP, frames[-1])
                    real = how == "pointer"
                else:
                    self.mouse.scroll(*at, -PAGE_STEP, real=real)
                    nxt = self._wait_change(grabber, mon, frames[-1], timeout=self._end_wait,
                                            poll=SCROLL_POLL)
                if nxt is None:
                    break  # the end of the pane
                notches += PAGE_STEP
                if len(frames) == 1:
                    # how long this page takes to answer the wheel: the end of a pane is
                    # known after a few times that with no movement
                    self._end_wait = min(0.6, max(0.35, 3 * self.reacted))
                    first = stitch.moved_region(cur, nxt)
                    if first is None or any(_overlap(first, d) > 0.5 for d in done):
                        frames.append(nxt)
                        return None  # nothing of its own (or the same pane again)
                frames.append(nxt)
        finally:
            back = notches - up  # to the top, then down to where you had it
            if back:
                self.mouse.scroll(*at, back, real=real)
                self._wait_change(grabber, mon, frames[-1], timeout=1.0, poll=SCROLL_POLL)
        return stitch.build(frames, keep_left_of=x0)

    def _turn(self, grabber, mon, at, notches, ref) -> tuple[np.ndarray | None, str]:
        """A wheel turn where something should move: through the "second mouse" first;
        if the page doesn't take that, once with your pointer (and from then on)."""
        how = self.mouse.scroll(*at, notches, real=self._pointer["wheel"])
        nxt = self._wait_change(grabber, mon, ref, timeout=max(self._end_wait, 0.5),
                                poll=SCROLL_POLL)
        if how == "posted":
            if nxt is not None:
                self._posted["wheel"] = True
            elif not self._posted["wheel"] and self.alive():
                how = self.mouse.scroll(*at, notches, real=True)
                nxt = self._wait_change(grabber, mon, ref, timeout=max(self._end_wait, 0.5),
                                        poll=SCROLL_POLL)
                if nxt is not None:
                    self._pointer["wheel"] = True
                    log.info("This page only scrolls with the real pointer; using it")
        return nxt, how

    # ---- steps --------------------------------------------------------------------------
    def _wrong(self, grabber, mon, frame, det: Detection, opts, mine, out: Outcome) -> None:
        show = self.find_button(frame, SHOW_RE)
        if show is None:
            if self.find_button(frame, HIDE_RE) is not None:
                # you opened it yourself: read it as it is and leave it open
                m, idx = op.split_shown([op.blueness(frame, o) for o in opts], mine)
                if out.mine == "?":
                    out.mine = op.letter(m) or "?"
                out.correct = op.letter(idx) or "?"
                out.note = "answer was already showing"
                if idx is None:
                    self._keep_for_diagnosis(frame, det)
            else:
                out.note = "no Show Answer button found"
            return
        if not self._wait_idle():
            out.note, out.later = "you were using the mouse: Show Answer not clicked yet", True
            return
        if not self._ready(grabber, mon, frame, det):
            out.note, out.later = "page changed before Show Answer", True
            return
        after = self._reveal(grabber, mon, frame, show)
        if after is None:
            out.note = "Show Answer didn't change the page"
            return
        out.revealed = True
        if not self._same_question(after, frame, det):
            out.note, out.retry = "you moved on before the answer showed", True
            return
        idx = self._read_correct(grabber, mon, frame, after, det, mine, opts)
        out.correct = op.letter(idx) or "?"
        if idx is None:
            out.note = "couldn't tell which answer is marked"
            self._keep_for_diagnosis(after, det)
        hide = self._hide(grabber, mon, after, det)
        out.hidden = hide == ""
        if hide:
            out.note = (out.note + "; " if out.note else "") + hide

    def _reveal(self, grabber, mon, frame, btn) -> np.ndarray | None:
        for attempt in range(2):  # a click can get lost while the page is busy
            if not self.alive():
                return None
            if attempt and not (self._wait_idle() and self._ready(grabber, mon, frame, None)):
                return None
            # the "second mouse" first; the second go with your pointer, unless the page
            # is known to take the first
            real = self._pointer["click"] or (attempt == 1 and not self._posted["click"])
            how = self._click(mon, btn, real)
            unsure = how == "posted" and not self._posted["click"]
            after = self._wait_change(grabber, mon, frame, timeout=2.5 if unsure else 4.0)
            if after is not None:
                self._learn_click(how)
                return after
        return None

    def _read_correct(self, grabber, mon, before, after, det: Detection,
                      mine: int | None, opts_b: list[op.Option] | None = None) -> int | None:
        # the page may spell it out: "Correct Answer : B"
        h, w = after.shape[:2]
        regions = det.rois(w, h)[:1] if det.tag_box else None
        if regions:
            for line in group_lines(self._ocr(after, regions)):
                m = LABEL_RE.search(line.compact)
                if m:
                    return op.LETTERS.index(m.group(1).upper())
        opts_a = op.find_options(after)
        if opts_b is None:
            opts_b = op.find_options(before)
        if not opts_a:
            return None
        score_a = [op.blueness(after, o) for o in opts_a]
        score_b = [op.blueness(before, o) for o in opts_a] if op.same_layout(opts_a, opts_b) \
            else None
        idx = op.pick_correct(score_a, mine, score_b)
        if idx is not None:
            return idx
        if score_b is not None:  # not blue: the option whose row changed (tick, colour...)
            idx = op.pick_changed(op.row_change(before, after, opts_a), mine)
            if idx is not None:
                log.info("Correct answer read from the row that changed")
                return idx
        if any(s >= op.FAINT for i, s in enumerate(score_a) if i != mine):
            return None  # something is marked but ambiguous: don't scroll and guess
        return self._scroll_search(grabber, mon, after, opts_a, mine)

    def _scroll_search(self, grabber, mon, frame, opts: list[op.Option],
                       mine: int | None) -> int | None:
        """The marked answer may be below the visible part of a long answer list."""
        if not any(b[0] > opts[0].x for b in stitch.scrollbars(frame)):
            return None  # no scroll bar beside the list: every option is on screen
        ys = [o.y for o in opts]  # option positions in the first frame's coordinates
        r = opts[0].r
        point = (opts[0].x + 4 * r, (opts[0].y + opts[-1].y) / 2)
        at = self._screen(mon, point)
        real = self._pointer["wheel"]
        cur, cur_opts, offset, notches, found = frame, opts, 0.0, 0, None
        try:
            for _ in range(MAX_SCROLLS):
                if not self.alive():
                    break
                if notches == 0:
                    nxt, how = self._turn(grabber, mon, at, -2, cur)
                    real = how == "pointer"
                else:
                    self.mouse.scroll(*at, -2, real=real)
                    nxt = self._wait_change(grabber, mon, cur, timeout=1.5)
                if nxt is None:
                    break  # the list doesn't move: nothing more below
                notches += 2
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
                self.mouse.scroll(*at, notches, real=real)  # back to the top
                self._wait_change(grabber, mon, cur, timeout=1.0)
        return found

    def _hide(self, grabber, mon, after, det: Detection) -> str:
        """Click "Hide Answer" so the page is back the way it was. "" when done."""
        if not self.alive():
            return "stopped before Hide Answer"
        if not self._wait_idle():
            return "you were using the mouse: Hide Answer not clicked"
        now = grabber.grab(mon)
        if frame_changed(after, now) and not self._same_question(now, after, det):
            return "you moved on before Hide Answer"
        btn = self.find_button(now, HIDE_RE)
        if btn is None:
            return "no Hide Answer button"
        how = self._click(mon, btn, self._pointer["click"])
        moved = self._wait_change(grabber, mon, now, timeout=3.0, settle=False)
        if moved is None and how == "posted" and not self._posted["click"]:
            how = self._click(mon, btn, True)  # the page didn't take it: your pointer
            moved = self._wait_change(grabber, mon, now, timeout=3.0, settle=False)
        if moved is not None:
            self._learn_click(how)
        return ""

    # ---- helpers ------------------------------------------------------------------------
    def _options(self, frame: np.ndarray) -> list[op.Option]:
        """The answer buttons on this frame (looked up once per frame)."""
        if self._opts[0] is not frame:
            self._opts = (frame, op.find_options(frame))
        return self._opts[1]

    def _wait_idle(self) -> bool:
        """Don't click while you're holding a mouse button or moving the pointer."""
        busy = getattr(self.mouse, "busy", None)
        if busy is None:
            return True
        # just waited in vain: don't wait all over again (watching would stall)
        recent = self.clock() - self._gave_up < 0.5
        end = self.clock() + (0 if recent else IDLE_WAIT)
        while busy():
            if self.clock() >= end or not self.alive():
                self._gave_up = self.clock()
                return False
            self.sleep(0.1)
        return True

    def _ready(self, grabber, mon, frame, det: Detection | None) -> bool:
        """Is the question from ``frame`` still on screen?"""
        now = grabber.grab(mon)
        if not frame_changed(frame, now):
            return True
        return det is not None and self._same_question(now, frame, det)

    def _same_question(self, img: np.ndarray, ref: np.ndarray, det: Detection) -> bool:
        """Does ``img`` still show question ``det.question``? (read from its header)"""
        h, w = img.shape[:2]
        rois = det.rois(w, h)
        if det.question_box is not None:
            rois = rois[-1:]  # just the header: the tag itself changes when the answer shows
        d = None
        try:
            d = self.detector.detect(img, rois, require_tag=False, hint=[det.question_box])
        except Exception:
            log.exception("Could not re-read the question number")
        if d is not None:
            return d.question == det.question
        return _similar(ref, img)  # header unreadable: same page if it looks the same

    def find_button(self, frame: np.ndarray, pattern: re.Pattern) -> tuple[float, float] | None:
        """Centre of a button with matching text in the bottom 40% of the screen.

        Where it was last time is looked at first (a tiny read); then the bottom
        right, where it normally is; then the whole bottom of the screen.
        """
        h, w = frame.shape[:2]
        areas = []
        last = self._button.get((w, h))
        if last is not None:
            bw, bh = last[2] - last[0], last[3] - last[1]
            areas.append((max(0, last[0] - bw), max(0, last[1] - 2 * bh),
                          min(w, last[2] + bw), min(h, last[3] + 2 * bh)))
        top = int(h * 0.6)
        areas += [(w // 2, top, w, h), (0, top, w // 2, h)]
        for area in areas:
            if self._read_frame is not frame:  # Show and Hide are looked for in one read
                self._read_frame, self._read = frame, {}
            if area not in self._read:
                self._read[area] = self._ocr(frame, [area])
            items = self._read[area]
            hits = [ln for ln in group_lines(items) if pattern.search(ln.compact.strip(".:|"))]
            if hits:
                b = max(hits, key=lambda ln: (ln.box[2], ln.box[3])).box  # right-most, lowest
                self._button[(w, h)] = b
                return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        return None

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

    def _click(self, mon, p, real: bool = False) -> str:
        x, y = self._screen(mon, p)
        how = self.mouse.click(x, y, real=real)
        log.info("Click at %s,%s (%s)", x, y, "your pointer" if how == "pointer" else "no pointer")
        return how

    def _learn_click(self, how: str) -> None:
        """A click that worked: remember how (pointer-free, or it needs your pointer)."""
        if how == "posted":
            self._posted["click"] = True
        elif not self._posted["click"] and not self._pointer["click"]:
            self._pointer["click"] = True
            log.info("This page only takes clicks from the real pointer; using it")

    def _wait_change(self, grabber, mon, ref: np.ndarray, timeout: float,
                     settle: bool = True, poll: float = 0.1) -> np.ndarray | None:
        """Wait for the screen to change (and settle); that frame, or None.
        ``poll``: how often to look (scrolling looks twice as often as clicks)."""
        start = self.clock()
        end = start + timeout
        last = None
        while self.clock() < end:
            self.sleep(poll)
            f = grabber.grab(mon)
            if last is None:
                if frame_changed(ref, f):
                    self.reacted = self.clock() - start
                    if not settle:
                        return f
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

