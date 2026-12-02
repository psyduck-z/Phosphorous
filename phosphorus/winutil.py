"""Small Win32 helpers. Every function is a safe no-op on other platforms."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)
IS_WIN = sys.platform == "win32"

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "Phosphorus"


def set_dpi_aware() -> None:
    """Physical-pixel coordinates everywhere (screenshots + popup placement)."""
    if not IS_WIN:
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def system_dpi_scale() -> float:
    if not IS_WIN:
        return 1.0
    try:
        return ctypes.windll.user32.GetDpiForSystem() / 96.0
    except Exception:
        return 1.0


def work_area() -> tuple[int, int, int, int] | None:
    """Primary monitor area excluding the taskbar (left, top, right, bottom)."""
    if not IS_WIN:
        return None
    r = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
        return r.left, r.top, r.right, r.bottom
    return None


def cursor_pos() -> tuple[int, int] | None:
    if not IS_WIN:
        return None
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return pt.x, pt.y
    return None


_mutex = None
MUTEX_NAME = "Local\\Phosphorus.SingleInstance"
EVENT_SHOW = "Local\\Phosphorus.Show"  # a second launch asks the running copy to show Settings
EVENT_QUIT = "Local\\Phosphorus.Quit"  # ``Phosphorus.exe --quit`` (installer, scripts)


def _kernel32():
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = wintypes.HANDLE
    k.OpenMutexW.restype = wintypes.HANDLE
    k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
                                         wintypes.BOOL, wintypes.DWORD]
    return k


def single_instance() -> bool:
    """False if another Phosphorus is already running."""
    global _mutex
    if not IS_WIN:
        return True
    k = _kernel32()
    _mutex = k.CreateMutexW(None, False, MUTEX_NAME)
    return k.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def instance_running() -> bool:
    if not IS_WIN:
        return False
    k = _kernel32()
    h = k.OpenMutexW(0x00100000, False, MUTEX_NAME)  # SYNCHRONIZE
    if h:
        k.CloseHandle(h)
    return bool(h)


def signal_instance(name: str, retries: int = 20) -> bool:
    """Set one of the running copy's named events. True if it was delivered."""
    if not IS_WIN:
        return False
    k = _kernel32()
    for _ in range(retries):  # the running copy may still be starting up
        h = k.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
        if h:
            try:
                return bool(k.SetEvent(h))
            finally:
                k.CloseHandle(h)
        time.sleep(0.25)
    return False


def listen_for_signals(callbacks: dict[str, Callable[[], None]]) -> None:
    """Create the named events and call back (on a daemon thread) when one is set."""
    if not IS_WIN or not callbacks:
        return
    k = _kernel32()
    names = list(callbacks)
    handles = (wintypes.HANDLE * len(names))(*[k.CreateEventW(None, False, False, n) for n in names])

    def loop() -> None:
        while True:
            r = k.WaitForMultipleObjects(len(names), handles, False, 0xFFFFFFFF)
            if r >= len(names):
                log.error("Signal wait failed (%s)", r)
                return
            try:
                callbacks[names[r]]()
            except Exception:
                log.exception("Signal handler failed")

    threading.Thread(target=loop, name="phosphorus-signals", daemon=True).start()


def pictures_dir() -> Path:
    """The user's Pictures folder (follows OneDrive / moved folders)."""
    if IS_WIN:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion"
                                r"\Explorer\User Shell Folders") as k:
                p = Path(os.path.expandvars(winreg.QueryValueEx(k, "My Pictures")[0]))
            if p.is_dir():
                return p
        except OSError:
            pass
    p = Path.home() / "Pictures"
    return p if p.is_dir() else Path.home()


# Same AppId as installer/Phosphorus.iss. After a self-update, keep the
# version shown in Settings > Apps in step with what is really installed.
UNINSTALL_KEY = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
                 r"\{9FFB98C1-DAF4-4E24-BCC5-F76DBFB38C46}_is1")


def sync_installed_version(app_dir: Path, version: str) -> None:
    if not IS_WIN or not getattr(sys, "frozen", False):
        return
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            loc = winreg.QueryValueEx(k, "InstallLocation")[0]
            if Path(loc).resolve() != app_dir.resolve():
                return
            if winreg.QueryValueEx(k, "DisplayVersion")[0] != version:
                winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, version)
                log.info("Installed version updated to %s", version)
    except OSError:
        pass  # not installed with the installer (zip copy)


GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x00040000
WDA_EXCLUDEFROMCAPTURE = 0x11
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40


