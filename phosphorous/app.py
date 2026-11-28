"""Phosphorous - tray app entry point.

Threads:
  main     tkinter loop (hidden root, folder picker, the tiny popup)
  tray     pystray icon + menu
  hotkey   Win32 RegisterHotKey message loop
  watcher  screen grabbing + local OCR + saving
Everything that touches tkinter is marshalled onto the main thread via a queue.
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import subprocess
import sys
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import filedialog

from PIL import Image, ImageOps

from . import __version__, winutil
from .config import Config, data_dir
from .detector import Detector
from .hotkey import HotkeyListener
from .manual import ManualCapturer
from .watcher import Watcher

log = logging.getLogger("phosphorous")
ASSETS = Path(__file__).resolve().parent / "assets"


def setup_logging() -> Path:
    path = data_dir() / "phosphorous.log"
    handlers: list[logging.Handler] = [RotatingFileHandler(path, maxBytes=1_000_000,
                                                           backupCount=2, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return path


def load_logo() -> Image.Image:
    """%APPDATA%/Phosphorous/logo.png overrides the bundled placeholder."""
    for p in (data_dir() / "logo.png", ASSETS / "logo.png"):
        if p.exists():
            try:
                return Image.open(p).convert("RGBA")
            except Exception:
                log.exception("Bad logo %s", p)
    return Image.new("RGBA", (64, 64), (80, 255, 160, 255))


class App:
    def __init__(self) -> None:
        self.cfg = Config.load()
        self.q: queue.Queue = queue.Queue()
        self.logo = load_logo()
        self.logo_idle = ImageOps.grayscale(self.logo.convert("RGB")).convert("RGBA")
        self.logo_idle.putalpha(self.logo.getchannel("A").point(lambda a: int(a * 0.6)))

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Phosphorous")

        from .toast import Toast

        self.toast = Toast(self.root, self.logo, self.cfg.toast_size, self.cfg.toast_opacity,
                           self.cfg.toast_ms)
        self.detector = Detector(self.cfg.ocr_max_side, set(self.cfg.statuses),
                                 self.cfg.min_confidence)

        from .capture import ScreenGrabber

        self.watcher = Watcher(self.cfg, self.detector, ScreenGrabber,
                               on_saved=lambda e: self.q.put(("saved", e)))
        self.manual = ManualCapturer(self.cfg, self.detector, ScreenGrabber,
                                     on_done=lambda r: self.q.put(("saved", r)),
                                     on_question_saved=self.watcher.mark_saved)
        self.hotkey = HotkeyListener(
            [(self.cfg.hotkey, lambda: self.q.put(("toggle", None))),
             # cursor position is taken at the moment of the key press
             (self.cfg.capture_hotkey, lambda: self.q.put(("capture", winutil.cursor_pos())))],
            on_error=lambda m: self.q.put(("error", m)))
        self.tray = self._build_tray()

    # ---- tray -------------------------------------------------------------
    def _build_tray(self):
        import pystray
        from pystray import Menu, MenuItem as Item

        def post(kind):
            return lambda icon, item: self.q.put((kind, None))

        menu = Menu(
            Item(lambda i: f"Watching  ({self.cfg.hotkey.upper()})", post("toggle"),
                 checked=lambda i: self.watcher.active, default=True),
            Item(lambda i: f"Capture now  ({self.cfg.capture_hotkey.upper()})", post("capture")),
            Menu.SEPARATOR,
            Item(lambda i: f"Save to: {self._short_folder()}", None, enabled=False),
            Item("Choose save folder…", post("choose")),
            Item("Open save folder", post("open"),
                 enabled=lambda i: bool(self.cfg.save_folder)),
            Menu.SEPARATOR,
            Item("Start with Windows", post("autostart"),
                 checked=lambda i: self.cfg.start_with_windows),
            Item("Settings file…", post("settings")),
            Menu.SEPARATOR,
            Item("Quit Phosphorous", post("quit")),
        )
        return pystray.Icon("Phosphorous", self.logo_idle, self._tooltip(), menu)

    def _short_folder(self) -> str:
        f = self.cfg.save_folder
        if not f:
            return "(not chosen)"
        return f if len(f) <= 40 else "…" + f[-39:]

    def _tooltip(self) -> str:
        state = "watching" if self.watcher.active else "idle"
        return (f"Phosphorous - {state} ({self.cfg.hotkey.upper()} watch, "
                f"{self.cfg.capture_hotkey.upper()} capture)")

    def _refresh_tray(self) -> None:
        self.tray.icon = self.logo if self.watcher.active else self.logo_idle
        self.tray.title = self._tooltip()
        try:
            self.tray.update_menu()
        except Exception:
            pass

    # ---- actions (main thread) ---------------------------------------------
    def choose_folder(self) -> bool:
        host = tk.Toplevel(self.root)
        host.overrideredirect(True)
        host.geometry("1x1+0+0")
        host.attributes("-topmost", True)
        host.lift()
        host.focus_force()
        try:
            folder = filedialog.askdirectory(parent=host, title="Phosphorous - save screenshots to",
                                             initialdir=self.cfg.save_folder or str(Path.home()),
                                             mustexist=False)
        finally:
            host.destroy()
        if not folder:
            return False
        Path(folder).mkdir(parents=True, exist_ok=True)
        self.cfg.save_folder = str(Path(folder))
        self.cfg.save()
        log.info("Save folder set to %s", self.cfg.save_folder)
        if self.watcher.active:  # new folder = new session
            self.watcher.activate(Path(self.cfg.save_folder))
        self._refresh_tray()
        return True

    def toggle(self) -> None:
        if self.watcher.active:
            self.watcher.deactivate()
            self.toast.show("off")
        else:
            if not self.cfg.save_folder or not Path(self.cfg.save_folder).is_dir():
                if not self.choose_folder():
                    return
            self.watcher.activate(Path(self.cfg.save_folder))
            self.toast.show("on")
        self._refresh_tray()

    def capture(self, cursor=None) -> None:
        if not self.cfg.save_folder or not Path(self.cfg.save_folder).is_dir():
            if not self.choose_folder():
                return
            # let the folder dialog disappear before grabbing the screen
            self.root.after(400, lambda: self.manual.request(Path(self.cfg.save_folder), cursor))
            return
        self.manual.request(Path(self.cfg.save_folder), cursor)

    def open_folder(self) -> None:
        if self.cfg.save_folder and Path(self.cfg.save_folder).is_dir():
            _open(self.cfg.save_folder)

    def toggle_autostart(self) -> None:
        self.cfg.start_with_windows = not self.cfg.start_with_windows
        try:
            winutil.set_start_with_windows(self.cfg.start_with_windows, user_choice=True)
        except Exception:
            log.exception("Could not change autostart")
        self.cfg.save()
        self._refresh_tray()

    def sync_autostart(self) -> None:
        """Keep the Run entry pointing at wherever this exe lives now."""
        try:
            winutil.set_start_with_windows(self.cfg.start_with_windows)
        except Exception:
            log.exception("Could not update autostart")

    def _pump(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "toggle":
                    self.toggle()
                elif kind == "saved":
                    self.toast.show("saved")
                elif kind == "capture":
                    if payload is None:  # from the tray menu: let the menu close first
                        self.root.after(350, self.capture)
                    else:
                        self.capture(payload)
                elif kind == "choose":
                    self.choose_folder()
                elif kind == "open":
                    self.open_folder()
                elif kind == "autostart":
                    self.toggle_autostart()
                elif kind == "settings":
                    _open(str(Config.path()))
                elif kind == "error":
                    log.error(payload)
                    self.tray.title = f"Phosphorous - {payload}"
                elif kind == "quit":
                    self.quit()
                    return
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def run(self) -> None:
        self.sync_autostart()
        self.watcher.start()
        self.manual.start()
        self.hotkey.start()
        self.tray.run_detached()
        self.root.after(80, self._pump)
        log.info("Phosphorous %s ready (hotkey %s, capture %s)", __version__, self.cfg.hotkey,
                 self.cfg.capture_hotkey)
        self.root.mainloop()

    def quit(self) -> None:
        log.info("Quitting")
        self.watcher.stop()
        self.manual.stop()
        self.hotkey.stop()
        try:
            self.tray.stop()
        except Exception:
            pass
        self.root.quit()


def _open(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path])


# --------------------------------------------------------------------------- #
# Self test (used by CI on a real Windows machine)
# --------------------------------------------------------------------------- #

def selftest(images: list[str]) -> int:
    import numpy as np

    def print(*a):  # noqa: A001 - windowed exe has no console, so log it
        log.info(" ".join(str(x) for x in a))

    from .capture import ScreenGrabber

    ok = True
    det = Detector()
    det.warm_up()
    print("OCR model loaded")
    for p in images:
        name = Path(p).stem  # e.g. Q16
        d = det.detect(np.asarray(Image.open(p).convert("RGB")))
        good = d is not None and f"Q{d.question}" == name
        ok &= good
        print(f"{'PASS' if good else 'FAIL'} {p}: {d and (d.question, d.status)}")

    g = ScreenGrabber()
    frame = g.grab(g.monitors()[0])
    print(f"Screen grab OK {frame.shape}")
    g.close()

    from .hotkey import parse_hotkey

    print("Hotkey parse OK", parse_hotkey(Config().hotkey), parse_hotkey(Config().capture_hotkey))
    for p in images:  # manual mode must read the number without needing the tag
        d = det.detect(np.asarray(Image.open(p).convert("RGB")), require_tag=False)
        good = d is not None and f"Q{d.question}" == Path(p).stem
        ok &= good
        print(f"{'PASS' if good else 'FAIL'} manual {p}: {d and (d.question, d.status)}")

    root = tk.Tk()
    root.withdraw()
    from .toast import Toast

    t = Toast(root, load_logo(), 18, 0.35, 300)
    t.show("saved")
    root.after(1500, root.quit)
    root.mainloop()
    print("Toast OK")

    import pystray

    pystray.Icon("PhosphorousTest", load_logo(), "test")
    print("Tray backend OK")
    print("SELFTEST", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="Phosphorous")
    ap.add_argument("--selftest", nargs="*", metavar="IMAGE",
                    help="check OCR/screen/popup/tray and exit")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)

    # A windowed (no console) build has no stdout/stderr; some libraries print.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    winutil.set_dpi_aware()
    setup_logging()
    if args.selftest is not None:
        return selftest(args.selftest)
    if not winutil.single_instance():
        log.info("Already running")
        return 0
    App().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
