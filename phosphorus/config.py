"""User settings, stored as JSON in %APPDATA%\\Phosphorus\\config.json."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)
_SAVE_LOCK = threading.Lock()  # Settings (main thread) and the updater both save


OLD_NAME = "Phosphorous"  # the app's name (misspelt) before 0.6.0


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    d = base / "Phosphorus"
    if not d.exists():
        _move_old_settings(base / OLD_NAME, d)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _move_old_settings(old: Path, new: Path) -> None:
    """Bring settings, logo and log over from before the rename (once)."""
    if not old.is_dir():
        return
    try:
        old.rename(new)  # the old app isn't running any more: just rename the folder
        return
    except OSError:
        pass
    import shutil  # something holds a file in it: copy what can be copied

    try:
        shutil.copytree(old, new, dirs_exist_ok=True,
                        ignore=lambda d, names: [n for n in names if n.endswith(".log")])
    except (OSError, shutil.Error):
        pass


ALL_STATUSES = ("CORRECT", "INCORRECT", "NOT ANSWERED", "UNANSWERED")
OLD_TOAST = (18, 0.35, 1100)
NEW_TOAST = (30, 0.7, 1600)


@dataclass
class Config:
    save_folder: str = ""
    # "ctrl x3" = tap Ctrl three times; key combinations like "ctrl+f2" work too
    hotkey: str = "ctrl x3"            # start/stop watching
    capture_hotkey: str = "ctrl+shift x3"  # screenshot right now, tag not required
    # File name without extension. Fields: {question} {total} {status}
    filename_template: str = "Q{question}"
    manual_filename_template: str = "Q{question}"  # for the capture hotkey
    # When the file already exists: "number" -> "Q16 (2).png", "overwrite", "skip"
    # one file per question: watching skips a question already in the folder,
    # Ctrl+F3 replaces it. "number" keeps every copy (Q16 (2).png ...).
    if_exists: str = "skip"
    # Which result tags count as a review screen (every question: right, wrong, skipped).
    statuses: list[str] = field(default_factory=lambda: list(ALL_STATUSES))
    # "monitor" = the screen the question is on, "all" = every monitor stitched.
    capture: str = "monitor"
    scan_interval_s: float = 0.4       # how often the screen is checked
    full_scan_interval_s: float = 1.0  # min gap between whole-screen OCR passes
    confirm_scans: int = 2             # identical reads needed before saving
    min_confidence: float = 0.5
    ocr_max_side: int = 2048
    toast_size: int = 30               # logical px (scaled for DPI)
    toast_opacity: float = 0.7
    toast_ms: int = 1600
    toast_corner: str = "left"         # bottom-"left" or bottom-"right" of the screen
    # After each saved question: write it in Answers.xlsx; for wrong ones click
    # "Show Answer", read the right option, then "Hide Answer".
    record_answers: bool = True
    # A question that doesn't fit on the screen: scroll through it and save one
    # tall picture (the page is scrolled back afterwards).
    scroll_capture: bool = True
    sheet_rows: int = 40               # question numbers written up front
    start_with_windows: bool = True
    check_for_updates: bool = True
    update_repo: str = "psyduck-z/Phosphorous"
    last_update_check: float = 0.0
    version: int = 7  # settings format; bumped when a default must be re-applied

    @classmethod
    def path(cls) -> Path:
        return data_dir() / "config.json"

    @classmethod
    def load(cls) -> "Config":
        p = cls.path()
        cfg = cls()
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                known = {f.name for f in fields(cls)}
                for k, v in raw.items():
                    if k in known:
                        setattr(cfg, k, v)
                ver = raw.get("version", 1)
                if ver < 2:
                    # v1 wrote start_with_windows=false before the user chose
                    cfg.start_with_windows = True
                if ver < 3 and (cfg.toast_size, cfg.toast_opacity, cfg.toast_ms) == OLD_TOAST:
                    # the first popup was too faint to notice; only replaced if never changed
                    cfg.toast_size, cfg.toast_opacity, cfg.toast_ms = NEW_TOAST
                if ver < 4 and cfg.if_exists == "number":
                    cfg.if_exists = "skip"  # old default made Q16 (2).png duplicates
                if ver < 5:
                    # shortcuts became taps; the popup moved to the left
                    if cfg.hotkey == "ctrl+f2":
                        cfg.hotkey = "ctrl x3"
                    if cfg.capture_hotkey == "ctrl+f3":
                        cfg.capture_hotkey = "ctrl+shift x3"
                    cfg.toast_corner = "left"
                if ver < 6:  # faster scanning (only if never changed)
                    if cfg.scan_interval_s == 0.6:
                        cfg.scan_interval_s = 0.4
                    if cfg.full_scan_interval_s == 2.0:
                        cfg.full_scan_interval_s = 1.0
                if ver < 7 and sorted(cfg.statuses) == ["CORRECT", "INCORRECT"]:
                    cfg.statuses = list(ALL_STATUSES)  # skipped questions are captured too
                cfg.version = 7
            except Exception:
                log.exception("Could not read %s, using defaults", p)
                try:  # keep it for a look (a hand edit gone wrong), don't just overwrite it
                    os.replace(p, p.with_name("config (unreadable).json"))
                except OSError:
                    pass
                cfg = cls()
        cfg.save()  # writes any new defaults so they are discoverable
        return cfg

    def save(self) -> None:
        """Written whole or not at all (new file, then swapped in): a crash or two
        saves at once can't leave a half-written file that resets everything."""
        try:
            with _SAVE_LOCK:
                p = self.path()
                tmp = p.with_name(f"{p.name}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
                os.replace(tmp, p)
        except Exception:
            log.exception("Could not write config")
