"""Compare a lidar CHM with reference canopy height products on random samples of cells.

Two scales:
* 1 m: cell by cell against 1 m products (NEON lidar CHM, Meta/WRI). Sensitive to small
  geolocation offsets between datasets, so it mostly measures crown-level agreement.
* 10 m: the 95th percentile of 1 m heights in each 10 m block (a "canopy top height") against
  the same statistic from 1 m products, or directly against 10 m products (ETH). This is the
  fair scale for global maps.

Bias is reference minus ours: positive means the reference is taller than the 3DEP CHM.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from rasterio.enums import Resampling
from scipy import ndimage

from .raster import block_reduce, read_band, slope_degrees, write_cog
from .refs import (
    Grid,
    NeonTokenMissing,
    eth_urls,
    meta_dates,
    meta_urls,
    neon_chm_tiles,
    warp_to_grid,
)

log = logging.getLogger(__name__)

REFERENCE_INFO: dict[str, dict[str, str]] = {
    "neon": {
        "label": "NEON lidar CHM {year}",
        "kind": "airborne lidar, leaf-on",
        "license": "CC BY 4.0",
        "citation": "NEON (National Ecological Observatory Network). Ecosystem structure "
        "(DP3.30015.001). https://data.neonscience.org",
    },
    "meta_v2": {
        "label": "Meta/WRI CHM v2",
        "kind": "model from satellite imagery (DINOv3)",
        "license": "CC BY 4.0",
        "citation": "Meta and World Resources Institute (2026). Version 2 High Resolution Canopy "
        "Height Maps. Source imagery for CHM (c) 2016 Vantor.",
    },
    "meta_v1": {
        "label": "Meta/WRI CHM v1",
        "kind": "model from satellite imagery (DINOv2)",
        "license": "CC BY 4.0",
        "citation": "Meta and World Resources Institute (2024). High Resolution Canopy Height "
        "Maps. Source imagery for CHM (c) 2016 Maxar.",
    },
    "eth": {
        "label": "ETH Global Canopy Height 2020",
        "kind": "model from Sentinel-2 and GEDI, 10 m",
        "license": "CC BY 4.0",
        "citation": "Lang, N., Jetz, W., Schindler, K., Wegner, J.D. (2023). A high-resolution "
        "canopy height model of the Earth. Nature Ecology & Evolution.",
    },
}

SLOPE_BINS = (0, 10, 20, 90)
SLOPE_LABELS = ("0 to 10 deg", "10 to 20 deg", "over 20 deg")
HEIGHT_BINS = (-1, 5, 15, 25, 100)
HEIGHT_LABELS = ("under 5 m", "5 to 15 m", "15 to 25 m", "25 m and up")


@dataclass(frozen=True)
class Metrics:
    n: int
    bias: float  # mean(reference - ours), meters
    mae: float
    rmse: float
    r: float
    ours_mean: float
    ref_mean: float


def metrics(ours: np.ndarray, ref: np.ndarray) -> Metrics:
    """Agreement statistics over pairs where both values exist."""
    ok = np.isfinite(ours) & np.isfinite(ref)
    a, b = ours[ok].astype("float64"), ref[ok].astype("float64")
    if a.size < 3:
        return Metrics(int(a.size), *([float("nan")] * 6))
    d = b - a
    r = float(np.corrcoef(a, b)[0, 1]) if a.std() > 0 and b.std() > 0 else float("nan")
    return Metrics(
        n=int(a.size),
        bias=float(d.mean()),
        mae=float(np.abs(d).mean()),
        rmse=float(np.sqrt((d**2).mean())),
        r=r,
        ours_mean=float(a.mean()),
        ref_mean=float(b.mean()),
    )


def edge_distance(chm: np.ndarray, threshold: float = 2.0, res: float = 1.0) -> np.ndarray:
    """Distance in meters from each canopy cell to the nearest non-canopy cell.

    Open cells get the negative distance to the nearest canopy cell, so 0 is the canopy edge.
    """
    canopy = np.nan_to_num(chm, nan=0.0) > threshold
    inside = ndimage.distance_transform_edt(canopy) * res
    outside = ndimage.distance_transform_edt(~canopy) * res
    return np.where(canopy, inside, -outside).astype("float32")


def sample_index(valid: np.ndarray, n: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Random (row, col) positions of up to n valid cells, reproducible with `seed`."""
    rows, cols = np.nonzero(valid)
    rng = np.random.default_rng(seed)
    pick = rng.choice(rows.size, size=min(n, rows.size), replace=False)
    return rows[pick], cols[pick]


