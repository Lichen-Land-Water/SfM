"""Create NDVI from the Roaring Creek multispectral orthomosaic.

Run this file directly in VSCode. Requires numpy and rasterio.
Band order supplied: Green, Red, RedEdge, NIR, Alpha.
NDVI = (NIR - Red) / (NIR + Red).

Use calibrated reflectance for quantitative interpretation. This calculation
does not correct radiometric differences between flights or calibration groups.
"""

from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import Window


# ---------------------------- USER SETTINGS ----------------------------
INPUT_RASTER = Path(
    r"C:\L\Lichen\Lichen - Documents\Projects\20240010_RoaringCr Des (CCD)\07_GIS\Data_Out\SfM Products\20261009\Roaring_MS_Ortho_2026_v2.tif"
)
OUTPUT_RASTER = INPUT_RASTER.with_name(f"{INPUT_RASTER.stem}_NDVI.tif")
RED_BAND = 2
NIR_BAND = 4
ALPHA_BAND = 5  # Set to None for a raster without an alpha band.
NODATA = -9999.0
WINDOW_SIZE = 1024  # Processing window in pixels; limits memory use.
OVERWRITE = False
# -----------------------------------------------------------------------


def create_ndvi(
    input_raster: Path,
    output_raster: Path,
    red_band: int = RED_BAND,
    nir_band: int = NIR_BAND,
    alpha_band: int | None = ALPHA_BAND,
    overwrite: bool = OVERWRITE,
) -> Path:
    """Write a single-band Float32 GeoTIFF on the original raster grid."""
    input_raster, output_raster = Path(input_raster), Path(output_raster)
    if not input_raster.is_file():
        raise FileNotFoundError(f"Input raster not found: {input_raster}")
    if input_raster.resolve() == output_raster.resolve():
        raise ValueError("Input and output paths must differ.")
    if output_raster.exists() and not overwrite:
        raise FileExistsError(
            f"Output already exists: {output_raster}\n"
            "Change OUTPUT_RASTER or set OVERWRITE = True."
        )

    with rasterio.open(input_raster) as src:
        bands = [red_band, nir_band]
        if alpha_band is not None:
            bands.append(alpha_band)
        if any(not 1 <= band <= src.count for band in bands):
            raise ValueError(f"Requested bands {bands}; input has {src.count} bands.")
        if len(set(bands)) != len(bands):
            raise ValueError("Red, NIR, and alpha must use distinct bands.")

        # Read scale/offset metadata if present. A shared multiplicative scale
        # cancels in NDVI, but band-specific scales and offsets do not.
        red_scale, nir_scale = (src.scales[b - 1] for b in [red_band, nir_band])
        red_offset, nir_offset = (src.offsets[b - 1] for b in [red_band, nir_band])
        output_raster.parent.mkdir(parents=True, exist_ok=True)
        profile = dict(
            driver="GTiff", width=src.width, height=src.height,
            count=1, dtype="float32", crs=src.crs, transform=src.transform,
            nodata=NODATA, tiled=True, blockxsize=512, blockysize=512,
            compress="deflate", predictor=3, BIGTIFF="IF_SAFER",
        )
        total_windows = (
            ((src.width + WINDOW_SIZE - 1) // WINDOW_SIZE)
            * ((src.height + WINDOW_SIZE - 1) // WINDOW_SIZE)
        )
        valid_count = 0
        ndvi_min, ndvi_max = np.inf, -np.inf

        with rasterio.open(output_raster, "w", **profile) as dst:
            dst.set_band_description(1, "NDVI")
            dst.update_tags(
                formula="(NIR - Red) / (NIR + Red)",
                source_raster=input_raster.name,
                red_band=str(red_band), nir_band=str(nir_band),
                alpha_band=str(alpha_band),
                radiometry="Source band scale/offset metadata applied; no calibration performed",
            )
            completed = 0
            for row in range(0, src.height, WINDOW_SIZE):
                for col in range(0, src.width, WINDOW_SIZE):
                    window = Window(
                        col, row, min(WINDOW_SIZE, src.width - col),
                        min(WINDOW_SIZE, src.height - row),
                    )
                    # Cast before arithmetic to avoid unsigned-integer wraparound.
                    red = src.read(red_band, window=window, out_dtype="float32")
                    nir = src.read(nir_band, window=window, out_dtype="float32")
                    valid = (
                        (src.read_masks(red_band, window=window) > 0)
                        & (src.read_masks(nir_band, window=window) > 0)
                    )
                    if alpha_band is not None:
                        alpha = src.read(alpha_band, window=window)
                        valid &= np.isfinite(alpha) & (alpha > 0)
                    red = red * red_scale + red_offset
                    nir = nir * nir_scale + nir_offset
                    denominator = nir + red
                    valid &= (
                        np.isfinite(red) & np.isfinite(nir)
                        & np.isfinite(denominator) & (denominator != 0)
                    )
                    ndvi = np.full(red.shape, NODATA, dtype=np.float32)
                    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                        np.divide(nir - red, denominator, out=ndvi, where=valid)
                    valid &= np.isfinite(ndvi)
                    ndvi[~valid] = NODATA
                    dst.write(ndvi, 1, window=window)
                    if valid.any():
                        values = ndvi[valid]
                        valid_count += int(values.size)
                        ndvi_min = min(ndvi_min, float(values.min()))
                        ndvi_max = max(ndvi_max, float(values.max()))
                    completed += 1
                    if completed % max(1, total_windows // 20) == 0 or completed == total_windows:
                        print(f"Processed {completed:,}/{total_windows:,} windows", flush=True)

    print(f"Saved: {output_raster}")
    print(f"Valid pixels: {valid_count:,}")
    if valid_count:
        print(f"NDVI range: {ndvi_min:.4f} to {ndvi_max:.4f}")
        if ndvi_min < -1 or ndvi_max > 1:
            print("Values outside [-1, 1] were retained. Check source radiometry and offsets.")
    else:
        print("No valid pixels. Check source masks, bands, and scale/offset metadata.")
    return output_raster


if __name__ == "__main__":
    create_ndvi(INPUT_RASTER, OUTPUT_RASTER)
