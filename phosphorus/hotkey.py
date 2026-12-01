"""Global shortcuts, two kinds:

* key combinations like ``ctrl+f2``: Win32 RegisterHotKey, nothing else sees them
* modifier taps like ``ctrl x3`` (tap Ctrl three times) or ``ctrl+shift x3``
  (press and release Ctrl+Shift together, three times): a low-level keyboard
  hook that only *watches* keys. It never blocks or changes what you type.

A "tap" is pressing and releasing only modifier keys, quickly, with no other
key in between, so Ctrl+C, Ctrl+Shift+T etc. never count. The taps must come
in a quick row (each within ``GAP`` seconds of the last).
"""

from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger(__name__)

MODS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_ORDER = ("ctrl", "shift", "alt", "win")
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_TIMER = 0x0113

NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "pause": 0x13, "printscreen": 0x2C,
    "scrolllock": 0x91,
}

# virtual-key code -> modifier name (generic and left/right codes)
MOD_VKS = {0x10: "shift", 0xA0: "shift", 0xA1: "shift",
           0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
           0x12: "alt", 0xA4: "alt", 0xA5: "alt",
           0x5B: "win", 0x5C: "win"}

TAP_RE = re.compile(r"^([a-z+]+?)\s*[x×*]\s*([2-5])$")
GAP = 0.45       # max seconds between taps
HOLD = 0.6       # a tap is a short press; holding longer doesn't count
STUCK = 5.0      # a key "held" this long missed its key-up (Win+L, Ctrl+Alt+Del): forget it


@dataclass(frozen=True)
class Combo:
    mods: int
    vk: int


@dataclass(frozen=True)
class Taps:
    mods: frozenset[str]
    count: int


def _mod_name(p: str) -> str:
    if p not in MODS:
        raise ValueError(f"unknown modifier {p!r}")
    return "ctrl" if p == "control" else p


def parse_spec(spec: str) -> Combo | Taps:
    """'ctrl+f2' -> Combo, 'ctrl x3' / 'ctrl+shift x3' -> Taps. Raises ValueError."""
    s = spec.strip().lower()
    m = TAP_RE.match(s.replace(" ", ""))
    if m:
        mods = frozenset(_mod_name(p) for p in m.group(1).split("+") if p)
        if not mods:
            raise ValueError("empty hotkey")
        return Taps(mods, int(m.group(2)))
    mods, vk = parse_hotkey(s)
    return Combo(mods, vk)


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


def normalize(spec: str) -> str:
    """Canonical spelling, so 'Shift+Ctrl ×3' and 'ctrl+shift x3' compare equal."""
    p = parse_spec(spec)
    if isinstance(p, Taps):
        return "+".join(m for m in MOD_ORDER if m in p.mods) + f" x{p.count}"
    parts = [x for x in spec.lower().replace(" ", "").split("+") if x]
    mods = sorted({_mod_name(x) for x in parts[:-1]}, key=MOD_ORDER.index)
    return "+".join(mods + [parts[-1]])


def clash(a: str, b: str) -> bool:
    """Two tap shortcuts on the same keys ("Ctrl ×2" and "Ctrl ×3"): the shorter
    one always fires first, so the other could never be used."""
    try:
        pa, pb = parse_spec(a), parse_spec(b)
    except ValueError:
        return False
    return isinstance(pa, Taps) and isinstance(pb, Taps) and pa.mods == pb.mods


def pretty(spec: str) -> str:
    """'ctrl x3' -> 'Ctrl ×3', 'ctrl+f2' -> 'Ctrl+F2'."""
    try:
        spec = normalize(spec)
    except ValueError:
        pass
    keys, _, n = spec.partition(" x")
    out = "+".join(p.capitalize() if len(p) > 2 else p.upper() for p in keys.split("+"))
    return f"{out} ×{n}" if n else out


def describe(spec: str) -> str:
    """For sentences: 'tap Ctrl 3 times' / 'press Ctrl+F2'."""
    try:
        p = parse_spec(spec)
    except ValueError:
        return f"press {spec}"
    if isinstance(p, Taps):
        keys = "+".join(m.capitalize() for m in MOD_ORDER if m in p.mods)
        return f"tap {keys} {p.count} times"
    return f"press {pretty(spec)}"


