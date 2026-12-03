"""Individual tree tops and crown outlines from a CHM.

Tree tops: variable-window local maxima (Popescu and Wynne 2004). A cell is a tree top when it
is the tallest cell within a circle whose size grows with its height, because taller trees
have wider crowns. Crown width comes from a height-to-crown-width allometry.

Crowns: marker-controlled watershed. Water "flows downhill" from each tree top over the
inverted CHM, and each top claims the cells that drain to it, cut off below a share of the
top's height so crowns do not run into the understory.
"""

from __future__ import annotations

from collections.abc import Callable

import geopandas as gpd
import numpy as np
from affine import Affine
from rasterio.features import shapes
from rasterio.transform import xy
from scipy import ndimage
from shapely.geometry import Point, shape
from skimage.segmentation import watershed


def crown_width_deciduous(h: np.ndarray) -> np.ndarray:
    """Popescu and Wynne (2004) crown width (m) for deciduous trees from height (m)."""
    return 2.51503 + 0.00901 * h**2


def crown_width_conifer(h: np.ndarray) -> np.ndarray:
    """Popescu and Wynne (2004) crown width (m) for pines from height (m)."""
    return 3.09632 + 0.00895 * h**2


def _disk(radius: int) -> np.ndarray:
    y, x = np.ogrid[-radius : radius + 1, -radius : radius + 1]
    return (x * x + y * y) <= radius * radius


def tree_tops(
    chm: np.ndarray,
    res: float = 1.0,
    min_height: float = 5.0,
    smooth_sigma: float = 1.0,
    crown_width: Callable[[np.ndarray], np.ndarray] = crown_width_deciduous,
    window_scale: float = 0.5,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Rows, columns and heights of tree tops.

    The search window radius is `window_scale` x crown width / 2 (in cells), so neighboring
    crowns that touch can still each keep their top. A light Gaussian smoothing first removes
    the several bumps a single broad crown produces.
    """
    filled = np.nan_to_num(chm, nan=0.0).astype("float32")
    smooth = ndimage.gaussian_filter(filled, smooth_sigma) if smooth_sigma > 0 else filled
    cand = (smooth == ndimage.maximum_filter(smooth, size=3)) & (filled >= min_height)
    if not cand.any():
        return np.array([], int), np.array([], int), np.array([], "float32")
    radius = np.maximum(1, np.round(window_scale * crown_width(smooth) / 2 / res)).astype(int)
    keep = np.zeros_like(cand)
    for r in np.unique(radius[cand]):
        sel = cand & (radius == r)
        local_max = ndimage.maximum_filter(smooth, footprint=_disk(int(r)), mode="nearest")
        keep |= sel & (smooth >= local_max)
    # Plateaus give several equal cells; keep one per connected group.
    labels, n = ndimage.label(keep, structure=np.ones((3, 3)))
    if n == 0:
        return np.array([], int), np.array([], int), np.array([], "float32")
    centers = ndimage.maximum_position(filled, labels, index=np.arange(1, n + 1))
    rows = np.array([c[0] for c in centers], dtype=int)
    cols = np.array([c[1] for c in centers], dtype=int)
    return rows, cols, filled[rows, cols]


def crowns(
    chm: np.ndarray,
    rows: np.ndarray,
    cols: np.ndarray,
    min_height: float = 2.0,
    height_fraction: float = 0.5,
    smooth_sigma: float = 1.0,
) -> np.ndarray:
    """Crown label raster: 0 = no crown, k = crown of tree top k (1-based, same order)."""
    filled = np.nan_to_num(chm, nan=0.0).astype("float32")
    smooth = ndimage.gaussian_filter(filled, smooth_sigma) if smooth_sigma > 0 else filled
    markers = np.zeros(chm.shape, dtype="int32")
    markers[rows, cols] = np.arange(1, rows.size + 1, dtype="int32")
    labels = watershed(-smooth, markers=markers, mask=filled >= min_height)
    if rows.size:
        top_h = np.concatenate([[0.0], filled[rows, cols]]).astype("float32")
        labels[filled < height_fraction * top_h[labels]] = 0
    return labels.astype("int32")


def to_geodata(
    chm: np.ndarray,
    transform: Affine,
    crs: object,
    rows: np.ndarray,
    cols: np.ndarray,
    labels: np.ndarray,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Tree top points and crown polygons with height and crown area."""
    xs, ys = xy(transform, rows, cols, offset="center")
    heights = np.nan_to_num(chm[rows, cols]).round(2)
    tops = gpd.GeoDataFrame(
        {"tree_id": np.arange(1, rows.size + 1), "height_m": heights},
        geometry=[Point(x, y) for x, y in zip(xs, ys, strict=True)],
        crs=crs,
    )
    polys: dict[int, list] = {}
    for geom, value in shapes(labels, mask=labels > 0, transform=transform, connectivity=4):
        polys.setdefault(int(value), []).append(shape(geom))
    ids = sorted(polys)
    crown_gdf = gpd.GeoDataFrame(
        {"tree_id": ids},
        geometry=[
            gpd.GeoSeries(polys[i]).union_all() if len(polys[i]) > 1 else polys[i][0] for i in ids
        ],
        crs=crs,
    )
    crown_gdf["crown_area_m2"] = crown_gdf.area.round(1)
    crown_gdf["crown_diameter_m"] = (2 * np.sqrt(crown_gdf["crown_area_m2"] / np.pi)).round(2)
    crown_gdf = crown_gdf.merge(tops[["tree_id", "height_m"]], on="tree_id", how="left")
    return tops, crown_gdf
