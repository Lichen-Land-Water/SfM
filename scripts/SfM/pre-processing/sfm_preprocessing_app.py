"""Desktop app for the two DJI Mavic 3M SfM pre-processing steps.

1. Move multispectral photos for Emlid Studio
   (runs move_MS_drone_photos_for_PPK.py)
2. Geotag Multispectral Photos
   (runs correct_mavic3m_multispectral_ppk*.py)

Run with:  python sfm_preprocessing_app.py
Uses only the Python standard library (tkinter). Step 2 also needs ExifTool.
Keep this file in the same folder as the two scripts.

To build a standalone Windows .exe (no Python needed, ExifTool included),
run build_app.py in this folder.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

# Imported only so PyInstaller bundles the modules the loaded scripts need.
import csv, io, math, re, tempfile, collections, dataclasses, datetime, typing  # noqa: E401,F401

FROZEN = getattr(sys, "frozen", False)
# When packaged by PyInstaller, bundled files are unpacked to sys._MEIPASS.
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BUNDLED_EXIFTOOL = HERE / "exiftool" / "exiftool.exe"
ASSETS = HERE / "assets"  # drone icon and Lichen logo
CONFIG_FILE = Path.home() / ".sfm_preprocessing_app.json"
APP_TITLE = "SfM Pre-processing"
APP_SUBTITLE = "DJI Mavic 3M multispectral workflow for Emlid Studio PPK"

# Palette
BG = "#EEF1F3"
CARD = "#FFFFFF"
BORDER = "#D5DBE0"
TEXT = "#1E2A32"
MUTED = "#5E6B76"
ACCENT = "#1F6F5C"
ACCENT_HOVER = "#185A4B"
ACCENT_DISABLED = "#9FBDB4"
OPTION_BG = "#F5F8F7"
FONT = "Segoe UI"
ICON_FONT = "Segoe MDL2 Assets"  # built into Windows 10/11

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


class QueueWriter:
    """File-like object that forwards print() output to the GUI log."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, text: str) -> int:
        self.q.put(text)
        return len(text)

    def flush(self) -> None:
        pass


class RoundButton(tk.Canvas):
    """Rounded button with an optional icon, hover/pressed states and keyboard use.

    Mimics the ttk state()/instate() calls the app uses to enable/disable buttons.
    """

    STYLES = {  # fill, hover, pressed, text, outline, disabled fill, disabled text
        "primary": (ACCENT, ACCENT_HOVER, "#134A3E", "white", None, ACCENT_DISABLED, "#F4F8F7"),
        "secondary": (CARD, "#EFF4F2", "#E2EBE8", ACCENT, "#B9CCC5", "#F3F5F6", "#9AA5AE"),
    }

    def __init__(self, parent, text: str, command, *, icon: str = "", kind: str = "primary",
                 scale: float = 1.0, height: int = 40, width: int | None = None, parent_bg: str = CARD):
        self.kind, self.command, self.disabled, self.hover = kind, command, False, False
        bold = kind == "primary"
        self.text_font = tkfont.Font(family=FONT, size=10, weight="bold" if bold else "normal")
        self.icon_font = tkfont.Font(family=ICON_FONT, size=11 if bold else 10)
        s = lambda v: int(round(v * scale))  # noqa: E731
        icon_w = self.icon_font.measure(icon) + s(8) if icon else 0
        content_w = icon_w + self.text_font.measure(text)
        w = s(width) if width else content_w + s(22) * 2
        h = s(height)
        super().__init__(parent, width=w, height=h, bg=parent_bg, highlightthickness=0,
                         bd=0, cursor="hand2", takefocus=1)
        r, x0 = s(7), (w - content_w) / 2
        pts = [r, 1, w - r, 1, w - 1, 1, w - 1, r, w - 1, h - r, w - 1, h - 1, w - r, h - 1,
               r, h - 1, 1, h - 1, 1, h - r, 1, r, 1, 1]
        self.shape = self.create_polygon(pts, smooth=True, width=1)
        self.icon_id = self.create_text(x0, h / 2, text=icon, anchor="w", font=self.icon_font) if icon else None
        self.text_id = self.create_text(x0 + icon_w, h / 2, text=text, anchor="w", font=self.text_font)
        for seq, fn in (("<Enter>", lambda e: self._hover(True)), ("<Leave>", lambda e: self._hover(False)),
                        ("<ButtonPress-1>", lambda e: self._paint(pressed=True)),
                        ("<ButtonRelease-1>", self._release), ("<Return>", lambda e: self._invoke()),
                        ("<space>", lambda e: self._invoke()),
                        ("<FocusIn>", lambda e: self._paint()), ("<FocusOut>", lambda e: self._paint())):
            self.bind(seq, fn)
        self._paint()

    def _paint(self, pressed: bool = False) -> None:
        fill, hover, down, fg, outline, dis_fill, dis_fg = self.STYLES[self.kind]
        if self.disabled:
            colour, text = dis_fill, dis_fg
        else:
            colour = down if pressed else hover if self.hover else fill
            text = fg
        edge = outline or colour
        if self.focus_get() is self and not self.disabled:
            edge = TEXT if self.kind == "secondary" else "#0E3A30"
        self.itemconfigure(self.shape, fill=colour, outline=edge)
        for item in (self.icon_id, self.text_id):
            if item:
                self.itemconfigure(item, fill=text)

    def _hover(self, on: bool) -> None:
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


