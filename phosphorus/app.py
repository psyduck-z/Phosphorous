"""Phosphorus - tray app entry point.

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
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import filedialog

from PIL import Image, ImageOps

from . import __version__, updater, winutil
from .config import Config, data_dir
from .detector import Detector
from .hotkey import HotkeyListener
from .manual import ManualCapturer
from .watcher import Watcher

log = logging.getLogger("phosphorus")
ASSETS = Path(__file__).resolve().parent / "assets"


def setup_logging() -> Path:
    path = data_dir() / "phosphorus.log"
    handlers: list[logging.Handler] = [RotatingFileHandler(path, maxBytes=1_000_000,
                                                           backupCount=2, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return path


def load_logo() -> Image.Image:
    """%APPDATA%/Phosphorus/logo.png overrides the bundled placeholder."""
    for p in (data_dir() / "logo.png", ASSETS / "logo.png"):
        if p.exists():
            try:
                return Image.open(p).convert("RGBA")
            except Exception:
                log.exception("Bad logo %s", p)
    return Image.new("RGBA", (64, 64), (80, 255, 160, 255))


class App:
    def __init__(self, q: queue.Queue | None = None) -> None:
        self.cfg = Config.load()
        self.q: queue.Queue = q or queue.Queue()
        self.logo = load_logo()
        self.logo_idle = ImageOps.grayscale(self.logo.convert("RGB")).convert("RGBA")
        self.logo_idle.putalpha(self.logo.getchannel("A").point(lambda a: int(a * 0.6)))

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Phosphorus")

        from .toast import Toast

        self._Toast = Toast
        self.toast = Toast(self.root, self.logo, self.cfg.toast_size, self.cfg.toast_opacity,
                           self.cfg.toast_ms, self.cfg.toast_corner)
        self._preview = None
        self.detector = Detector(self.cfg.ocr_max_side, set(self.cfg.statuses),
                                 self.cfg.min_confidence)

        from .capture import ScreenGrabber

        save_error = lambda m: self.q.put(("save_error", m))  # noqa: E731
        from .autopilot import Autopilot

        self.autopilot = Autopilot(self.cfg, self.detector, winutil.Mouse())
        self.watcher = Watcher(self.cfg, self.detector, ScreenGrabber,
                               on_saved=lambda e: self.q.put(("saved", e)), on_error=save_error,
                               autopilot=self.autopilot,
                               on_answer=lambda o: self.q.put(("answer", o)),
                               on_sheet=lambda m: self.q.put(("sheet", m)))
        self.manual = ManualCapturer(self.cfg, self.detector, ScreenGrabber,
                                     on_done=lambda r: self.q.put(("saved", r)),
                                     on_question_saved=self.watcher.mark_saved,
                                     on_error=save_error,
                                     pager=lambda g, m, f, d: self.autopilot.full_page(
                                         g, m, f, d, alive=lambda: True),
                                     recorder=self._record_manual)
        self.hotkey = self._make_hotkeys()
        self.settings_win = None
        self.update_info: updater.UpdateInfo | None = None
        self.update_state = "idle"  # idle|checking|current|offline|downloading|failed
        self.update_progress = 0.0
        self.update_error = ""  # why the last check couldn't reach GitHub
        self.hotkey_problem = ""
        self.save_problem = ""
        self.sheet_problem = ""
        self.answer_count = 0  # questions with their answer in Answers.xlsx since the app started
        self._answered: set[tuple[str, int]] = set()  # (folder, question): each counted once
        self.last_answer = None  # autopilot.Outcome
        self.session_count = 0  # screenshots saved since the app started (Settings shows it)
        self.last_saved: Path | None = None
        self.last_saved_at = 0.0
        self._last_fail_toast = 0.0
        self._problem_shown = False
        self.tray = self._build_tray()

    @property
    def problem(self) -> str:
        return self.hotkey_problem or self.save_problem or self.sheet_problem

    def _make_hotkeys(self) -> HotkeyListener:
        return HotkeyListener(
            [(self.cfg.hotkey, lambda: self.q.put(("toggle", None))),
             # cursor position is taken at the moment of the key press
             (self.cfg.capture_hotkey, lambda: self.q.put(("capture", winutil.cursor_pos())))],
            on_error=lambda m: self.q.put(("error", m)))

    # ---- tray -------------------------------------------------------------
    def _build_tray(self):
        import pystray
        from pystray import Menu, MenuItem as Item

        def post(kind):
            return lambda icon, item: self.q.put((kind, None))

        menu = Menu(
            Item(lambda i: f"Phosphorus {__version__}  ·  "
                           f"{'Watching' if self.watcher.active else 'Idle'}", None, enabled=False),
            Item(lambda i: f"⚠ {self.problem}", post("settings"),
                 visible=lambda i: bool(self.problem)),
            Menu.SEPARATOR,
            Item(lambda i: f"Watching\t{_keys(self.cfg.hotkey)}", post("toggle"),
                 checked=lambda i: self.watcher.active),
            Item(lambda i: f"Capture now\t{_keys(self.cfg.capture_hotkey)}", post("capture")),
            Menu.SEPARATOR,
            Item("Open save folder", post("open"), enabled=lambda i: bool(self.cfg.save_folder)),
            Item("Settings…", post("settings"), default=True),
            Item(lambda i: f"Update to {self.update_info.version}…" if self.update_info else "",
                 post("install"), visible=lambda i: self.update_info is not None),
            Menu.SEPARATOR,
            Item("Quit", post("quit")),
        )
        return pystray.Icon("Phosphorus", self.logo_idle, self._tooltip(), menu)

    def _tooltip(self) -> str:
        if self.problem:
            return f"Phosphorus - {self.problem}"[:127]
        state = "watching" if self.watcher.active else "idle"
        upd = f" · update {self.update_info.version} available" if self.update_info else ""
        return f"Phosphorus {state} · {_keys(self.cfg.hotkey)} watch · {_keys(self.cfg.capture_hotkey)} capture{upd}"[:127]

    def _refresh_tray(self) -> None:
        self.tray.icon = self.logo if self.watcher.active else self.logo_idle
        self.tray.title = self._tooltip()
        try:
            self.tray.update_menu()
        except Exception:
            pass
        if self.settings_win and self.settings_win.exists():
            self.settings_win.refresh()

    # ---- dialogs -------------------------------------------------------------
    def _host(self) -> tk.Toplevel:
        """Invisible topmost parent so dialogs come to the front."""
        host = tk.Toplevel(self.root)
        host.overrideredirect(True)
        host.geometry("1x1+0+0")
        host.attributes("-topmost", True)
        host.lift()
        host.focus_force()
        return host

    def ask(self, title: str, text: str) -> bool:
        from tkinter import messagebox

        host = self._host()
        try:
            return messagebox.askyesno(title, text, parent=host)
        finally:
            host.destroy()

    def notice(self, title: str, text: str) -> None:
        """A message that doesn't hold anything up (unlike tell): hotkeys, toasts
        and watching keep working while it's open. A newer one replaces it."""
        from tkinter import ttk

        self._close_notice()
        win = self._notice = tk.Toplevel(self.root)
        win.title(title)
        win.resizable(False, False)
        ttk.Label(win, text=text, justify="left", wraplength=440, padding=(18, 16, 18, 8)).pack()
        ttk.Button(win, text="OK", command=win.destroy).pack(pady=(0, 14))
        win.attributes("-topmost", True)  # in front once, then like any window
        win.after(300, lambda: win.winfo_exists() and win.attributes("-topmost", False))

    def _close_notice(self) -> None:
        old, self._notice = getattr(self, "_notice", None), None
        if old is not None:
            try:
                old.destroy()
            except tk.TclError:
                pass

    def tell(self, title: str, text: str) -> None:
        from tkinter import messagebox

        host = self._host()
        try:
            messagebox.showinfo(title, text, parent=host)
        finally:
            host.destroy()

    def _record_manual(self, grabber, mon, frame, det, folder) -> None:
        """Capture-now (manual thread): fill in Answers.xlsx like watching does."""
        if not self.autopilot.enabled:
            return
        out = self.autopilot.handle(grabber, mon, frame, det, folder, alive=lambda: True)
        if not (out.retry or out.later):
            self.watcher.mark_handled(det.question)
        self.q.put(("answer", out))

    # ---- actions (main thread) ---------------------------------------------
    def choose_folder(self) -> bool:
        host = self._host()
        try:
            folder = filedialog.askdirectory(parent=host, title="Phosphorus - save screenshots to",
                                             initialdir=self.cfg.save_folder
                                             or str(winutil.pictures_dir()),
                                             mustexist=False)
        finally:
            host.destroy()
        if not folder:
            return False
        self._set_folder(folder)
        return True

    def _set_folder(self, folder: str) -> None:
        Path(folder).mkdir(parents=True, exist_ok=True)
        changed = str(Path(folder)) != self.cfg.save_folder
        self.cfg.save_folder = str(Path(folder))
        self.cfg.save()
        log.info("Save folder set to %s", self.cfg.save_folder)
        if changed and self.watcher.active:  # new folder = new session
            self.watcher.activate(Path(self.cfg.save_folder))
        self._refresh_tray()

    def toggle(self) -> None:
        if self.watcher.active:
            self.watcher.deactivate()
            self.toast.show("off")
            self._report_missing()
        else:
            if not self.cfg.save_folder or not Path(self.cfg.save_folder).is_dir():
                if not self.choose_folder():
                    return
            self._close_notice()  # it mustn't sit over the page being watched
            self.watcher.activate(Path(self.cfg.save_folder))
            self.toast.show("on")
        self._refresh_tray()

    def _report_missing(self) -> None:
        """After watching: say which questions of the test weren't captured."""
        try:
            total, missing = self.watcher.missing()
        except Exception:
            log.exception("Could not work out the missed questions")
            return
        if not total:
            return
        if not missing:
            log.info("Session: all %d questions captured", total)
            return
        log.info("Session: %d of %d captured; not captured: %s", total - len(missing), total,
                 ", ".join(f"Q{q}" for q in missing))
        shown = ", ".join(f"Q{q}" for q in missing[:30]) + (" ..." if len(missing) > 30 else "")
        self.notice("Phosphorus - questions not captured",
                  f"{total - len(missing)} of {total} questions captured.\n\n"
                  f"Not captured yet: {shown}\n\n"
                  f"Open those with watching on ({self.cfg.hotkey}) and they're added.")

    def capture(self, cursor=None) -> None:
        if not self.cfg.save_folder or not Path(self.cfg.save_folder).is_dir():
            if not self.choose_folder():
                return
            # let the folder dialog disappear before grabbing the screen
            self.root.after(400, lambda: self.manual.request(Path(self.cfg.save_folder), cursor))
            return
        self.manual.request(Path(self.cfg.save_folder), cursor)

    def open_path(self, path: str) -> None:
        _open(path)

    def reveal(self, path: Path) -> None:
        """Open the folder with this file selected."""
        if sys.platform == "win32" and path.exists():
            subprocess.Popen(["explorer", f"/select,{path}"])
        else:
            _open(str(path.parent))

    def open_folder(self) -> None:
        if self.cfg.save_folder and Path(self.cfg.save_folder).is_dir():
            _open(self.cfg.save_folder)

    def sync_autostart(self, user_choice: bool = False) -> None:
        """Keep the Run entry pointing at wherever this exe lives now."""
        try:
            winutil.set_start_with_windows(self.cfg.start_with_windows, user_choice=user_choice)
        except Exception:
            log.exception("Could not update autostart")

    # ---- settings window ------------------------------------------------------
    def open_settings(self) -> None:
        if self.settings_win and self.settings_win.exists():
            self.settings_win.focus()
            return
        from .settings_ui import SettingsWindow

        self.settings_win = SettingsWindow(self, self.root, self.logo, self.apply_settings)
        log.info("Settings window shown")

    def preview_toast(self, size: int, opacity: float, corner: str | None = None) -> None:
        if self._preview is not None:
            try:
                self._preview.win.destroy()
            except tk.TclError:
                pass
        self._preview = self._Toast(self.root, self.logo, size, opacity, self.cfg.toast_ms,
                                    corner or self.cfg.toast_corner)
        self._preview.show("saved")

    def apply_settings(self, changes: dict) -> None:
        old = {k: getattr(self.cfg, k) for k in changes}
        folder = changes.pop("save_folder")
        for k, v in changes.items():
            setattr(self.cfg, k, v)
        self.cfg.save()
        if folder and folder != old["save_folder"]:
            self._set_folder(folder)
        if (self.cfg.hotkey, self.cfg.capture_hotkey) != (old["hotkey"], old["capture_hotkey"]) \
                or self.hotkey_problem:
            self.hotkey_problem = ""
            self.hotkey.stop()
            self.hotkey.join(timeout=2)
            self.hotkey = self._make_hotkeys()
            self.hotkey.start()
            # tell the user right away if the new shortcut can't be used
            if self.hotkey.registered.wait(2.0) and self.hotkey.errors:
                self.hotkey_problem = self.hotkey.errors[0]
                self.tell("Phosphorus", "\n".join(self.hotkey.errors)
                          + "\n\nPick a different shortcut in Settings.")
        if (self.cfg.toast_size, self.cfg.toast_opacity) != (old["toast_size"], old["toast_opacity"]):
            self.toast.win.destroy()
            self.toast = self._Toast(self.root, self.logo, self.cfg.toast_size,
                                     self.cfg.toast_opacity, self.cfg.toast_ms,
                                     self.cfg.toast_corner)
        self.toast.corner = self.cfg.toast_corner
        if self.cfg.start_with_windows != old["start_with_windows"]:
            self.sync_autostart(user_choice=True)
        log.info("Settings saved")
        self._refresh_tray()

    # ---- updates --------------------------------------------------------------
    def _auto_update_loop(self) -> None:
        import threading

        def loop():
            time.sleep(45)  # let sign-in settle; never slow down startup
            while not self._stopping:
                if self.cfg.check_for_updates and updater.due(self.cfg.last_update_check):
                    self._check(manual=False)
                time.sleep(3600)

        threading.Thread(target=loop, name="phosphorus-updates", daemon=True).start()

    def _check(self, manual: bool) -> None:
        """Runs on a worker thread."""
        self.q.put(("update_state", "checking"))
        try:
            info = updater.check(self.cfg.update_repo)
        except Exception as e:  # offline, or GitHub answered something unexpected
            if not isinstance(e, ConnectionError):
                log.exception("Update check failed")
            self.update_error = str(e)
            self.q.put(("update_result", ("offline", None, manual)))
            return
        self.update_error = ""
        self.cfg.last_update_check = time.time()
        self.cfg.save()
        self.q.put(("update_result", ("current" if info is None else "available", info, manual)))

    def check_updates_now(self) -> None:
        import threading

        threading.Thread(target=self._check, args=(True,), daemon=True).start()

    def install_update(self) -> None:
        info = self.update_info
        if info is None or self.update_state == "downloading":
            return
        if not updater.can_self_update():
            self.tell("Phosphorus", "This copy runs from source. Update it with:  git pull")
            return
        if not updater.writable(updater.app_dir()):
            self.tell("Phosphorus", f"Phosphorus can't update itself in\n{updater.app_dir()}\n\n"
                      "Download Phosphorus-Setup.exe from the release page that opens now.")
            _open(info.page or f"https://github.com/{self.cfg.update_repo}/releases/latest")
            return
        notes = f"\n\n{info.notes[:600]}" if info.notes else ""
        if not self.ask("Update Phosphorus",
                        f"Install version {info.version}? (you have {__version__})\n\n"
                        f"Phosphorus will close for a few seconds and reopen by itself.{notes}"):
            return
        import tempfile
        import threading

        def work():
            try:
                z = updater.download(info, Path(tempfile.gettempdir()) / "Phosphorus-update",
                                     progress=lambda f: self.q.put(("update_progress", f)))
                self.q.put(("update_ready", z))
            except Exception as e:
                log.exception("Update download failed")
                self.q.put(("update_failed", str(e)))

        self.update_state = "downloading"
        self.update_progress = 0.0
        self._refresh_tray()
        threading.Thread(target=work, name="phosphorus-download", daemon=True).start()

    def _finish_update(self, zip_path: Path) -> None:
        try:
            if self.update_info is not None and self.update_info.kind == "setup":
                updater.run_setup(zip_path)
            else:
                updater.apply(zip_path, updater.app_dir(), os.getpid(),
                              data_dir() / "phosphorus.log")
        except Exception as e:
            log.exception("Update failed")
            self.update_state = "failed"
            self.tell("Phosphorus", f"The update couldn't be installed:\n{e}")
            self._refresh_tray()
            return
        self.quit()

    # ---- event pump -------------------------------------------------------------
    def _pump(self) -> None:
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(kind, payload)
            except Exception:  # one bad event must never stop the pump (hotkeys, popup...)
                log.exception("Handling %s failed", kind)
            if kind == "quit":
                return
        self.root.after(80, self._pump)

    def _handle(self, kind: str, payload) -> None:
        if kind == "toggle":
            self.toggle()
        elif kind == "saved":
            self.toast.show("saved")
            self.session_count += 1
            self.last_saved, self.last_saved_at = payload.path, time.time()
            self.save_problem = ""
            self._refresh_tray()
        elif kind == "answer":
            if payload.correct and payload.correct != "?":
                self._answered.add((self.cfg.save_folder or "", payload.question))
                self.answer_count = len(self._answered)
            self.last_answer = payload
            if payload.sheet_error != self.sheet_problem:
                self.sheet_problem = payload.sheet_error
                if payload.sheet_error:
                    self._fail_toast()
            self._refresh_tray()
        elif kind == "sheet":  # answers that waited for Excel were written (or still can't be)
            self.sheet_problem = payload
            self._refresh_tray()
        elif kind == "save_error":
            self.save_problem = payload
            self._fail_toast()
            self._refresh_tray()
        elif kind == "show":  # Phosphorus.exe was started again
            log.info("Settings opened by a second launch")
            self.open_settings()
        elif kind == "capture":
            if payload is None:  # from the tray menu: let the menu close first
                self.root.after(350, self.capture)
            else:
                self.capture(payload)
        elif kind == "open":
            self.open_folder()
        elif kind == "settings":
            self.open_settings()
        elif kind == "install":
            self.install_update()
        elif kind == "update_state":
            if self.update_state != "downloading":  # a check meanwhile mustn't re-enable Install
                self.update_state = payload
            self._refresh_tray()
        elif kind == "update_result":
            state, info, manual = payload
            if self.update_state == "downloading":  # the one being downloaded stays the one
                self._refresh_tray()
                return
            self.update_state = state if state != "available" else "idle"
            if info is not None:
                self.update_info = info
                log.info("Update %s available", info.version)
            self._refresh_tray()
        elif kind == "update_progress":
            self.update_progress = payload
            if self.settings_win and self.settings_win.exists():
                self.settings_win.refresh_update()
        elif kind == "update_ready":
            self._finish_update(payload)
        elif kind == "update_failed":
            self.update_state = "failed"
            self._refresh_tray()
            self.tell("Phosphorus", f"The update couldn't be downloaded:\n{payload}")
        elif kind == "error":  # a shortcut couldn't be registered
            log.error(payload)
            self.hotkey_problem = payload
            self._fail_toast()
            self._refresh_tray()
            if not self._problem_shown:  # Settings says what's wrong + lets you fix it
                self._problem_shown = True
                self.open_settings()
        elif kind == "quit":
            self.quit()

    def _fail_toast(self) -> None:
        now = time.monotonic()
        if now - self._last_fail_toast > 8:
            self._last_fail_toast = now
            self.toast.show("fail")

    def run(self, show_settings: bool = False) -> None:
        self._stopping = False
        updater.cleanup_old_files()
        winutil.retire_old_name()
        if updater.can_self_update():
            winutil.sync_installed_version(updater.app_dir(), __version__)
        self.sync_autostart()
        self.watcher.start()
        self.manual.start()
        self.hotkey.start()
        self.tray.run_detached()
        self._auto_update_loop()
        self.root.after(80, self._pump)
        if show_settings or not self.cfg.save_folder:
            self.root.after(300, self.open_settings)  # first run: show where things are
        log.info("Phosphorus %s ready (hotkey %s, capture %s)", __version__, self.cfg.hotkey,
                 self.cfg.capture_hotkey)
        self.root.mainloop()

    def quit(self) -> None:
        log.info("Quitting")
        self._stopping = True
        self.watcher.stop()
        self.manual.stop()
        try:  # answers still waiting for Excel aren't lost
            self.autopilot.close()
        except Exception:
            log.exception("Could not write the waiting answers")
        self.hotkey.stop()
        try:
            self.tray.stop()
        except Exception:
            pass
        self.root.quit()