def _edge_class_1m(dist: np.ndarray) -> np.ndarray:
    out = np.full(dist.shape, "open", dtype=object)
    out[(dist > 0) & (dist <= 3)] = "canopy edge (0 to 3 m in)"
    out[(dist > 3) & (dist <= 10)] = "canopy 3 to 10 m in"
    out[dist > 10] = "canopy interior (over 10 m in)"
    return out


def _edge_class_10m(cover: np.ndarray) -> np.ndarray:
    out = np.full(cover.shape, "mixed (edge)", dtype=object)
    out[cover >= 0.9] = "closed canopy"
    out[cover <= 0.1] = "open"
    return out


def load_references(
    names: Sequence[str],
    grid: Grid,
    bounds_wgs84: tuple[float, float, float, float],
    cache_dir: Path,
    neon_site: str | None,
) -> tuple[dict[str, np.ndarray], dict[str, dict[str, object]]]:
    """Read each named reference onto `grid` (1 m) or `grid.coarsen(10)` (ETH)."""
    arrays: dict[str, np.ndarray] = {}
    info: dict[str, dict[str, object]] = {}
    for name in names:
        if name.startswith("neon_"):
            if not neon_site:
                raise ValueError("NEON references need --neon-site")
            year = int(name.split("_")[1])
            try:
                paths = neon_chm_tiles(neon_site, year, grid.bounds, cache_dir)
            except NeonTokenMissing as e:
                log.warning("Skipping %s: %s", name, e)
                info[name] = {"skipped": str(e)}
                continue
            arrays[name] = warp_to_grid(paths, grid, Resampling.nearest)
            meta: dict[str, object] = dict(REFERENCE_INFO["neon"])
            meta["label"] = REFERENCE_INFO["neon"]["label"].format(year=year)
            meta["date"] = str(year)
            meta["tiles"] = [Path(p).name for p in paths]
        elif name in ("meta_v2", "meta_v1"):
            arrays[name] = warp_to_grid(meta_urls(name, bounds_wgs84), grid, Resampling.nearest)
            meta = dict(REFERENCE_INFO[name])
            meta["imagery_dates"] = meta_dates(name, bounds_wgs84)
        elif name == "eth":
            arrays[name] = warp_to_grid(
                eth_urls(bounds_wgs84), grid.coarsen(10), Resampling.nearest
            )
            meta = dict(REFERENCE_INFO["eth"])
            meta["date"] = "2020"
        else:
            raise ValueError(f"Unknown reference {name!r}")
        info[name] = meta
        log.info(
            "Loaded %s: %.0f%% of cells have values",
            name,
            100 * float(np.isfinite(arrays[name]).mean()),
        )
    return arrays, info


def best_shift(ours: np.ndarray, ref: np.ndarray, max_shift: int = 3) -> tuple[int, int, float]:
    """Integer (dy, dx) shift of `ref` that best matches `ours` (lowest RMSE), and that RMSE.

    A non-zero answer points to a horizontal offset between datasets (different datums or
    georeferencing), which inflates 1 m errors without being a height error.
    """
    best = (0, 0, float("inf"))
    for dy in range(-max_shift, max_shift + 1):
        for dx in range(-max_shift, max_shift + 1):
            shifted = np.roll(np.roll(ref, dy, axis=0), dx, axis=1)
            m = metrics(
                ours[max_shift:-max_shift, max_shift:-max_shift],
                shifted[max_shift:-max_shift, max_shift:-max_shift],
            )
            if m.rmse < best[2]:
                best = (dy, dx, m.rmse)
    return best


