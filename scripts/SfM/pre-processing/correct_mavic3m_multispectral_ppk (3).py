"""Transfer Emlid Studio RGB position corrections to DJI Mavic 3M TIFFs.

Run this file directly in VS Code. Edit USER SETTINGS below if necessary.
Requires Python 3.10+ and ExifTool (https://exiftool.org/); no Python packages.
On Windows, extract the ExifTool Windows distribution, keep its companion
files, rename exiftool(-k).exe to exiftool.exe, and put it beside this script
or set EXIFTOOL_PATH below. A copy already on PATH also works.

METHOD, per exposure and per band, in Earth-centered Cartesian coordinates:
    corrected_MS = corrected_RGB + (original_MS - original_RGB)

This retains the original DJI sensor-center offset. Emlid's RTK-drone mode
already applies the MRK antenna-to-RGB offset; do not apply that offset again.
The method assumes the original RGB and MS geotags describe synchronized
sensor centers from the same navigation solution. It cannot recover a sensor
offset absent from those original tags or fix an incorrectly paired PPK run.

Coordinates inherit the corrected RGB reference frame. The calculations use
ellipsoidal heights and WGS84 ellipsoid geometry for the short offset vector;
they are NOT a datum/epoch/geoid transformation. In Metashape, explicitly use
the reference CRS represented by your Emlid base coordinates, which might be
NAD83(2011). Do not infer that CRS from the GPSMapDatum tag alone.

OUTPUTS
* A separate drone_MS_PPK_corrected tree with flight/MS/original_name.TIF.
* Per-run audit CSV and summary JSON under _reports.
* Green-band and all-band reference CSVs, including coordinates and per-axis
  accuracy in meters, plus camera yaw/pitch/roll and angular accuracy in degrees.
  Both filename and filename-stem labels are supplied.
* CSV_ONLY=True creates the CSVs without copying or editing photos. Import
  the Green-band CSV against the original multispectral camera groups.
* ADD_ACCURACY_ONLY=True reads an existing coordinate CSV and creates a new
  CSV with XYZ and yaw/pitch/roll accuracy. It does not recalculate coordinates
  or require the original RGB/MS folders. Configure EXISTING_COORDINATES_CSV.
  Missing orientation can also be filled when the corresponding original MS
  photo is available; RGB-labelled rows use their own corrected RGB metadata.

Originals and existing corrected-RGB/MS folders are not edited. Every output
is staged, its positions and retained XMP metadata are checked, and its image
data hash is compared with the original before publishing the file. Existing
outputs are checked and reused, or reported as conflicts; no overwrite by
default. Partial runs can be rerun safely using the same original inputs.

Quality tags: default 'copy_rgb' transfers available RtkStd*/RtkFlag values
from the corrected RGB. The same per-axis values go into both CSVs. Review
the source values: copying them does not independently verify PPK quality.
Missing/invalid values remain blank and are reported. Optional explicit
fallback accuracies can fill missing axes; no values are assumed by default.
Optional 'clear' removes accuracy/fix tags and exports blank accuracy fields.
No extra sensor-offset or base-position uncertainty is added to the copied
values. EXIF GPS positioning errors are not treated as PPK standard deviations.
The undefined XMP-Camera GPSXYAccuracy/GPSZAccuracy fields are not written.
Yaw/pitch/roll accuracy is exported in degrees when explicitly available in
metadata, or from optional assessed fallbacks. Angles themselves are never
used as accuracies. These uncertainties are exported to CSVs; the TIFF quality
updates use the supported DJI RtkStd*/RtkFlag tags only.

ORIENTATION
MS camera angles come from that TIFF's own DJI GimbalYaw/Pitch/RollDegree tags.
RGB aircraft/flight angles are not substituted for camera gimbal orientation.
PPK position processing does not correct attitude. TIFF orientation tags remain
unchanged. Each CSV includes raw dji_gimbal_*_deg fields and yaw_deg/pitch_deg/
roll_deg in ANGLE_CONVENTION. Default 'metashape' converts the full DJI NED ZYX
rotation to Metashape aerial YPR, including 180-degree roll cases. Nadir becomes
pitch approximately 0 degrees; 'dji' keeps the original gimbal convention.
The conversion matches Metashape 2.3.2's XMP import for the supplied examples.
Import yaw_deg/pitch_deg/roll_deg as Yaw/Pitch/Roll in Metashape; do not import
the raw dji_gimbal_* fields as Metashape YPR. Angular accuracy fields retain
their existing source/fallback policy; no covariance propagation is performed.

Existing complete CSV angle triplets are retained by default without conversion
and labelled 'existing_csv' in orientation_convention. Set REPLACE_EXISTING_ANGLES
to replace them from photo metadata in the requested ANGLE_CONVENTION. Original
CSV coordinate fields are never changed. Missing MS orientation stays blank;
angles from another camera or another exposure are never substituted.

Accuracy-only mode keeps coordinate/angle cells as their original text and
preserves all input columns. Reference fields are moved to the front in the
same order as the normal Metashape reference exports. Existing valid accuracy fields take precedence
unless REPLACE_EXISTING_ACCURACY=True. Missing source values never erase an
existing valid accuracy. The input CSV is never overwritten. A companion CSV
reports matching and missing-field problems. A photo label column is required;
standard labels and Windows/POSIX image paths are accepted. CSVs require a
header; common delimiters and leading comment lines are detected.

CSV axis mapping: X/East = RtkStdLon, Y/North = RtkStdLat, Z = RtkStdHgt.
In Metashape's Import Reference dialog map longitude/latitude/height to X/Y/Z
and accuracy_x_m/accuracy_y_m/accuracy_z_m to Accuracy X/Y/Z (meters). Use the
corrected RGB reference CRS, and the label column matching the camera labels.
Green must be the master for the Green CSV; all-band CSV supports other masters.

CSV COLUMN ORDER (1-based; additional diagnostic fields follow column 13)
1 Label; 2 Longitude/X; 3 Latitude/Y; 4 Altitude/Z;
5 Yaw; 6 Pitch; 7 Roll; 8 Longitude/X accuracy; 9 Latitude/Y accuracy;
10 Altitude/Z accuracy; 11 Yaw accuracy; 12 Pitch accuracy; 13 Roll accuracy.
label_stem, RTK flags, raw DJI angles, paths, and provenance follow those fields.
In Metashape use comma delimiter and start import at row 2 to skip the header.

DRY_RUN=True creates a planning audit and empty reference CSVs; it takes
precedence over CSV_ONLY. Otherwise CSV_ONLY=False writes TIFF copies and
CSVs; CSV_ONLY=True writes only CSVs. ExifTool is needed in either mode.
In ADD_ACCURACY_ONLY mode, DRY_RUN instead writes a new '_preview' CSV.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ----------------------------- USER SETTINGS -----------------------------
ORIGINAL_RGB_ROOT = Path(r"E:\SfM\20261008_RC_imagery")
CORRECTED_RGB_ROOT = Path(
    r"C:\L\Lichen\Lichen - Documents\Projects\20240010_RoaringCr Des (CCD)"
    r"\06_Photos\20261009 - Drone flight\drone"
)
ORIGINAL_MS_ROOT = Path(r"E:\SfM\20261008_RC_imagery")

# Separate sibling of 'drone'; does not overwrite its existing MS subfolders.
OUTPUT_MS_ROOT = CORRECTED_RGB_ROOT.with_name("drone_MS_PPK_corrected")

# None searches beside this script and on PATH. Or enter a full executable path.
EXIFTOOL_PATH: str | None = r"C:\Users\AlexThornton-Dunwood\exiftool.exe"   # e.g. r"C:\Tools\ExifTool\exiftool.exe"
DRY_RUN = False
OVERWRITE_OUTPUTS = False
CSV_ONLY = False  # True: create coordinate/accuracy CSVs; no TIFF copies/edits.
# This mode takes precedence over CSV_ONLY and only reads corrected RGB photos.
ADD_ACCURACY_ONLY = False
EXISTING_COORDINATES_CSV: Path | None = None  # e.g. Path(r"E:\SfM\corrected_coordinates.csv")
ACCURACY_ONLY_OUTPUT_CSV: Path | None = None  # None: <input>_with_accuracy.csv
CSV_LABEL_COLUMN: str | None = None  # None: detect label/filename/camera column.
CSV_DELIMITER: str | None = None  # None: detect comma, semicolon, tab, or pipe.
REPLACE_EXISTING_ACCURACY = False
INCLUDE_ORIENTATION = True
ANGLE_CONVENTION = "metashape"  # 'metashape' (default) or raw 'dji'.
REPLACE_EXISTING_ANGLES = False  # Applies only to existing-CSV enrichment.

# 'auto' requires original EXIF/XMP positions to agree, when both are present.
# Explicit 'exif' or 'xmp' overrides that original-position consistency check.
ORIGINAL_POSITION_SOURCE = "auto"
# Emlid writes standard EXIF GPS positions; use them even if old XMP is stale.
CORRECTED_POSITION_SOURCE = "exif"
ACCURACY_MODE = "copy_rgb"  # 'copy_rgb' (default) or 'clear'.
# Optional assessed 1-sigma X/East, Y/North, Z accuracies, in meters. Used only
# for axes missing valid corrected-RGB RtkStd* values. None leaves them blank.
FALLBACK_ACCURACY_XYZ_M: tuple[float, float, float] | None = None
# Optional assessed angular 1-sigma uncertainties, in YAW, PITCH, ROLL order
# and DEGREES. None leaves missing source values blank. No default is assumed.
FALLBACK_YAW_PITCH_ROLL_ACCURACY_DEG: tuple[float, float, float] | None = None
# Names listed here must contain uncertainty in degrees, not measured angles.
# Customize the names if your software writes a different documented field.
ORIENTATION_ACCURACY_TAGS = {
    axis: (
        f"XMP-Camera:{axis.title()}Accuracy",
        f"XMP-Camera:GPS{axis.title()}Accuracy",
        f"XMP-drone-dji:{axis.title()}Accuracy",
        f"XMP-drone-dji:{axis.title()}AccuracyDegree",
        f"XMP-drone-dji:Gimbal{axis.title()}Accuracy",
        f"XMP-drone-dji:Gimbal{axis.title()}AccuracyDegree",
        f"XMP-drone-dji:Gimbal{axis.title()}DegreeAccuracy",
    ) for axis in ("yaw", "pitch", "roll")
}

# Sanity limits, not accuracy estimates. Excesses are reported, not written.
MAX_RGB_CORRECTION_M = 250.0
MAX_ORIGINAL_SENSOR_OFFSET_M = 2.0
METADATA_CONFLICT_TOLERANCE_M = 0.20
OUTPUT_POSITION_TOLERANCE_M = 0.005
BATCH_SIZE = 40
# -------------------------------------------------------------------------

RGB_PATTERN = re.compile(r"^(DJI_\d{14}_\d+)_D\.(?:JPG|JPEG)$", re.I)
MS_PATTERN = re.compile(r"^(DJI_\d{14}_\d+)_MS_(G|R|RE|NIR)\.(?:TIF|TIFF)$", re.I)
WGS84_A = 6378137.0
WGS84_E2 = (1 / 298.257223563) * (2 - 1 / 298.257223563)
QUALITY_TAGS = (
    "XMP-drone-dji:RtkStdLat", "XMP-drone-dji:RtkStdLon",
    "XMP-drone-dji:RtkStdHgt", "XMP-drone-dji:RtkFlag",
)
POSITION_XMP_TAGS = {
    "XMP-drone-dji:GPSLatitude", "XMP-drone-dji:GPSLongitude",
    "XMP-drone-dji:GPSLongtitude", "XMP-drone-dji:Latitude",
    "XMP-drone-dji:Longitude", "XMP-drone-dji:AbsoluteAltitude",
    "XMP-exif:GPSLatitude", "XMP-exif:GPSLongitude",
    "XMP-exif:GPSAltitude", "XMP-exif:GPSAltitudeRef",
    "XMP-exif:GPSMapDatum",
    "XMP-x:XMPToolkit",  # Serialization software marker, not sensor metadata.
}
ANGLE_COLUMNS = ("yaw_deg", "pitch_deg", "roll_deg")
RAW_ANGLE_COLUMNS = tuple(f"dji_gimbal_{axis}_deg" for axis in ("yaw", "pitch", "roll"))
ORIENTATION_COLUMNS = ANGLE_COLUMNS + RAW_ANGLE_COLUMNS + (
    "orientation_source", "orientation_photo", "orientation_convention", "orientation_missing_axes",
)


@dataclass(frozen=True)
class Position:
    latitude: float
    longitude: float
    height: float


@dataclass(frozen=True)
class Settings:
    original_rgb: Path = ORIGINAL_RGB_ROOT
    corrected_rgb: Path = CORRECTED_RGB_ROOT
    original_ms: Path = ORIGINAL_MS_ROOT
    output: Path = OUTPUT_MS_ROOT
    exiftool: str | None = EXIFTOOL_PATH
    dry_run: bool = DRY_RUN
    overwrite: bool = OVERWRITE_OUTPUTS
    csv_only: bool = CSV_ONLY
    add_accuracy_only: bool = ADD_ACCURACY_ONLY
    existing_csv: Path | None = EXISTING_COORDINATES_CSV
    accuracy_output_csv: Path | None = ACCURACY_ONLY_OUTPUT_CSV
    csv_label_column: str | None = CSV_LABEL_COLUMN
    csv_delimiter: str | None = CSV_DELIMITER
    replace_existing_accuracy: bool = REPLACE_EXISTING_ACCURACY
    include_orientation: bool = INCLUDE_ORIENTATION
    angle_convention: str = ANGLE_CONVENTION
    replace_existing_angles: bool = REPLACE_EXISTING_ANGLES
    original_source: str = ORIGINAL_POSITION_SOURCE
    corrected_source: str = CORRECTED_POSITION_SOURCE
    accuracy_mode: str = ACCURACY_MODE
    fallback_accuracy_xyz_m: tuple[float, float, float] | None = FALLBACK_ACCURACY_XYZ_M
    fallback_rotation_deg: tuple[float, float, float] | None = FALLBACK_YAW_PITCH_ROLL_ACCURACY_DEG
    max_correction: float = MAX_RGB_CORRECTION_M
    max_offset: float = MAX_ORIGINAL_SENSOR_OFFSET_M
    conflict_tolerance: float = METADATA_CONFLICT_TOLERANCE_M
    batch_size: int = BATCH_SIZE


def path_key(path: Path | str) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def find_exiftool(configured: str | None) -> str:
    candidates = [configured] if configured else [
        str(Path(__file__).resolve().parent / "exiftool.exe"),
        shutil.which("exiftool"), shutil.which("exiftool.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            version = subprocess.run([candidate, "-ver"], capture_output=True,
                                     text=True, encoding="utf-8", errors="replace", timeout=30)
            if version.returncode == 0:
                print(f"ExifTool {version.stdout.strip()}: {candidate}")
                return str(Path(candidate).resolve())
    raise FileNotFoundError(
        "ExifTool was not found. Install its Windows distribution from "
        "https://exiftool.org/, retain the companion files, rename "
        "exiftool(-k).exe to exiftool.exe, and set EXIFTOOL_PATH or put the "
        "executable beside this script."
    )


def run_exiftool(executable: str, arguments: list[str]) -> subprocess.CompletedProcess:
    # An argument file avoids Windows command-line limits and preserves spaces.
    if any("\n" in arg or "\r" in arg for arg in arguments):
        raise ValueError("Newlines in ExifTool arguments/paths are unsupported.")
    with tempfile.TemporaryDirectory(prefix="m3m_args_") as temp:
        argfile = Path(temp) / "args.txt"
        argfile.write_text("\n".join(arguments) + "\n", encoding="utf-8")
        return subprocess.run(
            [executable, "-charset", "filename=UTF8", "-@", str(argfile)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=3600, shell=False,
        )


def read_metadata(executable: str, paths: list[Path], hashes: bool = False,
                  batch_size: int = BATCH_SIZE) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    unique = list(dict.fromkeys(Path(p).resolve() for p in paths))
    for start in range(0, len(unique), batch_size):
        batch = unique[start:start + batch_size]
        args = ["-j", "-n", "-G1", "-s", "-EXIF:all", "-XMP:all", "-Error", "-Warning"]
        if hashes:
            args += ["-api", "ImageHashType=SHA256", "-ImageDataHash"]
        proc = run_exiftool(executable, args + [str(p) for p in batch])
        try:
            records = json.loads(proc.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"ExifTool metadata read failed: {proc.stderr[:1500]}") from error
        for record in records:
            results[path_key(record["SourceFile"])] = record
        if proc.stderr.strip():
            print(f"  ExifTool read note: {proc.stderr.strip()[:600]}")
    return results


def geodetic_to_xyz(p: Position) -> tuple[float, float, float]:
    lat, lon = math.radians(p.latitude), math.radians(p.longitude)
    n = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(lat) ** 2)
    return ((n + p.height) * math.cos(lat) * math.cos(lon),
            (n + p.height) * math.cos(lat) * math.sin(lon),
            (n * (1 - WGS84_E2) + p.height) * math.sin(lat))


def xyz_to_geodetic(xyz: tuple[float, float, float]) -> Position:
    x, y, z = xyz
    rho = math.hypot(x, y)
    if rho < 1e-9:
        raise ValueError("Polar or invalid camera position is unsupported.")
    lat = math.atan2(z, rho * (1 - WGS84_E2))
    for _ in range(15):
        n = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(lat) ** 2)
        updated = math.atan2(z + WGS84_E2 * n * math.sin(lat), rho)
        if abs(updated - lat) < 1e-14:
            lat = updated
            break
        lat = updated
    n = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(lat) ** 2)
    height = rho / math.cos(lat) - n
    return Position(math.degrees(lat), math.degrees(math.atan2(y, x)), height)


def distance(a: Position, b: Position) -> float:
    return math.dist(geodetic_to_xyz(a), geodetic_to_xyz(b))


def raw_position(meta: dict[str, Any], source: str) -> Position | None:
    if source == "exif":
        fields = [meta.get(f"GPS:{tag}") for tag in
                  ("GPSLatitude", "GPSLongitude", "GPSAltitude")]
        if any(value is None for value in fields):
            return None
        lat_ref = str(meta.get("GPS:GPSLatitudeRef", "")).upper()
        lon_ref = str(meta.get("GPS:GPSLongitudeRef", "")).upper()
        alt_ref = int(meta.get("GPS:GPSAltitudeRef", -1))
        if lat_ref not in ("N", "S") or lon_ref not in ("E", "W") or alt_ref not in (0, 1):
            raise ValueError("Missing/unsupported EXIF GPS hemisphere or altitude reference.")
        lat = abs(float(fields[0])) * (-1 if lat_ref == "S" else 1)
        lon = abs(float(fields[1])) * (-1 if lon_ref == "W" else 1)
        height = abs(float(fields[2])) * (-1 if alt_ref == 1 else 1)
    else:
        lat = meta.get("XMP-drone-dji:GPSLatitude", meta.get("XMP-drone-dji:Latitude"))
        lon = meta.get("XMP-drone-dji:GPSLongitude", meta.get(
            "XMP-drone-dji:GPSLongtitude", meta.get("XMP-drone-dji:Longitude")))
        height = meta.get("XMP-drone-dji:AbsoluteAltitude")
        if lat is None or lon is None or height is None:
            return None
        lat, lon, height = float(lat), float(lon), float(height)
    if not all(math.isfinite(v) for v in (lat, lon, height)):
        raise ValueError("Non-finite camera position.")
    if not -90 < lat < 90 or not -180 <= lon <= 180 or (lat == 0 and lon == 0):
        raise ValueError("Invalid or placeholder latitude/longitude.")
    return Position(lat, lon, height)


def select_position(meta: dict[str, Any], source: str, tolerance: float
                    ) -> tuple[Position, str, str]:
    error = meta.get("ExifTool:Error", meta.get("Error"))
    if error:
        raise ValueError(f"Metadata error: {error}")
    exif = raw_position(meta, "exif")
    xmp = raw_position(meta, "xmp")
    conflict = ""
    if exif is not None and xmp is not None:
        disagreement = distance(exif, xmp)
        if disagreement > tolerance:
            conflict = f"EXIF/XMP differ by {disagreement:.3f} m; selected {source}."
            if source == "auto":
                raise ValueError(conflict + " Inspect the original metadata before overriding the source.")
    chosen = (exif or xmp) if source == "auto" else (exif if source == "exif" else xmp)
    if chosen is None:
        raise ValueError(f"No complete {source} latitude/longitude/absolute-height position.")
    selected_source = "exif" if chosen is exif else "xmp"
    return chosen, selected_source, conflict


def positive_accuracy(value: Any) -> float | None:
    """Return a finite, positive standard deviation; never invent a default."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def finite_angle(value: Any) -> float | None:
    """Angles may be zero or negative, unlike standard deviations."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def multiply_rotations(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def dji_to_metashape(yaw: float, pitch: float, roll: float) -> tuple[float, float, float]:
    """Convert DJI NED ZYX gimbal orientation to Metashape aerial ZXY YPR.

    Change NED to ENU, gimbal forward/right/down to image right/down/forward,
    then image down/forward to Metashape's up/backward camera reference axes.
    Full matrix conversion is necessary: adding 90 to pitch alone is incorrect
    for nonzero roll, including the supplied RGB's 180-degree roll case.
    """
    y, p, r = map(math.radians, (yaw, pitch, roll))
    cy, sy, cp, sp, cr, sr = math.cos(y), math.sin(y), math.cos(p), math.sin(p), math.cos(r), math.sin(r)
    rz = [[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]]
    ry = [[cp, 0.0, sp], [0.0, 1.0, 0.0], [-sp, 0.0, cp]]
    rx = [[1.0, 0.0, 0.0], [0.0, cr, -sr], [0.0, sr, cr]]
    ned_to_enu = [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]]
    camera_to_gimbal = [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
    camera_axes = [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]]
    matrix = ned_to_enu
    for part in (rz, ry, rx, camera_to_gimbal, camera_axes):
        matrix = multiply_rotations(matrix, part)
    output_pitch = math.asin(max(-1.0, min(1.0, matrix[2][1])))
    if math.hypot(matrix[0][1], matrix[1][1]) < 1e-12:
        output_yaw, output_roll = math.atan2(-matrix[1][0], matrix[0][0]), 0.0
    else:
        output_yaw = math.atan2(matrix[0][1], matrix[1][1])
        output_roll = math.atan2(-matrix[2][0], matrix[2][2])
    result = (math.degrees(output_yaw) % 360, math.degrees(output_pitch), math.degrees(output_roll))
    return tuple(0.0 if abs(v) < 1e-10 or (i == 0 and abs(v - 360) < 1e-10) else v
                 for i, v in enumerate(result))


def orientation_information(meta: dict[str, Any], s: Settings, source: str,
                            photo: Path | None = None) -> tuple[dict, list[str]]:
    fields = {name: None for name in ANGLE_COLUMNS + RAW_ANGLE_COLUMNS}
    fields.update(orientation_source="disabled", orientation_photo=str(photo) if photo else "",
                  orientation_convention=s.angle_convention, orientation_missing_axes="")
    if not s.include_orientation:
        return fields, []
    values = tuple(finite_angle(meta.get(f"XMP-drone-dji:Gimbal{axis.title()}Degree"))
                   for axis in ("yaw", "pitch", "roll"))
    fields.update(zip(RAW_ANGLE_COLUMNS, values))
    missing = [axis for axis, value in zip(("yaw", "pitch", "roll"), values) if value is None]
    fields["orientation_missing_axes"] = "/".join(missing)
    if missing:
        fields["orientation_source"] = "unavailable" if len(missing) == 3 else source + " (incomplete)"
        return fields, ["Camera gimbal orientation missing for " + "/".join(missing)
                        + "; exported orientation triplet is blank."]
    angles = dji_to_metashape(*values) if s.angle_convention == "metashape" else values
    fields.update(zip(ANGLE_COLUMNS, angles))
    fields["orientation_source"] = source
    return fields, []


def rotation_accuracy_information(meta: dict[str, Any], s: Settings) -> tuple[dict, list[str]]:
    fields: dict[str, Any] = {f"accuracy_{axis}_deg": None for axis in ("yaw", "pitch", "roll")}
    fields.update(rotation_accuracy_source="disabled", rotation_accuracy_missing_axes="")
    if s.accuracy_mode == "clear":
        return fields, []
    by_name = {name.casefold(): name for name in meta}
    sources, missing, notes = [], [], []
    for index, axis in enumerate(("yaw", "pitch", "roll")):
        value, selected_tag = None, None
        for tag in ORIENTATION_ACCURACY_TAGS[axis]:
            actual_tag = by_name.get(tag.casefold())
            if actual_tag is not None:
                candidate = positive_accuracy(meta[actual_tag])
                if candidate is not None:
                    value, selected_tag = candidate, actual_tag
                    break
        if value is not None:
            sources.append(f"{axis}:corrected RGB {selected_tag}")
        elif s.fallback_rotation_deg is not None:
            value = float(s.fallback_rotation_deg[index])
            sources.append(f"{axis}:user-specified fallback")
        else:
            missing.append(axis)
        fields[f"accuracy_{axis}_deg"] = value
    fields["rotation_accuracy_source"] = "; ".join(sources) or "unavailable"
    fields["rotation_accuracy_missing_axes"] = "/".join(missing)
    if missing:
        notes.append("Orientation uncertainty unavailable for " + "/".join(missing)
                     + "; angular accuracy fields are blank.")
    return fields, notes


def accuracy_information(meta: dict[str, Any], s: Settings) -> tuple[dict, list[str]]:
    """Read axis uncertainties from the corrected RGB, with optional fallbacks.

    DJI RtkStdLon/Lat/Hgt values are carried as metric axis standard deviations.
    The resulting fields express metadata supplied by the corrected RGB, not
    an independent uncertainty estimate for the transferred camera positions.
    """
    fields: dict[str, Any] = {
        "accuracy_x_m": None, "accuracy_y_m": None, "accuracy_z_m": None,
        "accuracy_source": "disabled", "rtk_flag": "", "accuracy_missing_axes": "",
    }
    rotation, rotation_notes = rotation_accuracy_information(meta, s)
    fields.update(rotation)
    if s.accuracy_mode == "clear":
        return fields, []
    sources, missing, notes = [], [], list(rotation_notes)
    for axis_index, (axis, tag) in enumerate(zip("xyz", ("RtkStdLon", "RtkStdLat", "RtkStdHgt"))):
        value = positive_accuracy(meta.get("XMP-drone-dji:" + tag))
        if value is not None:
            sources.append("corrected RGB RtkStd* metadata")
        elif s.fallback_accuracy_xyz_m is not None:
            value = float(s.fallback_accuracy_xyz_m[axis_index])
            sources.append("user-specified fallback")
            notes.append(f"Accuracy {axis.upper()} used the configured fallback.")
        else:
            missing.append(axis.upper())
        fields[f"accuracy_{axis}_m"] = value
    fields["accuracy_source"] = "; ".join(dict.fromkeys(sources)) or "unavailable"
    fields["accuracy_missing_axes"] = "/".join(missing)
    # A copied status is retained as supplied; it is not set to FIXED by this script.
    flag = meta.get("XMP-drone-dji:RtkFlag")
    if flag is not None:
        fields["rtk_flag"] = flag
    if missing:
        notes.append("Corrected RGB accuracy missing/invalid for " + "/".join(missing)
                     + "; CSV values are blank and corresponding TIFF tags are removed.")
    return fields, notes


def quality_tag_values(job: dict) -> dict[str, Any]:
    row = job["row"]
    return {
        "XMP-drone-dji:RtkStdLon": row.get("accuracy_x_m") or "",
        "XMP-drone-dji:RtkStdLat": row.get("accuracy_y_m") or "",
        "XMP-drone-dji:RtkStdHgt": row.get("accuracy_z_m") or "",
        "XMP-drone-dji:RtkFlag": row.get("rtk_flag", ""),
    }


def make_index(paths: list[Path]) -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = defaultdict(list)
    for path in paths:
        index[path.name.casefold()].append(path)
    return index


def choose_match(candidates: list[Path], preferred: Path) -> Path:
    if not candidates:
        raise ValueError(f"Missing matching RGB: {preferred.name}")
    preferred_key = path_key(preferred)
    exact = [p for p in candidates if path_key(p) == preferred_key]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError(f"Ambiguous RGB filename ({len(candidates)} matches): {preferred.name}")


def relative_flight_folder(ms_path: Path, root: Path) -> Path:
    parent = ms_path.relative_to(root).parent
    # Source TIFFs may be beside RGBs, or already inside a flight/MS folder.
    if parent.name.casefold() == "ms":
        parent = parent.parent
    return parent


def validate_accuracy_options(s: Settings) -> None:
    if s.accuracy_mode not in ("clear", "copy_rgb") or s.batch_size < 1:
        raise ValueError("Invalid accuracy mode or batch size.")
    for values, name in ((s.fallback_accuracy_xyz_m, "XYZ fallback accuracy"),
                         (s.fallback_rotation_deg, "Yaw/pitch/roll fallback accuracy")):
        if values is not None and (len(values) != 3 or any(
                positive_accuracy(value) is None for value in values)):
            raise ValueError(f"{name} must contain three finite, positive values.")
    if s.csv_delimiter is not None and (len(s.csv_delimiter) != 1 or s.csv_delimiter in "\r\n"):
        raise ValueError("CSV_DELIMITER must be a single delimiter character.")
    if s.angle_convention not in ("metashape", "dji"):
        raise ValueError("ANGLE_CONVENTION must be 'metashape' or 'dji'.")


def validate_settings(s: Settings) -> None:
    validate_accuracy_options(s)
    for root in (s.original_rgb, s.corrected_rgb, s.original_ms):
        if not root.is_dir():
            raise FileNotFoundError(f"Input directory does not exist: {root}")
    if path_key(s.original_rgb) == path_key(s.corrected_rgb):
        raise ValueError("Original and corrected RGB directories must differ.")
    for source in (s.original_rgb, s.original_ms, s.corrected_rgb):
        if s.output.resolve() == source.resolve() or s.output.resolve() in source.resolve().parents:
            raise ValueError("Output cannot equal or contain an input directory.")
    for source in (s.original_rgb, s.original_ms):
        if source.resolve() in s.output.resolve().parents:
            raise ValueError("Put output outside the original-image trees to prevent reprocessing outputs.")
    if s.original_source not in ("auto", "exif", "xmp") or s.corrected_source not in ("auto", "exif", "xmp"):
        raise ValueError("Position sources must be auto, exif, or xmp.")


def plan_jobs(s: Settings, original_index: dict, corrected_index: dict,
              ms_files: list[Path]) -> list[dict[str, Any]]:
    jobs = []
    for ms in ms_files:
        match = MS_PATTERN.fullmatch(ms.name)
        assert match is not None
        capture, band = match.group(1), match.group(2).upper()
        row: dict[str, Any] = dict(status="pending", band=band, capture=capture,
                                   original_ms=str(ms), message="")
        job = {"row": row, "ms": ms}
        try:
            flight = relative_flight_folder(ms, s.original_ms)
            rgb_name = capture + "_D.JPG"
            candidates = list(original_index.get(rgb_name.casefold(), []))
            candidates += original_index.get((capture + "_D.JPEG").casefold(), [])
            original = choose_match(candidates, s.original_rgb / flight / rgb_name)
            corrected = choose_match(corrected_index.get(original.name.casefold(), []),
                                     s.corrected_rgb / original.relative_to(s.original_rgb))
            if path_key(original) == path_key(corrected):
                raise ValueError("Matched the same file as original and corrected RGB.")
            output = s.output / flight / "MS" / ms.name
            row.update(original_rgb=str(original), corrected_rgb=str(corrected), output_ms=str(output))
            job.update(original=original, corrected=corrected, output=output)
        except (ValueError, OSError) as error:
            row.update(status="match_error", message=str(error))
        jobs.append(job)
    counts = Counter(path_key(j["output"]) for j in jobs if "output" in j)
    for job in jobs:
        if "output" in job and counts[path_key(job["output"])] > 1:
            job["row"].update(status="match_error", message="Multiple sources would write the same output.")
    return jobs


def calculate_job(job: dict, metadata: dict, s: Settings) -> None:
    row = job["row"]
    ms_meta = metadata[path_key(job["ms"])]
    original_meta = metadata[path_key(job["original"])]
    corrected_meta = metadata[path_key(job["corrected"])]
    original, source_o, note_o = select_position(original_meta, s.original_source, s.conflict_tolerance)
    corrected, source_c, note_c = select_position(corrected_meta, s.corrected_source, s.conflict_tolerance)
    ms, source_m, note_m = select_position(ms_meta, s.original_source, s.conflict_tolerance)
    if source_m != source_o:
        raise ValueError("Original RGB/MS would use different position namespaces; select a common source explicitly.")
    correction = tuple(c - o for c, o in zip(geodetic_to_xyz(corrected), geodetic_to_xyz(original)))
    offset = tuple(m - o for m, o in zip(geodetic_to_xyz(ms), geodetic_to_xyz(original)))
    correction_length, offset_length = math.hypot(*correction), math.hypot(*offset)
    if correction_length > s.max_correction:
        raise ValueError(f"RGB correction {correction_length:.3f} m exceeds {s.max_correction} m.")
    if offset_length > s.max_offset:
        raise ValueError(f"Original MS-to-RGB offset {offset_length:.3f} m exceeds {s.max_offset} m.")
    result = xyz_to_geodetic(tuple(c + d for c, d in zip(geodetic_to_xyz(corrected), offset)))
    accuracy, accuracy_notes = accuracy_information(corrected_meta, s)
    orientation, orientation_notes = orientation_information(ms_meta, s, "original MS gimbal metadata", job["ms"])
    notes = [note for note in (note_o, note_c, note_m) if note] + accuracy_notes + orientation_notes
    if correction_length < 0.001:
        notes.append("RGB positions differ by less than 1 mm; confirm these JPGs were corrected.")
    if offset_length < 0.001:
        notes.append("Original geotags contain no resolvable MS-to-RGB offset.")
    datum = corrected_meta.get("GPS:GPSMapDatum")
    row.update(
        status="planned", message=" ".join(notes), original_position_source=source_o,
        corrected_position_source=source_c, corrected_rgb_map_datum_tag=datum or "",
        original_ms_latitude=ms.latitude, original_ms_longitude=ms.longitude,
        original_ms_height_m=ms.height, corrected_latitude=result.latitude,
        corrected_longitude=result.longitude, corrected_height_m=result.height,
        rgb_correction_m=correction_length, original_sensor_offset_m=offset_length,
        correction_x_m=correction[0], correction_y_m=correction[1], correction_z_m=correction[2],
        offset_x_m=offset[0], offset_y_m=offset[1], offset_z_m=offset[2],
    )
    row.update(accuracy)
    row.update(orientation)
    job.update(position=result, ms_meta=ms_meta, corrected_meta=corrected_meta)


def write_arguments(job: dict, target: Path, s: Settings) -> list[str]:
    p, original, corrected = job["position"], job["ms_meta"], job["corrected_meta"]
    tags: dict[str, Any] = {
        "GPS:GPSLatitude": abs(p.latitude), "GPS:GPSLatitudeRef": "N" if p.latitude >= 0 else "S",
        "GPS:GPSLongitude": abs(p.longitude), "GPS:GPSLongitudeRef": "E" if p.longitude >= 0 else "W",
        "GPS:GPSAltitude": abs(p.height), "GPS:GPSAltitudeRef": 0 if p.height >= 0 else 1,
        "XMP-drone-dji:GPSLatitude": p.latitude, "XMP-drone-dji:GPSLongitude": p.longitude,
        "XMP-drone-dji:AbsoluteAltitude": p.height,
    }
    for tag, value in (
        ("XMP-drone-dji:Latitude", p.latitude), ("XMP-drone-dji:Longitude", p.longitude),
        ("XMP-drone-dji:GPSLongtitude", p.longitude),
        ("XMP-exif:GPSLatitude", p.latitude), ("XMP-exif:GPSLongitude", p.longitude),
        ("XMP-exif:GPSAltitude", abs(p.height)), ("XMP-exif:GPSAltitudeRef", int(p.height < 0)),
    ):
        if tag in original:
            tags[tag] = value
    if corrected.get("GPS:GPSMapDatum"):
        tags["GPS:GPSMapDatum"] = corrected["GPS:GPSMapDatum"]
        if "XMP-exif:GPSMapDatum" in original:
            tags["XMP-exif:GPSMapDatum"] = corrected["GPS:GPSMapDatum"]
    tags.update(quality_tag_values(job))
    arguments = ["-overwrite_original", "-P", "-n", "-charset", "filename=UTF8"]
    for tag, value in tags.items():
        formatted = format(value, ".12f") if isinstance(value, float) else str(value)
        arguments.append(f"-{tag}={formatted}")
    return arguments + [str(target.resolve())]


def verify_output(job: dict, after: dict, s: Settings) -> None:
    before = job["ms_meta"]
    expected = job["position"]
    for source in ("exif", "xmp"):
        actual = raw_position(after, source)
        if actual is None or distance(actual, expected) > OUTPUT_POSITION_TOLERANCE_M:
            raise ValueError(f"Written {source} position differs from the expected position.")
    old_hash, new_hash = before.get("File:ImageDataHash"), after.get("File:ImageDataHash")
    if not old_hash or not new_hash:
        raise ValueError("ExifTool did not return an image-data hash; output was not accepted.")
    if old_hash != new_hash:
        raise ValueError("Image-data hash changed; output was not accepted.")
    allowed = POSITION_XMP_TAGS | set(QUALITY_TAGS)
    for tag, value in before.items():
        if tag.startswith("XMP-") and tag not in allowed and after.get(tag) != value:
            raise ValueError(f"Retained XMP metadata changed or disappeared: {tag}")
    for tag in ("IFD0:ImageWidth", "IFD0:ImageHeight", "IFD0:BitsPerSample",
                "IFD0:Compression", "IFD0:SamplesPerPixel", "ExifIFD:DateTimeOriginal"):
        if tag in before and after.get(tag) != before[tag]:
            raise ValueError(f"TIFF structure/capture metadata changed: {tag}")
    for tag, value in quality_tag_values(job).items():
        if value == "":
            if tag in after:
                raise ValueError(f"Old RTK quality tag was not removed: {tag}")
        elif tag.endswith("RtkFlag"):
            if str(after.get(tag)) != str(value):
                raise ValueError("Written RTK status differs from the corrected RGB status.")
        else:
            actual = positive_accuracy(after.get(tag))
            if actual is None or not math.isclose(actual, float(value), rel_tol=1e-9, abs_tol=1e-10):
                raise ValueError(f"Written RTK accuracy differs from the expected value: {tag}")


def process_batch(batch: list[dict], executable: str, s: Settings) -> None:
    staged_jobs = []
    with tempfile.TemporaryDirectory(prefix=".m3m_stage_", dir=s.output) as staging:
        arguments = []
        for index, job in enumerate(batch):
            try:
                staged = Path(staging) / f"{index:05d}.TIF"
                shutil.copy2(job["ms"], staged)
                staged.chmod(staged.stat().st_mode | 0o200)
                if arguments:
                    arguments.append("-execute")
                arguments.extend(write_arguments(job, staged, s))
                staged_jobs.append((job, staged))
            except (OSError, ValueError) as error:
                job["row"].update(status="write_error", message=str(error))
        if not staged_jobs:
            return
        proc = run_exiftool(executable, arguments)
        if proc.stderr.strip():
            print(f"  ExifTool write note: {proc.stderr.strip()[:800]}")
        after_all = read_metadata(executable, [p for _, p in staged_jobs], hashes=True,
                                  batch_size=s.batch_size)
        for job, staged in staged_jobs:
            try:
                verify_output(job, after_all[path_key(staged)], s)
                output = job["output"]
                output.parent.mkdir(parents=True, exist_ok=True)
                if output.exists() and not s.overwrite:
                    raise FileExistsError("Output appeared during processing; rerun to verify it.")
                # Stage and output share a filesystem; replace is atomic.
                os.replace(staged, output)
                job["row"]["status"] = "written"
            except (OSError, ValueError, KeyError) as error:
                job["row"].update(status="write_error", message=str(error))


def normalized_column(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


LABEL_COLUMN_NAMES = (
    "label", "labelstem", "filename", "imagefilename", "camera", "cameralabel",
    "photo", "image", "name", "photofile", "originalms", "sourcefile", "path",
)
ACCURACY_COLUMN_ALIASES = {
    "accuracy_x_m": ("accuracyxm", "accuracyx", "xaccuracym", "xaccuracy", "sigmax", "rtkstdlon"),
    "accuracy_y_m": ("accuracyym", "accuracyy", "yaccuracym", "yaccuracy", "sigmay", "rtkstdlat"),
    "accuracy_z_m": ("accuracyzm", "accuracyz", "zaccuracym", "zaccuracy", "sigmaz", "rtkstdhgt"),
    **{f"accuracy_{axis}_deg": (
        f"accuracy{axis}deg", f"accuracy{axis}", f"{axis}accuracydeg",
        f"{axis}accuracy", f"sigma{axis}deg", f"sigma{axis}",
    ) for axis in ("yaw", "pitch", "roll")},
}


def metashape_column_order(headers: list[str], label_column: str) -> list[str]:
    """Move recognized reference fields first; retain every other column."""
    by_name = {normalized_column(name): name for name in headers}
    roles = (
        (normalized_column(label_column),),
        ("longitude", "longitudedeg", "longitudedegrees", "lon", "long", "x", "easting", "xcoordinate", "xlongitude"),
        ("latitude", "latitudedeg", "latitudedegrees", "lat", "y", "northing", "ycoordinate", "ylatitude"),
        ("heightm", "altitude", "altitudem", "height", "elevation", "elevationm", "z", "zcoordinate", "zaltitude"),
        ("yawdeg", "yaw"), ("pitchdeg", "pitch"), ("rolldeg", "roll"),
        ("accuracyxm",), ("accuracyym",), ("accuracyzm",),
        ("accuracyyawdeg",), ("accuracypitchdeg",), ("accuracyrolldeg",),
    )
    leading = []
    for aliases in roles:
        name = next((by_name[alias] for alias in aliases if alias in by_name), None)
        if name is not None and name not in leading:
            leading.append(name)
    return leading + [name for name in headers if name not in leading]


def read_coordinate_csv(path: Path, s: Settings) -> tuple[list[str], list[dict], str, str, str]:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines(keepends=True)
    first = 0
    # Retain a '#Label,...' header, but allow leading descriptive comment lines.
    while first < len(lines):
        line = lines[first].strip()
        first_token = re.split(r"[,;\t|]", line, maxsplit=1)[0].strip('"\' ')
        if line and (not line.startswith("#") or normalized_column(first_token) in LABEL_COLUMN_NAMES):
            break
        first += 1
    prefix, body = "".join(lines[:first]), "".join(lines[first:])
    if not body.strip():
        raise ValueError("The existing coordinate CSV has no header/data.")
    delimiter = s.csv_delimiter
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(body[:65536], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.DictReader(io.StringIO(body, newline=""), delimiter=delimiter)
    headers = reader.fieldnames
    if not headers or len(headers) != len(set(headers)) or any(not h.strip() for h in headers):
        raise ValueError("The existing CSV must have unique, nonempty column headers.")
    by_name = {normalized_column(name): name for name in headers}
    if s.csv_label_column is not None:
        label_column = by_name.get(normalized_column(s.csv_label_column))
    else:
        label_column = next((by_name[name] for name in LABEL_COLUMN_NAMES if name in by_name), None)
    if label_column is None:
        raise ValueError("Cannot identify a photo label column. Set CSV_LABEL_COLUMN to its header.")
    rows = []
    for number, row in enumerate(reader, start=2):
        if None in row:
            raise ValueError(f"CSV row {number} has more cells than the header; check CSV_DELIMITER.")
        rows.append({key: value if value is not None else "" for key, value in row.items()})
    return headers, rows, delimiter, prefix, label_column


def corrected_rgb_for_csv(row: dict, label_column: str, index: dict, root: Path) -> Path:
    label = row.get(label_column, "").strip().strip('"')
    filename = re.split(r"[\\/]", label)[-1]
    match = re.fullmatch(r"(DJI_\d{14}_\d+)_(?:D|MS_(?:G|R|RE|NIR))(?:\.(?:JPG|JPEG|TIF|TIFF))?",
                         filename, re.I)
    if match is None:
        raise ValueError(f"Photo label is not a recognized DJI RGB/MS filename: {label}")
    capture = match.group(1)
    candidates = list(index.get((capture + "_D.JPG").casefold(), []))
    candidates += index.get((capture + "_D.JPEG").casefold(), [])
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"No corrected RGB matched: {filename}")
    # Flight-folder hints disambiguate duplicate names without using coordinates.
    hints = [value.replace("\\", "/").casefold() for value in row.values()
             if isinstance(value, str) and ("/" in value or "\\" in value)]
    matched = []
    for candidate in candidates:
        relative_parent = candidate.parent.relative_to(root).as_posix().casefold()
        if relative_parent != "." and any(
                f"/{relative_parent}/" in "/" + hint.lstrip("/") for hint in hints):
            matched.append(candidate)
    if len(matched) == 1:
        return matched[0]
    raise ValueError(f"Ambiguous corrected RGB filename ({len(candidates)} matches): {filename}")


def multispectral_photo_for_csv(row: dict, label_column: str, index: dict,
                                root: Path, csv_directory: Path) -> Path | None:
    """Find this exact MS band's photo; never substitute another sensor."""
    filename = re.split(r"[\\/]", row.get(label_column, "").strip().strip('"'))[-1]
    if not Path(filename).suffix:
        filename += ".TIF"
    if MS_PATTERN.fullmatch(filename) is None:
        return None
    target_stem = Path(filename).stem.casefold()
    # A CSV may already point to an original or corrected TIFF that exists.
    preferred_columns = [label_column, "original_ms", "photo_file", "output_file", "output_ms"]
    for column in preferred_columns:
        value = row.get(column, "").strip().strip('"')
        if not value or Path(re.split(r"[\\/]", value)[-1]).stem.casefold() != target_stem:
            continue
        for path in (Path(value), csv_directory / value):
            if path.is_file() and path.suffix.casefold() in (".tif", ".tiff"):
                return path.resolve()
    candidates = list(index.get(filename.casefold(), []))
    alternative = Path(filename).stem + (".TIFF" if Path(filename).suffix.casefold() == ".tif" else ".TIF")
    candidates += index.get(alternative.casefold(), [])
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        return None
    hints = [value.replace("\\", "/").casefold() for value in row.values()
             if isinstance(value, str) and ("/" in value or "\\" in value)]
    matched = [path for path in candidates if any(
        f"/{path.parent.relative_to(root).as_posix().casefold()}/" in "/" + hint.lstrip("/")
        for hint in hints)]
    if len(matched) == 1:
        return matched[0]
    raise ValueError(f"Ambiguous MS orientation photo ({len(candidates)} matches): {filename}")


