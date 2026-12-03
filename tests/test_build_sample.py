"""End-to-end build on a 200 m square of real 3DEP data (no network needed)."""

from __future__ import annotations

import json

import geopandas as gpd
import numpy as np
import rasterio
from osgeo_utils.samples.validate_cloud_optimized_geotiff import validate

from chm3dep.build import BuildResult


def _read(path: object) -> np.ndarray:
    with rasterio.open(path) as src:
        return src.read(1, masked=True).astype("float32").filled(np.nan)


def test_outputs_are_valid_cogs(sample_build: BuildResult) -> None:
    for key in ("chm", "chm_unfilled", "dtm", "density", "height_classes", "canopy_cover"):
        errors, _, _ = validate(str(sample_build.files[key]))
        assert errors == [], key
    with rasterio.open(sample_build.files["chm"]) as src:
        assert src.crs.to_epsg() == 6346  # NAD83(2011) UTM 17N, not the source's Web Mercator
        assert src.res == (1.0, 1.0)
        assert 200 <= src.width <= 202 and 200 <= src.height <= 202
        assert src.tags()["SOURCE"] == "scbi_sample_2020"


def test_heights_are_plausible(sample_build: BuildResult) -> None:
    chm = _read(sample_build.files["chm"])
    h = chm[np.isfinite(chm)]
    assert h.size > 0.9 * 200 * 200
    assert h.min() >= 0
    # The NEON tower (52 m) is excluded, so the tallest cells are trees.
    assert 30 < h.max() < 50
    assert 15 < np.median(h) < 35  # mature eastern deciduous forest
    stats = sample_build.summary["stats"]
    assert 60 < stats["canopy_cover_pct"] <= 100
    diag = sample_build.summary["diagnostics"]
    assert diag["empty_cells_after_fill_pct"] == 0
    assert diag["excluded_structure_cells"] > 0
    assert 4 < diag["mean_point_density_per_m2"] < 12  # QL2 project, roughly 7 pts/m2 here


def test_unfilled_chm_keeps_raw_heights(sample_build: BuildResult) -> None:
    raw = _read(sample_build.files["chm_unfilled"])
    assert np.nanmax(raw) > 50  # the tower is still in the raw maximum
    filled = _read(sample_build.files["chm"])
    tower = (filled == 0) & (raw > 0)  # the excluded tower footprint is set to 0 m
    both = np.isfinite(raw) & np.isfinite(filled) & ~tower
    # Pit filling only raises cells, and only some of them.
    assert (filled[both] >= raw[both] - 1e-4).all()
    assert 0 < np.mean(filled[both] > raw[both] + 1e-4) < 0.3


def test_dtm_and_density(sample_build: BuildResult) -> None:
    dtm = _read(sample_build.files["dtm"])
    assert 300 < np.nanmedian(dtm) < 400  # SCBI tower site sits around 350 m
    with rasterio.open(sample_build.files["density"]) as src:
        allpts, ground = src.read(1), src.read(2)
    assert ground.mean() < allpts.mean()


def test_grid_summary(sample_build: BuildResult) -> None:
    g = gpd.read_file(sample_build.files["summary_grid"])
    assert len(g) >= 16  # 50 m cells over a 200 m square
    assert {"mean_h", "p95_h", "cover_pct", "pct_class_0"} <= set(g.columns)
    assert g["cover_pct"].between(0, 100).all()
    summary = json.loads(sample_build.files["summary"].read_text())
    assert summary["source"]["name"] == "scbi_sample_2020"


def test_tile_seams_do_not_show(sample_build: BuildResult, tiled_build: BuildResult) -> None:
    one = _read(sample_build.files["chm"])
    four = _read(tiled_build.files["chm"])
    assert one.shape == four.shape
    diff = np.abs(one - four)[np.isfinite(one) & np.isfinite(four)]
    # Buffered tiles: ground interpolation near seams sees the same neighbors.
    assert np.percentile(diff, 99) < 0.5
