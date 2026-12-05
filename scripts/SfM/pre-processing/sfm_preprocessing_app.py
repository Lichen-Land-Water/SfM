"""Desktop app for the two DJI Mavic 3M SfM pre-processing steps.

1. Move multispectral photos for Emlid Studio
   (runs move_MS_drone_photos_for_PPK.py)
2. Geotag Multispectral Photos
   (runs correct_mavic3m_multispectral_ppk*.py)

Run with:  python sfm_preprocessing_app.py
Uses only the Python standard library (tkinter). Step 2 also needs ExifTool.
Keep this file, the two scripts and the assets folder together.
Styling follows Lichen's Riverwright app (dark slate theme, teal accent).

To build a standalone Windows .exe (no Python needed, ExifTool included),
run build_app.py in this folder.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk
from tkinter import font as tkfont

# Imported only so PyInstaller bundles the modules the loaded scripts need.
import csv, io, math, tempfile, collections, dataclasses, datetime, typing  # noqa: E401,F401

FROZEN = getattr(sys, "frozen", False)
# When packaged by PyInstaller, bundled files are unpacked to sys._MEIPASS.
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BUNDLED_EXIFTOOL = HERE / "exiftool" / "exiftool.exe"
ASSETS = HERE / "assets"  # drone icon and Lichen logo
CONFIG_FILE = Path.home() / ".sfm_preprocessing_app.json"
APP_TITLE = "SfM Pre-processing"
APP_SUBTITLE = "Mavic 3M multispectral geotagging for Emlid PPK"

# ----------------------------- Riverwright palette -----------------------------
BG = "#0d141c"
PANEL = "#121b25"
PANEL2 = "#17222e"
CARD = "#16212c"
LINE = "#233140"
LINE2 = "#2c3d4f"
TEXT = "#e6edf3"
LABEL = "#c3cfda"
MUTED = "#8b9bab"
FAINT = "#5d6e7f"
ACCENT = "#3cc8bd"
ACCENT_HOVER = "#52d6cb"
ACCENT_INK = "#062523"
AMBER = "#f2b45a"
RED = "#f0716b"
BLUE = "#6fa8ff"
INPUT_BG = "#0f1821"
CONSOLE_BG = "#0f1720"
LOG_TEXT = "#b9c6d2"
ICON_FONT = "Segoe MDL2 Assets"  # built into Windows 10/11

# Set by App once Tk knows the display scaling and installed fonts.
SCALE = 1.0
UI_FONT, SEMI_FONT, MONO_FONT = "Segoe UI", "Segoe UI Semibold", "Consolas"

if os.name == "nt":
    # A windowed .exe has no console: stop each ExifTool call flashing a
    # console window, and give it an empty stdin instead of an invalid one.
    _original_run = subprocess.run

    def _quiet_run(*args, **kwargs):
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
        if "input" not in kwargs:
            kwargs.setdefault("stdin", subprocess.DEVNULL)
        return _original_run(*args, **kwargs)

    subprocess.run = _quiet_run

    # Crisp (not blurry) text on high-DPI displays.
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


# ------------------------------------ helpers ------------------------------------
def px(value: float) -> int:
    return int(round(value * SCALE))


def font(size: float, weight: str = "normal") -> tuple:
    """Font at a Riverwright CSS pixel size, scaled for the display."""
    if weight == "semibold":
        return (SEMI_FONT, -px(size), "bold" if SEMI_FONT == UI_FONT else "normal")
    return (UI_FONT, -px(size), "bold" if weight == "bold" else "normal")


def mono(size: float) -> tuple:
    return (MONO_FONT, -px(size))


def mix(colour: str, other: str, amount: float) -> str:
    """Blend `amount` of colour into other (like a CSS rgba overlay)."""
    a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(y + (x - y) * amount):02x}" for x, y in zip(a, b))


def rounded(canvas: tk.Canvas, x1, y1, x2, y2, r, **kw) -> int:
    r = max(1, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
           x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


def load_sized_image(prefix: str, height: int) -> tk.PhotoImage | None:
    """Pick the pre-sized asset closest to the wanted height (Tk can't resample)."""
    sizes = sorted(int(p.stem.rsplit("_", 1)[1]) for p in ASSETS.glob(f"{prefix}_*.png"))
    if not sizes:
        return None
    best = min(sizes, key=lambda h: abs(h - height))
    try:
        return tk.PhotoImage(file=str(ASSETS / f"{prefix}_{best}.png"))
    except tk.TclError:
        return None


def dark_title_bar(window: tk.Misc) -> None:
    """Dark Windows title bar in the panel colour (Windows 10 20H1+/11)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        on = ctypes.c_int(1)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new, old)
            if dwm(hwnd, attribute, ctypes.byref(on), 4) == 0:
                break
        r, g, b = (int(PANEL[i:i + 2], 16) for i in (1, 3, 5))
        colour = ctypes.c_int(r | g << 8 | b << 16)  # COLORREF 0x00BBGGRR
        dwm(hwnd, 35, ctypes.byref(colour), 4)  # DWMWA_CAPTION_COLOR (Windows 11)
    except (AttributeError, OSError):
        pass


def load_module(name: str, pattern: str):
    """Load a sibling script by filename (handles spaces/parentheses in names)."""
    matches = sorted(HERE.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"Could not find {pattern} beside this app in {HERE}")
    spec = importlib.util.spec_from_file_location(name, matches[0])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # needed so dataclasses can resolve the module
    spec.loader.exec_module(module)
    return module


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config: dict) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except OSError:
        pass


def guess_exiftool(config: dict) -> str:
    candidates = [str(BUNDLED_EXIFTOOL), config.get("exiftool"), str(HERE / "exiftool.exe"),
                  shutil.which("exiftool"), shutil.which("exiftool.exe")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return ""


def open_folder(path: Path) -> None:
    if path.is_dir() and os.name == "nt":
        os.startfile(path)  # noqa: S606 - opens Explorer


def format_eta(seconds: float) -> str:
    if seconds < 45:
        return "less than a minute left"
    minutes = round(seconds / 60)
    return f"about {minutes} min left" if minutes < 90 else f"about {minutes / 60:.1f} h left"


# ------------------------------- progress tracking -------------------------------
class QueueWriter:
    """File-like object that forwards print() output to the GUI (and a tracker)."""

    def __init__(self, q: queue.Queue, tracker=None):
        self.q, self.tracker = q, tracker

    def write(self, text: str) -> int:
        self.q.put(("log", text))
        if self.tracker:
            self.tracker.feed(text)
        return len(text)

    def flush(self) -> None:
        pass


class MoveProgress:
    """Counts the 'Moved:' lines printed by relocate_tifs."""

    def __init__(self, q: queue.Queue, total: int):
        self.q, self.total, self.done = q, max(total, 1), 0

    def feed(self, text: str) -> None:
        moved = text.count("Moved: ")
        if moved:
            self.done += moved
            self.q.put(("progress", self.done / self.total,
                        f"Moving .TIF files  {self.done:,} / {self.total:,}"))


class GeotagProgress:
    """Reports real progress through the geotag script without editing it.

    The script's ExifTool metadata reads are split into the same 40-file batches
    it already uses, counting files as each batch finishes. Writing progress
    comes from the script's own 'Writing/checking TIFFs a-b of N' lines.
    """

    WRITE_LINE = re.compile(r"Writing/checking TIFFs (\d+)-(\d+) of (\d+)")

    def __init__(self, ppk, q: queue.Queue, csv_only: bool):
        self.q, self.reads, self.writing = q, 0, False
        self.write_done = self.write_total = 0
        if csv_only:
            self.read_phases = [("Reading geotagged RGB positions", 0.02, 0.35),
                                ("Reading multispectral metadata", 0.35, 0.97)]
            self.write_range = (0.97, 0.97)
        else:
            self.read_phases = [("Reading geotagged RGB positions", 0.02, 0.18),
                                ("Reading multispectral metadata", 0.18, 0.42),
                                ("Checking existing outputs", 0.42, 0.46)]
            self.write_range = (0.46, 0.98)
        self.original_read, self.original_batch = ppk.read_metadata, ppk.process_batch
        ppk.read_metadata, ppk.process_batch = self.read_metadata, self.process_batch
        self.send(0.01, "Indexing photos")

    def send(self, fraction: float, label: str) -> None:
        self.q.put(("progress", fraction, label))

    def read_metadata(self, executable, paths, hashes=False, batch_size=40):
        if self.writing or self.reads >= len(self.read_phases):
            return self.original_read(executable, paths, hashes=hashes, batch_size=batch_size)
        label, low, high = self.read_phases[self.reads]
        self.reads += 1
        unique = list(dict.fromkeys(Path(p).resolve() for p in paths))
        results = {}
        for start in range(0, len(unique), batch_size):
            chunk = unique[start:start + batch_size]
            results.update(self.original_read(executable, chunk, hashes=hashes, batch_size=batch_size))
            done = start + len(chunk)
            self.send(low + (high - low) * done / len(unique), f"{label}  {done:,} / {len(unique):,}")
        self.send(high, label)
        return results

    def process_batch(self, batch, executable, s):
        self.writing = True
        try:
            return self.original_batch(batch, executable, s)
        finally:
            self.writing = False
            if self.write_total:
                low, high = self.write_range
                self.send(low + (high - low) * self.write_done / self.write_total,
                          f"Writing geotagged TIFFs  {self.write_done:,} / {self.write_total:,}")

    def feed(self, text: str) -> None:
        match = self.WRITE_LINE.search(text)
        if match:
            self.write_done, self.write_total = int(match.group(2)), int(match.group(3))
        elif "Status counts" in text:
            self.send(0.99, "Writing spreadsheets")


# ------------------------------------ widgets ------------------------------------
class RoundPanel(tk.Canvas):
    """Rounded, bordered container; put children in `.inner`. Height follows content."""

    def __init__(self, parent, *, fill: str, border: str, radius: float, pad=(4, 4),
                 parent_bg: str):
        padx, pady = px(pad[0]), px(pad[1])
        # Start tall enough for the inner frame to be on-screen: Tk only maps (and
        # reports size changes for) canvas windows that are at least partly visible.
        super().__init__(parent, bg=parent_bg, highlightthickness=0, bd=0, height=2 * pady + 2)
        self.fill, self.border, self.radius = fill, border, px(radius)
        self.padx, self.pady = padx, pady
        self.inner = tk.Frame(self, bg=fill)
        self.window = self.create_window(self.padx, self.pady, anchor="nw", window=self.inner)
        self.shape = None
        self.inner.bind("<Configure>", self._fit_height)
        self.bind("<Configure>", self._redraw)

    def _fit_height(self, _event=None) -> None:
        height = self.inner.winfo_reqheight() + 2 * self.pady
        if int(self.cget("height")) != height:
            self.configure(height=height)

    def _redraw(self, event) -> None:
        if self.shape:
            self.delete(self.shape)
        self.shape = rounded(self, 1, 1, event.width - 2, event.height - 2, self.radius,
                             fill=self.fill, outline=self.border, width=max(1, px(1)))
        self.tag_lower(self.shape)
        self.itemconfigure(self.window, width=max(1, event.width - 2 * self.padx))

    def set_border(self, colour: str) -> None:
        self.border = colour
        if self.shape:
            self.itemconfigure(self.shape, outline=colour)


class Tooltip:
    def __init__(self, widget: tk.Widget, text: str):
        self.widget, self.text, self.tip = widget, text, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _event=None) -> None:
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.configure(bg=LINE2)
        tk.Label(self.tip, text=self.text, bg=PANEL2, fg=TEXT, font=font(12),
                 padx=px(8), pady=px(4)).pack(padx=1, pady=1)
        x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(6)
        self.tip.wm_geometry(f"+{x - self.tip.winfo_reqwidth() // 2}+{y}")

    def hide(self, _event=None) -> None:
        if self.tip:
            self.tip.destroy()
            self.tip = None


class Button(tk.Canvas):
    """Riverwright-style button: 'primary', 'secondary' or square 'icon'.

    Mimics the ttk state()/instate() calls the app uses to enable/disable buttons.
    """

    STYLES = {
        "primary": dict(fill=ACCENT, hover=ACCENT_HOVER, border=ACCENT, hover_border=ACCENT_HOVER,
                        fg=ACCENT_INK, hover_fg=ACCENT_INK),
        "secondary": dict(fill=PANEL2, hover="#1c2936", border=LINE2, hover_border="#3a5066",
                          fg=TEXT, hover_fg=TEXT),
        "icon": dict(fill=PANEL2, hover=PANEL2, border=LINE2, hover_border=ACCENT,
                     fg=MUTED, hover_fg=ACCENT),
    }

    def __init__(self, parent, text: str, command, *, icon: str = "", kind: str = "primary",
                 parent_bg: str = CARD, tooltip: str = ""):
        self.style, self.command, self.parent_bg = self.STYLES[kind], command, parent_bg
        self.disabled = self.hover = False
        text_font = tkfont.Font(font=font(13, "semibold"))
        icon_font = tkfont.Font(family=ICON_FONT, size=-px(13 if kind == "icon" else 12))
        if kind == "icon":
            w = h = px(30)
        else:
            gap = px(8) if icon and text else 0
            w = icon_font.measure(icon) + gap + text_font.measure(text) + 2 * px(15)
            h = px(34)
        super().__init__(parent, width=w, height=h, bg=parent_bg, highlightthickness=0, bd=0,
                         cursor="hand2", takefocus=1)
        self.shape = rounded(self, 1, 1, w - 2, h - 2, px(7 if kind == "icon" else 8), width=max(1, px(1)))
        if kind == "icon":
            self.items = [self.create_text(w / 2, h / 2, text=icon, font=icon_font)]
        else:
            x = (w - (icon_font.measure(icon) + (px(8) if icon else 0) + text_font.measure(text))) / 2
            self.items = []
            if icon:
                self.items.append(self.create_text(x, h / 2 + px(1), text=icon, font=icon_font, anchor="w"))
                x += icon_font.measure(icon) + px(8)
            self.items.append(self.create_text(x, h / 2, text=text, font=text_font, anchor="w"))
        for sequence, handler in (
                ("<Enter>", lambda e: self._set_hover(True)), ("<Leave>", lambda e: self._set_hover(False)),
                ("<ButtonPress-1>", lambda e: self._paint(pressed=True)), ("<ButtonRelease-1>", self._release),
                ("<Return>", lambda e: self._invoke()), ("<space>", lambda e: self._invoke()),
                ("<FocusIn>", lambda e: self._paint()), ("<FocusOut>", lambda e: self._paint())):
            self.bind(sequence, handler, add="+")
        if tooltip:
            Tooltip(self, tooltip)
        self._paint()

    def _paint(self, pressed: bool = False) -> None:
        s, hot = self.style, (self.hover or pressed) and not self.disabled
        fill = s["hover"] if hot else s["fill"]
        focused = self.focus_get() is self and not self.disabled
        border = s["hover_border"] if hot or focused else s["border"]
        fg = s["hover_fg"] if hot else s["fg"]
        if pressed and not self.disabled:
            fill = mix(fill, "#000000", 0.88)
        if self.disabled:  # Riverwright: opacity .45
            fill, border, fg = (mix(c, self.parent_bg, 0.45) for c in (s["fill"], s["border"], s["fg"]))
        self.itemconfigure(self.shape, fill=fill, outline=border)
        for item in self.items:
            self.itemconfigure(item, fill=fg)

    def _set_hover(self, on: bool) -> None:
        self.hover = on
        self._paint()

    def _release(self, event) -> None:
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        self._paint()
        if inside:
            self._invoke()

    def _invoke(self) -> None:
        if not self.disabled and self.command:
            self.command()

    def state(self, flags: list[str]) -> None:
        if "disabled" in flags:
            self.disabled = True
        elif "!disabled" in flags:
            self.disabled = False
        self.configure(cursor="arrow" if self.disabled else "hand2")
        self._paint()

    def instate(self, flags: list[str]) -> bool:
        return self.disabled if "disabled" in flags else not self.disabled


class Checkbox(tk.Frame):
    """Rounded accent checkbox with a label and help text."""

    def __init__(self, parent, text: str, variable: tk.BooleanVar, help_text: str, *, bg: str):
        super().__init__(parent, bg=bg, cursor="hand2")
        self.var, self.hover = variable, False
        size = px(16)
        self.box = tk.Canvas(self, width=size, height=size, bg=bg, highlightthickness=0, bd=0)
        self.box.grid(row=0, column=0, sticky="n", pady=(px(2), 0))
        self.shape = rounded(self.box, 1, 1, size - 2, size - 2, px(4), width=max(1, px(1)))
        s = size / 16
        self.tick = self.box.create_line(4 * s, 8.2 * s, 6.8 * s, 11 * s, 12 * s, 5 * s, fill=ACCENT_INK,
                                         width=max(2, px(2)), capstyle="round", joinstyle="round")
        title = tk.Label(self, text=text, bg=bg, fg=TEXT, font=font(13, "semibold"), anchor="w")
        title.grid(row=0, column=1, sticky="w", padx=(px(9), 0))
        helper = tk.Label(self, text=help_text, bg=bg, fg=MUTED, font=font(12), justify="left", anchor="w")
        helper.grid(row=1, column=1, sticky="ew", padx=(px(9), 0), pady=(px(2), 0))
        helper.bind("<Configure>", lambda e: helper.configure(wraplength=max(1, e.width)))
        self.columnconfigure(1, weight=1)
        for widget in (self, self.box, title, helper):
            widget.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
            widget.bind("<Enter>", lambda e: self._set_hover(True))
            widget.bind("<Leave>", lambda e: self._set_hover(False))
        variable.trace_add("write", lambda *a: self._paint())
        self._paint()

    def _set_hover(self, on: bool) -> None:
        self.hover = on
        self._paint()

    def _paint(self) -> None:
        on = self.var.get()
        fill = (ACCENT_HOVER if self.hover else ACCENT) if on else INPUT_BG
        border = fill if on else (ACCENT if self.hover else LINE2)
        self.box.itemconfigure(self.shape, fill=fill, outline=border)
        self.box.itemconfigure(self.tick, state="normal" if on else "hidden")


class Pill(tk.Canvas):
    """Small status pill: Ready / Running / Done / Failed."""

    COLOURS = {"ready": MUTED, "running": BLUE, "done": ACCENT, "failed": RED}

    def __init__(self, parent, *, bg: str):
        super().__init__(parent, height=px(20), width=px(60), bg=bg, highlightthickness=0, bd=0)
        self.bg, self.font = bg, tkfont.Font(font=font(11))
        self.set("ready", "Ready")

    def set(self, state: str, text: str) -> None:
        colour = self.COLOURS[state]
        w, h = self.font.measure(text) + px(18), px(20)
        self.configure(width=w)
        self.delete("all")
        fill = self.bg if state == "ready" else mix(colour, self.bg, 0.12)
        border = LINE2 if state == "ready" else mix(colour, self.bg, 0.42)
        rounded(self, 1, 1, w - 2, h - 2, px(10), fill=fill, outline=border, width=max(1, px(1)))
        self.create_text(w / 2, h / 2, text=text, fill=colour, font=self.font)


class StepBadge(tk.Canvas):
    def __init__(self, parent, number: int, *, bg: str):
        size = px(22)
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0, bd=0)
        self.bg = bg
        self.shape = rounded(self, 1, 1, size - 2, size - 2, px(6), width=max(1, px(1)))
        self.label = self.create_text(size / 2, size / 2, text=str(number), font=font(11.5, "bold"))
        self.set("ready")

    def set(self, state: str) -> None:
        if state == "ready":
            fill, border, fg = PANEL2, LINE2, MUTED
        else:
            colour = Pill.COLOURS[state]
            fill, border, fg = mix(colour, self.bg, 0.14), mix(colour, self.bg, 0.45), colour
        self.itemconfigure(self.shape, fill=fill, outline=border)
        self.itemconfigure(self.label, fill=fg)


class ProgressBar(tk.Canvas):
    """Thin rounded progress bar with determinate and indeterminate modes."""

    def __init__(self, parent, *, height: float = 4, width: float | None = None, track: str = LINE,
                 bg: str = CONSOLE_BG):
        super().__init__(parent, height=px(height), bg=bg, highlightthickness=0, bd=0,
                         **({"width": px(width)} if width else {}))
        self.track, self.fraction, self.colour, self.animating, self.phase = track, 0.0, ACCENT, False, 0.0
        self.bind("<Configure>", lambda e: self._draw())

    def set(self, fraction: float, colour: str = ACCENT) -> None:
        self.animating = False
        self.fraction, self.colour = max(0.0, min(1.0, fraction)), colour
        self._draw()

    def start(self) -> None:
        if not self.animating:
            self.animating = True
            self._animate()

    def _animate(self) -> None:
        if self.animating:
            self.phase = (self.phase + 0.018) % 1.35
            self._draw()
            self.after(16, self._animate)

    def _draw(self) -> None:
        self.delete("all")
        w, h = self.winfo_width(), int(self.cget("height"))
        if w < 2:
            return
        r = h / 2
        if self.track:
            rounded(self, 0, 0, w, h, r, fill=self.track, outline=self.track)
        if self.animating:
            x1 = (self.phase - 0.35) * w
            x1, x2 = max(0, x1), min(w, x1 + 0.35 * w)
        else:
            x1, x2 = 0, w * self.fraction
        if x2 - x1 >= 1:
            rounded(self, x1, 0, x2, h, r, fill=self.colour, outline=self.colour)


class PathField(tk.Frame):
    """Label, rounded input box, browse icon-button and help text."""

    def __init__(self, parent, label: str, variable: tk.StringVar, browse, help_text: str, *, bg: str):
        super().__init__(parent, bg=bg)
        self.columnconfigure(0, weight=1)
        tk.Label(self, text=label, bg=bg, fg=LABEL, font=font(12.5), anchor="w").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(4)))
        box = RoundPanel(self, fill=INPUT_BG, border=LINE2, radius=7, pad=(9, 6), parent_bg=bg)
        box.grid(row=1, column=0, sticky="ew")
        entry = tk.Entry(box.inner, textvariable=variable, bd=0, relief="flat", bg=INPUT_BG, fg=TEXT,
                         insertbackground=TEXT, selectbackground=mix(ACCENT, INPUT_BG, 0.35),
                         selectforeground=TEXT, font=font(13), highlightthickness=0)
        entry.pack(fill="x")
        entry.bind("<FocusIn>", lambda e: box.set_border(ACCENT))
        entry.bind("<FocusOut>", lambda e: box.set_border(LINE2))
        Button(self, "", browse, icon="\uED25", kind="icon", parent_bg=bg, tooltip="Browse…").grid(
            row=1, column=1, padx=(px(6), 0))
        self.help = tk.Label(self, text=help_text, bg=bg, fg=FAINT, font=font(11.5), anchor="w", justify="left")
        self.help.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(px(3), 0))
        self.help.bind("<Configure>", lambda e: self.help.configure(wraplength=max(1, e.width)))


class StepCard(RoundPanel):
    """Riverwright step card: badge, title, status pill, body, footer and progress strip."""

    def __init__(self, parent, number: int, title: str, subtitle: str):
        super().__init__(parent, fill=CARD, border=LINE, radius=10, pad=(4, 4), parent_bg=BG)
        inner = self.inner
        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x", padx=px(10), pady=(px(9), px(4)))
        self.badge = StepBadge(head, number, bg=CARD)
        self.badge.pack(side="left", anchor="n", pady=(px(2), 0))
        titles = tk.Frame(head, bg=CARD)
        titles.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
        tk.Label(titles, text=title, bg=CARD, fg=TEXT, font=font(14.5, "semibold"), anchor="w").pack(anchor="w")
        tk.Label(titles, text=subtitle, bg=CARD, fg=MUTED, font=font(11.5), anchor="w").pack(anchor="w")
        self.pill = Pill(head, bg=CARD)
        self.pill.pack(side="right", anchor="n", pady=(px(2), 0))
        self.body = tk.Frame(inner, bg=CARD)
        self.body.pack(fill="x", padx=(px(42), px(10)), pady=(px(4), px(8)))
        self.strip = ProgressBar(inner, height=3, track="", bg=CARD)
        self.strip.pack(fill="x", padx=px(6), pady=(0, px(1)))

    def description(self, text: str) -> None:
        label = tk.Label(self.body, text=text, bg=CARD, fg=MUTED, font=font(12.5),
                         justify="left", anchor="w")
        label.pack(fill="x")
        label.bind("<Configure>", lambda e: label.configure(wraplength=max(1, e.width)))

    def footer(self, hint: str, make_button) -> Button:
        tk.Frame(self.body, bg=LINE, height=max(1, px(1))).pack(fill="x", pady=(px(12), px(10)))
        row = tk.Frame(self.body, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text=hint, bg=CARD, fg=FAINT, font=font(11.5), anchor="w").pack(side="left")
        button = make_button(row)
        button.pack(side="right")
        return button

    def set_state(self, state: str, text: str, fraction: float | None = None) -> None:
        self.pill.set(state, text)
        self.badge.set(state)
        self.set_border({"running": mix(ACCENT, CARD, 0.6), "failed": mix(RED, CARD, 0.5)}.get(state, LINE))
        if fraction is not None:
            self.strip.set(fraction, RED if state == "failed" else ACCENT)


class Dialog(tk.Toplevel):
    """Dark modal dialog in Riverwright's style. `result` is the chosen button's value.

    buttons: (text, value, kind) tuples; the first is placed right-most.
    """

    ICONS = {"info": ("\uE946", BLUE), "success": ("\uE73E", ACCENT),
             "warning": ("\uE7BA", AMBER), "error": ("\uE783", RED)}

    def __init__(self, root: tk.Tk, title: str, message: str, *, kind: str = "info",
                 buttons=(("OK", True, "primary"),), detail: str = ""):
        super().__init__(root, bg=PANEL)
        self.result = None
        self.withdraw()
        self.title(title)
        self.resizable(False, False)
        self.transient(root)
        if (ASSETS / "drone.ico").is_file():
            self.iconbitmap(str(ASSETS / "drone.ico"))
        frame = tk.Frame(self, bg=PANEL, padx=px(24), pady=px(22))
        frame.pack(fill="both", expand=True)
        glyph, colour = self.ICONS[kind]
        size = px(36)
        icon = tk.Canvas(frame, width=size, height=size, bg=PANEL, highlightthickness=0)
        icon.create_oval(1, 1, size - 2, size - 2, fill=mix(colour, PANEL, 0.16),
                         outline=mix(colour, PANEL, 0.45), width=max(1, px(1)))
        icon.create_text(size / 2, size / 2, text=glyph, fill=colour, font=(ICON_FONT, -px(16)))
        icon.grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, px(16)))
        tk.Label(frame, text=title, bg=PANEL, fg=TEXT, font=font(18, "semibold"), anchor="w").grid(
            row=0, column=1, sticky="w")
        tk.Label(frame, text=message, bg=PANEL, fg=MUTED, font=font(13), justify="left",
                 wraplength=px(430), anchor="w").grid(row=1, column=1, sticky="w", pady=(px(4), 0))
        row = 2
        if detail:
            box = RoundPanel(frame, fill=INPUT_BG, border=LINE2, radius=8, pad=(12, 10), parent_bg=PANEL)
            box.grid(row=row, column=1, sticky="ew", pady=(px(12), 0))
            tk.Label(box.inner, text=detail, bg=INPUT_BG, fg=LOG_TEXT, font=mono(11.5), justify="left",
                     anchor="w", wraplength=px(410)).pack(fill="x")
            row += 1
        actions = tk.Frame(frame, bg=PANEL)
        actions.grid(row=row, column=0, columnspan=2, sticky="e", pady=(px(20), 0))
        first = None
        for text, value, kind_ in buttons:
            b = Button(actions, text, lambda v=value: self.close(v), kind=kind_, parent_bg=PANEL)
            b.pack(side="right", padx=(px(8), 0))
            first = first or b
        cancel = buttons[-1][1] if len(buttons) > 1 else buttons[0][1]
        self.bind("<Escape>", lambda e: self.close(cancel))
        self.bind("<Return>", lambda e: self.close(buttons[0][1]))
        self.protocol("WM_DELETE_WINDOW", lambda: self.close(cancel if len(buttons) > 1 else None))
        self.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - self.winfo_reqwidth()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.deiconify()
        dark_title_bar(self)
        self.grab_set()
        first.focus_set()
        root.wait_window(self)

    def close(self, value) -> None:
        self.result = value
        self.grab_release()
        self.destroy()


# -------------------------------------- app --------------------------------------
class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        global SCALE, UI_FONT, SEMI_FONT, MONO_FONT
        SCALE = self.winfo_fpixels("1i") / 96  # 1.0 at 100 % Windows scaling
        families = set(tkfont.families(self))
        UI_FONT = next((f for f in ("Segoe UI Variable Text", "Segoe UI") if f in families), "TkDefaultFont")
        SEMI_FONT = next((f for f in ("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
                          if f in families), UI_FONT)
        MONO_FONT = next((f for f in ("Cascadia Mono", "Consolas") if f in families), "TkFixedFont")

        self.title(APP_TITLE)
        if (ASSETS / "drone.ico").is_file():
            self.iconbitmap(default=str(ASSETS / "drone.ico"))
        self.configure(bg=BG)
        height = min(px(860), int(self.winfo_screenheight() * 0.88))
        self.geometry(f"{px(900)}x{height}")
        self.minsize(px(700), px(480))
        self.config_data = load_config()
        self.events: queue.Queue = queue.Queue()
        self.buttons: list[Button] = []
        self.console_open = False
        self.job_card: StepCard | None = None
        self.job_started = 0.0
        self._setup_ttk()

        self.exiftool_var = tk.StringVar(value=guess_exiftool(self.config_data))
        self.original_var = tk.StringVar(value=self.config_data.get("original", ""))
        self.corrected_var = tk.StringVar(value=self.config_data.get("corrected", ""))
        self.output_var = tk.StringVar(value=self.config_data.get("output", ""))
        self.csv_only_var = tk.BooleanVar(value=True)  # spreadsheet only by default
        self.corrected_var.trace_add("write", self._suggest_output)
        self.csv_only_var.trace_add("write", self._update_output_help)

        self._build_topbar()
        self._build_console()  # packed at the bottom before the scrolling body
        self._build_body()
        self._update_output_help()
        self.bind_all("<MouseWheel>", self._on_wheel)
        dark_title_bar(self)
        self.after(60, self._drain_events)

    # ------------------------------ layout ------------------------------
    def _setup_ttk(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        for name, trough in (("Thin.Vertical.TScrollbar", BG), ("Console.Vertical.TScrollbar", CONSOLE_BG)):
            style.layout(name, [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
            style.configure(name, troughcolor=trough, background=LINE2, bordercolor=trough,
                            lightcolor=LINE2, darkcolor=LINE2, gripcount=0, width=px(9), arrowsize=0)
            style.map(name, background=[("active", "#3a5066"), ("pressed", "#3a5066")],
                      lightcolor=[("active", "#3a5066")], darkcolor=[("active", "#3a5066")])

    def _build_topbar(self) -> None:
        bar = tk.Frame(self, bg=PANEL, height=px(56))
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Frame(self, bg=LINE, height=max(1, px(1))).pack(fill="x")
        brand = tk.Frame(bar, bg=PANEL)
        brand.pack(side="left", padx=(px(16), 0))
        self.app_icon = load_sized_image("drone", px(30))
        if self.app_icon:
            tk.Label(brand, image=self.app_icon, bg=PANEL).pack(side="left")
        names = tk.Frame(brand, bg=PANEL)
        names.pack(side="left", padx=(px(10), 0))
        tk.Label(names, text=APP_TITLE, bg=PANEL, fg=TEXT, font=font(15, "bold"), anchor="w").pack(anchor="w")
        tk.Label(names, text=APP_SUBTITLE, bg=PANEL, fg=MUTED, font=font(10.5), anchor="w").pack(anchor="w")

        # Publisher mark: Lichen logo on a small white chip, as in Riverwright's About box.
        self.logo = load_sized_image("lichen_logo", px(42))
        if self.logo:
            chip = RoundPanel(bar, fill="#ffffff", border="#ffffff", radius=8, pad=(7, 4), parent_bg=PANEL)
            tk.Label(chip.inner, image=self.logo, bg="#ffffff", bd=0).pack()
            chip.configure(width=self.logo.width() + px(14) + 2)
            chip.pack(side="right", padx=(0, px(16)))

    def _build_body(self) -> None:
        holder = tk.Frame(self, bg=BG)
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=BG, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview,
                                       style="Thin.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        content = tk.Frame(self.canvas, bg=BG)
        window = self.canvas.create_window(0, 0, anchor="nw", window=content)
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(window, width=e.width),
                                                   self._update_scroll()))
        content.bind("<Configure>", lambda e: self._update_scroll())

        inner = tk.Frame(content, bg=BG)
        inner.pack(fill="x", padx=px(16), pady=(px(14), px(10)))
        intro = tk.Label(inner, bg=BG, fg=MUTED, font=font(12.5), anchor="w", justify="left", text=(
            "Run step 1 on the SD-card photos before Emlid Studio, then step 2 once Emlid "
            "Studio has written the PPK-corrected RGB photos."))
        intro.pack(fill="x", padx=px(4), pady=(0, px(10)))
        intro.bind("<Configure>", lambda e: intro.configure(wraplength=max(1, e.width)))
        self.card1 = self._build_step1(inner)
        self.card2 = self._build_step2(inner)

    def _update_scroll(self) -> None:
        region = self.canvas.bbox("all")
        self.canvas.configure(scrollregion=region)
        needed = bool(region) and region[3] > self.canvas.winfo_height() + 1
        if needed and not self.scrollbar.winfo_ismapped():
            self.scrollbar.pack(side="right", fill="y", padx=(0, px(3)), pady=px(3))
        elif not needed and self.scrollbar.winfo_ismapped():
            self.scrollbar.pack_forget()
            self.canvas.yview_moveto(0)

    def _on_wheel(self, event) -> None:
        """Scroll the step area unless the pointer is over the console log."""
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None:
            if widget is self.log:
                return
            if widget is self.canvas:
                if self.scrollbar.winfo_ismapped():
                    self.canvas.yview_scroll(int(-event.delta / 120) * 3, "units")
                return
            widget = widget.master

    def _build_step1(self, parent) -> StepCard:
        card = StepCard(parent, 1, "Prepare photos for Emlid Studio", "Before PPK processing")
        card.pack(fill="x", pady=(0, px(12)))
        card.description(
            "Emlid Studio needs folders containing only RGB photos (.JPG). You'll be asked to "
            "choose the top-level folder of drone photos (for example DCIM). Every multispectral "
            ".TIF in it or its subfolders is moved into an 'MS' subfolder beside it; RGB photos "
            "stay where they are.")
        self.buttons.append(card.footer("Moves files only; nothing is deleted", lambda row: Button(
            row, "Move multispectral photos for Emlid Studio", self.move_ms_photos, icon="\uE8DE")))
        return card

    def _build_step2(self, parent) -> StepCard:
        card = StepCard(parent, 2, "Geotag multispectral photos", "After Emlid Studio PPK processing")
        card.pack(fill="x", pady=(0, px(12)))
        card.description(
            "Applies Emlid's PPK correction of each RGB photo to its matching multispectral "
            "photos, keeping DJI's RGB-to-multispectral sensor offset. Original photos are "
            "never edited.")
        fields = tk.Frame(card.body, bg=CARD)
        fields.pack(fill="x", pady=(px(8), 0))
        if not BUNDLED_EXIFTOOL.is_file():  # the packaged app includes ExifTool
            PathField(fields, "ExifTool program", self.exiftool_var, self.browse_exiftool,
                      "exiftool.exe from exiftool.org, with its exiftool_files folder beside it",
                      bg=CARD).pack(fill="x", pady=(px(6), px(4)))
        PathField(fields, "Original drone photos", self.original_var,
                  lambda: self.browse_dir(self.original_var, "Select the folder of ORIGINAL drone photos"),
                  "The folder from step 1: original RGB .JPGs, with multispectral .TIFs in 'MS' subfolders",
                  bg=CARD).pack(fill="x", pady=(px(6), px(4)))
        PathField(fields, "Geotagged RGB photos", self.corrected_var,
                  lambda: self.browse_dir(self.corrected_var, "Select the folder of Emlid-GEOTAGGED RGB photos"),
                  "The PPK-corrected RGB .JPGs written by Emlid Studio",
                  bg=CARD).pack(fill="x", pady=(px(6), px(4)))
        self.output_field = PathField(fields, "Output folder", self.output_var,
                                      lambda: self.browse_dir(self.output_var, "Select the output folder"),
                                      "", bg=CARD)
        self.output_field.pack(fill="x", pady=(px(6), px(4)))

        option = RoundPanel(card.body, fill=INPUT_BG, border=LINE2, radius=8, pad=(12, 10), parent_bg=CARD)
        option.pack(fill="x", pady=(px(10), 0))
        Checkbox(option.inner, "Only create the geotagging spreadsheet (recommended)", self.csv_only_var,
                 "Writes Metashape reference CSVs (corrected positions, orientation and accuracy) "
                 "without copying any photos. Untick to also write geotagged copies of the .TIFs.",
                 bg=INPUT_BG).pack(fill="x")

        self.buttons.append(card.footer("A summary opens when finished", lambda row: Button(
            row, "Geotag Multispectral Photos", self.geotag_ms_photos, icon="\uE707")))
        return card

    def _build_console(self) -> None:
        console = tk.Frame(self, bg=CONSOLE_BG)
        console.pack(side="bottom", fill="x")
        tk.Frame(console, bg=LINE, height=max(1, px(1))).pack(fill="x")
        bar = tk.Frame(console, bg=CONSOLE_BG, height=px(38))
        bar.pack(fill="x")
        bar.pack_propagate(False)
        self.console_toggle = tk.Label(bar, text="\uE70E", bg=CONSOLE_BG, fg=TEXT,
                                       font=(ICON_FONT, -px(10)), cursor="hand2")
        self.console_toggle.pack(side="left", padx=(px(14), px(6)))
        title = tk.Label(bar, text="Console", bg=CONSOLE_BG, fg=TEXT, font=font(12.5, "semibold"),
                         cursor="hand2")
        title.pack(side="left")
        for widget in (self.console_toggle, title):
            widget.bind("<Button-1>", lambda e: self.toggle_console())
        self.progress = ProgressBar(bar, width=160, height=4, bg=CONSOLE_BG)
        self.progress.pack(side="right", padx=(0, px(16)))
        self.percent = tk.Label(bar, text="", bg=CONSOLE_BG, fg=TEXT, font=font(11.5, "semibold"))
        self.percent.pack(side="right", padx=(0, px(10)))
        self.eta = tk.Label(bar, text="", bg=CONSOLE_BG, fg=MUTED, font=font(11.5))
        self.eta.pack(side="right", padx=(0, px(10)))
        self.status = tk.Label(bar, text="Ready", bg=CONSOLE_BG, fg=MUTED, font=font(12), anchor="w", width=1)
        self.status.pack(side="left", fill="x", expand=True, padx=(px(14), px(10)))

        self.console_body = tk.Frame(console, bg=CONSOLE_BG, height=px(190))
        self.console_body.pack_propagate(False)
        tk.Frame(self.console_body, bg=LINE, height=max(1, px(1))).pack(fill="x")
        self.log = tk.Text(self.console_body, wrap="word", state="disabled", bd=0, bg=CONSOLE_BG, fg=LOG_TEXT,
                           font=mono(11.5), padx=px(14), pady=px(8), highlightthickness=0,
                           selectbackground=mix(ACCENT, CONSOLE_BG, 0.3), spacing1=px(1), spacing3=px(1))
        self.log.tag_configure("head", foreground=ACCENT)
        self.log.tag_configure("bad", foreground=RED)
        scroll = ttk.Scrollbar(self.console_body, orient="vertical", command=self.log.yview,
                               style="Console.Vertical.TScrollbar")
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", padx=(0, px(3)), pady=px(3))
        self.log.pack(side="left", fill="both", expand=True)

    def toggle_console(self, force: bool | None = None) -> None:
        self.console_open = (not self.console_open) if force is None else force
        if self.console_open:
            self.console_body.pack(fill="x")
        else:
            self.console_body.pack_forget()
        self.console_toggle.configure(text="\uE70D" if self.console_open else "\uE70E")

    # ------------------------------ helpers ------------------------------
    def browse_dir(self, var: tk.StringVar, title: str) -> None:
        path = filedialog.askdirectory(title=title, initialdir=var.get() or None)
        if path:
            var.set(str(Path(path)))

    def browse_exiftool(self) -> None:
        path = filedialog.askopenfilename(
            title="Select exiftool.exe",
            filetypes=[("ExifTool", "exiftool*.exe"), ("Programs", "*.exe"), ("All files", "*.*")])
        if path:
            self.exiftool_var.set(str(Path(path)))

    def _suggest_output(self, *_args) -> None:
        corrected = self.corrected_var.get().strip()
        if corrected:
            p = Path(corrected)
            self.output_var.set(str(p.with_name(p.name + "_MS_PPK_corrected")))

    def _update_output_help(self, *_args) -> None:
        self.output_field.help.configure(text=(
            "Spreadsheets are saved in its '_reports' subfolder. Must be outside the folders above."
            if self.csv_only_var.get() else
            "Geotagged .TIF copies go here and spreadsheets in '_reports'. Must be outside the folders above."))

    def message(self, title: str, text: str, kind: str = "info", **kwargs):
        return Dialog(self, title, text, kind=kind, **kwargs).result

    def _write_log(self, text: str, tag: str | None = None) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text, tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    def _drain_events(self) -> None:
        latest = None
        while not self.events.empty():
            event = self.events.get_nowait()
            if event[0] == "log":
                text = event[1]
                self._write_log(text, "bad" if "Traceback" in text or "Error" in text else None)
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if lines and self.job_card and self.progress.animating:
                    self.status.configure(text=lines[-1][:160])
            elif event[0] == "progress":
                latest = event
        if latest and self.job_card:
            _, fraction, label = latest
            self.progress.set(fraction)
            self.job_card.set_state("running", f"Running · {fraction:.0%}", fraction)
            self.percent.configure(text=f"{fraction:.0%}")
            self.status.configure(text=label)
            elapsed = time.monotonic() - self.job_started
            if fraction > 0.04 and elapsed > 4:
                self.eta.configure(text=format_eta(elapsed * (1 - fraction) / fraction))
        self.after(60, self._drain_events)

    def run_in_background(self, card: StepCard, label: str, work, on_success, tracker_factory=None) -> None:
        """Run work() off the GUI thread; its print() output goes to the console."""
        for b in self.buttons:
            b.state(["disabled"])
        self.job_card, self.job_started = card, time.monotonic()
        card.set_state("running", "Running", 0.0)
        self.status.configure(text=f"{label}…")
        self.eta.configure(text="")
        self.percent.configure(text="")
        self.progress.start()
        self._write_log(f"\n▸ {label}  ({time.strftime('%H:%M:%S')})\n", "head")

        def target() -> None:
            ok, result = True, None
            try:
                tracker = tracker_factory() if tracker_factory else None
            except Exception:  # progress is optional; never block the job
                tracker = None
            writer = QueueWriter(self.events, tracker)
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                try:
                    result = work()
                except Exception as error:  # show any failure to the user
                    traceback.print_exc()
                    ok, result = False, str(error)
            self.after(150, self._finish, card, label, ok, result, on_success)

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, card: StepCard, label: str, ok: bool, result, on_success) -> None:
        while not self.events.empty():  # flush remaining console output
            event = self.events.get_nowait()
            if event[0] == "log":
                self._write_log(event[1])
        self.job_card = None
        for b in self.buttons:
            b.state(["!disabled"])
        elapsed = time.monotonic() - self.job_started
        self.eta.configure(text=f"took {elapsed / 60:.1f} min" if elapsed >= 60 else f"took {elapsed:.0f} s")
        if ok:
            self.progress.set(1.0)
            self.percent.configure(text="100%")
            card.set_state("done", "Done", 1.0)
            self.status.configure(text=f"{label}: complete")
            self._write_log(f"✓ {label} complete\n", "head")
            on_success(result)
        else:
            reached = max(card.strip.fraction, 0.03)
            self.progress.set(reached, RED)
            self.percent.configure(text="")
            card.set_state("failed", "Failed", reached)
            self.status.configure(text=f"{label}: failed")
            self._write_log(f"✗ {label} failed\n", "bad")
            self.toggle_console(True)
            self.message(f"{label} failed", "The console at the bottom of the window shows details.",
                         kind="error", detail=str(result)[:600])

    # ------------------------------ step 1 ------------------------------
    def move_ms_photos(self) -> None:
        root = filedialog.askdirectory(
            title="Select the top-level folder containing your drone photos (e.g. DCIM)")
        if not root:
            return
        root_path = Path(root)
        tifs = [p for p in root_path.rglob("*")
                if p.is_file() and p.suffix.lower() == ".tif" and p.parent.name != "MS"]
        if not tifs:
            self.message("Nothing to move", "No .TIF files outside 'MS' folders were found in:",
                         detail=str(root_path))
            return
        if not self.message("Move multispectral photos?",
                            f"{len(tifs):,} .TIF file(s) will be moved into 'MS' subfolders under:",
                            detail=str(root_path),
                            buttons=(("Move files", True, "primary"), ("Cancel", False, "secondary"))):
            return

        def work() -> int:
            mover = load_module("move_ms_photos", "move_MS_drone_photos_for_PPK.py")
            mover.relocate_tifs(str(root_path), "move")
            return len(tifs)

        def done(count: int) -> None:
            self.message("Photos ready for Emlid Studio",
                         f"Moved {count:,} .TIF file(s) into 'MS' subfolders. The photo folders now "
                         "contain only RGB photos.", kind="success")

        self.run_in_background(self.card1, "Moving multispectral photos", work, done,
                               tracker_factory=lambda: MoveProgress(self.events, len(tifs)))

    # ------------------------------ step 2 ------------------------------
    def geotag_ms_photos(self) -> None:
        exiftool = self.exiftool_var.get().strip()
        original = self.original_var.get().strip()
        corrected = self.corrected_var.get().strip()
        output = self.output_var.get().strip()
        csv_only = self.csv_only_var.get()
        if not exiftool or not Path(exiftool).is_file():
            self.message("ExifTool needed", "Please select exiftool.exe (download it from exiftool.org).",
                         kind="warning")
            return
        for name, value in (("Original drone photos", original),
                            ("Geotagged RGB photos", corrected), ("Output folder", output)):
            if not value:
                self.message("Folder missing", f"Please choose the '{name}' folder.", kind="warning")
                return
        for name, value in (("Original drone photos", original), ("Geotagged RGB photos", corrected)):
            if not Path(value).is_dir():
                self.message("Folder not found", f"The '{name}' folder does not exist:", kind="warning",
                             detail=value)
                return

        self.config_data.update(original=original, corrected=corrected, output=output)
        # The bundled copy lives in a temporary folder that changes each launch.
        if Path(exiftool) != BUNDLED_EXIFTOOL:
            self.config_data["exiftool"] = exiftool
        save_config(self.config_data)
        ppk = load_module("correct_mavic3m_ms_ppk", "correct_mavic3m_multispectral_ppk*.py")

        def work() -> dict:
            settings = ppk.Settings(
                original_rgb=Path(original),
                original_ms=Path(original),
                corrected_rgb=Path(corrected),
                output=Path(output),
                exiftool=exiftool,
                dry_run=False,
                csv_only=csv_only,
                add_accuracy_only=False,
            )
            return ppk.run(settings)

        def done(result: dict) -> None:
            counts = result.get("status_counts", {})
            total = sum(counts.values())
            good = sum(counts.get(k, 0) for k in ("csv_only", "written", "existing_verified"))
            problems = total - good
            reports = Path(output) / "_reports"
            if csv_only:
                text = f"{good:,} of {total:,} multispectral images processed. Spreadsheets were saved in:"
                detail = "\n".join([str(reports), "",
                                    f"{Path(result['green_reference_csv']).name}   ← import in Metashape",
                                    Path(result["all_bands_reference_csv"]).name,
                                    f"{Path(result['audit_csv']).name}   (per-photo audit)"])
            else:
                text = f"{good:,} of {total:,} multispectral images geotagged. Photos and spreadsheets were saved in:"
                detail = output
            if problems:
                text += f"\n\n{problems:,} image(s) need attention: see the audit spreadsheet."
            if self.message("Geotagging complete", text, kind="warning" if problems else "success",
                            detail=detail,
                            buttons=(("Open folder", True, "primary"), ("Close", False, "secondary"))):
                open_folder(reports if csv_only else Path(output))

        self.run_in_background(
            self.card2, "Creating geotag spreadsheet" if csv_only else "Geotagging multispectral photos",
            work, done, tracker_factory=lambda: GeotagProgress(ppk, self.events, csv_only))


if __name__ == "__main__":
    App().mainloop()
