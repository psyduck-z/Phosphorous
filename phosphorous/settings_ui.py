"""The Settings window (tray left-click or "Settings…")."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable

from PIL import Image, ImageTk

from . import __version__, winutil
from .capture import build_path
from .hotkey import parse_hotkey

BG = "#0b1020"
PANEL = "#121a30"
FIELD = "#19223d"
LINE = "#25304f"
TEXT = "#e6ecff"
MUTED = "#8a96b8"
ACCENT = "#3d8bff"
ACCENT_HI = "#66a6ff"
GOOD = "#4cd6a0"
WARN = "#ffb547"

FONT = ("Segoe UI", 10) if sys.platform == "win32" else ("Liberation Sans", 10)
FONT_B = (FONT[0], 10, "bold")
FONT_H = (FONT[0], 15, "bold")
FONT_S = (FONT[0], 9)


def _style(root: tk.Misc) -> None:
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=TEXT, font=FONT, bordercolor=LINE,
                 lightcolor=PANEL, darkcolor=PANEL, troughcolor=FIELD, focuscolor=ACCENT)
    st.configure("Panel.TFrame", background=PANEL)
    st.configure("TLabel", background=BG, foreground=TEXT)
    st.configure("Panel.TLabel", background=PANEL)
    st.configure("Muted.TLabel", background=PANEL, foreground=MUTED, font=FONT_S)
    st.configure("Section.TLabel", background=BG, foreground=MUTED, font=(FONT[0], 9, "bold"))
    st.configure("Head.TLabel", background=BG, font=FONT_H)
    st.configure("TEntry", fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT,
                 bordercolor=LINE, padding=6)
    st.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
    st.configure("TButton", background=FIELD, foreground=TEXT, bordercolor=LINE, padding=(12, 6))
    st.map("TButton", background=[("active", LINE), ("disabled", PANEL)],
           foreground=[("disabled", MUTED)])
    st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT,
                 font=FONT_B)
    st.map("Accent.TButton", background=[("active", ACCENT_HI), ("disabled", LINE)])
    st.configure("TCheckbutton", background=PANEL, foreground=TEXT, indicatorbackground=FIELD,
                 indicatorforeground=ACCENT, padding=(0, 4))
    st.map("TCheckbutton", background=[("active", PANEL)],
           indicatorbackground=[("selected", ACCENT)], indicatorforeground=[("selected", "#fff")])
    st.configure("Horizontal.TScale", background=PANEL, troughcolor=FIELD, bordercolor=LINE,
                 sliderthickness=14)


def _dark_titlebar(win: tk.Toplevel) -> None:
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), 4)
    except Exception:
        pass


def pretty_keys(spec: str) -> str:
    return "+".join(p.capitalize() if len(p) > 2 else p.upper() for p in spec.lower().split("+"))


class HotkeyField(ttk.Entry):
    """Click, then press the key combination you want."""

    def __init__(self, master, value: str):
        value = pretty_keys(value)
        self.var = tk.StringVar(value=value)
        super().__init__(master, textvariable=self.var, width=16)
        self._before = value
        self.bind("<FocusIn>", self._arm)
        self.bind("<FocusOut>", self._disarm)
        self.bind("<KeyPress>", self._key)

    def _arm(self, _e=None):
        self._before = self.var.get()
        self.var.set("press keys…")

    def _disarm(self, _e=None):
        if self.var.get() == "press keys…":
            self.var.set(self._before)

    def _key(self, e):
        name = e.keysym.lower()
        if name in ("control_l", "control_r", "shift_l", "shift_r", "alt_l", "alt_r",
                    "win_l", "win_r", "super_l", "super_r"):
            return "break"
        if name == "escape":
            self.var.set(self._before)
            self.master.focus_set()
            return "break"
        mods = []
        if e.state & 0x4:
            mods.append("ctrl")
        if e.state & (0x20000 if sys.platform == "win32" else 0x8):
            mods.append("alt")
        if e.state & 0x1:
            mods.append("shift")
        key = {"prior": "pageup", "next": "pagedown", "return": "enter"}.get(name, name)
        spec = "+".join(mods + [key])
        try:
            parse_hotkey(spec)
        except ValueError:
            return "break"
        spec = pretty_keys(spec)
        self.var.set(spec)
        self._before = spec
        self.master.focus_set()
        return "break"


class SettingsWindow:
    """One instance at a time; ``on_save(changes)`` applies them in the app."""

    def __init__(self, app, root: tk.Tk, logo: Image.Image, on_save: Callable[[dict], None]):
        self.app = app
        self.cfg = app.cfg
        self.on_save = on_save
        self.win = tk.Toplevel(root, bg=BG)
        self.win.title("Phosphorous")
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        _style(self.win)
        self._icon = ImageTk.PhotoImage(logo.resize((64, 64), Image.LANCZOS))
        self.win.iconphoto(False, self._icon)
        self._logo = ImageTk.PhotoImage(logo.resize((44, 44), Image.LANCZOS))
        self._build()
        _dark_titlebar(self.win)
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        x = (self.win.winfo_screenwidth() - w) // 2
        y = (self.win.winfo_screenheight() - h) // 3
        self.win.geometry(f"+{x}+{y}")
        self.win.lift()
        self.win.attributes("-topmost", True)
        self.win.after(200, lambda: self.win.attributes("-topmost", False))
        self.win.focus_force()

    # ---- layout ---------------------------------------------------------------
    def _section(self, parent, title: str) -> ttk.Frame:
        ttk.Label(parent, text=title.upper(), style="Section.TLabel").pack(anchor="w", pady=(14, 6))
        box = ttk.Frame(parent, style="Panel.TFrame", padding=14)
        box.pack(fill="x")
        return box

    def _build(self) -> None:
        outer = ttk.Frame(self.win, padding=(22, 18, 22, 18))
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        tk.Label(head, image=self._logo, bg=BG).pack(side="left")
        titles = ttk.Frame(head)
        titles.pack(side="left", padx=12)
        ttk.Label(titles, text="Phosphorous", style="Head.TLabel").pack(anchor="w")
        self.status_lbl = ttk.Label(titles, text="", foreground=MUTED, font=FONT_S)
        self.status_lbl.pack(anchor="w")
        self.problem_lbl = ttk.Label(outer, text="", foreground=WARN, font=FONT_S,
                                     wraplength=440, justify="left")
        self._refresh_status()

        # -- save folder
        box = self._section(outer, "Save screenshots to")
        # first run: suggest Pictures\Phosphorous so it's one click to get going
        self.folder = tk.StringVar(
            value=self.cfg.save_folder or str(winutil.pictures_dir() / "Phosphorous"))
        row = ttk.Frame(box, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.folder, width=44).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse…", command=self._browse).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="Open", command=self._open_folder).pack(side="left", padx=(6, 0))

        # -- shortcuts + naming
        box = self._section(outer, "Shortcuts & naming")
        grid = ttk.Frame(box, style="Panel.TFrame")
        grid.pack(fill="x")
        ttk.Label(grid, text="Start / stop watching", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        self.hk_watch = HotkeyField(grid, self.cfg.hotkey)
        self.hk_watch.grid(row=0, column=1, sticky="e", pady=3)
        ttk.Label(grid, text="Capture now", style="Panel.TLabel").grid(row=1, column=0, sticky="w")
        self.hk_cap = HotkeyField(grid, self.cfg.capture_hotkey)
        self.hk_cap.grid(row=1, column=1, sticky="e", pady=3)
        ttk.Label(grid, text="File name", style="Panel.TLabel").grid(row=2, column=0, sticky="w")
        self.template = tk.StringVar(value=self.cfg.filename_template)
        ttk.Entry(grid, textvariable=self.template, width=18).grid(row=2, column=1, sticky="e", pady=3)
        grid.columnconfigure(0, weight=1)
        self.preview_lbl = ttk.Label(box, style="Muted.TLabel")
        self.preview_lbl.pack(anchor="w", pady=(6, 0))
        ttk.Label(box, style="Muted.TLabel",
                  text="Click a shortcut box, then press the keys.  Fields: {question} {total} {status}"
                  ).pack(anchor="w")
        self.template.trace_add("write", lambda *_: self._update_preview())
        self._update_preview()

        # -- popup
        box = self._section(outer, "Saved indicator")
        self.size = tk.IntVar(value=self.cfg.toast_size)
        self.opacity = tk.DoubleVar(value=self.cfg.toast_opacity)
        self._slider(box, "Size", self.size, 10, 48, lambda v: f"{int(v)} px")
        self._slider(box, "Opacity", self.opacity, 0.1, 1.0, lambda v: f"{int(v * 100)} %")
        ttk.Button(box, text="Preview", command=self._preview_toast).pack(anchor="e", pady=(6, 0))

        # -- system
        box = self._section(outer, "System")
        self.autostart = tk.BooleanVar(value=self.cfg.start_with_windows)
        self.autoupdate = tk.BooleanVar(value=self.cfg.check_for_updates)
        ttk.Checkbutton(box, text="Start with Windows", variable=self.autostart).pack(anchor="w")
        ttk.Checkbutton(box, text="Check for updates automatically (once a day, when online)",
                        variable=self.autoupdate).pack(anchor="w")

        # -- updates
        box = self._section(outer, "Updates")
        row = ttk.Frame(box, style="Panel.TFrame")
        row.pack(fill="x")
        self.update_lbl = ttk.Label(row, style="Panel.TLabel")
        self.update_lbl.pack(side="left")
        self.install_btn = ttk.Button(row, text="Install", style="Accent.TButton",
                                      command=self.app.install_update)
        self.check_btn = ttk.Button(row, text="Check now", command=self.app.check_updates_now)
        self.check_btn.pack(side="right")
        self.refresh_update()

        # -- footer
        foot = ttk.Frame(outer)
        foot.pack(fill="x", pady=(18, 0))
        self.err = ttk.Label(foot, text="", foreground=WARN, font=FONT_S)
        self.err.pack(side="left")
        ttk.Button(foot, text="Save", style="Accent.TButton", command=self._save).pack(side="right")
        ttk.Button(foot, text="Cancel", command=self.close).pack(side="right", padx=8)
        self.win.bind("<Escape>", lambda e: self.close())

    def _slider(self, box, label, var, lo, hi, fmt) -> None:
        row = ttk.Frame(box, style="Panel.TFrame")
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, style="Panel.TLabel", width=9).pack(side="left")
        val = ttk.Label(row, text=fmt(var.get()), style="Panel.TLabel", width=7, anchor="e")
        scale = ttk.Scale(row, from_=lo, to=hi, variable=var, length=300,
                          command=lambda v: val.configure(text=fmt(float(v))))
        scale.pack(side="left", fill="x", expand=True, padx=8)
        val.pack(side="left")

    # ---- behaviour ---------------------------------------------------------------
    def _refresh_status(self) -> None:
        watching = self.app.watcher.active
        self.status_lbl.configure(
            text=f"v{__version__}  ·  {'● Watching' if watching else '○ Idle'}",
            foreground=GOOD if watching else MUTED)
        problem = getattr(self.app, "problem", "")
        self.problem_lbl.configure(text=f"⚠  {problem}" if problem else "")
        if problem and not self.problem_lbl.winfo_manager():
            self.problem_lbl.pack(anchor="w", pady=(10, 0), after=self.status_lbl.master.master)
        elif not problem:
            self.problem_lbl.pack_forget()

    def refresh_update(self) -> None:
        if not self.win.winfo_exists():
            return
        st = self.app.update_state
        info = self.app.update_info
        self.install_btn.pack_forget()
        if st == "downloading":
            text = f"Downloading v{info.version}…  {int(self.app.update_progress * 100)} %"
        elif info is not None:
            text = f"Version {info.version} is available  (you have {__version__})"
            self.install_btn.pack(side="right", padx=(8, 0))
        elif st == "checking":
            text = "Checking…"
        elif st == "offline":
            text = f"You have {__version__}.  Couldn't reach GitHub (offline?)"
        elif st == "current":
            text = f"You have the latest version ({__version__})"
        else:
            text = f"You have {__version__}"
        self.update_lbl.configure(text=text)
        self.check_btn.state(["disabled"] if st in ("checking", "downloading") else ["!disabled"])
        self._refresh_status()

    def _update_preview(self) -> None:
        p = build_path(Path("."), self.template.get() or "Q{question}", "overwrite",
                       question=16, total=35, status="INCORRECT")
        self.preview_lbl.configure(text=f"e.g.  {p.name if p else ''}")

    def _browse(self) -> None:
        from tkinter import filedialog

        d = filedialog.askdirectory(parent=self.win, initialdir=self.folder.get() or str(Path.home()),
                                    title="Save screenshots to")
        if d:
            self.folder.set(str(Path(d)))

    def _open_folder(self) -> None:
        if self.folder.get() and Path(self.folder.get()).is_dir():
            self.app.open_path(self.folder.get())

    def _preview_toast(self) -> None:
        self.app.preview_toast(int(self.size.get()), round(float(self.opacity.get()), 2))

    def _save(self) -> None:
        watch, cap = self.hk_watch.var.get().lower(), self.hk_cap.var.get().lower()
        for spec in (watch, cap):
            try:
                parse_hotkey(spec)
            except ValueError:
                self.err.configure(text=f"“{spec}” isn't a valid shortcut")
                return
        if watch == cap:
            self.err.configure(text="The two shortcuts must be different")
            return
        folder = self.folder.get().strip().strip('"')
        if folder:
            try:
                Path(folder).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self.err.configure(text=f"Can't use that folder: {e.strerror or e}")
                return
        try:
            self.template.get().format(question=1, total=2, status="X")
        except (KeyError, IndexError, ValueError):
            self.err.configure(text="File name: use only {question} {total} {status}")
            return
        self.on_save({
            "save_folder": str(Path(folder)) if folder else "",
            "hotkey": watch,
            "capture_hotkey": cap,
            "filename_template": self.template.get() or "Q{question}",
            "manual_filename_template": self.template.get() or "Q{question}",
            "toast_size": int(self.size.get()),
            "toast_opacity": round(float(self.opacity.get()), 2),
            "start_with_windows": bool(self.autostart.get()),
            "check_for_updates": bool(self.autoupdate.get()),
        })
        self.close()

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
