"""The tiny, silent, see-through logo blip in a bottom corner of the screen.

No sound, no Windows notification, no focus steal. The window is created once,
kept at opacity 0, click-through and excluded from screen capture, and just
fades in/out when something is saved.
"""

from __future__ import annotations

import logging
import tkinter as tk

from PIL import Image, ImageOps, ImageTk

from . import winutil

log = logging.getLogger(__name__)

KEY = "#ff00fe"  # transparent colour key
KEY_RGB = (255, 0, 254)
EDGE_RGB = (40, 40, 40)  # half-transparent logo edges are blended onto this


def _prepare(img: Image.Image, size: int) -> Image.Image:
    img = img.convert("RGBA").resize((size, size), Image.LANCZOS)
    bg = Image.new("RGB", img.size, EDGE_RGB)
    bg.paste(img, mask=img.getchannel("A"))
    key = Image.new("RGB", img.size, KEY_RGB)
    mask = img.getchannel("A").point(lambda a: 255 if a >= 96 else 0)
    key.paste(bg, mask=mask)
    return key


class Toast:
    def __init__(self, root: tk.Tk, logo: Image.Image, size: int, opacity: float,
                 duration_ms: int, corner: str = "left"):
        self.root = root
        self.corner = corner
        self.opacity = max(0.05, min(1.0, opacity))
        self.duration_ms = duration_ms
        self.size = max(8, int(round(size * winutil.system_dpi_scale())))
        self.margin = max(4, self.size // 2)

        self.hwnd = None
        self._job = None
        self._alpha = 0.0
        logo = logo.convert("RGBA")
        colour = ImageTk.PhotoImage(_prepare(logo, self.size))
        self._imgs = {
            "saved": colour,
            "on": colour,
            "off": ImageTk.PhotoImage(_prepare(_grey_rgba(logo), self.size)),
            # something went wrong (couldn't save, shortcut taken): same blip, ember red
            "fail": ImageTk.PhotoImage(_prepare(_tint_rgba(logo, (255, 92, 72)), self.size)),
        }

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.configure(bg=KEY)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-transparentcolor", KEY)
        except tk.TclError:
            pass
        self.win.attributes("-alpha", 0.0)
        self.label = tk.Label(self.win, image=self._imgs["saved"], bg=KEY, bd=0,
                              highlightthickness=0)
        self.label.pack()
        self._place()
        self.win.update_idletasks()
        self.hwnd = winutil.toplevel_hwnd(self.win)
        winutil.make_ghost_window(self.hwnd)

    def _place(self) -> None:
        area = winutil.work_area()
        if area:
            left, _, right, bottom = area
        else:
            left, right = 0, self.root.winfo_screenwidth()
            bottom = self.root.winfo_screenheight() - 48
        x = (left + self.margin) if self.corner == "left" else (right - self.size - self.margin)
        y = bottom - self.size - self.margin
        self.win.geometry(f"{self.size}x{self.size}+{x}+{y}")
        if self.hwnd:
            winutil.place_topmost(self.hwnd, x, y, self.size, self.size)

    def show(self, variant: str = "saved") -> None:
        self.label.configure(image=self._imgs.get(variant, self._imgs["saved"]))
        if self._job:
            self.root.after_cancel(self._job)
        self._place()
        peak = self.opacity * (0.7 if variant == "off" else 1.0)
        if variant == "fail":  # must be noticeable, still small and silent
            peak = max(peak, 0.6)
        self._fade(peak, 140, then=lambda: self._hold())

    def _hold(self) -> None:
        self._job = self.root.after(self.duration_ms, lambda: self._fade(0.0, 380))

    def _fade(self, target: float, ms: int, then=None, steps: int = 10) -> None:
        start = self._alpha
        step_ms = max(10, ms // steps)

        def step(i: int = 1) -> None:
            self._alpha = start + (target - start) * i / steps
            try:
                self.win.attributes("-alpha", max(0.0, self._alpha))
            except tk.TclError:
                return
            if i < steps:
                self._job = self.root.after(step_ms, step, i + 1)
            else:
                self._job = None
                if then:
                    then()

        step()


def _grey_rgba(img: Image.Image) -> Image.Image:
    a = img.getchannel("A")
    g = ImageOps.grayscale(img.convert("RGB")).convert("RGBA")
    g.putalpha(a)
    return g


def _tint_rgba(img: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    a = img.getchannel("A")
    g = ImageOps.grayscale(img.convert("RGB"))
    t = ImageOps.colorize(g, black=(0, 0, 0), white=rgb, mid=tuple(c // 2 + 40 for c in rgb))
    t = t.convert("RGBA")
    t.putalpha(a)
    return t
