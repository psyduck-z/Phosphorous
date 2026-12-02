"""Screen grabbing (mss) and saving."""

from __future__ import annotations

import re
import time
from pathlib import Path

import numpy as np
from PIL import Image


class ScreenGrabber:
    """Must be created and used on a single thread (mss is not thread-safe)."""

    def __init__(self) -> None:
        import mss

        self._sct = mss.mss()

    def monitors(self) -> list[dict]:
        # mss: [0] is the virtual screen spanning all monitors, [1:] are real ones
        return list(self._sct.monitors[1:]) or [self._sct.monitors[0]]

    def all_monitors(self) -> dict:
        return self._sct.monitors[0]

    def grab(self, mon: dict) -> np.ndarray:
        shot = self._sct.grab(mon)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        return np.ascontiguousarray(bgra[:, :, 2::-1])  # -> RGB

    def close(self) -> None:
        self._sct.close()


_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def build_path(folder: Path, template: str, if_exists: str, **fields) -> Path | None:
    try:
        name = template.format(**fields)
    except Exception:  # a template Settings let through: {question.x}, {status[0]}...
        name = "Q{question}".format(**fields)
    name = _BAD.sub("_", name).strip(" .") or "capture"
    p = folder / f"{name}.png"
    if not p.exists() or if_exists == "overwrite":
        return p
    if if_exists == "skip":
        return None
    n = 2
    while (folder / f"{name} ({n}).png").exists():
        n += 1
    return folder / f"{name} ({n}).png"


def save_png(img: np.ndarray, path: Path, tries: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".png.part")
    Image.fromarray(img).save(tmp, "PNG", compress_level=3)
    for i in range(tries):
        try:
            tmp.replace(path)
            return
        except PermissionError:  # Explorer's thumbnail maker (COM Surrogate) is reading the
            if i == tries - 1:   # old one: it lets go in a moment
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.2)
