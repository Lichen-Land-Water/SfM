"""Build SfM_Preprocessing.exe: a single-file Windows app that needs no Python.

The .exe bundles Python, the GUI, both pre-processing scripts and ExifTool, so
recipients just download and double-click it.

One-time setup on the build machine (any Python 3.10+ with tkinter):
    python -m pip install pyinstaller
Then, from this folder:
    python build_app.py
    python build_app.py --exiftool-dir "C:\\path\\to\\ExifTool"   # if not in ~/ExifTool

The ExifTool folder must contain exiftool.exe (renamed from exiftool(-k).exe)
and its exiftool_files folder, as unzipped from https://exiftool.org/.
Output: dist/SfM_Preprocessing.exe beside this script (dist/ is git-ignored).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_NAME = "SfM_Preprocessing"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exiftool-dir", type=Path, default=Path.home() / "ExifTool",
                        help="Folder containing exiftool.exe and exiftool_files (default: ~/ExifTool)")
    parser.add_argument("--console", action="store_true",
                        help="Troubleshooting build that also shows a console with error messages")
    args = parser.parse_args()

    exiftool_exe = args.exiftool_dir / "exiftool.exe"
    exiftool_files = args.exiftool_dir / "exiftool_files"
    if not exiftool_exe.is_file() or not exiftool_files.is_dir():
        sys.exit(f"Need {exiftool_exe} and {exiftool_files}. Use --exiftool-dir.")

    ppk_scripts = sorted(HERE.glob("correct_mavic3m_multispectral_ppk*.py"))
    if not ppk_scripts:
        sys.exit("correct_mavic3m_multispectral_ppk*.py not found beside build_app.py")

    data = [
        (HERE / "move_MS_drone_photos_for_PPK.py", "."),
        (ppk_scripts[0], "."),
        (exiftool_exe, "exiftool"),
        (exiftool_files, "exiftool/exiftool_files"),
        (HERE / "assets", "assets"),
    ]
    # Conda Pythons keep the Tcl/Tk DLLs in Library\bin; without them on PATH
    # PyInstaller silently omits them and the .exe fails on other computers.
    env = os.environ.copy()
    conda_bin = Path(sys.base_prefix) / "Library" / "bin"
    if conda_bin.is_dir():
        env["PATH"] = f"{conda_bin}{os.pathsep}{env.get('PATH', '')}"

    # Keep PyInstaller's scratch files out of the (OneDrive-synced) repository.
    with tempfile.TemporaryDirectory(prefix="sfm_build_") as work:
        command = [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--clean", "--onefile",
            "--console" if args.console else "--windowed",
            "--name", APP_NAME + ("_console" if args.console else ""),
            "--icon", str(HERE / "assets" / "drone.ico"),
            "--distpath", str(HERE / "dist"),
            "--workpath", str(Path(work) / "build"),
            "--specpath", work,
        ]
        for source, dest in data:
            command += ["--add-data", f"{source}{os.pathsep}{dest}"]
        command.append(str(HERE / "sfm_preprocessing_app.py"))
        subprocess.run(command, check=True, env=env)
    print(f"\nBuilt: {HERE / 'dist' / (APP_NAME + ('_console' if args.console else '') + '.exe')}")


if __name__ == "__main__":
    main()
