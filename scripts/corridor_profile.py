"""Canopy height against distance from power lines, to spot wires and towers in a CHM.

A cleared right-of-way should read near 0 m close to the line. A band of tall "vegetation" at
the conductors' offsets, with few points per cell, means the lidar caught the wires; isolated
spikes at regular spacing along the line are towers.

Usage: python scripts/corridor_profile.py BUILD_DIR LINES [--max-dist 60]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import shapely
from rasterio.windows import from_bounds

from chm3dep.strike import corridor_cells


def profile(build: Path, lines_path: Path, max_dist: float, band: float = 5.0) -> pd.DataFrame:
    summary = json.loads((build / "summary.json").read_text())
    with rasterio.open(build / "chm.tif") as src, rasterio.open(build / "density.tif") as den:
        crs = src.crs
        aoi = gpd.read_file(summary["aoi"]).to_crs(crs).geometry.union_all()
        lines = gpd.read_file(lines_path).to_crs(crs).clip(aoi)
        x0, y0, x1, y1 = lines.total_bounds
        win = (
            from_bounds(x0 - max_dist, y0 - max_dist, x1 + max_dist, y1 + max_dist, src.transform)
            .round_offsets()
            .round_lengths()
        )
        chm = src.read(1, window=win, boundless=True, masked=True).astype("float32").filled(np.nan)
        pts = den.read(1, window=win, boundless=True, masked=True).astype("float32").filled(np.nan)
        tf = src.window_transform(win)
    union = shapely.union_all(lines.geometry.values)
    rows, cols, _, dist = corridor_cells(chm, tf, union, max_dist)
    df = pd.DataFrame({"dist": dist, "h": chm[rows, cols], "pts": pts[rows, cols]})
    df["band_m"] = np.floor(df["dist"] / band) * band
    g = df.groupby("band_m")
    return pd.DataFrame(
        {
            "cells": g.size(),
            "median_h": g["h"].median().round(1),
            "p90_h": g["h"].quantile(0.9).round(1),
            "share_over_15m": (100 * g["h"].apply(lambda v: float(np.mean(v > 15)))).round(1),
            "median_pts_per_m2": g["pts"].median().round(1),
        }
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("build")
    p.add_argument("lines")
    p.add_argument("--max-dist", type=float, default=60.0)
    p.add_argument("--band", type=float, default=5.0, help="distance band width (m)")
    a = p.parse_args()
    print(profile(Path(a.build), Path(a.lines), a.max_dist, a.band).to_string())


if __name__ == "__main__":
    main()
