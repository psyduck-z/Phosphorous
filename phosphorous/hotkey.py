"""System-wide hotkey via Win32 RegisterHotKey (no admin rights, no hooks)."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from typing import Callable

log = logging.getLogger(__name__)

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "pause": 0x13, "printscreen": 0x2C,
    "scrolllock": 0x91,
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+f2' -> (modifiers, virtual-key code). Raises ValueError."""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    mods = 0
    for p in parts[:-1]:
        if p not in MODS:
            raise ValueError(f"unknown modifier {p!r}")
        mods |= MODS[p]
    key = parts[-1]
    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key in NAMED_KEYS:
        vk = NAMED_KEYS[key]
    else:
        raise ValueError(f"unknown key {key!r}")
    return mods, vk


class HotkeyListener(threading.Thread):
    """Registers several global hotkeys; each one gets its own callback."""

    def __init__(self, bindings: list[tuple[str, Callable[[], None]]],
                 on_error: Callable[[str], None] | None = None):
        super().__init__(name="phosphorous-hotkey", daemon=True)
        self.bindings = bindings
        self._on_error = on_error or (lambda m: None)
        self.errors: list[str] = []
        self._tid = 0
        self.registered = threading.Event()

    def on_error(self, msg: str) -> None:
        self.errors.append(msg)
        self._on_error(msg)

    def run(self) -> None:
        if sys.platform != "win32":
            self.on_error("Global hotkeys are only supported on Windows")
            self.registered.set()
            return
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        self._tid = kernel32.GetCurrentThreadId()
        callbacks: dict[int, Callable[[], None]] = {}
        for hk_id, (spec, cb) in enumerate(self.bindings, start=1):
            try:
                mods, vk = parse_hotkey(spec)
            except ValueError as e:
                self.on_error(f"Bad hotkey {spec!r}: {e}")
                continue
            if not user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                self.on_error(f"{_pretty(spec)} is already used by another program")
                continue
            callbacks[hk_id] = cb
            log.info("Hotkey %s registered", spec)
        self.registered.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in callbacks:
                    try:
                        callbacks[msg.wParam]()
                    except Exception:
                        log.exception("Hotkey callback failed")
        finally:
            for hk_id in callbacks:
                user32.UnregisterHotKey(None, hk_id)

    def stop(self) -> None:
        if self._tid and sys.platform == "win32":
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)


def _pretty(spec: str) -> str:
    return "+".join(p.capitalize() if len(p) > 2 else p.upper()
                    for p in spec.replace(" ", "").split("+"))
