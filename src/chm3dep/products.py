"""Forest structure products derived from a CHM: canopy cover, height classes, zonal summaries."""

from __future__ import annotations

from collections.abc import Sequence

import geopandas as gpd
import numpy as np
import pandas as pd
from affine import Affine
from rasterio.features import rasterize
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from .raster import block_reduce

# Height class breaks in meters: open (< 2), shrub or regeneration (2 to 5), then canopy layers.
DEFAULT_BREAKS: tuple[float, ...] = (2.0, 5.0, 15.0, 25.0, 35.0)
CLASS_NODATA = 255
# Colors for the class raster (open ground to very tall canopy).
CLASS_COLORS: tuple[tuple[int, int, int], ...] = (
    (240, 236, 214),
    (199, 225, 161),
    (127, 191, 104),
    (61, 145, 76),
    (23, 99, 58),
    (8, 58, 38),
)


def class_labels(breaks: Sequence[float] = DEFAULT_BREAKS) -> list[str]:
    """Readable labels, one per class, for the given breaks."""
    b = [f"{v:g}" for v in breaks]
    labels = [f"< {b[0]} m"]
    labels += [f"{lo} to {hi} m" for lo, hi in zip(b[:-1], b[1:], strict=True)]
    labels.append(f">= {b[-1]} m")
    return labels


def height_classes(chm: np.ndarray, breaks: Sequence[float] = DEFAULT_BREAKS) -> np.ndarray:
    """Classify heights into 0..len(breaks); NaN becomes CLASS_NODATA."""
    out = np.digitize(np.nan_to_num(chm, nan=-1.0), np.asarray(breaks)).astype("uint8")
    out[~np.isfinite(chm)] = CLASS_NODATA
    return out


def class_colormap(
    breaks: Sequence[float] = DEFAULT_BREAKS,
) -> dict[int, tuple[int, int, int, int]]:
    n = len(breaks) + 1
    colors = list(CLASS_COLORS[:n]) + [(0, 0, 0)] * max(0, n - len(CLASS_COLORS))
    return {i: (*c, 255) for i, c in enumerate(colors)}


def canopy_cover(
    chm: np.ndarray, transform: Affine, threshold: float = 2.0, factor: int = 10
) -> tuple[np.ndarray, Affine]:
    """Canopy cover as the share (0 to 1) of CHM cells taller than `threshold`.

    Computed on blocks of `factor` x `factor` cells, so a 1 m CHM gives cover at 10 m.
    """
    canopy = np.where(np.isfinite(chm), (chm > threshold).astype("float32"), np.nan)
    cover = block_reduce(canopy, factor, "mean")
    return cover, transform @ Affine.scale(factor)


def grid_units(aoi: BaseGeometry, crs: object, size: float = 100.0) -> gpd.GeoDataFrame:
    """Square summary units (default 1 ha) clipped to the AOI."""
    xmin, ymin, xmax, ymax = aoi.bounds
    x0, y0 = np.floor(xmin / size) * size, np.floor(ymin / size) * size
    cells = [
        box(x, y, x + size, y + size)
        for y in np.arange(y0, ymax, size)
        for x in np.arange(x0, xmax, size)
    ]
    g = gpd.GeoDataFrame(geometry=cells, crs=crs)
    g = g[g.intersects(aoi)].copy()
    g["geometry"] = g.geometry.intersection(aoi)
    g = g[g.area > 0.05 * size * size].reset_index(drop=True)  # drop slivers under 5 percent
    g.insert(0, "unit_id", np.arange(1, len(g) + 1))
    return g


def zonal_summary(
    chm: np.ndarray,
    transform: Affine,
    units: gpd.GeoDataFrame,
    id_col: str = "unit_id",
    threshold: float = 2.0,
    breaks: Sequence[float] = DEFAULT_BREAKS,
) -> gpd.GeoDataFrame:
    """Height and cover statistics per polygon.

    Columns: area_ha, n_cells, mean_h, p50_h, p95_h, max_h (meters, over all cells), canopy_h
    (mean height of canopy cells), cover_pct (share of cells above `threshold`), and pct_class_k
    (share of cells in each height class).
    """
    codes = np.arange(1, len(units) + 1, dtype="int32")
    zone = rasterize(
        zip(units.geometry, codes, strict=True),
        out_shape=chm.shape,
        transform=transform,
        fill=0,
        dtype="int32",
    )
    sel = (zone > 0) & np.isfinite(chm)
    df = pd.DataFrame({"zone": zone[sel], "h": chm[sel]})
    df["canopy"] = df["h"] > threshold
    df["cls"] = np.digitize(df["h"], np.asarray(breaks))
    g = df.groupby("zone")
    stats = pd.DataFrame(
        {
            "n_cells": g.size(),
            "mean_h": g["h"].mean(),
            "p50_h": g["h"].median(),
            "p95_h": g["h"].quantile(0.95),
            "max_h": g["h"].max(),
            "canopy_h": df[df["canopy"]].groupby("zone")["h"].mean(),
            "cover_pct": 100 * g["canopy"].mean(),
        }
    )
    shares = 100 * pd.crosstab(df["zone"], df["cls"], normalize="index")
    shares = shares.reindex(columns=range(len(breaks) + 1), fill_value=0.0)
    shares.columns = [f"pct_class_{c}" for c in shares.columns]
    stats = stats.join(shares)
    out = units.copy()
    out["area_ha"] = (out.geometry.area / 1e4).round(3)
    out["_zone"] = codes
    out = out.merge(stats.round(2), left_on="_zone", right_index=True, how="left")
    return out.drop(columns="_zone")


def overall_summary(
    chm: np.ndarray,
    res: float = 1.0,
    threshold: float = 2.0,
    breaks: Sequence[float] = DEFAULT_BREAKS,
) -> dict[str, float]:
    """Whole-AOI numbers for the README and metadata."""
    h = chm[np.isfinite(chm)]
    canopy = h[h > threshold]
    cls = np.bincount(np.digitize(h, np.asarray(breaks)), minlength=len(breaks) + 1)
    out = {
        "area_ha": h.size * res * res / 1e4,
        "mean_height_m": float(h.mean()),
        "canopy_mean_height_m": float(canopy.mean()) if canopy.size else float("nan"),
        "p95_height_m": float(np.percentile(h, 95)),
        "max_height_m": float(h.max()),
        "canopy_cover_pct": 100 * canopy.size / h.size,
    }
    for label, n in zip(class_labels(breaks), cls, strict=True):
        out[f"class {label} pct"] = 100 * float(n) / h.size
    return {k: round(v, 2) for k, v in out.items()}
