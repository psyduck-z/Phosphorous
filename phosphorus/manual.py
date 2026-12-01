"""Ctrl+F3: take a screenshot right now and name it after the question number.

Unlike watching mode this does not need the CORRECT/INCORRECT tag. The screen
is grabbed the instant the key is pressed (OCR runs afterwards, so the delay
never changes what is saved). If no question number can be read anywhere, the
screenshot is still kept, named with the date and time, because you asked for it.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .capture import build_path, save_png
from .detector import Detection

log = logging.getLogger(__name__)


@dataclass
class ManualResult:
    path: Path
    detection: Detection | None
    frame: np.ndarray | None = None  # the screen as grabbed (before any stitching)
    monitor: dict | None = None


def pick_screen(frames: list[np.ndarray], detector) -> tuple[int, Detection | None]:
    """Which monitor shows a question? Prefer one with the result tag."""
    found: list[tuple[int, Detection]] = []
    for i, f in enumerate(frames):
        d = detector.detect(f, require_tag=False)
        if d is not None:
            found.append((i, d))
    if not found:
        return 0, None
    found.sort(key=lambda t: (t[1].status == "", -t[1].confidence))
    return found[0]


def monitor_at(monitors: list[dict], point: tuple[int, int] | None) -> int | None:
    if point is None:
        return None
    x, y = point
    for i, m in enumerate(monitors):
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            return i
    return None


def capture_now(cfg, detector, grabber, folder: Path, cursor: tuple[int, int] | None = None,
                now: Callable[[], float] = time.time, pager: Callable | None = None
                ) -> ManualResult:
    monitors = grabber.monitors()
    frames = [grabber.grab(m) for m in monitors]  # grab first, think later
    whole = grabber.grab(grabber.all_monitors()) if cfg.capture == "all" else None

    idx, det = pick_screen(frames, detector)
    if det is None:  # nothing recognised: keep the screen the mouse is on
        idx = monitor_at(monitors, cursor) or 0
    image = whole if whole is not None else frames[idx]
    if whole is None and det is not None and pager is not None and cfg.scroll_capture:
        try:  # a question taller than the screen: one stitched picture of all of it
            paged = pager(grabber, monitors[idx], image, det)
            if paged is not None:  # None: not now (mouse in use): the screen as it is
                image = paged
        except Exception:
            log.exception("Long-question capture failed; saving the screen as it is")

    if det is not None:
        # One file per question: a key press is never dropped, it replaces the
        # earlier shot of that question (unless the user wants every copy).
        mode = "number" if cfg.if_exists == "number" else "overwrite"
        path = build_path(folder, cfg.manual_filename_template, mode, question=det.question,
                          total=det.total or "", status=det.status or "UNKNOWN")
    else:
        stamp = time.strftime("%Y-%m-%d %H%M%S", time.localtime(now()))
        path = build_path(folder, f"Screenshot {stamp}", "number", question="", total="",
                          status="")
    save_png(image, path)
    log.info("Manual capture -> %s (%s)", path,
             f"Q{det.question} {det.status or 'no tag'}" if det else "no question found")
    return ManualResult(path, det, frames[idx], monitors[idx])


class ManualCapturer(threading.Thread):
    """Runs captures one at a time off the UI thread."""

    def __init__(self, cfg, detector, grabber_factory: Callable,
                 on_done: Callable[[ManualResult], None],
                 on_question_saved: Callable[[int], None] = lambda q: None,
                 on_error: Callable[[str], None] = lambda m: None,
                 pager: Callable | None = None, recorder: Callable | None = None):
        super().__init__(name="phosphorus-manual", daemon=True)
        self.pager = pager
        self.recorder = recorder  # (grabber, mon, frame, det, folder): fill in Answers.xlsx
        self.cfg = cfg
        self.detector = detector
        self.grabber_factory = grabber_factory
        self.on_done = on_done
        self.on_question_saved = on_question_saved
        self.on_error = on_error
        self.q: queue.Queue = queue.Queue()

    def request(self, folder: Path, cursor: tuple[int, int] | None = None) -> None:
        self.q.put((Path(folder), cursor))

    def stop(self) -> None:
        self.q.put(None)

    def run(self) -> None:
        grabber = None
        while True:
            job = self.q.get()
            if job is None:
                break
            try:
                if grabber is None:
                    grabber = self.grabber_factory()
                res = capture_now(self.cfg, self.detector, grabber, *job, pager=self.pager)
                if res.detection is not None:
                    self.on_question_saved(res.detection.question)
                self.on_done(res)
                det = res.detection
                if self.recorder is not None and det is not None and det.status:
                    try:  # logged like a watched question (after the screenshot)
                        self.recorder(grabber, res.monitor, res.frame, det, job[0])
                    except Exception:
                        log.exception("Recording the answer of a manual capture failed")
            except OSError as e:
                log.exception("Manual capture failed")
                self.on_error(f"Can't save to {job[0]}: {e.strerror or e}")
            except Exception as e:
                log.exception("Manual capture failed")
                self.on_error(f"Capture failed: {e}")
                grabber = None
