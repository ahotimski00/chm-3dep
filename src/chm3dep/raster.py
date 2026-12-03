"""Raster helpers: reading, masking, gap and pit filling, slope, and Cloud-Optimized GeoTIFFs."""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import rasterio
import rasterio.shutil
from affine import Affine
from rasterio.features import geometry_mask
from rasterio.fill import fillnodata
from rasterio.io import MemoryFile
from scipy import ndimage
from shapely.geometry.base import BaseGeometry

FloatArray = np.ndarray


def read_band(path: str | Path, band: int = 1) -> tuple[FloatArray, Affine, rasterio.crs.CRS]:
    """Read one band as float32 with NaN for nodata."""
    with rasterio.open(path) as src:
        arr = src.read(band, masked=True).astype("float32").filled(np.nan)
        return arr, src.transform, src.crs


def mask_outside(arr: FloatArray, transform: Affine, geom: BaseGeometry) -> FloatArray:
    """Set cells whose centers fall outside `geom` to NaN."""
    outside = geometry_mask([geom], out_shape=arr.shape, transform=transform, invert=False)
    out = arr.copy()
    out[outside] = np.nan
    return out


def fill_gaps(arr: FloatArray, max_distance: float = 3) -> FloatArray:
    """Fill small empty cells (no lidar point landed there) by inverse-distance interpolation.

    Only gaps within `max_distance` cells of real data are filled; large holes (water, missing
    data) stay NaN.
    """
    valid = np.isfinite(arr)
    if valid.all() or not valid.any():
        return arr.copy()
    work = np.where(valid, arr, 0).astype("float32")
    filled = fillnodata(work, mask=valid.astype("uint8"), max_search_distance=max_distance)
    # fillnodata leaves unreachable cells untouched (still 0 here); restore them to NaN.
    reach = ndimage.binary_dilation(valid, iterations=int(np.ceil(max_distance)))
    out = np.where(valid | reach, filled, np.nan).astype("float32")
    return out


def fill_pits(
    chm: FloatArray, threshold: float = 2.0, max_low_neighbors: int = 2, min_height: float = 2.0
) -> tuple[FloatArray, int]:
    """Replace "pits" with the median of their 8 neighbors.

    A pit is a cell inside the canopy that is much lower than the cells around it because the
    laser slipped between branches instead of hitting the crown top. A cell counts as a pit when
    it sits more than `threshold` meters below all but at most `max_low_neighbors` of its 8
    neighbors, and those neighbors are canopy (>= `min_height`). Requiring nearly all neighbors
    to be tall keeps the corners and edges of real canopy gaps intact, which a plain median
    filter would round off.
    """
    valid = np.isfinite(chm)
    work = np.where(valid, chm, 0).astype("float32")
    ring = np.ones((3, 3), dtype=bool)
    ring[1, 1] = False
    # Third-lowest neighbor (rank 2): tall when at most two neighbors are low.
    low_rank = ndimage.rank_filter(work, rank=max_low_neighbors, footprint=ring, mode="nearest")
    med = ndimage.median_filter(work, footprint=ring, mode="nearest")
    pits = valid & (low_rank >= min_height) & ((low_rank - work) > threshold)
    out = chm.copy()
    out[pits] = med[pits]
    return out, int(pits.sum())


def slope_degrees(dtm: FloatArray, res: float) -> FloatArray:
    """Terrain slope in degrees from a DTM."""
    dzdy, dzdx = np.gradient(dtm, res)
    return np.degrees(np.arctan(np.hypot(dzdx, dzdy))).astype("float32")


def block_reduce(
    arr: FloatArray, factor: int, func: str = "mean", min_valid: float = 0.5
) -> FloatArray:
    """Aggregate a raster by whole blocks of `factor` x `factor` cells.

    `func` is 'mean', 'max', or 'pNN' for a percentile. Blocks with less than `min_valid` share of
    valid cells become NaN. Edges are padded with NaN.
    """
    h, w = arr.shape
    ph, pw = (-h) % factor, (-w) % factor
    a = np.pad(arr, ((0, ph), (0, pw)), constant_values=np.nan)
    nby, nbx = a.shape[0] // factor, a.shape[1] // factor
    blocks = (
        a.reshape(nby, factor, nbx, factor).swapaxes(1, 2).reshape(nby, nbx, factor * factor)
    )
    valid = np.isfinite(blocks).mean(axis=2)
    with warnings.catch_warnings():  # all-NaN blocks are expected outside the AOI
        warnings.simplefilter("ignore", category=RuntimeWarning)
        if func == "mean":
            out = np.nanmean(blocks, axis=2)
        elif func == "max":
            out = np.nanmax(blocks, axis=2)
        elif func.startswith("p"):
            out = np.nanpercentile(blocks, float(func[1:]), axis=2)
        else:
            raise ValueError(f"unknown func {func!r}")
    out[valid < min_valid] = np.nan
    return out.astype("float32")


def write_cog(
    path: str | Path,
    data: FloatArray | Sequence[FloatArray],
    transform: Affine,
    crs: object,
    *,
    dtype: str = "float32",
    nodata: float | int = -9999.0,
    resampling: str = "average",
    descriptions: Sequence[str] | None = None,
    tags: dict[str, str] | None = None,
    colormap: dict[int, tuple[int, int, int, int]] | None = None,
) -> Path:
    """Write one or more bands as a Cloud-Optimized GeoTIFF (tiled, compressed, with overviews).

    NaN cells are written as `nodata`.
    """
    bands = data if isinstance(data, np.ndarray) else np.stack(list(data))
    if bands.ndim == 2:
        bands = bands[None]
    out = (
        np.where(np.isfinite(bands), bands, nodata)
        if np.issubdtype(bands.dtype, np.floating)
        else bands
    )
    profile = {
        "driver": "GTiff",
        "width": bands.shape[2],
        "height": bands.shape[1],
        "count": bands.shape[0],
        "dtype": dtype,
        "crs": crs,
        "transform": transform,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "deflate",
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with MemoryFile() as mem:
        if colormap:
            profile["photometric"] = "palette"
        with mem.open(**profile) as dst:
            if colormap:
                dst.write_colormap(1, colormap)
            dst.write(out.astype(dtype))
            if descriptions:
                for i, d in enumerate(descriptions, start=1):
                    dst.set_band_description(i, d)
            if tags:
                dst.update_tags(**tags)
        with mem.open() as src:
            rasterio.shutil.copy(
                src,
                path,
                driver="COG",
                COMPRESS="DEFLATE",
                PREDICTOR="YES",
                BLOCKSIZE=512,
                OVERVIEW_RESAMPLING=resampling.upper(),
                BIGTIFF="IF_SAFER",
            )
    return path
