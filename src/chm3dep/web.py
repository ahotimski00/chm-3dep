"""Small web copies of the outputs for a static map (GitHub Pages).

Browsers draw web maps in Web Mercator, so the CHM is warped to EPSG:3857 and stored as one
byte per cell (height in quarter meters, 0 to 63.5 m) in a COG. The viewer reads it directly
over HTTP range requests; there is no tile server.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.warp import calculate_default_transform

from .raster import write_cog
from .refs import Grid, warp_array

WEB_NODATA = 255
STEP = 0.25  # meters per stored unit


def export_web_chm(chm_path: Path, out: Path, res: float = 1.25) -> Path:
    """CHM as a byte COG in EPSG:3857 (heights / STEP), nodata 255."""
    with rasterio.open(chm_path) as src:
        arr = src.read(1, masked=True).astype("float32").filled(np.nan)
        tf, w, h = calculate_default_transform(
            src.crs, "EPSG:3857", src.width, src.height, *src.bounds, resolution=res
        )
        grid = Grid(tf, w, h, rasterio.crs.CRS.from_epsg(3857))
        web = warp_array(arr, src.transform, src.crs, grid, Resampling.bilinear)
    q = np.where(np.isfinite(web), np.clip(np.round(web / STEP), 0, 254), WEB_NODATA)
    return write_cog(
        out,
        q.astype("uint8"),
        grid.transform,
        grid.crs,
        dtype="uint8",
        nodata=WEB_NODATA,
        resampling="average",
        tags={"SCALE": str(STEP), "UNITS": "m", "SOURCE": str(chm_path)},
    )


def export_web_classes(path: Path, out: Path, nodata: int, res: float = 5.0) -> Path:
    """A categorical raster (change classes, height classes) as a byte COG in EPSG:3857."""
    with rasterio.open(path) as src:
        arr = src.read(1).astype("float32")
        arr[arr == nodata] = np.nan
        tf, w, h = calculate_default_transform(
            src.crs, "EPSG:3857", src.width, src.height, *src.bounds, resolution=res
        )
        grid = Grid(tf, w, h, rasterio.crs.CRS.from_epsg(3857))
        web = warp_array(arr, src.transform, src.crs, grid, Resampling.nearest)
    q = np.where(np.isfinite(web), web, nodata).astype("uint8")
    return write_cog(
        out, q, grid.transform, grid.crs, dtype="uint8", nodata=nodata, resampling="mode"
    )


def export_boundary(aoi: Path, out: Path) -> Path:
    g = gpd.read_file(aoi).to_crs(4326)
    out.parent.mkdir(parents=True, exist_ok=True)
    g[["geometry"]].to_file(out, driver="GeoJSON")
    return out
