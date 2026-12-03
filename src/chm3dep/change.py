"""Canopy height change between two CHMs (for example two 3DEP acquisitions years apart).

Both CHMs are brought onto the coarser grid with a block maximum, so a sparse early survey
and a dense later one are compared on canopy tops rather than on single 1 m cells. Lower
point density usually misses the very top of a crown, so an older, sparser survey reads a
little short; the median change over stable closed canopy estimates that offset, and the
report shows it next to the raw numbers.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from affine import Affine
from rasterio.enums import Resampling
from scipy import ndimage

from .raster import read_band
from .refs import Grid, warp_array

CHANGE_CLASSES = ("no data", "stable", "canopy loss", "canopy gain", "growth")
CHANGE_COLORS = {
    0: (255, 255, 255, 0),
    1: (240, 239, 236, 255),
    2: (227, 73, 72, 255),
    3: (42, 120, 214, 255),
    4: (134, 182, 239, 255),
}


@dataclass(frozen=True)
class ChangeResult:
    before: np.ndarray
    after: np.ndarray
    diff: np.ndarray
    classes: np.ndarray
    grid: Grid
    summary: dict[str, float]


def load_pair(
    before_path: str, after_path: str, res: float | None = None
) -> tuple[np.ndarray, np.ndarray, Grid]:
    """Both CHMs on one grid: the coarser of the two (or `res`), aggregated by maximum."""
    b, b_tf, b_crs = read_band(before_path)
    a, a_tf, a_crs = read_band(after_path)
    target_res = res or max(b_tf.a, a_tf.a)
    base_tf, base_shape, base_crs = (
        (b_tf, b.shape, b_crs) if b_tf.a >= a_tf.a else (a_tf, a.shape, a_crs)
    )
    factor = target_res / base_tf.a
    grid = Grid(base_tf, base_shape[1], base_shape[0], base_crs)
    if factor != 1:
        grid = Grid(
            base_tf @ Affine.scale(factor),
            int(np.ceil(base_shape[1] / factor)),
            int(np.ceil(base_shape[0] / factor)),
            base_crs,
        )
    before = warp_array(b, b_tf, b_crs, grid, Resampling.max)
    after = warp_array(a, a_tf, a_crs, grid, Resampling.max)
    return before, after, grid


def classify(
    before: np.ndarray,
    after: np.ndarray,
    loss_threshold: float = 5.0,
    gain_threshold: float = 5.0,
    canopy: float = 5.0,
) -> np.ndarray:
    """0 no data, 1 stable, 2 canopy loss, 3 canopy gain (new canopy), 4 growth.

    Loss: was canopy (>= `canopy` m) and dropped by more than `loss_threshold`.
    Gain: was not canopy and rose by more than `gain_threshold` (regrowth, young stands).
    Growth: was canopy and rose by more than `gain_threshold`.
    """
    d = after - before
    ok = np.isfinite(before) & np.isfinite(after)
    out = np.zeros(before.shape, dtype="uint8")
    out[ok] = 1
    out[ok & (before >= canopy) & (d < -loss_threshold)] = 2
    out[ok & (before < canopy) & (d > gain_threshold)] = 3
    out[ok & (before >= canopy) & (d > gain_threshold)] = 4
    return out


def remove_small_patches(classes: np.ndarray, min_cells: int) -> np.ndarray:
    """Turn change patches (classes 2 to 4) smaller than `min_cells` back into 'stable'.

    A minimum mapping unit: single cells of loss or gain are mostly crown tops that one survey
    hit and the other missed, not real change.
    """
    if min_cells <= 1:
        return classes
    out = classes.copy()
    for k in (2, 3, 4):
        labels, n = ndimage.label(classes == k, structure=np.ones((3, 3)))
        if n == 0:
            continue
        sizes = np.bincount(labels.ravel())
        small = sizes < min_cells
        small[0] = False
        out[small[labels]] = 1
    return out


def change(
    before_path: str,
    after_path: str,
    res: float | None = None,
    loss_threshold: float = 5.0,
    gain_threshold: float = 5.0,
    min_patch_m2: float = 0.0,
) -> ChangeResult:
    before, after, grid = load_pair(before_path, after_path, res)
    diff = after - before
    classes = classify(before, after, loss_threshold, gain_threshold)
    cell_m2 = grid.transform.a * grid.transform.a
    classes = remove_small_patches(classes, int(np.ceil(min_patch_m2 / cell_m2)))
    cell_ha = grid.transform.a * grid.transform.a / 1e4
    both = classes > 0
    stable_closed = (classes == 1) & (before >= 15) & (after >= 15)
    summary = {
        "resolution_m": float(grid.transform.a),
        "min_patch_m2": float(min_patch_m2),
        "mean_change_m": float(np.nanmean(diff)),
        "median_change_stable_closed_canopy_m": float(np.nanmedian(diff[stable_closed]))
        if stable_closed.any()
        else float("nan"),
        "loss_ha": float((classes == 2).sum() * cell_ha),
        "gain_ha": float((classes == 3).sum() * cell_ha),
        "growth_ha": float((classes == 4).sum() * cell_ha),
        "compared_ha": float((classes > 0).sum() * cell_ha),
        "canopy_cover_before_pct": float(100 * np.mean(before[both] >= 2)),
        "canopy_cover_after_pct": float(100 * np.mean(after[both] >= 2)),
    }
    return ChangeResult(
        before, after, diff, classes, grid, {k: round(v, 2) for k, v in summary.items()}
    )