def _user32():
    u = ctypes.windll.user32
    u.GetParent.restype = wintypes.HWND
    u.GetParent.argtypes = [wintypes.HWND]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    return u


def toplevel_hwnd(tk_widget) -> int | None:
    if not IS_WIN:
        return None
    return _user32().GetParent(tk_widget.winfo_id()) or tk_widget.winfo_id()


def make_ghost_window(hwnd: int) -> None:
    """Click-through, never focused, hidden from Alt+Tab and from screenshots."""
    if not IS_WIN or not hwnd:
        return
    u = _user32()
    style = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    style &= ~WS_EX_APPWINDOW
    u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
    # Windows 10 2004+: our own captures never contain the popup.
    if not u.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        log.debug("SetWindowDisplayAffinity not supported")


def place_topmost(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    if not IS_WIN or not hwnd:
        return
    _user32().SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST).value, x, y, w, h,
                           SWP_NOACTIVATE | SWP_SHOWWINDOW)


APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def autostart_command() -> str | None:
    """Command line Windows should run at sign-in, or None if not installable."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        temp = Path(os.environ.get("TEMP", "") or "/nonexistent").resolve()
        # Running straight out of a zip (Explorer extracts it to %TEMP%): that
        # copy disappears, so registering it would break autostart.
        if temp in exe.parents:
            return None
        return f'"{exe}"'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else sys.executable}" -m phosphorus'


def get_start_with_windows() -> str | None:
    if not IS_WIN:
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, APP_NAME)[0]
    except FileNotFoundError:
        return None


def set_start_with_windows(enabled: bool, user_choice: bool = False) -> bool:
    """Add/remove the HKCU Run entry. Returns True if the requested state holds.

    ``user_choice``: the user ticked it in our menu, so also clear a
    "disabled" mark Task Manager may have left (otherwise Windows skips it).
    """
    if not IS_WIN:
        return False
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                        winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if enabled:
            cmd = autostart_command()
            if cmd is None:
                log.warning("Not registering autostart: running from a temporary folder. "
                            "Unzip Phosphorus to a permanent folder first.")
                return False
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
            log.info("Start with Windows: %s", cmd)
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
            log.info("Start with Windows: off")
    if enabled and user_choice:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP_NAME)
        except FileNotFoundError:
            pass
    return True


OLD_NAME = "Phosphorous"  # before 0.6.0
OLD_EVENT_QUIT = "Local\\Phosphorous.Quit"


def retire_old_name() -> None:
    """Tidy what the app left under its old (misspelt) name, once.

    A copy still running under the old name is asked to close (two copies would
    fight over the shortcuts). Its start-with-Windows entry goes; if Task Manager
    had it disabled, that choice moves to the new entry.
    """
    if not IS_WIN:
        return
    import winreg

    if signal_instance(OLD_EVENT_QUIT, retries=1):
        log.info("Asked the old Phosphorous to close")
    approved = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            try:
                approved = winreg.QueryValueEx(k, OLD_NAME)
                winreg.DeleteValue(k, OLD_NAME)
            except FileNotFoundError:
                pass
            if approved is not None:
                winreg.SetValueEx(k, APP_NAME, 0, approved[1], approved[0])
    except OSError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            winreg.QueryValueEx(k, OLD_NAME)
            winreg.DeleteValue(k, OLD_NAME)
            log.info("Removed the old Phosphorous start-with-Windows entry")
    except OSError:
        pass


class Mouse:
    """Clicks and wheel turns at screen coordinates (physical pixels).

    By default they're sent straight to the window under that spot, as if a
    second mouse were there: your pointer doesn't move at all. (Whether the page
    took it is checked by the caller, from the screen.) ``real=True`` uses the
    actual pointer instead, and puts it back where it was afterwards. Each call
    says which it did: "posted" or "pointer".
    """

    LEFTDOWN, LEFTUP, WHEEL = 0x0002, 0x0004, 0x0800
    WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEWHEEL = 0x200, 0x201, 0x202, 0x20A
    MK_LBUTTON = 0x0001

    def __init__(self) -> None:
        if IS_WIN:
            u = ctypes.windll.user32
            u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            u.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.DWORD, ctypes.c_size_t]
            u.GetAsyncKeyState.argtypes = [ctypes.c_int]
            u.GetAsyncKeyState.restype = ctypes.c_short
            u.WindowFromPoint.argtypes = [wintypes.POINT]
            u.WindowFromPoint.restype = wintypes.HWND
            u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM]
            u.PostMessageW.restype = wintypes.BOOL
            u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
            u.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                   ctypes.POINTER(wintypes.DWORD)]
            u.GetWindowThreadProcessId.restype = wintypes.DWORD
            try:
                u.PhysicalToLogicalPointForPerMonitorDPI.argtypes = [
                    wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
                self._to_logical = u.PhysicalToLogicalPointForPerMonitorDPI
            except AttributeError:  # before Windows 8.1: no scaling to undo
                self._to_logical = None
            self._u = u

    # ---- the real pointer ----------------------------------------------------------------
    def _at(self, x: int, y: int, *events: tuple[int, int]) -> None:
        if not IS_WIN:
            return
        back = cursor_pos()
        self._u.SetCursorPos(int(x), int(y))
        time.sleep(0.06)  # let the page see the pointer arrive (hover)
        for flags, data in events:
            self._u.mouse_event(flags, 0, 0, data & 0xFFFFFFFF, 0)
            time.sleep(0.05)
        time.sleep(0.05)
        if back is not None:
            self._u.SetCursorPos(*back)

    # ---- the "second mouse": messages to the window ---------------------------------------
    def _window(self, x: int, y: int):
        """The window under (x, y) - not one of ours (the popup) - or None."""
        hwnd = self._u.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return None if pid.value == os.getpid() else hwnd

    def _logical(self, hwnd, x: int, y: int) -> tuple[int, int]:
        """Our (physical) pixels as that window counts them (it may be scaled by Windows)."""
        pt = wintypes.POINT(int(x), int(y))
        if self._to_logical is not None:
            self._to_logical(hwnd, ctypes.byref(pt))
        return pt.x, pt.y

    @staticmethod
    def _lparam(x: int, y: int) -> int:
        return ((y & 0xFFFF) << 16) | (x & 0xFFFF)

    def _post_wheel(self, x: int, y: int, notches: int) -> bool:
        hwnd = self._window(x, y)
        if hwnd is None:
            return False
        lp = self._lparam(*self._logical(hwnd, x, y))  # wheel messages carry screen coordinates
        delta = 120 if notches > 0 else -120
        for _ in range(abs(notches)):
            if not self._u.PostMessageW(hwnd, self.WM_MOUSEWHEEL, (delta & 0xFFFF) << 16, lp):
                return False  # e.g. a window running as administrator: not allowed
            time.sleep(0.01)
        return True

    def _post_click(self, x: int, y: int) -> bool:
        hwnd = self._window(x, y)
        if hwnd is None:
            return False
        sx, sy = self._logical(hwnd, x, y)
        origin = wintypes.POINT(0, 0)
        self._u.ClientToScreen(hwnd, ctypes.byref(origin))  # where its inside starts
        ox, oy = self._logical(hwnd, origin.x, origin.y)
        lp = self._lparam(sx - ox, sy - oy)  # click messages carry window coordinates
        post = self._u.PostMessageW
        ok = post(hwnd, self.WM_MOUSEMOVE, 0, lp)
        ok = ok and post(hwnd, self.WM_LBUTTONDOWN, self.MK_LBUTTON, lp)
        time.sleep(0.03)
        return bool(ok and post(hwnd, self.WM_LBUTTONUP, 0, lp))

    # ---- what the autopilot uses -----------------------------------------------------------
    def busy(self) -> bool:
        """You're using the mouse: a button is held, or the pointer is moving.

        (Typing doesn't count - you may be taking notes in another window.)
        """
        if not IS_WIN:
            return False
        try:
            if any(self._u.GetAsyncKeyState(vk) & 0x8000 for vk in (0x01, 0x02, 0x04)):
                return True
            p = cursor_pos()
            time.sleep(0.08)
            return p is not None and cursor_pos() != p
        except Exception:
            return False

    def click(self, x: int, y: int, real: bool = False) -> str:
        if IS_WIN and not real:
            try:
                if self._post_click(x, y):
                    return "posted"
            except Exception:
                log.exception("Couldn't send the click to the window")
        self._at(x, y, (self.LEFTDOWN, 0), (self.LEFTUP, 0))
        return "pointer"

    def scroll(self, x: int, y: int, notches: int, real: bool = False) -> str:
        """Negative = down (towards the end of the page)."""
        if IS_WIN and not real:
            try:
                if self._post_wheel(x, y, notches):
                    return "posted"
            except Exception:
                log.exception("Couldn't send the wheel turn to the window")
        self._at(x, y, *[(self.WHEEL, 120 if notches > 0 else -120)] * abs(notches))
        return "pointer"