def add_csv_orientation(row: dict, original_headers: dict, information: dict,
                         s: Settings) -> list[str]:
    existing = []
    canonical_present = False
    for axis, column in zip(("yaw", "pitch", "roll"), ANGLE_COLUMNS):
        canonical = original_headers.get(normalized_column(column))
        if canonical is not None and finite_angle(row.get(canonical)) is not None:
            canonical_present = True
        name = next((original_headers[key] for key in (axis + "deg", axis)
                     if key in original_headers and finite_angle(row.get(original_headers[key])) is not None), None)
        existing.append(row[name] if name is not None else None)
    fields = dict(information)
    notes = []
    if not s.replace_existing_angles and all(value is not None for value in existing):
        fields.update(zip(ANGLE_COLUMNS, existing))
        fields.update(orientation_source="existing CSV", orientation_convention="existing_csv",
                      orientation_missing_axes="")
    elif not s.replace_existing_angles and canonical_present:
        # Avoid combining a partial, unspecified CSV angle convention with photo angles.
        fields.update(zip(ANGLE_COLUMNS, existing))
        missing = [axis for axis, value in zip(("yaw", "pitch", "roll"), existing) if value is None]
        fields.update(orientation_source="existing CSV (incomplete)", orientation_convention="existing_csv",
                      orientation_missing_axes="/".join(missing))
        notes.append("Partial existing angle columns retained; set REPLACE_EXISTING_ANGLES=True to use a complete photo triplet.")
    for column in ORIENTATION_COLUMNS:
        value = fields[column]
        if column in RAW_ANGLE_COLUMNS and not s.replace_existing_angles:
            original_name = original_headers.get(normalized_column(column))
            if original_name is not None and finite_angle(row.get(original_name)) is not None:
                value = row[original_name]
        row[column] = "" if value is None else (f"{value:.9f}" if isinstance(value, float) else value)
    if fields["orientation_missing_axes"]:
        notes.append("Missing camera orientation: " + fields["orientation_missing_axes"])
    return notes


