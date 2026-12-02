"""Background loop that decides *when* to take a screenshot.

Per monitor, every ``scan_interval_s``:

1. Grab the screen and build a tiny thumbnail signature. If nothing changed
   since the last read and nothing is waiting for confirmation, skip OCR.
2. If the review page was found before, re-read only the two small regions
   around the tag and the question header (fast path). Otherwise, once the
   screen has stopped changing, read the whole screen (rate-limited to
   ``full_scan_interval_s``), starting where the header was last time.
3. A capture is only taken once the same question + status is on screen on
   ``confirm_scans`` consecutive, visually stable frames - so half-rendered
   pages and page transitions are never saved. A frame whose header and tag
   pixels are identical needs no second OCR: it can only read the same.
4. Each question number is saved once: never twice in a session, and (by
   default, ``if_exists="skip"``) not at all if its file is already in the
   folder - e.g. after a manual capture, or when watching is restarted.
5. Right after that, the autopilot (if on) writes the answer in Answers.xlsx
   and, for wrong answers, reveals the right one (Show Answer, then Hide
   Answer). If you moved on half-way, it's done when you come back to it.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

import numpy as np

from .capture import build_path, save_png
from .detector import Box, Detection

log = logging.getLogger(__name__)

SIG_W, SIG_H = 96, 54
CHANGE_THRESHOLD = 1.0  # mean abs grey-level difference of the thumbnail


def signature(frame: np.ndarray) -> np.ndarray:
    h, w = frame.shape[:2]
    sy, sx = max(1, h // SIG_H), max(1, w // SIG_W)
    return frame[::sy, ::sx].mean(axis=2, dtype=np.float32)


def changed(a: np.ndarray | None, b: np.ndarray | None) -> bool:
    if a is None or b is None or a.shape != b.shape:
        return True
    return float(np.abs(a - b).mean()) > CHANGE_THRESHOLD


def same_pixels(a: np.ndarray | None, b: np.ndarray | None, regions: list[Box]) -> bool:
    """Are these regions (practically) pixel-identical in both frames?"""
    if a is None or b is None or a.shape != b.shape:
        return False
    for x0, y0, x1, y1 in regions:
        d = np.abs(a[y0:y1, x0:x1].astype(np.int16) - b[y0:y1, x0:x1].astype(np.int16))
        if np.count_nonzero(d.max(axis=2) > 24) > 3:
            return False
    return True


BUSY_INTERVAL = 0.1  # s between looks while a question is being confirmed
BLANK_WAIT = 2.0  # s to wait for a page that's still blank where its header goes


def empty(frame: np.ndarray, regions: list[Box]) -> bool:
    """Nothing drawn in these regions yet (a page that is still loading)."""
    return all(float(frame[y0:y1:2, x0:x1:2].std()) < 3.0 for x0, y0, x1, y1 in regions
               if x1 > x0 and y1 > y0)


@dataclass
class MonitorState:
    sig: np.ndarray | None = None       # last frame that was read
    read: np.ndarray | None = None      # ... the frame itself
    rois: list[Box] | None = None       # regions around where the header and tag were found
    anchors: list[Box] | None = None    # ... and exactly where they were
    last_full: float = -1e9
    blank_since: float | None = None    # header region empty (page loading) since
    need_full: bool = False             # the quick read missed: read the whole screen once it's still
    prev: np.ndarray | None = None      # the frame grabbed on the previous tick
    prev_sig: np.ndarray | None = None
    pending: Detection | None = None
    pending_frame: np.ndarray | None = None
    pending_sig: np.ndarray | None = None
    pending_count: int = 0


@dataclass
class SavedEvent:
    path: Path
    detection: Detection


@dataclass
class Session:
    folder: Path
    saved: set[int] = field(default_factory=set)
    handled: set[int] = field(default_factory=set)  # autopilot done with it
    tries: dict[int, int] = field(default_factory=dict)
    waits: dict[int, int] = field(default_factory=dict)  # put off: you were using the mouse
    tall: set[int] = field(default_factory=set)  # long question still to be saved whole
    paths: dict[int, Path] = field(default_factory=dict)
    total: int | None = None  # "of 35" (the one read most often: one misread can't change it)
    totals: dict[int, int] = field(default_factory=dict)  # each "of N" read -> how often
    unsettled: dict[int, int] = field(default_factory=dict)  # long question: page kept changing


MAX_WAITS = 50  # put off this often (mouse in use): give up on clicking that one
MAX_UNSETTLED = 10  # a long question whose page never holds still (a clock?): keep the plain one


MAX_TRIES = 3  # per question, when the page keeps moving on mid-way


class Watcher(threading.Thread):
    def __init__(self, cfg, detector, grabber_factory: Callable,
                 on_saved: Callable[[SavedEvent], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 on_error: Callable[[str], None] | None = None,
                 autopilot=None, on_answer: Callable | None = None,
                 on_sheet: Callable[[str], None] | None = None):
        super().__init__(name="phosphorus-watcher", daemon=True)
        self.cfg = cfg
        self.detector = detector
        self.grabber_factory = grabber_factory
        self.on_saved = on_saved or (lambda e: None)
        self.on_error = on_error or (lambda m: None)
        self.clock = clock
        self.autopilot = autopilot
        self.on_answer = on_answer or (lambda o: None)
        self.on_sheet = on_sheet or (lambda m: None)
        self._active = threading.Event()
        self._stop = threading.Event()
        if autopilot is not None:  # stop clicking the moment watching is switched off
            autopilot.alive = lambda: self._active.is_set() and not self._stop.is_set()
        self._lock = threading.Lock()
        self._session: Session | None = None
        self._states: dict[int, MonitorState] = {}
        self.grabber = None

    # ---- control (any thread) --------------------------------------------
    @property
    def active(self) -> bool:
        return self._active.is_set()

    def activate(self, folder: Path) -> None:
        with self._lock:
            self._session = Session(Path(folder))
            self._states = {}
        self._active.set()
        log.info("Watching started -> %s", folder)

    def mark_saved(self, question: int) -> None:
        """A manual capture already saved this question: don't save it again."""
        with self._lock:
            if self._session is not None:
                self._session.saved.add(question)

    def mark_handled(self, question: int) -> None:
        """A manual capture already wrote this question's answer."""
        with self._lock:
            if self._session is not None:
                self._session.handled.add(question)

    def missing(self) -> tuple[int | None, list[int]]:
        """("of N", the questions of 1..N not captured): neither saved while
        watching nor already in the folder or in Answers.xlsx."""
        with self._lock:
            session = self._session
        if session is None or not session.total:
            return None, []
        total = session.total
        done = set(session.saved)
        rows = None
        if self.autopilot is not None and self.autopilot.enabled:
            from .sheet import AnswerSheet

            rows = AnswerSheet(session.folder)
        statuses = list(self.cfg.statuses) + [""]
        for q in range(1, total + 1):
            if q in done:
                continue
            if any(build_path(session.folder, self.cfg.filename_template, "skip", question=q,
                              total=total, status=s) is None for s in statuses):
                done.add(q)  # its screenshot is in the folder (from before)
            elif rows is not None and rows.get(q).result:
                done.add(q)
        return total, [q for q in range(1, total + 1) if q not in done]

    def deactivate(self) -> None:
        self._active.clear()
        log.info("Watching stopped")

    def stop(self) -> None:
        self._stop.set()
        self._active.set()  # wake the loop so it can exit

    # ---- loop -------------------------------------------------------------
    def run(self) -> None:
        try:
            self.detector.warm_up()
        except Exception:
            log.exception("OCR model failed to load")
        last_flush = self.clock()
        while not self._stop.is_set():
            if self.autopilot is not None and self.clock() - last_flush > 5:
                last_flush = self.clock()
                self._flush_sheet()
            if not self._active.wait(0.5):
                continue
            if self._stop.is_set():
                break
            t0 = self.clock()
            try:
                if self.grabber is None:
                    self.grabber = self.grabber_factory()
                self.tick()
            except Exception:
                log.exception("Scan failed")
                self.grabber = None
                self._stop.wait(1.0)
            spent = self.clock() - t0
            # something half-seen (a question to confirm, a page still loading): look again soon
            busy = any(st.pending is not None or st.need_full for st in self._states.values())
            interval = min(BUSY_INTERVAL, self.cfg.scan_interval_s) if busy else self.cfg.scan_interval_s
            self._stop.wait(max(0.05, interval - spent))
        if self.grabber is not None and hasattr(self.grabber, "close"):
            self.grabber.close()

    def tick(self) -> list[SavedEvent]:
        """One scan of every monitor. Returns what was saved (for tests)."""
        with self._lock:
            session = self._session
        if session is None or not self._active.is_set():
            return []
        events = []
        for idx, mon in enumerate(self.grabber.monitors()):
            ev = self._scan_monitor(idx, mon, session)
            if ev:
                events.append(ev)
        return events

    def _scan_monitor(self, idx: int, mon, session: Session) -> SavedEvent | None:
        st = self._states.setdefault(idx, MonitorState())
        frame = self.grabber.grab(mon)
        sig = signature(frame)
        prev, prev_sig = st.prev, st.prev_sig
        st.prev, st.prev_sig = frame, sig
        stable = prev_sig is not None and not changed(sig, prev_sig)
        h, w = frame.shape[:2]

        # same question still on screen, identical where it was read: confirmed without OCR
        if st.pending is not None:
            rois = st.pending.rois(w, h)
            if not changed(sig, st.pending_sig) and same_pixels(frame, st.pending_frame, rois):
                st.pending_count += 1
                return self._maybe_confirm(st, mon, frame, st.pending, session)

        # the thumbnail can miss a page that only differs in its text (same layout,
        # short question): the header and tag themselves are compared too
        is_new = changed(sig, st.sig) or (
            st.sig is not None and bool(st.rois) and not same_pixels(frame, st.read, st.rois))
        if not is_new and st.pending is None and not st.need_full:
            return None

        det: Detection | None = None
        if st.rois and (is_new or st.pending is not None):
            det = self.detector.detect(frame, st.rois, hint=st.anchors)
        st.sig, st.read = sig, frame
        if det is None:
            now = self.clock()
            if st.rois and empty(frame, st.rois):
                st.blank_since = st.blank_since if st.blank_since is not None else now
            else:
                st.blank_since = None
            loading = st.blank_since is not None and now - st.blank_since < BLANK_WAIT
            if not stable or loading or now - st.last_full < self.cfg.full_scan_interval_s:
                # still loading/animating, or just read: look again on a later tick
                st.need_full = True
                st.pending, st.pending_count = None, 0
                return None
            st.last_full, st.need_full = now, False
            det = self.detector.detect(frame, hint=st.anchors)
        if det is not None:  # kept after a miss: a blank loading frame doesn't lose them
            st.rois, st.anchors = det.rois(w, h), [det.tag_box, det.question_box]

        pilot = self.autopilot is not None and self.autopilot.enabled
        if det is None or (det.question in session.saved and det.question not in session.tall
                           and (not pilot or det.question in session.handled)):
            st.pending, st.pending_count = None, 0
            return None

        same = (st.pending is not None and st.pending.key() == det.key()
                and not changed(sig, st.pending_sig))
        count = st.pending_count + 1 if same else 1
        if not same and stable and same_pixels(frame, prev, det.rois(w, h)):
            count += 1  # the previous frame showed exactly this too
        st.pending, st.pending_frame, st.pending_sig, st.pending_count = det, frame, sig, count
        return self._maybe_confirm(st, mon, frame, det, session)

    def _maybe_confirm(self, st: MonitorState, mon, frame: np.ndarray, det: Detection,
                       session: Session) -> SavedEvent | None:
        if st.pending_count < max(1, int(self.cfg.confirm_scans)):
            return None
        st.pending, st.pending_frame, st.pending_count = None, None, 0
        pilot = self.autopilot is not None and self.autopilot.enabled
        ev = None
        if det.total:
            session.totals[det.total] = session.totals.get(det.total, 0) + 1
            session.total = max(session.totals, key=session.totals.get)
        if det.question not in session.saved:
            ev = self._save(frame, det, session, mon)
        elif det.question in session.tall:  # a long question put off earlier: now whole
            self._finish_tall(mon, frame, det, session)
        if det.question in session.tall:  # still put off: look again soon, same screen or not
            st.sig, st.last_full = None, -1e9
            st.prev = st.prev_sig = None
        if pilot and det.question in session.saved and det.question not in session.handled:
            session.handled.add(det.question)  # screenshot first, then the answer
            self._pilot(mon, frame, det, session)
            st.sig, st.last_full = None, -1e9  # the page may have moved on: look again now
            st.prev = st.prev_sig = None
        return ev

    def _whole_question(self, mon, frame: np.ndarray, det: Detection) -> np.ndarray | None:
        """A question taller than the screen: one stitched picture of all of it.
        None: not now (mouse in use, page changing): try again when it's back."""
        if self.autopilot is None or not self.cfg.scroll_capture or self.cfg.capture == "all":
            return frame
        try:
            return self.autopilot.full_page(self.grabber, mon, frame, det)
        except Exception:
            log.exception("Long-question capture failed; saving the screen as it is")
            return frame

    def _finish_tall(self, mon, frame: np.ndarray, det: Detection, session: Session) -> None:
        tall = self._whole_question(mon, frame, det)
        if tall is None:  # still not now
            if getattr(self.autopilot, "deferred", "") == "page":
                n = session.unsettled[det.question] = session.unsettled.get(det.question, 0) + 1
                if n >= MAX_UNSETTLED:
                    session.tall.discard(det.question)
                    log.info("Q%s: the page never held still; keeping the plain screenshot",
                             det.question)
            return
        session.tall.discard(det.question)
        path = session.paths.get(det.question)
        if tall is not frame and path is not None:
            try:
                save_png(tall, path)
                log.info("Q%s saved whole (long question)", det.question)
            except OSError as e:
                log.error("Could not save the full-length %s: %s", path, e)

    def _pilot(self, mon, frame: np.ndarray, det: Detection, session: Session) -> None:
        if session.total and det.total != session.total:
            det = replace(det, total=session.total)  # the sheet gets the test's real length
        try:
            out = self.autopilot.handle(self.grabber, mon, frame, det, session.folder)
        except Exception:
            log.exception("Autopilot failed on Q%s", det.question)
            return
        if out.retry:  # it had clicked already: only a few more goes
            n = session.tries[det.question] = session.tries.get(det.question, 0) + 1
            if n < MAX_TRIES:
                session.handled.discard(det.question)  # again when it's back on screen
        elif out.later:  # nothing clicked yet: again as soon as you leave the mouse alone
            n = session.waits[det.question] = session.waits.get(det.question, 0) + 1
            if n < MAX_WAITS:
                session.handled.discard(det.question)
        try:
            self.on_answer(out)
        except Exception:
            log.exception("on_answer callback failed")

    def _flush_sheet(self) -> None:
        try:
            err = self.autopilot.flush()
        except Exception:
            log.exception("Writing the answers failed")
            return
        if err is not None:
            self.on_sheet(err)

    def _save(self, frame: np.ndarray, det: Detection, session: Session,
              mon=None) -> SavedEvent | None:
        if self.cfg.capture == "all" and hasattr(self.grabber, "all_monitors"):
            frame = self.grabber.grab(self.grabber.all_monitors())
        path = build_path(session.folder, self.cfg.filename_template, self.cfg.if_exists,
                          question=det.question, total=det.total or "", status=det.status)
        if path is None:
            session.saved.add(det.question)
            log.info("Q%s already exists, skipped", det.question)
            return None
        later = False
        if mon is not None:  # a long question: one tall picture, written once (a file written
            whole = self._whole_question(mon, frame, det)  # twice keeps Explorer's thumbnail
            if whole is None:  # maker busy with it, and in your way when you delete it)
                later = True  # not now (mouse in use, page moving): the screen now, whole later
                if getattr(self.autopilot, "deferred", "") == "page":
                    session.unsettled[det.question] = 1
            else:
                frame = whole
        try:
            save_png(frame, path)
        except OSError as e:  # folder gone, drive unplugged, disk full, no permission...
            # not marked as saved: it is tried again when the page is shown again
            log.error("Could not save %s: %s", path, e)
            self.on_error(f"Can't save to {session.folder}: {e.strerror or e}")
            return None
        session.saved.add(det.question)
        session.paths[det.question] = path
        log.info("Saved %s (Q%s %s, conf %.2f)", path, det.question, det.status, det.confidence)
        ev = SavedEvent(path, det)
        try:
            self.on_saved(ev)
        except Exception:
            log.exception("on_saved callback failed")
        if later:
            session.tall.add(det.question)
        return ev
