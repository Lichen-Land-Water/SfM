"""Simple desktop app for the two DJI Mavic 3M SfM pre-processing steps.

1. Move multispectral photos for Emlid Studio
   (runs move_MS_drone_photos_for_PPK.py)
2. Geotag Multispectral Photos
   (runs correct_mavic3m_multispectral_ppk*.py)

Run with:  python sfm_preprocessing_app.py
Uses only the Python standard library (tkinter). Step 2 also needs ExifTool.
Keep this file in the same folder as the two scripts.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import queue
import shutil
import sys
import threading
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

HERE = Path(__file__).resolve().parent
CONFIG_FILE = Path.home() / ".sfm_preprocessing_app.json"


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
    candidates = [config.get("exiftool"), str(HERE / "exiftool.exe"),
                  shutil.which("exiftool"), shutil.which("exiftool.exe")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return ""


class QueueWriter:
    """File-like object that forwards print() output to the GUI log."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, text: str) -> int:
        self.q.put(text)
        return len(text)

    def flush(self) -> None:
        pass


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("SfM Pre-processing (DJI Mavic 3M)")
        self.geometry("820x720")
        self.minsize(700, 600)
        self.config_data = load_config()
        self.log_queue: queue.Queue = queue.Queue()
        self.buttons: list[ttk.Button] = []

        main = ttk.Frame(self, padding=12)
        main.pack(fill="both", expand=True)

        # ------------------------- Step 1 -------------------------
        step1 = ttk.LabelFrame(main, text="Step 1 - Before Emlid Studio", padding=10)
        step1.pack(fill="x")
        ttk.Label(step1, wraplength=760, justify="left", text=(
            "Emlid Studio's Drone Data Processing expects a folder containing only RGB "
            "photos (.JPG). The Mavic 3M saves multispectral .TIF photos in the same "
            "folders, which interferes with that workflow.\n\n"
            "Click the button and choose the top-level folder holding your drone photos "
            "(e.g. the DCIM folder copied from the SD card). Every .TIF found in that "
            "folder or any subfolder is moved into a new 'MS' subfolder next to it. "
            "The RGB .JPGs stay where they are, ready for Emlid Studio."
        )).pack(anchor="w")
        b1 = ttk.Button(step1, text="Move multispectral photos for Emlid Studio",
                        command=self.move_ms_photos)
        b1.pack(anchor="w", pady=(8, 0))
        self.buttons.append(b1)

        # ------------------------- Step 2 -------------------------
        step2 = ttk.LabelFrame(main, text="Step 2 - After Emlid Studio", padding=10)
        step2.pack(fill="x", pady=(12, 0))
        ttk.Label(step2, wraplength=760, justify="left", text=(
            "Applies Emlid's PPK correction of each RGB photo to the matching "
            "multispectral photos (keeping DJI's original RGB-to-MS sensor offset). "
            "Corrected copies are written to a separate output folder; originals are "
            "never edited. Audit and Metashape reference CSVs go in its '_reports' folder."
        )).pack(anchor="w", pady=(0, 8))

        grid = ttk.Frame(step2)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.exiftool_var = tk.StringVar(value=guess_exiftool(self.config_data))
        self.original_var = tk.StringVar(value=self.config_data.get("original", ""))
        self.corrected_var = tk.StringVar(value=self.config_data.get("corrected", ""))
        self.output_var = tk.StringVar(value=self.config_data.get("output", ""))
        self.corrected_var.trace_add("write", self._suggest_output)

        rows = [
            ("ExifTool (exiftool.exe):", self.exiftool_var, self.browse_exiftool,
             "Download the Windows version from exiftool.org, unzip it (keep the "
             "exiftool_files folder), and rename exiftool(-k).exe to exiftool.exe."),
            ("Original drone photos:", self.original_var,
             lambda: self.browse_dir(self.original_var, "Select folder with ORIGINAL drone photos"),
             "The folder from Step 1 - holds the original (uncorrected) RGB .JPGs "
             "and the multispectral .TIFs in their 'MS' subfolders."),
            ("Geotagged RGB photos:", self.corrected_var,
             lambda: self.browse_dir(self.corrected_var, "Select folder with Emlid-GEOTAGGED RGB photos"),
             "The folder of PPK-corrected RGB .JPGs that Emlid Studio wrote."),
            ("Output folder:", self.output_var,
             lambda: self.browse_dir(self.output_var, "Select output folder for corrected MS photos"),
             "Where corrected .TIFs are written. Must be outside the two folders above."),
        ]
        for r, (label, var, command, hint) in enumerate(rows):
            ttk.Label(grid, text=label).grid(row=2 * r, column=0, sticky="w", padx=(0, 6))
            ttk.Entry(grid, textvariable=var).grid(row=2 * r, column=1, sticky="ew")
            ttk.Button(grid, text="Browse...", command=command).grid(row=2 * r, column=2, padx=(6, 0))
            ttk.Label(grid, text=hint, foreground="gray40", wraplength=600,
                      justify="left").grid(row=2 * r + 1, column=1, sticky="w", pady=(0, 6))

        b2 = ttk.Button(step2, text="Geotag Multispectral Photos", command=self.geotag_ms_photos)
        b2.pack(anchor="w", pady=(4, 0))
        self.buttons.append(b2)

        # ------------------------- Log -------------------------
        ttk.Label(main, text="Progress:").pack(anchor="w", pady=(12, 2))
        self.log = ScrolledText(main, height=12, state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True)
        self.after(100, self._drain_log)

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

    def _drain_log(self) -> None:
        chunks = []
        while not self.log_queue.empty():
            chunks.append(self.log_queue.get_nowait())
        if chunks:
            self.log.configure(state="normal")
            self.log.insert("end", "".join(chunks))
            self.log.see("end")
            self.log.configure(state="disabled")
        self.after(100, self._drain_log)

    def run_in_background(self, label: str, work) -> None:
        """Run work() off the GUI thread, sending its print() output to the log."""
        for b in self.buttons:
            b.state(["disabled"])
        self.log_queue.put(f"\n===== {label} =====\n")

        def target() -> None:
            writer = QueueWriter(self.log_queue)
            ok, message = True, ""
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                try:
                    message = work() or ""
                except Exception as error:  # show any failure to the user
                    traceback.print_exc()
                    ok, message = False, str(error)
            self.after(0, self._finish, label, ok, message)

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, label: str, ok: bool, message: str) -> None:
        for b in self.buttons:
            b.state(["!disabled"])
        self.log_queue.put(f"===== {'Finished' if ok else 'FAILED'}: {label} =====\n")
        if ok:
            messagebox.showinfo(label, message or "Done.")
        else:
            messagebox.showerror(label, message)

    # ------------------------- Step 1 -------------------------
    def move_ms_photos(self) -> None:
        messagebox.showinfo(
            "Select drone photo folder",
            "In the next window, select the top-level folder containing your drone "
            "photos (for example the DCIM folder).\n\nAll multispectral .TIF files in it "
            "and its subfolders will be moved into an 'MS' subfolder beside where they "
            "are now. RGB .JPG files are not touched.")
        root = filedialog.askdirectory(title="Select the top-level folder containing drone photos")
        if not root:
            return
        root_path = Path(root)
        tifs = [p for p in root_path.rglob("*")
                if p.is_file() and p.suffix.lower() == ".tif" and p.parent.name != "MS"]
        if not tifs:
            messagebox.showinfo("Nothing to move",
                                f"No .TIF files outside 'MS' folders were found in:\n{root_path}")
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
                    "The folders now contain only RGB photos for Emlid Studio.")

        self.run_in_background("Move multispectral photos", work)

    # ------------------------- Step 2 -------------------------
    def geotag_ms_photos(self) -> None:
        exiftool = self.exiftool_var.get().strip()
        original = self.original_var.get().strip()
        corrected = self.corrected_var.get().strip()
        output = self.output_var.get().strip()
        if not exiftool or not Path(exiftool).is_file():
            messagebox.showerror("ExifTool needed",
                                 "Please select your exiftool.exe (download from https://exiftool.org/).")
            return
        for name, value in (("Original drone photos", original),
                            ("Geotagged RGB photos", corrected), ("Output", output)):
            if not value:
                messagebox.showerror("Missing folder", f"Please choose the '{name}' folder.")
                return
        for name, value in (("Original drone photos", original), ("Geotagged RGB photos", corrected)):
            if not Path(value).is_dir():
                messagebox.showerror("Folder not found", f"'{name}' folder does not exist:\n{value}")
                return

        self.config_data.update(exiftool=exiftool, original=original,
                                corrected=corrected, output=output)
        save_config(self.config_data)

        def work() -> str:
            ppk = load_module("correct_mavic3m_ms_ppk", "correct_mavic3m_multispectral_ppk*.py")
            settings = ppk.Settings(
                original_rgb=Path(original),
                original_ms=Path(original),
                corrected_rgb=Path(corrected),
                output=Path(output),
                exiftool=exiftool,
                dry_run=False,
                csv_only=False,
                add_accuracy_only=False,
            )
            result = ppk.run(settings)
            counts = result.get("status_counts", {})
            failures = sum(n for status, n in counts.items()
                           if status.endswith("_error") or status == "existing_conflict")
            summary = "\n".join(f"  {status}: {n}" for status, n in counts.items())
            message = f"Results:\n{summary}\n\nOutput folder:\n{output}"
            if failures:
                message += (f"\n\n{failures} file(s) need attention - see the audit CSV "
                            "in the output '_reports' folder.")
            return message

        self.run_in_background("Geotag multispectral photos", work)


if __name__ == "__main__":
    App().mainloop()
