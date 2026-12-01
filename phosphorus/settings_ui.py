"""The Settings window: tray left-click, "Settings…", or starting Phosphorus again.

Plain tkinter with hand-drawn controls (switches, sliders, flat buttons) so it
looks the same everywhere. Round shapes are drawn with PIL at 4x and scaled
down, because Tk's canvas ovals aren't anti-aliased on Windows. Two columns
keep it short enough for a 1366x768 laptop, or a 1080p screen at 150%.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageTk

from . import __version__, winutil
from .capture import build_path
from .hotkey import clash, describe, normalize, parse_spec, pretty

log = logging.getLogger(__name__)

# ---- look -------------------------------------------------------------------
BG = "#0a0f1e"
CARD = "#111933"
CARD_HI = "#1a2550"
FIELD = "#0c1329"
LINE = "#232e52"
TEXT = "#e8edff"
SUB = "#a9b3d6"
MUTED = "#6c78a0"
ACCENT = "#3d8bff"
ACCENT_HI = "#62a2ff"
GOOD = "#3ddc97"
GOOD_BG = "#0f2b25"
WARN = "#ffb547"
WARN_BG = "#2b2212"
DANGER = "#ff6b5a"
STOP_BG = "#3a1d27"
STOP_HI = "#4b2533"

WIN = sys.platform == "win32"
FAMILY = "Segoe UI" if WIN else "Liberation Sans"
F = (FAMILY, 10)
F_S = (FAMILY, 9)
F_B = (FAMILY, 10, "bold")
F_SEC = (FAMILY, 8, "bold")
F_H = ("Segoe UI Semibold", 16) if WIN else (FAMILY, 16, "bold")
F_BIG = ("Segoe UI Semibold", 12) if WIN else (FAMILY, 12, "bold")
F_KEY = ("Consolas", 10) if WIN else ("Liberation Mono", 10)

_S = winutil.system_dpi_scale()


def px(n: float) -> int:
    """Logical -> physical pixels (the process is DPI aware)."""
    return int(round(n * _S))


def _dark_titlebar(win: tk.Toplevel) -> None:
    if not WIN:
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)  # dark mode
        cap = ctypes.c_int(0x001E0F0A)  # BG as COLORREF (0x00BBGGRR): Windows 11 caption colour
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap), 4)
    except Exception:
        pass


def _rgb(hex_: str) -> tuple[int, int, int]:
    return int(hex_[1:3], 16), int(hex_[3:5], 16), int(hex_[5:7], 16)


def _smooth(w: int, h: int, draw: Callable[[ImageDraw.ImageDraw, int], None]) -> ImageTk.PhotoImage:
    """Anti-aliased shape: draw at 4x, scale down."""
    k = 4
    img = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
    draw(ImageDraw.Draw(img), k)
    return ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))


def pretty_keys(spec: str) -> str:
    return pretty(spec)


def _spaced(title: str) -> str:
    """Letter-spaced small caps look for section titles."""
    return "   ".join(" ".join(word) for word in title.upper().split())


# ---- controls ---------------------------------------------------------------

class FlatButton(tk.Label):
    KINDS = {  # normal, hover, text
        "primary": (ACCENT, ACCENT_HI, "#ffffff"),
        "secondary": (CARD_HI, LINE, TEXT),
        "ghost": (None, CARD_HI, SUB),
        "link": (None, None, ACCENT_HI),
        "stop": (STOP_BG, STOP_HI, "#ffd9d3"),
    }

    def __init__(self, master, text: str, command: Callable[[], None], kind: str = "secondary",
                 font=F, padx: int = 14, pady: int = 6):
        self._parent_bg = master.cget("bg")
        super().__init__(master, text=text, font=font, padx=px(padx), pady=px(pady),
                         takefocus=1, highlightthickness=px(1), bd=0)
        self.command = command
        self.enabled = True
        self._hover = False
        self.set_kind(kind)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<space>", self._click)
        self.bind("<Return>", self._click)

    def set_kind(self, kind: str) -> None:
        bg, hi, self._fg = self.KINDS[kind]
        self._link = kind == "link"
        self._bg = bg or self._parent_bg
        self._hi = hi or self._bg
        self._paint()

    def _paint(self) -> None:
        hot = self._hover and self.enabled
        font = tkfont.Font(font=self.cget("font")) if self._link else None
        if font is not None:
            font.configure(underline=hot)
            self._link_font = font
        bg = self._hi if hot else self._bg
        if not self.enabled and self._bg not in (self._parent_bg,):
            bg = CARD_HI  # filled buttons go quiet when disabled
        self.configure(bg=bg, fg=self._fg if self.enabled else MUTED,
                       highlightbackground=self._parent_bg, highlightcolor=ACCENT,
                       cursor="hand2" if self.enabled else "arrow",
                       **({"font": font} if font is not None else {}))

    def _set_hover(self, on: bool) -> None:
        self._hover = on
        self._paint()

    def set_enabled(self, on: bool) -> None:
        if on != self.enabled:
            self.enabled = on
            self._paint()

    def _click(self, e=None):
        if e is not None and str(e.type) == "ButtonRelease":
            if not (0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height()):
                return None  # dragged off the button: cancel
        if self.enabled:
            self.command()
        return "break"


class Switch(tk.Label):
    """On/off toggle. ``var`` is a BooleanVar."""

    def __init__(self, master, value: bool):
        bg = master.cget("bg")
        super().__init__(master, bg=bg, bd=0, cursor="hand2", takefocus=1,
                         highlightthickness=px(1), highlightbackground=bg, highlightcolor=ACCENT)
        self._imgs = {on: _smooth(px(40), px(22), self._drawer(on)) for on in (True, False)}
        self.var = tk.BooleanVar(value=value)
        self.var.trace_add("write", lambda *_: self._paint())
        self._paint()
        for seq in ("<ButtonRelease-1>", "<space>"):
            self.bind(seq, self._flip)

    @staticmethod
    def _drawer(on: bool):
        def draw(d: ImageDraw.ImageDraw, k: int) -> None:
            w, h = px(40) * k, px(22) * k
            d.rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=ACCENT if on else LINE)
            r = h / 2 - 3 * k * _S
            cx = w - h / 2 if on else h / 2
            d.ellipse([cx - r, h / 2 - r, cx + r, h / 2 + r], fill="#ffffff" if on else SUB)
        return draw

    def _paint(self) -> None:
        self.configure(image=self._imgs[bool(self.var.get())])

    def _flip(self, _e=None):
        self.var.set(not self.var.get())
        return "break"


class Slider(tk.Canvas):
    def __init__(self, master, lo: float, hi: float, value: float, step: float,
                 length: int = 150):
        bg = master.cget("bg")
        self.h, self.w = px(24), px(length)
        super().__init__(master, width=self.w, height=self.h, bg=bg, highlightthickness=0,
                         takefocus=1, cursor="hand2")
        self.lo, self.hi, self.step = lo, hi, step
        self.var = tk.DoubleVar(value=value)
        d = px(16)

        def knob(ring: str) -> ImageTk.PhotoImage:
            def draw(dr: ImageDraw.ImageDraw, k: int) -> None:
                s = d * k
                dr.ellipse([0, 0, s - 1, s - 1], fill=ring)
                b = 3 * k * _S
                dr.ellipse([b, b, s - 1 - b, s - 1 - b], fill="#ffffff")
            return _smooth(d, d, draw)

        self._knob = {False: knob(ACCENT), True: knob(ACCENT_HI)}
        self._focused = False
        self.var.trace_add("write", lambda *_: self._draw())
        self.bind("<Button-1>", self._mouse)
        self.bind("<B1-Motion>", self._mouse)
        self.bind("<Left>", lambda e: self._nudge(-1))
        self.bind("<Right>", lambda e: self._nudge(1))
        self.bind("<FocusIn>", lambda e: self._focus(True))
        self.bind("<FocusOut>", lambda e: self._focus(False))
        self._draw()

    def _x(self, frac: float) -> float:
        pad = px(9)
        return pad + (self.w - 2 * pad) * frac

    def _draw(self) -> None:
        self.delete("all")
        frac = (self.var.get() - self.lo) / (self.hi - self.lo)
        y, x0, x1, fx = self.h / 2, self._x(0), self._x(1), self._x(frac)
        self.create_line(x0, y, x1, y, fill=LINE, width=px(4), capstyle="round")
        self.create_line(x0, y, fx, y, fill=ACCENT, width=px(4), capstyle="round")
        self.create_image(fx, y, image=self._knob[self._focused])

    def _set(self, v: float) -> None:
        v = round(min(self.hi, max(self.lo, round(v / self.step) * self.step)), 4)
        if abs(v - self.var.get()) > 1e-9:
            self.var.set(v)

    def _mouse(self, e) -> None:
        self.focus_set()
        frac = (e.x - self._x(0)) / (self._x(1) - self._x(0))
        self._set(self.lo + frac * (self.hi - self.lo))

    def _nudge(self, d: int):
        self._set(self.var.get() + d * self.step)
        return "break"

    def _focus(self, on: bool) -> None:
        self._focused = on
        self._draw()


class HotkeyField(tk.Entry):
    """Click, then press a key combination (Ctrl+F2) or tap modifier keys a few
    times (Ctrl Ctrl Ctrl). Esc cancels. ``spec`` holds the saved form."""

    WAITING = "press or tap…"
    MOD_KEYS = {"control_l": "ctrl", "control_r": "ctrl", "shift_l": "shift", "shift_r": "shift",
                "alt_l": "alt", "alt_r": "alt", "win_l": "win", "win_r": "win",
                "super_l": "win", "super_r": "win"}
    TAP_GAP_MS = 700

    def __init__(self, master, value: str):
        try:
            self.spec = normalize(value)
        except ValueError:
            self.spec = value
        self.var = tk.StringVar(value=pretty(self.spec))
        super().__init__(master, textvariable=self.var, width=14, justify="center", font=F_KEY,
                         bg=FIELD, fg=TEXT, relief="flat", insertwidth=0, cursor="hand2",
                         highlightthickness=px(1), highlightbackground=LINE, highlightcolor=ACCENT)
        self._armed = False
        self._job = None
        self.bind("<FocusIn>", self._arm)
        self.bind("<FocusOut>", self._disarm)
        self.bind("<KeyPress>", self._key)
        self.bind("<KeyRelease>", self._release)

    def _arm(self, _e=None):
        self._armed = True
        self._held: set[str] = set()
        self._chord: set[str] = set()
        self._dirty = False
        self._taps, self._last, self._last_t = 0, None, 0
        self.var.set(self.WAITING)
        self.configure(fg=ACCENT_HI)

    def _disarm(self, _e=None):
        self._armed = False
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        self.var.set(pretty(self.spec))
        self.configure(fg=TEXT)

    def _set(self, spec: str) -> None:
        self.spec = normalize(spec)
        self.var.set(pretty(self.spec))
        self.winfo_toplevel().focus_set()

    def _key(self, e):
        name = e.keysym.lower()
        if name in self.MOD_KEYS:
            if not self._held:
                self._chord, self._dirty = set(), False
            self._held.add(self.MOD_KEYS[name])
            self._chord.add(self.MOD_KEYS[name])
            return "break"
        if name in ("tab", "iso_left_tab"):
            return None  # let Tab move on
        if name == "escape":
            self.winfo_toplevel().focus_set()
            return "break"
        self._dirty, self._taps = True, 0
        mods = []
        if e.state & 0x4:
            mods.append("ctrl")
        if e.state & (0x20000 if WIN else 0x8):
            mods.append("alt")
        if e.state & 0x1:
            mods.append("shift")
        key = {"prior": "pageup", "next": "pagedown", "return": "enter"}.get(name, name)
        spec = "+".join(mods + [key])
        try:
            parse_spec(spec)
        except ValueError:
            return "break"
        self._set(spec)
        return "break"

    def _release(self, e):
        mod = self.MOD_KEYS.get(e.keysym.lower())
        if mod is None or not self._armed:
            return None
        self._held.discard(mod)
        if self._held or self._dirty or not self._chord:
            return "break"
        chord = frozenset(self._chord)
        if chord == self._last and e.time - self._last_t <= self.TAP_GAP_MS:
            self._taps = min(5, self._taps + 1)
        else:
            self._taps = 1
        self._last, self._last_t = chord, e.time
        keys = "+".join(m for m in ("ctrl", "shift", "alt", "win") if m in chord)
        self.var.set(f"{pretty(keys)} ×{self._taps}…")
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(self.TAP_GAP_MS, lambda: self._finish(keys))
        return "break"

    def _finish(self, keys: str) -> None:
        self._job = None
        if not self._armed:
            return
        if self._taps >= 2:
            self._set(f"{keys} x{self._taps}")
        else:  # a single tap is too easy to do by accident
            self._taps = 0
            self.var.set(self.WAITING)


class _Tip:
    """Small hover tooltip."""

    def __init__(self, widget: tk.Widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _e=None) -> None:
        if self.tip is not None:
            return
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(4)
        self.tip = tk.Toplevel(self.widget)
        self.tip.overrideredirect(True)
        self.tip.geometry(f"+{x}+{y}")
        tk.Label(self.tip, text=self.text, bg=CARD_HI, fg=TEXT, font=F_S, padx=px(8), pady=px(4),
                 highlightthickness=1, highlightbackground=LINE).pack()

    def _hide(self, _e=None) -> None:
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def _entry(master, var: tk.StringVar, width: int) -> tk.Entry:
    return tk.Entry(master, textvariable=var, width=width, font=F, bg=FIELD, fg=TEXT,
                    insertbackground=TEXT, relief="flat", highlightthickness=px(1),
                    highlightbackground=LINE, highlightcolor=ACCENT,
                    selectbackground=ACCENT, selectforeground="#ffffff")


def _ago(t: float) -> str:
    s = max(0.0, time.time() - t)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    return time.strftime("at %H:%M", time.localtime(t))


# ---- window -------------------------------------------------------------------

class SettingsWindow:
    """One at a time. ``on_save(changes)`` applies them in the app."""

    COL_W = 372  # logical px per column

    def __init__(self, app, root: tk.Tk, logo: Image.Image, on_save: Callable[[dict], None]):
        self.app = app
        self.cfg = app.cfg
        self.logo = logo.convert("RGBA")
        self.on_save = on_save
        self._ready = False
        self.win = tk.Toplevel(root, bg=BG)
        self.win.withdraw()  # shown once it's built and placed (no jump, no off-screen start)
        self.win.title("Phosphorus")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._icon = ImageTk.PhotoImage(self.logo.resize((64, 64), Image.LANCZOS))
        self.win.iconphoto(False, self._icon)
        self._head_logo = ImageTk.PhotoImage(self.logo.resize((px(46), px(46)), Image.LANCZOS))
        self._build()
        self._ready = True
        self._sync_dirty()
        self.refresh()
        self._tick()
        self._place()
        self.win.deiconify()
        _dark_titlebar(self.win)
        # Windows may still drop a new window at its own default spot: put it back
        for ms in (50, 400):
            self.win.after(ms, self._place)
        self.win.lift()
        self.win.attributes("-topmost", True)
        self.win.after(200, lambda: self.win.attributes("-topmost", False))
        self.win.focus_force()

    def _place(self) -> None:
        """Centre in the usable screen area (above the taskbar), never off-screen."""
        if not self.exists():
            return
        self.win.update_idletasks()
        w = max(self.win.winfo_reqwidth(), self.win.winfo_width())
        h = max(self.win.winfo_reqheight(), self.win.winfo_height())
        area = winutil.work_area() or (0, 0, self.win.winfo_screenwidth(),
                                       self.win.winfo_screenheight() - px(48))
        left, top, right, bottom = area
        chrome = px(40)  # title bar + borders
        x = left + max(0, (right - left - w) // 2)
        y = top + max(0, (bottom - top - h - chrome) // 2)
        self.win.geometry(f"+{x}+{y}")
        log.debug("Settings placed at %s,%s (%sx%s, now at %s,%s)", x, y, w, h,
                  self.win.winfo_rootx(), self.win.winfo_rooty())

    # ---- building blocks ----------------------------------------------------------
    def _card(self, parent, title: str) -> tk.Frame:
        tk.Label(parent, text=_spaced(title), bg=BG, fg=MUTED, font=F_SEC).pack(
            anchor="w", pady=(px(14), px(5)))
        card = tk.Frame(parent, bg=CARD, highlightthickness=px(1), highlightbackground=LINE)
        card.pack(fill="x")
        return card

    def _row(self, card: tk.Frame, title: str, sub: str = "",
             sub_var: tk.StringVar | None = None) -> tk.Frame:
        if card.winfo_children():
            tk.Frame(card, bg=LINE, height=1).pack(fill="x", padx=px(14))
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", padx=px(14), pady=px(8))
        left = tk.Frame(row, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=title, bg=CARD, fg=TEXT, font=F).pack(anchor="w")
        if sub or sub_var is not None:
            lbl = tk.Label(left, text=sub, bg=CARD, fg=MUTED, font=F_S, justify="left",
                           wraplength=px(220))
            if sub_var is not None:
                lbl.configure(textvariable=sub_var)
            lbl.pack(anchor="w")
        right = tk.Frame(row, bg=CARD)
        right.pack(side="right")
        self._last_left = left
        return right

    # ---- layout -------------------------------------------------------------------
    def _build(self) -> None:
        outer = tk.Frame(self.win, bg=BG, padx=px(22), pady=px(14))
        outer.pack(fill="both", expand=True)

        # header: logo, name, version ........................ status pill
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        tk.Label(head, image=self._head_logo, bg=BG).pack(side="left")
        names = tk.Frame(head, bg=BG)
        names.pack(side="left", padx=px(12))
        tk.Label(names, text="Phosphorus", bg=BG, fg=TEXT, font=F_H).pack(anchor="w")
        tk.Label(names, text=f"Version {__version__}   ·   saves review screens by question number",
                 bg=BG, fg=MUTED, font=F_S).pack(anchor="w")
        self.pill = tk.Label(head, font=F_B, padx=px(12), pady=px(4))
        self.pill.pack(side="right")

        self.banner = tk.Frame(outer, bg=WARN_BG, highlightthickness=px(1),
                               highlightbackground="#5a4520")
        self.banner_lbl = tk.Label(self.banner, bg=WARN_BG, fg=WARN, font=F, justify="left",
                                   anchor="w", wraplength=px(self.COL_W * 2))
        self.banner_lbl.pack(fill="x", padx=px(12), pady=px(8))

        self._cols = tk.Frame(outer, bg=BG)
        self._cols.pack(fill="both")
        left = tk.Frame(self._cols, bg=BG)
        right = tk.Frame(self._cols, bg=BG)
        left.pack(side="left", fill="y", anchor="n")
        tk.Frame(self._cols, bg=BG, width=px(20)).pack(side="left")
        right.pack(side="left", fill="y", anchor="n")
        # fixed column widths so the layout doesn't jump while things change
        for col in (left, right):
            tk.Frame(col, bg=BG, width=px(self.COL_W), height=0).pack()

        self._build_watch(left)
        self._build_folder(left)
        self._build_indicator(left)
        self._build_shortcuts(right)
        self._build_answers(right)
        self._build_general(right)

        foot = tk.Frame(outer, bg=BG)
        foot.pack(fill="x", pady=(px(14), 0))
        self.msg = tk.Label(foot, text="", bg=BG, fg=DANGER, font=F_S)
        self.msg.pack(side="left")
        self.save_btn = FlatButton(foot, "Save changes", self._save, kind="primary", font=F_B,
                                   padx=20)
        self.save_btn.pack(side="right")
        FlatButton(foot, "Close", self.close, kind="ghost").pack(side="right", padx=(0, px(8)))
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<Control-s>", lambda e: self._save())

    def _build_watch(self, parent) -> None:
        card = tk.Frame(parent, bg=CARD, highlightthickness=px(1), highlightbackground=LINE)
        card.pack(fill="x", pady=(px(16), 0))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=px(16), pady=px(14))
        top = tk.Frame(inner, bg=CARD)
        top.pack(fill="x")
        self.watch_btn = FlatButton(top, "Start watching", self.app.toggle, kind="primary",
                                    font=F_BIG, padx=20, pady=9)
        self.watch_btn.pack(side="left")
        self.watch_key = tk.Label(top, bg=CARD, fg=MUTED, font=F_KEY)
        self.watch_key.pack(side="left", padx=px(12))
        self.activity = tk.Label(inner, bg=CARD, fg=SUB, font=F_S, anchor="w", justify="left",
                                 wraplength=px(self.COL_W - 40))
        self.activity.pack(fill="x", pady=(px(12), 0))
        self.links = tk.Frame(inner, bg=CARD)
        self.show_last = FlatButton(self.links, "Show in folder", self._reveal_last, kind="link",
                                    font=F_S, padx=0, pady=1)
        self.open_sheet = FlatButton(self.links, "Open Answers.xlsx", self._open_sheet,
                                     kind="link", font=F_S, padx=0, pady=1)

    def _build_folder(self, parent) -> None:
        card = self._card(parent, "Save screenshots to")
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=px(14), pady=px(12))
        # first run: suggest Pictures\Phosphorus so it's one click to get going
        self.folder = tk.StringVar(
            value=self.cfg.save_folder or str(winutil.pictures_dir() / "Phosphorus"))
        _entry(inner, self.folder, 30).pack(fill="x", ipady=px(5))
        btns = tk.Frame(inner, bg=CARD)
        btns.pack(fill="x", pady=(px(8), 0))
        FlatButton(btns, "Change…", self._browse, font=F_S, padx=12, pady=4).pack(side="left")
        FlatButton(btns, "Open", self._open_folder, font=F_S, padx=12, pady=4).pack(
            side="left", padx=px(6))
        tk.Label(btns, text="Tip: one folder per test", bg=CARD, fg=MUTED,
                 font=F_S).pack(side="right")
        names = tk.Frame(inner, bg=CARD)
        names.pack(fill="x", pady=(px(10), 0))
        tk.Label(names, text="File name", bg=CARD, fg=TEXT, font=F).pack(side="left")
        self.template = tk.StringVar(value=self.cfg.filename_template)
        name = _entry(names, self.template, 13)
        name.pack(side="left", padx=px(10), ipady=px(3))
        _Tip(name, "Use {question}, {total} and {status}, e.g. Q{question} {status}")
        self.name_hint = tk.StringVar()
        tk.Label(names, textvariable=self.name_hint, bg=CARD, fg=MUTED, font=F_S).pack(side="left")
        self.template.trace_add("write", lambda *_: self._update_name_hint())
        self._update_name_hint()

    def _build_shortcuts(self, parent) -> None:
        card = self._card(parent, "Shortcuts")
        r = self._row(card, "Start / stop watching", "Saves each new question by itself")
        self.hk_watch = HotkeyField(r, self.cfg.hotkey)
        self.hk_watch.pack(ipady=px(4))
        _Tip(self.hk_watch, "Click, then press keys (Ctrl+F2) or tap one a few times (Ctrl Ctrl Ctrl)")
        r = self._row(card, "Capture now", "Saves this screen right away")
        self.hk_cap = HotkeyField(r, self.cfg.capture_hotkey)
        self.hk_cap.pack(ipady=px(4))
        _Tip(self.hk_cap, "Click, then press keys (Ctrl+F3) or tap one a few times (Ctrl+Shift ×3)")

    def _build_answers(self, parent) -> None:
        card = self._card(parent, "On the review page")
        r = self._row(card, "Fill in Answers.xlsx",
                      "On wrong ones it clicks Show Answer, notes the right option, "
                      "then Hide Answer")
        self.record_answers = Switch(r, self.cfg.record_answers)
        self.record_answers.pack()
        r = self._row(card, "Capture long questions whole",
                      "If a question doesn't fit, it scrolls through it and saves one tall "
                      "picture")
        self.scroll_capture = Switch(r, self.cfg.scroll_capture)
        self.scroll_capture.pack()

    def _build_indicator(self, parent) -> None:
        card = self._card(parent, "Saved indicator")
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=px(14), pady=px(12))
        sliders = tk.Frame(inner, bg=CARD)
        sliders.pack(side="left", fill="x", expand=True)
        self.size_s = self._slider(sliders, "Size", 12, 64, self.cfg.toast_size, 1,
                                   lambda v: f"{int(v)} px")
        self.opacity_s = self._slider(sliders, "Opacity", 0.15, 1.0, self.cfg.toast_opacity, 0.05,
                                      lambda v: f"{int(round(v * 100))} %")
        row = tk.Frame(sliders, bg=CARD)
        row.pack(fill="x", pady=(px(6), 0))
        tk.Label(row, text="Corner", bg=CARD, fg=TEXT, font=F, width=7, anchor="w").pack(side="left")
        self.corner = tk.StringVar(value=self.cfg.toast_corner)
        self.corner_btns = {}
        for c in ("left", "right"):
            b = FlatButton(row, c.capitalize(), lambda c=c: self.corner.set(c), font=F_S,
                           padx=10, pady=3)
            b.pack(side="left", padx=(0, px(4)))
            self.corner_btns[c] = b
        self.corner.trace_add("write", lambda *_: self._corner_changed())
        self._paint_corner()
        side = tk.Frame(inner, bg=CARD)
        side.pack(side="right", padx=(px(10), 0))
        self.pw, self.ph = px(112), px(84)
        self.preview = tk.Label(side, bg=CARD, bd=0)
        self.preview.pack()
        FlatButton(side, "Try it", self._preview_toast, kind="link", font=F_S, padx=0,
                   pady=1).pack(pady=(px(4), 0))
        self._preview_bg = self._make_corner()
        self._draw_preview()

    def _paint_corner(self) -> None:
        for c, b in self.corner_btns.items():
            b.set_kind("primary" if self.corner.get() == c else "secondary")

    def _corner_changed(self) -> None:
        self._paint_corner()
        self._draw_preview()
        self._sync_dirty()

    def _slider(self, parent, label, lo, hi, value, step, fmt) -> Slider:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=px(2))
        tk.Label(row, text=label, bg=CARD, fg=TEXT, font=F, width=7, anchor="w").pack(side="left")
        s = Slider(row, lo, hi, value, step, length=120)
        s.pack(side="left")
        val = tk.Label(row, text=fmt(value), bg=CARD, fg=SUB, font=F_S, width=5, anchor="e")
        val.pack(side="left")

        def changed(*_):
            val.configure(text=fmt(s.var.get()))
            self._draw_preview()
            self._sync_dirty()

        s.var.trace_add("write", changed)
        return s

    def _build_general(self, parent) -> None:
        card = self._card(parent, "General")
        r = self._row(card, "Start with Windows", "Waits in the tray for your shortcut")
        self.autostart = Switch(r, self.cfg.start_with_windows)
        self.autostart.pack()
        self.update_text = tk.StringVar()
        r = self._row(card, "Check for updates")
        self.autoupdate = Switch(r, self.cfg.check_for_updates)
        self.autoupdate.pack()
        status = tk.Frame(self._last_left, bg=CARD)  # "You have version x  ·  Check now"
        status.pack(anchor="w")
        tk.Label(status, textvariable=self.update_text, bg=CARD, fg=MUTED, font=F_S,
                 justify="left", wraplength=px(230)).pack(side="left")
        links = tk.Frame(status, bg=CARD)
        links.pack(side="left", padx=(px(8), 0))
        self.check_btn = FlatButton(links, "Check now", self.app.check_updates_now, kind="link",
                                    font=F_S, padx=0, pady=0)
        self.install_btn = FlatButton(links, "Install", self.app.install_update, kind="primary",
                                      font=(FAMILY, 9, "bold"), padx=10, pady=1)
        for var in (self.autostart.var, self.autoupdate.var, self.folder, self.template,
                    self.hk_watch.var, self.hk_cap.var, self.record_answers.var,
                    self.scroll_capture.var):
            var.trace_add("write", lambda *_: self._sync_dirty())

    # ---- popup preview: a screen corner with the blip where it will appear ----------
    def _make_corner(self) -> Image.Image:
        w, h = self.pw, self.ph
        img = Image.new("RGB", (w, h))
        top, bot = _rgb("#2b3d66"), _rgb("#141c33")
        d = ImageDraw.Draw(img)
        for y in range(h):  # soft wallpaper gradient
            t = y / max(1, h - 1)
            d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bot)))
        bar = px(14)
        d.rectangle([0, h - bar, w, h], fill=_rgb("#0b0f1c"))
        for i, x in enumerate((px(45), px(56), px(67))):  # taskbar icons, centred
            d.rounded_rectangle([x, h - bar + px(4), x + px(7), h - px(4)], radius=px(2),
                                fill=_rgb("#3d8bff") if i == 0 else _rgb("#33415f"))
        for i in range(3):  # clock
            d.rectangle([w - px(24) + i * px(5), h - bar + px(6), w - px(21) + i * px(5),
                         h - px(5)], fill=_rgb("#56627f"))
        return img

    def _draw_preview(self) -> None:
        if not hasattr(self, "_preview_bg") or not hasattr(self, "corner"):
            return
        size = max(4, px(self.size_s.var.get()))
        op = float(self.opacity_s.var.get())
        img = self._preview_bg.copy().convert("RGBA")
        orb = self.logo.resize((size, size), Image.LANCZOS)
        orb.putalpha(orb.getchannel("A").point(lambda a: int(a * op)))
        margin = max(px(4), size // 2)
        x = margin if self.corner.get() == "left" else max(0, self.pw - size - margin)
        y = max(0, self.ph - px(14) - size - margin)
        img.alpha_composite(orb, (x, y))
        k = 4  # rounded corners
        mask = Image.new("L", (self.pw * k, self.ph * k), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, self.pw * k - 1, self.ph * k - 1],
                                               radius=px(8) * k, fill=255)
        img.putalpha(mask.resize((self.pw, self.ph), Image.LANCZOS))
        self._preview_img = ImageTk.PhotoImage(img)
        self.preview.configure(image=self._preview_img)

    # ---- state ----------------------------------------------------------------------
    def _values(self) -> dict:
        tmpl = self.template.get().strip() or "Q{question}"
        return {
            "save_folder": self.folder.get().strip().strip('"'),
            "hotkey": self.hk_watch.spec,
            "capture_hotkey": self.hk_cap.spec,
            "filename_template": tmpl,
            "manual_filename_template": tmpl,
            "toast_size": int(self.size_s.var.get()),
            "toast_opacity": round(float(self.opacity_s.var.get()), 2),
            "toast_corner": self.corner.get(),
            "record_answers": bool(self.record_answers.var.get()),
            "scroll_capture": bool(self.scroll_capture.var.get()),
            "start_with_windows": bool(self.autostart.var.get()),
            "check_for_updates": bool(self.autoupdate.var.get()),
        }

    def _dirty(self) -> bool:
        v = self._values()
        if v["save_folder"]:
            v["save_folder"] = str(Path(v["save_folder"]))
        old = {k: getattr(self.cfg, k) for k in v}
        for k in ("hotkey", "capture_hotkey"):
            try:
                old[k] = normalize(old[k])
            except ValueError:
                pass
        return v != old

    def _sync_dirty(self) -> None:
        if self._ready:
            self.save_btn.set_enabled(self._dirty())
            self._say("")

    def _say(self, text: str, good: bool = False) -> None:
        self.msg.configure(text=text, fg=GOOD if good else DANGER)

    def _tick(self) -> None:
        """Keep "2 min ago" fresh while the window is open."""
        if self.exists():
            self.refresh()
            self.win.after(20_000, self._tick)

    def refresh(self) -> None:
        """Live state from the app: watching, activity, problems, updates."""
        if not self.exists():
            return
        watching = self.app.watcher.active
        self.pill.configure(text="●  Watching" if watching else "○  Idle",
                            bg=GOOD_BG if watching else CARD, fg=GOOD if watching else MUTED)
        self.watch_btn.configure(text="Stop watching" if watching else "Start watching")
        self.watch_btn.set_kind("stop" if watching else "primary")
        self.watch_key.configure(text=pretty_keys(self.cfg.hotkey))

        last = getattr(self.app, "last_saved", None)
        ans = getattr(self.app, "last_answer", None)
        if last is not None or ans is not None:
            lines = []
            if last is not None:
                count = getattr(self.app, "session_count", 1)
                when = _ago(getattr(self.app, "last_saved_at", time.time()))
                lines.append(f"Last saved  {Path(last).name}  ·  {when}  ·  "
                             f"{count} screenshot{'s' if count != 1 else ''}")
            if ans is not None:
                n = getattr(self.app, "answer_count", 0)
                if ans.correct and ans.correct != "?":
                    what = f"Q{ans.question}: {ans.correct}"
                    if ans.mine == "-":
                        what += " (not answered)"
                    elif ans.mine and ans.mine != ans.correct:
                        what += f" (you picked {ans.mine})"
                elif getattr(ans, "later", False):
                    what = f"Q{ans.question}: answer read once you leave the mouse alone"
                elif getattr(ans, "retry", False):
                    what = f"Q{ans.question}: answer read when you're back on it"
                else:
                    what = f"Q{ans.question}: couldn't read the answer"
                lines.append(f"{what}  ·  {n} answer{'s' if n != 1 else ''} written")
            self.activity.configure(fg=SUB, text="\n".join(lines))
            if not self.links.winfo_manager():
                self.links.pack(anchor="w", pady=(px(4), 0))
            for b, show in ((self.show_last, last is not None), (self.open_sheet, self._sheet_path())):
                if show and not b.winfo_manager():
                    b.pack(side="left", padx=(0, px(14)))
                elif not show:
                    b.pack_forget()
        else:
            self.links.pack_forget()
            answers = " Answers go into Answers.xlsx." if self.cfg.record_answers else ""
            self.activity.configure(fg=MUTED, text=(
                f"Watching. Go through the review; each question is saved once.{answers}"
                if watching else
                f"Open the test review, then {describe(self.cfg.hotkey)}. "
                f"Each question is saved once, by itself.{answers}"))

        problem = getattr(self.app, "problem", "")
        if problem:
            self.banner_lbl.configure(text=f"⚠   {problem}")
            if not self.banner.winfo_manager():
                self.banner.pack(fill="x", pady=(px(14), 0), before=self._cols)
        else:
            self.banner.pack_forget()
        self.refresh_update()

    def refresh_update(self) -> None:
        if not self.exists():
            return
        st = self.app.update_state
        info = self.app.update_info
        if st == "downloading" and info is not None:
            text = f"Downloading {info.version}…  {int(self.app.update_progress * 100)} %"
        elif info is not None:
            text = f"Version {info.version} is ready to install"
        elif st == "checking":
            text = "Checking…"
        elif st == "offline":
            why = getattr(self.app, "update_error", "")
            text = f"Couldn't reach GitHub: {why}" if why else "Couldn't reach GitHub (offline?)"
        elif st == "current":
            text = f"You're up to date ({__version__})"
        else:
            text = f"You have version {__version__}"
        show, hide = ((self.install_btn, self.check_btn) if info is not None
                      else (self.check_btn, self.install_btn))
        hide.pack_forget()
        if not show.winfo_manager():
            show.pack(anchor="w")
        self.update_text.set(text)
        self.check_btn.set_enabled(st not in ("checking", "downloading"))
        self.install_btn.set_enabled(st != "downloading")

    def _update_name_hint(self) -> None:
        p = build_path(Path("."), self.template.get().strip() or "Q{question}", "overwrite",
                       question=16, total=35, status="INCORRECT")
        self.name_hint.set(f"e.g. {p.name if p else ''}")

    # ---- actions --------------------------------------------------------------------
    def _browse(self) -> None:
        from tkinter import filedialog

        d = filedialog.askdirectory(parent=self.win, title="Save screenshots to",
                                    initialdir=self.folder.get() or str(winutil.pictures_dir()))
        if d:
            self.folder.set(str(Path(d)))

    def _open_folder(self) -> None:
        f = self.folder.get().strip()
        if f and Path(f).is_dir():
            self.app.open_path(f)
        else:
            self._say("That folder doesn't exist yet. Save first.")

    def _sheet_path(self) -> Path | None:
        f = self.cfg.save_folder
        p = Path(f) / "Answers.xlsx" if f else None
        return p if p is not None and p.exists() else None

    def _open_sheet(self) -> None:
        p = self._sheet_path()
        if p is not None:
            self.app.open_path(str(p))

    def _reveal_last(self) -> None:
        last = getattr(self.app, "last_saved", None)
        if last is not None and hasattr(self.app, "reveal"):
            self.app.reveal(Path(last))

    def _preview_toast(self) -> None:
        self.app.preview_toast(int(self.size_s.var.get()),
                               round(float(self.opacity_s.var.get()), 2), self.corner.get())

    def _save(self) -> None:
        if not self.save_btn.enabled:
            return
        v = self._values()
        for spec in (v["hotkey"], v["capture_hotkey"]):
            try:
                parse_spec(spec)
            except ValueError:
                self._say(f"“{spec}” isn't a valid shortcut")
                return
        if v["hotkey"] == v["capture_hotkey"]:
            self._say("The two shortcuts must be different")
            return
        if clash(v["hotkey"], v["capture_hotkey"]):
            self._say("Tapping the same key(s) can't do two things: pick other keys for one")
            return
        try:
            for status in ("X", ""):  # "" when a page has no tag (capture-now)
                v["filename_template"].format(question=1, total=2, status=status)
        except Exception:
            self._say("File name: use only {question} {total} {status}")
            return
        if v["save_folder"]:
            try:
                Path(v["save_folder"]).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self._say(f"Can't use that folder: {e.strerror or e}")
                return
            v["save_folder"] = str(Path(v["save_folder"]))
        self.on_save(v)
        if not self.exists():
            return
        self.save_btn.set_enabled(self._dirty())
        self._say("✓  Saved", good=True)
        self.win.after(2000, lambda: self.exists() and self.msg.cget("fg") == GOOD
                       and self._say(""))
        self.refresh()

    def close(self) -> None:
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def exists(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def focus(self) -> None:
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