class RoundCheck(tk.Frame):
    """Checkbox with a rounded accent-coloured box, matching RoundButton."""

    def __init__(self, parent, text: str, variable: tk.BooleanVar, *, scale: float, bg: str):
        super().__init__(parent, bg=bg, cursor="hand2")
        self.var = variable
        size = int(round(18 * scale))
        self.box = tk.Canvas(self, width=size, height=size, bg=bg, highlightthickness=0, bd=0)
        self.box.pack(side="left")
        r, w = int(round(4 * scale)), size
        pts = [r, 1, w - r, 1, w - 1, 1, w - 1, r, w - 1, w - r, w - 1, w - 1, w - r, w - 1,
               r, w - 1, 1, w - 1, 1, w - r, 1, r, 1, 1]
        self.shape = self.box.create_polygon(pts, smooth=True, width=max(1, int(scale)))
        self.tick = self.box.create_text(w / 2, w / 2 + 1, text="", fill="white",
                                         font=(ICON_FONT, 9, "bold"))
        label = tk.Label(self, text=text, bg=bg, fg=TEXT, font=(FONT, 10, "bold"))
        label.pack(side="left", padx=(int(round(8 * scale)), 0))
        for widget in (self, self.box, label):
            widget.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
        variable.trace_add("write", lambda *a: self._paint())
        self._paint()

    def _paint(self) -> None:
        on = self.var.get()
        self.box.itemconfigure(self.shape, fill=ACCENT if on else CARD, outline=ACCENT if on else MUTED)
        self.box.itemconfigure(self.tick, state="normal" if on else "hidden")


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.scale = self.winfo_fpixels("1i") / 96  # 1.0 at 100 % Windows scaling
        self.title(APP_TITLE)
        if (ASSETS / "drone.ico").is_file():
            self.iconbitmap(default=str(ASSETS / "drone.ico"))
        self.configure(bg=BG)
        self.minsize(self.px(800), self.px(520))
        self.config_data = load_config()
        self.log_queue: queue.Queue = queue.Queue()
        self.buttons: list[RoundButton] = []
        self.log_visible = False
        self._setup_styles()

        self.exiftool_var = tk.StringVar(value=guess_exiftool(self.config_data))
        self.original_var = tk.StringVar(value=self.config_data.get("original", ""))
        self.corrected_var = tk.StringVar(value=self.config_data.get("corrected", ""))
        self.output_var = tk.StringVar(value=self.config_data.get("output", ""))
        self.csv_only_var = tk.BooleanVar(value=True)  # spreadsheet only by default
        self.status_var = tk.StringVar(value="Ready")
        self.corrected_var.trace_add("write", self._suggest_output)
        self.csv_only_var.trace_add("write", self._update_output_text)

        self._build_header()
        body = ttk.Frame(self, padding=(self.px(16), self.px(12), self.px(16), self.px(2)))
        body.pack(fill="both", expand=True)
        self._build_step1(body)
        self._build_step2(body)
        self._build_footer()
        self._update_output_text()
        self.after(100, self._drain_log)

    # ------------------------- look & layout -------------------------
    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def _setup_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        base = (FONT, 10)
        style.configure(".", font=base, background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Card.TLabel", background=CARD, foreground=TEXT)
        style.configure("Field.TLabel", background=CARD, foreground=TEXT, font=(FONT, 10, "bold"))
        style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=(FONT, 9))
        style.configure("CardTitle.TLabel", background=CARD, foreground=TEXT, font=(FONT, 13, "bold"))
        style.configure("Status.TLabel", background=BG, foreground=MUTED, font=(FONT, 9))

        pad = (self.px(18), self.px(8))
        style.configure("Accent.TButton", background=ACCENT, foreground="white",
                        bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT,
                        focuscolor=ACCENT, padding=pad, font=(FONT, 10, "bold"))
        style.map("Accent.TButton",
                  background=[("disabled", ACCENT_DISABLED), ("pressed", ACCENT_HOVER), ("active", ACCENT_HOVER)],
                  bordercolor=[("disabled", ACCENT_DISABLED), ("active", ACCENT_HOVER)],
                  lightcolor=[("disabled", ACCENT_DISABLED), ("active", ACCENT_HOVER)],
                  darkcolor=[("disabled", ACCENT_DISABLED), ("active", ACCENT_HOVER)],
                  foreground=[("disabled", "#F4F8F7")])
        style.configure("TButton", background=CARD, foreground=TEXT, bordercolor=BORDER,
                        lightcolor=CARD, darkcolor=CARD, focuscolor=CARD,
                        padding=(self.px(12), self.px(5)))
        style.map("TButton", background=[("active", "#F1F4F6"), ("pressed", "#E6EBEE")])
        style.configure("Link.TButton", background=BG, foreground=ACCENT, bordercolor=BG,
                        lightcolor=BG, darkcolor=BG, focuscolor=BG, padding=(0, 0),
                        font=(FONT, 9, "underline"))
        style.map("Link.TButton", background=[("active", BG)], foreground=[("active", ACCENT_HOVER)])
        style.configure("TEntry", fieldbackground=CARD, bordercolor=BORDER, lightcolor=CARD,
                        darkcolor=CARD, padding=(self.px(6), self.px(5)))
        style.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
        style.configure("Accent.Horizontal.TProgressbar", background=ACCENT, troughcolor="#DDE3E6",
                        bordercolor="#DDE3E6", lightcolor=ACCENT, darkcolor=ACCENT,
                        thickness=self.px(6))

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=CARD, padx=self.px(18), pady=self.px(10))
        header.pack(fill="x")
        logo = self._load_logo(self.px(56))
        if logo:
            self.logo_image = logo  # keep a reference so Tk doesn't discard it
            tk.Label(header, image=logo, bg=CARD).pack(side="left")
            tk.Frame(header, bg=BORDER, width=max(1, self.px(1))).pack(
                side="left", fill="y", padx=self.px(14), pady=self.px(4))
        titles = tk.Frame(header, bg=CARD)
        titles.pack(side="left", fill="y")
        tk.Label(titles, text=APP_TITLE, bg=CARD, fg=TEXT,
                 font=(FONT, 15, "bold")).pack(anchor="w", pady=(self.px(4), 0))
        tk.Label(titles, text=APP_SUBTITLE, bg=CARD, fg=MUTED,
                 font=(FONT, 9)).pack(anchor="w")
        # Thin strip in the logo's land-to-water colours.
        strip = tk.Canvas(self, height=self.px(4), highlightthickness=0, bd=0, bg=CARD)
        strip.pack(fill="x")
        strip.bind("<Configure>", lambda e: self._paint_gradient(strip, e.width, e.height))

    @staticmethod
    def _paint_gradient(canvas: tk.Canvas, width: int, height: int) -> None:
        stops = [(0x6B, 0x8E, 0x23), (0x8C, 0xC6, 0x3F), (0x2A, 0xA7, 0xB8), (0x1C, 0x7F, 0xD6)]
        canvas.delete("all")
        for x in range(0, max(width, 1), 2):
            t = x / max(width - 1, 1) * (len(stops) - 1)
            i = min(int(t), len(stops) - 2)
            f = t - i
            r, g, b = (round(a + (c - a) * f) for a, c in zip(stops[i], stops[i + 1]))
            canvas.create_rectangle(x, 0, x + 2, height, fill=f"#{r:02x}{g:02x}{b:02x}", width=0)

    @staticmethod
    def _load_logo(height: int) -> tk.PhotoImage | None:
        """Pick the pre-sized logo closest to the wanted height (Tk can't resample)."""
        sizes = sorted(int(p.stem.rsplit("_", 1)[1]) for p in ASSETS.glob("lichen_logo_*.png"))
        if not sizes:
            return None
        best = min(sizes, key=lambda h: abs(h - height))
        try:
            return tk.PhotoImage(file=str(ASSETS / f"lichen_logo_{best}.png"))
        except tk.TclError:
            return None

    def _card(self, parent, number: int, title: str, subtitle: str) -> ttk.Frame:
        outer = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        outer.pack(fill="x", pady=(0, self.px(10)))
        inner = ttk.Frame(outer, style="Card.TFrame", padding=(self.px(14), self.px(12)))
        inner.pack(fill="both", expand=True)
        inner.columnconfigure(1, weight=1)

        size = self.px(30)
        badge = tk.Canvas(inner, width=size, height=size, bg=CARD, highlightthickness=0)
        badge.create_oval(1, 1, size - 1, size - 1, fill=ACCENT, outline=ACCENT)
        badge.create_text(size / 2, size / 2, text=str(number), fill="white", font=(FONT, 11, "bold"))
        badge.grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, self.px(12)))
        ttk.Label(inner, text=title, style="CardTitle.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(inner, text=subtitle, style="Muted.TLabel").grid(row=1, column=1, sticky="w")
        content = ttk.Frame(inner, style="Card.TFrame")
        content.grid(row=2, column=1, sticky="ew", pady=(self.px(6), 0))
        content.columnconfigure(0, weight=1)
        return content

    def _wrap(self) -> int:
        return self.px(680)

    def _build_step1(self, parent) -> None:
        c = self._card(parent, 1, "Prepare photos for Emlid Studio",
                       "Run before PPK processing in Emlid Studio")
        ttk.Label(c, style="Card.TLabel", wraplength=self._wrap(), justify="left", text=(
            "Emlid Studio needs folders containing only RGB photos (.JPG). Choose the top-level "
            "folder of drone photos (e.g. DCIM): every multispectral .TIF in it or its subfolders "
            "is moved into an 'MS' subfolder beside it, and RGB photos stay in place."
        )).grid(row=0, column=0, sticky="w")
        b = RoundButton(c, "Move multispectral photos for Emlid Studio", self.move_ms_photos,
                        icon="", scale=self.scale)
        b.grid(row=1, column=0, sticky="w", pady=(self.px(10), 0))
        self.buttons.append(b)

    def _build_step2(self, parent) -> None:
        c = self._card(parent, 2, "Geotag multispectral photos",
                       "Run after Emlid Studio has corrected the RGB photos")
        ttk.Label(c, style="Card.TLabel", wraplength=self._wrap(), justify="left", text=(
            "Applies Emlid's PPK correction of each RGB photo to its matching multispectral "
            "photos, keeping DJI's RGB-to-multispectral sensor offset. Originals are never edited."
        )).grid(row=0, column=0, sticky="w")

        fields = ttk.Frame(c, style="Card.TFrame")
        fields.grid(row=1, column=0, sticky="ew", pady=(self.px(8), 0))
        fields.columnconfigure(0, weight=1)
        rows = []
        if not BUNDLED_EXIFTOOL.is_file():  # the packaged app includes ExifTool
            rows.append(("ExifTool program", self.exiftool_var, self.browse_exiftool,
                         "exiftool.exe from exiftool.org, with its exiftool_files folder",
                         None))
        rows += [
            ("Original drone photos", self.original_var,
             lambda: self.browse_dir(self.original_var, "Select the folder of ORIGINAL drone photos"),
             "Folder from step 1 (original .JPGs, .TIFs in 'MS' subfolders)",
             None),
            ("Geotagged RGB photos", self.corrected_var,
             lambda: self.browse_dir(self.corrected_var, "Select the folder of Emlid-GEOTAGGED RGB photos"),
             "PPK-corrected .JPGs written by Emlid Studio", None),
            ("Output folder", self.output_var,
             lambda: self.browse_dir(self.output_var, "Select the output folder"),
             "", "output"),
        ]
        row = 0
        for label, var, command, hint, key in rows:
            heading = ttk.Frame(fields, style="Card.TFrame")
            heading.grid(row=row, column=0, columnspan=2, sticky="w", pady=(self.px(6) if row else 0, 0))
            ttk.Label(heading, text=label, style="Field.TLabel").pack(side="left")
            hint_label = ttk.Label(heading, text=hint, style="Muted.TLabel")
            hint_label.pack(side="left", padx=(self.px(8), 0))
            ttk.Entry(fields, textvariable=var).grid(row=row + 1, column=0, sticky="ew", pady=(self.px(2), 0))
            RoundButton(fields, "Browse", command, icon="", kind="secondary",
                        scale=self.scale, height=32, width=104).grid(
                row=row + 1, column=1, padx=(self.px(8), 0), pady=(self.px(2), 0))
            if key == "output":
                self.output_hint = hint_label
            row += 2

        options = tk.Frame(c, bg=OPTION_BG, highlightthickness=1, highlightbackground="#DCE6E2",
                           padx=self.px(12), pady=self.px(8))
        options.grid(row=2, column=0, sticky="ew", pady=(self.px(12), 0))
        RoundCheck(options, "Only create the geotagging spreadsheet (recommended)",
                   self.csv_only_var, scale=self.scale, bg=OPTION_BG).pack(anchor="w")
        tk.Label(options, bg=OPTION_BG, fg=MUTED, font=(FONT, 9), justify="left",
                 wraplength=self.px(640), text=(
                     "Writes Metashape reference CSVs (corrected positions, orientation and accuracy) "
                     "without copying any photos. Untick to also write geotagged copies of the .TIFs."
                 )).pack(anchor="w", padx=(self.px(26), 0))

        b = RoundButton(c, "Geotag Multispectral Photos", self.geotag_ms_photos,
                        icon="", scale=self.scale)
        b.grid(row=3, column=0, sticky="w", pady=(self.px(10), 0))
        self.buttons.append(b)

    def _build_footer(self) -> None:
        footer = ttk.Frame(self, padding=(self.px(16), 0, self.px(16), self.px(12)))
        footer.pack(fill="x", side="bottom")
        self.footer = footer
        top = ttk.Frame(footer)
        top.pack(fill="x")
        ttk.Label(top, textvariable=self.status_var, style="Status.TLabel").pack(side="left")
        self.toggle_button = ttk.Button(top, text="Show details", style="Link.TButton",
                                        command=self.toggle_log, cursor="hand2")
        self.toggle_button.pack(side="right")
        self.progress = ttk.Progressbar(footer, mode="determinate", value=0,
                                        style="Accent.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(self.px(6), 0))

        self.log_frame = tk.Frame(footer, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        self.log = tk.Text(self.log_frame, height=7, wrap="word", state="disabled", bd=0,
                           bg="#FBFCFC", fg=TEXT, font=("Consolas", 9),
                           padx=self.px(8), pady=self.px(6))
        scroll = ttk.Scrollbar(self.log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

    def toggle_log(self) -> None:
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.log_frame.pack(fill="both", expand=True, pady=(self.px(8), 0))
        else:
            self.log_frame.pack_forget()
        self.toggle_button.configure(text="Hide details" if self.log_visible else "Show details")

    # ------------------------- helpers -------------------------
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

    def _update_output_text(self, *_args) -> None:
        self.output_hint.configure(text=(
            "spreadsheets go in its '_reports' subfolder"
            if self.csv_only_var.get() else
            "geotagged .TIFs go here, spreadsheets in '_reports'"))

    def _drain_log(self) -> None:
        chunks = []
        while not self.log_queue.empty():
            chunks.append(self.log_queue.get_nowait())
        if chunks:
            text = "".join(chunks)
            self.log.configure(state="normal")
            self.log.insert("end", text)
            self.log.see("end")
            self.log.configure(state="disabled")
            lines = [line.strip() for line in text.splitlines() if line.strip()
                     and not line.startswith("=====")]
            if lines and self.buttons[0].instate(["disabled"]):  # only while a job runs
                self.status_var.set(lines[-1][:110])
        self.after(100, self._drain_log)

    def run_in_background(self, label: str, work, on_success=None) -> None:
        """Run work() off the GUI thread, sending its print() output to the log."""
        for b in self.buttons:
            b.state(["disabled"])
        self.configure(cursor="watch")
        self.status_var.set(f"{label}…")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.log_queue.put(f"\n===== {label} =====\n")

        def target() -> None:
            writer = QueueWriter(self.log_queue)
            ok, result = True, None
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                try:
                    result = work()
                except Exception as error:  # show any failure to the user
                    traceback.print_exc()
                    ok, result = False, str(error)
            self.after(0, self._finish, label, ok, result, on_success)

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, label: str, ok: bool, result, on_success) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.configure(cursor="")
        for b in self.buttons:
            b.state(["!disabled"])
        self.log_queue.put(f"===== {'Finished' if ok else 'FAILED'}: {label} =====\n")
        self.status_var.set(f"{label}: {'complete' if ok else 'failed'}")
        if not ok:
            if not self.log_visible:
                self.toggle_log()
            messagebox.showerror(label, f"{result}\n\nSee 'details' in the window for more information.")
        elif on_success:
            on_success(result)
        else:
            messagebox.showinfo(label, result or "Done.")

    # ------------------------- Step 1 -------------------------
    def move_ms_photos(self) -> None:
        root = filedialog.askdirectory(
            title="Select the top-level folder containing your drone photos (e.g. DCIM)")
        if not root:
            return
        root_path = Path(root)
        tifs = [p for p in root_path.rglob("*")
                if p.is_file() and p.suffix.lower() == ".tif" and p.parent.name != "MS"]
        if not tifs:
            messagebox.showinfo("Nothing to move",
                                f"No .TIF files outside 'MS' folders were found in:\n\n{root_path}")
            return
        if not messagebox.askyesno(
                "Confirm move",
                f"Move {len(tifs)} multispectral .TIF file(s) into 'MS' subfolders under:\n\n"
                f"{root_path}\n\nContinue?"):
            return

        def work() -> str:
            mover = load_module("move_ms_photos", "move_MS_drone_photos_for_PPK.py")
            mover.relocate_tifs(str(root_path), "move")
            return (f"Moved {len(tifs)} .TIF file(s) into 'MS' subfolders.\n\n"
                    "The photo folders now contain only RGB photos, ready for Emlid Studio.")

        self.run_in_background("Moving multispectral photos", work)

    # ------------------------- Step 2 -------------------------
    def geotag_ms_photos(self) -> None:
        exiftool = self.exiftool_var.get().strip()
        original = self.original_var.get().strip()
        corrected = self.corrected_var.get().strip()
        output = self.output_var.get().strip()
        csv_only = self.csv_only_var.get()
        if not exiftool or not Path(exiftool).is_file():
            messagebox.showerror("ExifTool needed",
                                 "Please select exiftool.exe (download it from https://exiftool.org/).")
            return
        for name, value in (("Original drone photos", original),
                            ("Geotagged RGB photos", corrected), ("Output folder", output)):
            if not value:
                messagebox.showerror("Missing folder", f"Please choose the '{name}' folder.")
                return
        for name, value in (("Original drone photos", original), ("Geotagged RGB photos", corrected)):
            if not Path(value).is_dir():
                messagebox.showerror("Folder not found", f"The '{name}' folder does not exist:\n\n{value}")
                return

        self.config_data.update(original=original, corrected=corrected, output=output)
        # The bundled copy lives in a temporary folder that changes each launch.
        if Path(exiftool) != BUNDLED_EXIFTOOL:
            self.config_data["exiftool"] = exiftool
        save_config(self.config_data)

        def work() -> dict:
            ppk = load_module("correct_mavic3m_ms_ppk", "correct_mavic3m_multispectral_ppk*.py")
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
            lines = [f"{good} of {total} multispectral images processed successfully."]
            if csv_only:
                lines += ["", "Spreadsheets created in:", str(reports), "",
                          f"• {Path(result['green_reference_csv']).name}  (import in Metashape)",
                          f"• {Path(result['all_bands_reference_csv']).name}",
                          f"• {Path(result['audit_csv']).name}  (per-photo audit)"]
            else:
                lines += ["", "Geotagged photos and spreadsheets saved in:", output]
            if problems:
                lines += ["", f"{problems} image(s) need attention: see the audit spreadsheet."]
            lines += ["", "Open the folder now?"]
            if messagebox.askyesno("Geotagging complete", "\n".join(lines),
                                   icon="warning" if problems else "info"):
                open_folder(reports if csv_only else Path(output))

        self.run_in_background(
            "Creating geotag spreadsheet" if csv_only else "Geotagging multispectral photos",
            work, on_success=done)


if __name__ == "__main__":
    App().mainloop()
