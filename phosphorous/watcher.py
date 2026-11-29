"""Background loop that decides *when* to take a screenshot.

Per monitor, every ``scan_interval_s``:

1. Grab the screen and build a tiny thumbnail signature. If nothing changed
   since the last read and nothing is waiting for confirmation, skip OCR.
2. If the review page was found before, re-read only the two small regions
   around the tag and the question header (fast path). Otherwise run OCR on
   the whole screen (rate-limited to ``full_scan_interval_s``).
3. A capture is only taken once the same question + status has been read on
   ``confirm_scans`` consecutive, visually stable frames - so half-rendered
   pages and page transitions are never saved.
4. Each question number is saved once: never twice in a session, and (by
   default, ``if_exists="skip"``) not at all if its file is already in the
   folder - e.g. after Ctrl+F3, or when watching is restarted.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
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


@dataclass
class MonitorState:
    sig: np.ndarray | None = None
    rois: list[Box] | None = None
    last_full: float = -1e9
    pending: Detection | None = None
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


class Watcher(threading.Thread):
    def __init__(self, cfg, detector, grabber_factory: Callable,
                 on_saved: Callable[[SavedEvent], None] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 on_error: Callable[[str], None] | None = None):
        super().__init__(name="phosphorous-watcher", daemon=True)
        self.cfg = cfg
        self.detector = detector
        self.grabber_factory = grabber_factory
        self.on_saved = on_saved or (lambda e: None)
        self.on_error = on_error or (lambda m: None)
        self.clock = clock
        self._active = threading.Event()
        self._stop = threading.Event()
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
        while not self._stop.is_set():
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
            self._stop.wait(max(0.05, self.cfg.scan_interval_s - spent))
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
        is_new = changed(sig, st.sig)
        if not is_new and st.pending is None:
            return None

        det: Detection | None = None
        if st.rois:
            det = self.detector.detect(frame, st.rois)
        if det is None:
            now = self.clock()
            if now - st.last_full < self.cfg.full_scan_interval_s:
                return None  # retry on a later tick; keep old sig so it's still "new"
            st.last_full = now
            det = self.detector.detect(frame)
        st.sig = sig
        h, w = frame.shape[:2]
        st.rois = det.rois(w, h) if det else None

        if det is None or det.question in session.saved:
            st.pending, st.pending_count = None, 0
            return None

        same = (st.pending is not None and st.pending.key() == det.key()
                and not changed(sig, st.pending_sig))
        st.pending, st.pending_sig = det, sig
        st.pending_count = st.pending_count + 1 if same else 1
        if st.pending_count < max(1, int(self.cfg.confirm_scans)):
            return None

        st.pending, st.pending_count = None, 0
        return self._save(frame, det, session)

    def _save(self, frame: np.ndarray, det: Detection, session: Session) -> SavedEvent | None:
        if self.cfg.capture == "all" and hasattr(self.grabber, "all_monitors"):
            frame = self.grabber.grab(self.grabber.all_monitors())
        path = build_path(session.folder, self.cfg.filename_template, self.cfg.if_exists,
                          question=det.question, total=det.total or "", status=det.status)
        if path is None:
            session.saved.add(det.question)
            log.info("Q%s already exists, skipped", det.question)
            return None
        try:
            save_png(frame, path)
        except OSError as e:  # folder gone, drive unplugged, disk full, no permission...
            # not marked as saved: it is tried again when the page is shown again
            log.error("Could not save %s: %s", path, e)
            self.on_error(f"Can't save to {session.folder}: {e.strerror or e}")
            return None
        session.saved.add(det.question)
        log.info("Saved %s (Q%s %s, conf %.2f)", path, det.question, det.status, det.confidence)
        ev = SavedEvent(path, det)
        try:
            self.on_saved(ev)
        except Exception:
            log.exception("on_saved callback failed")
        return ev