def _keys(spec: str) -> str:
    from .hotkey import pretty

    return pretty(spec)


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
    import json

    for p in images:
        name = Path(p).stem  # e.g. Q16
        labels = Path(p).with_name("labels.json")
        tagged = True
        if labels.exists():
            tagged = bool(json.loads(labels.read_text()).get(Path(p).name, {}).get("status", True))
        d = det.detect(np.asarray(Image.open(p).convert("RGB")))
        good = (d is not None and f"Q{d.question}" == name) if tagged else d is None
        ok &= good
        print(f"{'PASS' if good else 'FAIL'} watch {p}: {d and (d.question, d.status)}")

    g = ScreenGrabber()
    frame = g.grab(g.monitors()[0])
    print(f"Screen grab OK {frame.shape}")
    g.close()

    from .hotkey import parse_spec

    print("Hotkey parse OK", parse_spec(Config().hotkey), parse_spec(Config().capture_hotkey))
    from .options import find_options, selected

    for p in images:  # the autopilot must find the 5 answer buttons and the picked one
        img = np.asarray(Image.open(p).convert("RGB"))
        opts = find_options(img)
        good = len(opts) == 5 and selected(img, opts) is not None
        ok &= good
        print(f"{'PASS' if good else 'FAIL'} options {p}: {len(opts)} found, picked {selected(img, opts)}")
    import openpyxl  # noqa: F401 - Answers.xlsx support is bundled

    print("openpyxl OK")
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

    pystray.Icon("PhosphorusTest", load_logo(), "test")
    print("Tray backend OK")
    print("SELFTEST", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="Phosphorus")
    ap.add_argument("--selftest", nargs="*", metavar="IMAGE",
                    help="check OCR/screen/popup/tray and exit")
    ap.add_argument("--settings", action="store_true", help="open the Settings window on start")
    ap.add_argument("--quit", action="store_true", help="close the running Phosphorus and exit")
    ap.add_argument("--check-update", action="store_true",
                    help="try both ways of reaching GitHub, log the result and exit")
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
    if args.quit:
        return quit_running()
    if args.check_update:
        return check_update_cli()
    if not winutil.single_instance():
        # Started again (Start menu, double-click): bring up the running copy's Settings.
        delivered = winutil.signal_instance(winutil.EVENT_SHOW)
        log.info("Already running%s", "; asked it to show Settings" if delivered else "")
        return 0
    q: queue.Queue = queue.Queue()
    winutil.listen_for_signals({winutil.EVENT_SHOW: lambda: q.put(("show", None)),
                                winutil.EVENT_QUIT: lambda: q.put(("quit", None))})
    App(q).run(show_settings=args.settings)
    log.info("Stopped")
    logging.shutdown()
    os._exit(0)  # don't let a stray library thread keep the process alive


def check_update_cli() -> int:
    """Diagnose updates: both routes must reach GitHub (exit code 0)."""
    import urllib.error

    repo = Config.load().update_repo
    ok = True
    for route in ("api", "page"):
        try:
            info = updater.check(repo, routes=(route,))
            log.info("check-update %s: OK (%s)", route,
                     f"update {info.version}" if info else "up to date")
        except ConnectionError as e:
            cause = e.__cause__
            if isinstance(cause, urllib.error.HTTPError) and cause.code in (403, 429):
                # GitHub answered (so it can be reached), it's just rationing a shared IP
                log.info("check-update %s: reachable, but rate-limited right now", route)
                continue
            ok = False
            log.error("check-update %s: FAILED - %s", route, e)
    return 0 if ok else 1


def quit_running(timeout: float = 15.0) -> int:
    if not winutil.instance_running():
        return 0
    if not winutil.signal_instance(winutil.EVENT_QUIT):
        log.error("--quit: could not reach the running copy")
        return 1
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not winutil.instance_running():
            log.info("--quit: closed")
            return 0
        time.sleep(0.2)
    log.error("--quit: still running after %ss", timeout)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