def run_accuracy_only(s: Settings) -> dict:
    """Append uncertainties to an existing CSV, leaving all coordinates as text."""
    validate_accuracy_options(s)
    if s.existing_csv is None or not s.existing_csv.is_file():
        raise FileNotFoundError("Set EXISTING_COORDINATES_CSV to the CSV that already has corrected coordinates.")
    if not s.corrected_rgb.is_dir():
        raise FileNotFoundError(f"Corrected RGB root does not exist: {s.corrected_rgb}")
    suffix = "_with_accuracy_preview.csv" if s.dry_run else "_with_accuracy.csv"
    output = s.accuracy_output_csv or s.existing_csv.with_name(s.existing_csv.stem + suffix)
    audit_path = output.with_name(output.stem + "_audit.csv")
    for target in (output, audit_path):
        if path_key(target) == path_key(s.existing_csv):
            raise ValueError("Accuracy-only output/audit must differ from the existing coordinate CSV.")
        if target.exists() and not s.overwrite:
            raise FileExistsError(f"Accuracy-only output exists: {target}. Change its path or enable OVERWRITE_OUTPUTS.")
    headers, rows, delimiter, prefix, label_column = read_coordinate_csv(s.existing_csv, s)
    executable = find_exiftool(s.exiftool)
    rgbs = sorted(p for p in s.corrected_rgb.rglob("*") if p.is_file() and RGB_PATTERN.fullmatch(p.name))
    index = make_index(rgbs)
    matches, matching_errors = {}, {}
    for number, row in enumerate(rows):
        try:
            matches[number] = corrected_rgb_for_csv(row, label_column, index, s.corrected_rgb)
        except ValueError as error:
            matching_errors[number] = str(error)
    print(f"Adding accuracy to {len(rows)} CSV rows; {len(matches)} RGB matches. Coordinates are retained.")
    metadata = read_metadata(executable, list(matches.values()), batch_size=s.batch_size)
    orientation_photos, orientation_errors = {}, {}
    if s.include_orientation:
        ms_photos = sorted(p for p in s.original_ms.rglob("*") if p.is_file() and MS_PATTERN.fullmatch(p.name)) if s.original_ms.is_dir() else []
        ms_index = make_index(ms_photos)
        for number, row in enumerate(rows):
            label = re.split(r"[\\/]", row.get(label_column, ""))[-1]
            if "_MS_" not in label.upper():
                if number in matches:
                    orientation_photos[number] = matches[number]
                continue
            try:
                photo = multispectral_photo_for_csv(row, label_column, ms_index, s.original_ms, s.existing_csv.parent)
                if photo is not None:
                    orientation_photos[number] = photo
            except ValueError as error:
                orientation_errors[number] = str(error)
        extra = [photo for photo in orientation_photos.values() if path_key(photo) not in metadata]
        metadata.update(read_metadata(executable, extra, batch_size=s.batch_size))
    managed_columns = list(ACCURACY_COLUMN_ALIASES) + [
        "ppk_accuracy_source", "ppk_rotation_accuracy_source", "ppk_accuracy_rgb_file",
        "ppk_accuracy_status", "ppk_accuracy_message",
    ]
    if s.include_orientation:
        managed_columns += list(ORIENTATION_COLUMNS)
    output_headers = headers + [name for name in managed_columns if name not in headers]
    output_headers = metashape_column_order(output_headers, label_column)
    original_headers = {normalized_column(name): name for name in headers}
    audit_rows = []
    for number, row in enumerate(rows):
        rgb = matches.get(number)
        meta = metadata.get(path_key(rgb), {}) if rgb is not None else {}
        info, _ = accuracy_information(meta, s)
        retained_xyz, retained_rotation = [], []
        for column, aliases in ACCURACY_COLUMN_ALIASES.items():
            existing = next((row[original_headers[alias]] for alias in aliases
                             if alias in original_headers and positive_accuracy(row[original_headers[alias]]) is not None), None)
            incoming = info[column]
            if existing is not None and (not s.replace_existing_accuracy or incoming is None):
                row[column] = existing
                (retained_rotation if column.endswith("_deg") else retained_xyz).append(column)
            else:
                row[column] = "" if incoming is None else f"{incoming:.9f}"
        notes = [matching_errors[number]] if number in matching_errors else []
        if s.include_orientation:
            photo = orientation_photos.get(number)
            angle_meta = metadata.get(path_key(photo), {}) if photo is not None else {}
            source = "MS gimbal metadata" if "_MS_" in row[label_column].upper() else "corrected RGB gimbal metadata"
            orientation, _ = orientation_information(angle_meta, s, source, photo)
            notes += add_csv_orientation(row, original_headers, orientation, s)
            if number in orientation_errors:
                notes.append(orientation_errors[number])
        missing_xyz = [axis.upper() for axis in "xyz" if positive_accuracy(row[f"accuracy_{axis}_m"]) is None]
        missing_rotation = [axis for axis in ("yaw", "pitch", "roll")
                            if positive_accuracy(row[f"accuracy_{axis}_deg"]) is None]
        if missing_xyz:
            notes.append("Missing XYZ accuracy: " + "/".join(missing_xyz))
        if missing_rotation:
            notes.append("Missing angular accuracy: " + "/".join(missing_rotation))
        xyz_source = info["accuracy_source"] + ("; retained input CSV values" if retained_xyz else "")
        rotation_source = info["rotation_accuracy_source"] + ("; retained input CSV values" if retained_rotation else "")
        row.update(
            ppk_accuracy_source=xyz_source, ppk_rotation_accuracy_source=rotation_source,
            ppk_accuracy_rgb_file=str(rgb) if rgb else "",
            ppk_accuracy_status="match_error" if number in matching_errors else "accuracy_added",
            ppk_accuracy_message="; ".join(notes),
        )
        audit_rows.append({"csv_row": number + 2, "label": row[label_column],
                           "status": row["ppk_accuracy_status"], "rgb_file": row["ppk_accuracy_rgb_file"],
                           **{column: row[column] for column in ACCURACY_COLUMN_ALIASES},
                           "accuracy_source": xyz_source, "rotation_accuracy_source": rotation_source,
                           "message": row["ppk_accuracy_message"]})
        if s.include_orientation:
            audit_rows[-1].update({name: row[name] for name in ORIENTATION_COLUMNS})
    output.parent.mkdir(parents=True, exist_ok=True)
    # Preserve source cell strings, all columns, delimiter, and comment preamble.
    # Reference fields lead; other original columns retain their relative order.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                     dir=output.parent, suffix=".csv", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(prefix)
            writer = csv.DictWriter(stream, fieldnames=output_headers, delimiter=delimiter)
            writer.writeheader()
            writer.writerows(rows)
        except Exception:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    os.replace(temporary, output)
    with audit_path.open("w", encoding="utf-8-sig", newline="") as stream:
        fields = list(audit_rows[0]) if audit_rows else ["csv_row", "label", "status", "message"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(audit_rows)
    summary = {"status_counts": dict(Counter(row["status"] for row in audit_rows)),
               "accuracy_only": True, "csv_only": True, "output_csv": str(output),
               "audit_csv": str(audit_path), "input_csv": str(s.existing_csv),
               "coordinates_recalculated": False}
    print("Accuracy-only CSV:", output)
    print("Accuracy audit:", audit_path)
    print("Status counts:", summary["status_counts"])
    return summary


def write_reference_csv(path: Path, jobs: list[dict], s: Settings,
                        band: str | None = None) -> None:
    """Export importable coordinates/accuracy; blank accuracy means unknown."""
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow([
            "label", "longitude", "latitude", "height_m",
            *ANGLE_COLUMNS,
            "accuracy_x_m", "accuracy_y_m", "accuracy_z_m",
            "accuracy_yaw_deg", "accuracy_pitch_deg", "accuracy_roll_deg",
            "label_stem", "rtk_flag",
            *RAW_ANGLE_COLUMNS, "orientation_source", "orientation_convention", "orientation_photo",
            "accuracy_source", "rotation_accuracy_source", "band", "photo_file", "output_file",
        ])
        for job in jobs:
            row = job["row"]
            if band is not None and row["band"] != band:
                continue
            if row["status"] not in ("written", "existing_verified", "csv_only"):
                continue
            p = job["position"]
            accuracy = ["" if row[f"accuracy_{axis}_m"] is None
                        else f"{row[f'accuracy_{axis}_m']:.9f}" for axis in "xyz"]
            angular_accuracy = ["" if row[f"accuracy_{axis}_deg"] is None
                                else f"{row[f'accuracy_{axis}_deg']:.9f}"
                                for axis in ("yaw", "pitch", "roll")]
            angles = ["" if row[name] is None else f"{row[name]:.9f}" for name in ANGLE_COLUMNS]
            raw_angles = ["" if row[name] is None else f"{row[name]:.9f}" for name in RAW_ANGLE_COLUMNS]
            photo_file = job["ms"] if s.csv_only else job["output"]
            writer.writerow([
                job["ms"].name, f"{p.longitude:.12f}",
                f"{p.latitude:.12f}", f"{p.height:.6f}", *angles, *accuracy,
                *angular_accuracy, job["ms"].stem, row["rtk_flag"], *raw_angles, row["orientation_source"],
                row["orientation_convention"], row["orientation_photo"], row["accuracy_source"],
                row["rotation_accuracy_source"], row["band"],
                str(photo_file), "" if s.csv_only else str(job["output"]),
            ])


def save_reports(jobs: list[dict], s: Settings, executable: str, run_id: str) -> dict:
    reports = s.output / "_reports"
    reports.mkdir(parents=True, exist_ok=True)
    rows = [job["row"] for job in jobs]
    columns = list(dict.fromkeys(key for row in rows for key in row))
    audit = reports / f"correction_audit_{run_id}.csv"
    with audit.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    references = reports / f"metashape_reference_G_{run_id}.csv"
    all_references = reports / f"metashape_reference_all_bands_{run_id}.csv"
    write_reference_csv(references, jobs, s, band="G")
    write_reference_csv(all_references, jobs, s)
    counts = dict(Counter(row["status"] for row in rows))
    summary = {
        "run_utc": run_id, "status_counts": counts, "dry_run": s.dry_run,
        "csv_only": s.csv_only,
        "settings": {k: str(v) if isinstance(v, Path) else v for k, v in vars(s).items()},
        "exiftool": executable, "audit_csv": str(audit), "green_reference_csv": str(references),
        "all_bands_reference_csv": str(all_references),
        "method": "MS_corrected_XYZ = RGB_corrected_XYZ + MS_original_XYZ - RGB_original_XYZ",
        "coordinate_reference": "Inherited from corrected RGB; no datum/epoch/geoid transformation.",
        "height_assumption": "Absolute ellipsoidal heights; never takeoff-relative heights.",
        "quality_note": "No independent PPK quality assessment; review Emlid solution and checkpoints.",
        "accuracy_mapping": "Meters: X/East=RtkStdLon, Y/North=RtkStdLat, Z=RtkStdHgt.",
        "accuracy_policy": "Copy valid corrected-RGB values, fill missing axes only with explicit fallbacks; otherwise blank.",
    }
    shifts = [row["rgb_correction_m"] for row in rows if "rgb_correction_m" in row]
    if shifts:
        summary["rgb_correction_range_m"] = [min(shifts), max(shifts)]
    missing_accuracy = sum(bool(row.get("accuracy_missing_axes")) for row in rows)
    summary["files_with_missing_accuracy"] = missing_accuracy
    if not s.csv_only:
        (reports / f"summary_{run_id}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\nStatus counts:", counts)
    print("Audit:", audit)
    print("Green reference CSV:", references)
    print("All-band reference CSV:", all_references)
    print("CSV-only reports:" if s.csv_only else "Output TIFF root:", reports if s.csv_only else s.output)
    if missing_accuracy:
        print(f"Accuracy was unavailable for one or more axes in {missing_accuracy} file(s); see the audit.")
    return summary


def run(settings: Settings | None = None) -> dict:
    s = settings or Settings()
    if s.add_accuracy_only:
        return run_accuracy_only(s)
    validate_settings(s)
    executable = find_exiftool(s.exiftool)
    print("Indexing filenames recursively...")
    original_rgbs = sorted(p for p in s.original_rgb.rglob("*") if p.is_file() and RGB_PATTERN.fullmatch(p.name))
    corrected_rgbs = sorted(p for p in s.corrected_rgb.rglob("*") if p.is_file() and RGB_PATTERN.fullmatch(p.name))
    ms_files = sorted(p for p in s.original_ms.rglob("*") if p.is_file() and MS_PATTERN.fullmatch(p.name))
    if not ms_files:
        raise FileNotFoundError("No DJI *_MS_G/R/RE/NIR.TIF files found in ORIGINAL_MS_ROOT.")
    print(f"Found {len(original_rgbs)} original RGB, {len(corrected_rgbs)} corrected RGB, {len(ms_files)} MS files.")
    jobs = plan_jobs(s, make_index(original_rgbs), make_index(corrected_rgbs), ms_files)
    eligible = [j for j in jobs if j["row"]["status"] == "pending"]
    rgb_paths = [j[k] for j in eligible for k in ("original", "corrected")]
    print("Reading paired RGB positions...")
    metadata = read_metadata(executable, rgb_paths, batch_size=s.batch_size)
    need_hashes = not (s.csv_only or s.dry_run)
    print("Reading original TIFF metadata" + (" and image-data hashes..." if need_hashes else "..."))
    metadata.update(read_metadata(executable, [j["ms"] for j in eligible],
                                  hashes=need_hashes, batch_size=s.batch_size))
    for job in eligible:
        try:
            calculate_job(job, metadata, s)
        except (ValueError, KeyError, TypeError, OSError) as error:
            job["row"].update(status="position_error", message=str(error))
    planned = [j for j in jobs if j["row"]["status"] == "planned"]
    s.output.mkdir(parents=True, exist_ok=True)
    if s.dry_run:
        for job in planned:
            job["row"]["status"] = "dry_run"
    elif s.csv_only:
        for job in planned:
            job["row"]["status"] = "csv_only"
    else:
        existing = [j for j in planned if j["output"].exists() and not s.overwrite]
        existing_meta = read_metadata(executable, [j["output"] for j in existing],
                                      hashes=True, batch_size=s.batch_size)
        for job in existing:
            try:
                verify_output(job, existing_meta[path_key(job["output"])], s)
                job["row"]["status"] = "existing_verified"
            except (ValueError, KeyError, TypeError) as error:
                job["row"].update(status="existing_conflict", message=str(error))
        pending = [j for j in planned if j["row"]["status"] == "planned"]
        for start in range(0, len(pending), s.batch_size):
            batch = pending[start:start + s.batch_size]
            print(f"Writing/checking TIFFs {start + 1}-{start + len(batch)} of {len(pending)}...")
            try:
                process_batch(batch, executable, s)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                for job in batch:
                    if job["row"]["status"] == "planned":
                        job["row"].update(status="write_error", message=str(error))
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    return save_reports(jobs, s, executable, run_id)


if __name__ == "__main__":
    result = run()
    failures = sum(count for status, count in result["status_counts"].items()
                   if status.endswith("_error") or status == "existing_conflict")
    if failures:
        print(f"\n{failures} file(s) need attention; see the audit CSV. Valid files were processed.")
        raise SystemExit(1)