def validate(
    chm_path: Path,
    dtm_path: Path,
    out_dir: Path,
    refs: Sequence[str],
    bounds_wgs84: tuple[float, float, float, float],
    cache_dir: Path = Path("data"),
    neon_site: str | None = None,
    n_1m: int = 5000,
    n_10m: int = 2000,
    seed: int = 42,
    threshold: float = 2.0,
) -> dict[str, object]:
    out_dir.mkdir(parents=True, exist_ok=True)
    chm, transform, crs = read_band(chm_path)
    dtm, _, _ = read_band(dtm_path)
    res = transform.a
    grid = Grid(transform, chm.shape[1], chm.shape[0], crs)
    coarse = grid.coarsen(10)

    slope = slope_degrees(dtm, res)
    edge = edge_distance(chm, threshold, res)
    ours10 = block_reduce(chm, 10, "p95")
    canopy = np.where(np.isfinite(chm), (chm > threshold).astype("float32"), np.nan)
    cover10 = block_reduce(canopy, 10, "mean")
    slope10 = block_reduce(slope, 10, "mean")

    arrays, info = load_references(refs, grid, bounds_wgs84, cache_dir, neon_site)

    rows_1m: list[pd.DataFrame] = []
    rows_10m: list[pd.DataFrame] = []
    shifts: dict[str, dict[str, float]] = {}
    for name, ref in arrays.items():
        if ref.shape == chm.shape:  # 1 m product
            valid = np.isfinite(chm) & np.isfinite(ref)
            r, c = sample_index(valid, n_1m, seed)
            rows_1m.append(
                pd.DataFrame(
                    {
                        "ref": name,
                        "ours": chm[r, c],
                        "value": ref[r, c],
                        "slope": slope[r, c],
                        "edge_m": edge[r, c],
                    }
                )
            )
            ref10 = block_reduce(ref, 10, "p95")
            dy, dx, rmse = best_shift(chm, ref)
            shifts[name] = {"dy_m": dy * res, "dx_m": dx * res, "rmse_at_best_shift": rmse}
        else:  # already 10 m
            ref10 = ref[: ours10.shape[0], : ours10.shape[1]]
        valid10 = np.isfinite(ours10) & np.isfinite(ref10)
        r, c = sample_index(valid10, n_10m, seed)
        rows_10m.append(
            pd.DataFrame(
                {
                    "ref": name,
                    "ours": ours10[r, c],
                    "value": ref10[r, c],
                    "slope": slope10[r, c],
                    "cover": cover10[r, c],
                }
            )
        )
        diff = np.where(valid10, ref10 - ours10, np.nan)
        write_cog(
            out_dir / f"diff_{name}_10m.tif",
            diff,
            coarse.transform,
            crs,
            descriptions=[f"{name} p95 minus 3DEP p95 (m)"],
        )

    s1 = pd.concat(rows_1m, ignore_index=True) if rows_1m else pd.DataFrame()
    s10 = pd.concat(rows_10m, ignore_index=True)
    if not s1.empty:
        s1["slope_class"] = pd.cut(s1["slope"], SLOPE_BINS, labels=SLOPE_LABELS)
        s1["edge_class"] = _edge_class_1m(s1["edge_m"].to_numpy())
        s1["height_class"] = pd.cut(s1["ours"], HEIGHT_BINS, labels=HEIGHT_LABELS)
        s1.to_csv(out_dir / "samples_1m.csv", index=False)
    s10["slope_class"] = pd.cut(s10["slope"], SLOPE_BINS, labels=SLOPE_LABELS)
    s10["edge_class"] = _edge_class_10m(s10["cover"].to_numpy())
    s10["height_class"] = pd.cut(s10["ours"], HEIGHT_BINS, labels=HEIGHT_LABELS)
    s10.to_csv(out_dir / "samples_10m.csv", index=False)

    overall = []
    strata = []
    for scale, df in (("1 m", s1), ("10 m p95", s10)):
        if df.empty:
            continue
        for name, g in df.groupby("ref", sort=False):
            overall.append(
                {
                    "reference": name,
                    "scale": scale,
                    **asdict(metrics(g["ours"].to_numpy(), g["value"].to_numpy())),
                }
            )
            for by in ("slope_class", "edge_class", "height_class"):
                for level, gg in g.groupby(by, observed=True):
                    m = metrics(gg["ours"].to_numpy(), gg["value"].to_numpy())
                    strata.append(
                        {
                            "reference": name,
                            "scale": scale,
                            "stratum": by,
                            "level": str(level),
                            **asdict(m),
                        }
                    )
    overall_df = pd.DataFrame(overall).round(3)
    strata_df = pd.DataFrame(strata).round(3)
    overall_df.to_csv(out_dir / "metrics.csv", index=False)
    strata_df.to_csv(out_dir / "metrics_by_stratum.csv", index=False)

    cover = {"3DEP (this CHM)": float(np.nanmean(canopy))}
    for name, ref in arrays.items():
        if ref.shape == chm.shape:
            ok = np.isfinite(ref) & np.isfinite(chm)
            cover[name] = float(np.mean(ref[ok] > threshold))
    report: dict[str, object] = {
        "chm": str(chm_path),
        "samples": {"n_1m": n_1m, "n_10m": n_10m, "seed": seed},
        "bias_definition": "reference minus 3DEP CHM, meters",
        "references": info,
        "overall": overall_df.to_dict(orient="records"),
        "canopy_cover_above_2m": {k: round(v, 3) for k, v in cover.items()},
        "best_shift_1m": shifts,
    }
    (out_dir / "validation.json").write_text(json.dumps(report, indent=2, default=str))
    return report
