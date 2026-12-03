from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine
from osgeo_utils.samples.validate_cloud_optimized_geotiff import validate
from shapely.geometry import box

from chm3dep.products import (
    CLASS_NODATA,
    canopy_cover,
    class_labels,
    grid_units,
    height_classes,
    overall_summary,
    zonal_summary,
)
from chm3dep.raster import (
    block_reduce,
    fill_gaps,
    fill_pits,
    mask_outside,
    slope_degrees,
    write_cog,
)

TF = Affine(1, 0, 0, 0, -1, 100)  # 1 m cells, top-left at (0, 100)


def test_fill_gaps_fills_small_holes_only() -> None:
    a = np.full((50, 50), 20.0, dtype="float32")
    a[10, 10] = np.nan  # one empty cell inside the canopy
    a[30:50, 30:50] = np.nan  # a big hole (a pond)
    out = fill_gaps(a, max_distance=3)
    assert out[10, 10] == pytest.approx(20.0)
    assert np.isnan(out[45, 45])  # far from data: stays empty
    assert np.isfinite(out[31, 31])  # edge of the hole is within reach


def test_fill_pits_keeps_real_gaps() -> None:
    a = np.full((30, 30), 25.0, dtype="float32")
    a[5, 5] = 3.0  # a pit: one cell far below its neighbors
    a[15:22, 15:22] = 0.5  # a real canopy gap, 7 m wide
    out, n = fill_pits(a, threshold=2.0)
    assert n == 1
    assert out[5, 5] == pytest.approx(25.0)
    assert out[18, 18] == pytest.approx(0.5)


def test_block_reduce_and_cover() -> None:
    a = np.zeros((20, 20), dtype="float32")
    a[:10, :10] = 30.0
    assert block_reduce(a, 10, "max").tolist() == [[30.0, 0.0], [0.0, 0.0]]
    cover, tf = canopy_cover(a, TF, threshold=2.0, factor=10)
    assert cover.tolist() == [[1.0, 0.0], [0.0, 0.0]]
    assert tf.a == 10
    a[15:, 15:] = np.nan
    assert block_reduce(a, 10, "mean")[1, 1] == pytest.approx(0.0)  # 75 percent valid
    a[10:, 10:] = np.nan
    assert np.isnan(block_reduce(a, 10, "mean")[1, 1])


def test_height_classes_and_labels() -> None:
    chm = np.array([[0.5, 3.0, 10.0], [20.0, 30.0, np.nan]], dtype="float32")
    cls = height_classes(chm, (2, 5, 15, 25))
    assert cls.tolist() == [[0, 1, 2], [3, 4, CLASS_NODATA]]
    assert class_labels((2, 5)) == ["< 2 m", "2 to 5 m", ">= 5 m"]


def test_slope_degrees() -> None:
    y = np.arange(10, dtype="float32")[:, None]
    dtm = np.repeat(y, 10, axis=1)  # rises 1 m per 1 m cell -> 45 degrees
    assert np.allclose(slope_degrees(dtm, 1.0), 45.0)


def test_zonal_summary_and_grid() -> None:
    chm = np.zeros((100, 100), dtype="float32")
    chm[:, :50] = 20.0  # west half forest, east half open
    units = grid_units(box(0, 0, 100, 100), "EPSG:6346", size=50)
    assert len(units) == 4
    s = zonal_summary(chm, TF, units, threshold=2.0, breaks=(2, 15)).set_index("unit_id")
    west = s[s.geometry.centroid.x < 50]
    east = s[s.geometry.centroid.x > 50]
    assert (west["cover_pct"] == 100).all() and (east["cover_pct"] == 0).all()
    assert (west["mean_h"] == 20).all() and (west["pct_class_2"] == 100).all()
    assert s["area_ha"].sum() == pytest.approx(1.0)
    summary = overall_summary(chm, res=1.0, threshold=2.0, breaks=(2, 15))
    assert summary["canopy_cover_pct"] == 50 and summary["area_ha"] == 1.0


def test_mask_outside() -> None:
    a = np.ones((100, 100), dtype="float32")
    out = mask_outside(a, TF, box(0, 50, 50, 100))  # top-left quarter
    assert np.isfinite(out[:50, :50]).all() and np.isnan(out[50:, :]).all()


def test_write_cog(tmp_path: Path) -> None:
    a = np.random.default_rng(0).uniform(0, 30, (1024, 1024)).astype("float32")
    a[:10] = np.nan
    p = write_cog(tmp_path / "x.tif", a, TF, "EPSG:6346", descriptions=["h"], tags={"K": "v"})
    errors, _, _ = validate(str(p))
    assert errors == []
    with rasterio.open(p) as src:
        assert src.crs.to_epsg() == 6346 and src.nodata == -9999.0
        assert src.overviews(1) and src.tags()["K"] == "v" and src.descriptions == ("h",)
        assert src.read(1, masked=True).mask[:10].all()