class TapDetector:
    """Feed it key events; it says when a tap sequence is complete."""

    def __init__(self, wanted: list[Taps], clock: Callable[[], float] = time.monotonic):
        self.wanted = wanted
        self.clock = clock
        self.held: set[str] = set()
        self.down_at: dict[str, float] = {}  # when each held key went down
        self.chord: set[str] = set()     # modifiers pressed during the current tap
        self.dirty = False               # another key was pressed: not a tap
        self.started = 0.0
        self.last: frozenset[str] | None = None
        self.last_t = -1e9
        self.count = 0

    def key(self, vk: int, down: bool, t: float | None = None) -> Taps | None:
        t = self.clock() if t is None else t
        mod = MOD_VKS.get(vk)
        if mod is None:
            if down:  # a normal key: this is typing / a shortcut, not a tap
                self.dirty = True
                self.count = 0
            return None
        if down:
            # a key-up the hook never saw (it happened on the lock screen) mustn't
            # block every tap after it
            for m in [m for m in self.held if m != mod and t - self.down_at.get(m, t) > STUCK]:
                self.held.discard(m)
            if not self.held:
                self.chord, self.dirty, self.started = set(), False, t
            self.held.add(mod)
            self.down_at.setdefault(mod, t)
            self.chord.add(mod)
            return None
        self.held.discard(mod)
        self.down_at.pop(mod, None)
        if self.held:
            return None
        chord = frozenset(self.chord)
        if self.dirty or not chord or t - self.started > HOLD:
            self.count = 0
            return None
        if chord == self.last and self.started - self.last_t <= GAP:
            self.count += 1
        else:
            self.count = 1
        self.last, self.last_t = chord, t
        for w in self.wanted:
            if w.mods == chord and w.count == self.count:
                self.count = 0
                return w
        return None


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM) \
    if sys.platform == "win32" else None
WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105


class HotkeyListener(threading.Thread):
    """Registers several global shortcuts; each one gets its own callback."""

    def __init__(self, bindings: list[tuple[str, Callable[[], None]]],
                 on_error: Callable[[str], None] | None = None):
        super().__init__(name="phosphorus-hotkey", daemon=True)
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
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                       wintypes.UINT]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE,
                                             wintypes.DWORD]
        user32.CallNextHookEx.restype = LRESULT
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM,
                                          wintypes.LPARAM]
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self._tid = kernel32.GetCurrentThreadId()

        combos: dict[int, Callable[[], None]] = {}
        taps: dict[Taps, Callable[[], None]] = {}
        for hk_id, (spec, cb) in enumerate(self.bindings, start=1):
            try:
                p = parse_spec(spec)
            except ValueError as e:
                self.on_error(f"Bad hotkey {spec!r}: {e}")
                continue
            if isinstance(p, Taps):
                taps[p] = cb
                continue
            if not user32.RegisterHotKey(None, hk_id, p.mods | MOD_NOREPEAT, p.vk):
                self.on_error(f"{pretty(spec)} is already used by another program")
                continue
            combos[hk_id] = cb
            log.info("Hotkey %s registered", spec)

        detector = TapDetector(list(taps))
        hook = None

        def proc(code, wparam, lparam):
            if code >= 0:
                try:
                    k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    hit = detector.key(k.vkCode, wparam in (WM_KEYDOWN, WM_SYSKEYDOWN))
                    if hit is not None:
                        taps[hit]()  # callbacks only queue work: returns at once
                except Exception:
                    log.exception("Key hook failed")
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._proc = HOOKPROC(proc)  # keep a reference: Windows calls it

        def install():
            nonlocal hook
            if hook:
                user32.UnhookWindowsHookEx(hook)
            hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc,
                                            kernel32.GetModuleHandleW(None), 0)
            return bool(hook)

        if taps:
            if install():
                log.info("Tap shortcuts active: %s", ", ".join(
                    pretty("+".join(m for m in MOD_ORDER if m in t.mods) + f" x{t.count}")
                    for t in taps))
                # Windows silently drops a hook that ever answers too slowly; renew it
                user32.SetTimer(None, 0, 60_000, None)
            else:
                self.on_error("Couldn't watch the keyboard for tap shortcuts")
        self.registered.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in combos:
                    try:
                        combos[msg.wParam]()
                    except Exception:
                        log.exception("Hotkey callback failed")
                elif msg.message == WM_TIMER and taps:
                    install()
        finally:
            for hk_id in combos:
                user32.UnregisterHotKey(None, hk_id)
            if hook:
                user32.UnhookWindowsHookEx(hook)

    def stop(self) -> None:
        if self._tid and sys.platform == "win32":
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
