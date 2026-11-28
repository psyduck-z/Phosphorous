"""Small Win32 helpers. Every function is a safe no-op on other platforms."""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

log = logging.getLogger(__name__)
IS_WIN = sys.platform == "win32"

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "Phosphorous"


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


_mutex = None


def single_instance() -> bool:
    """False if another Phosphorous is already running."""
    global _mutex
    if not IS_WIN:
        return True
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    _mutex = kernel32.CreateMutexW(None, False, "Local\\Phosphorous.SingleInstance")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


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


def set_start_with_windows(enabled: bool) -> None:
    if not IS_WIN:
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            if getattr(sys, "frozen", False):
                cmd = f'"{sys.executable}"'
            else:
                pyw = sys.executable.replace("python.exe", "pythonw.exe")
                cmd = f'"{pyw}" -m phosphorous'
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass
