from __future__ import annotations

import numpy as np
from affine import Affine

from chm3dep.change import classify
from chm3dep.trees import crowns, to_geodata, tree_tops


def _forest() -> np.ndarray:
    """Three cone-shaped trees of 30, 20 and 12 m on open ground."""
    y, x = np.mgrid[0:80, 0:80]
    chm = np.zeros((80, 80), dtype="float32")
    for cy, cx, h, r in [(20, 20, 30, 8), (20, 50, 20, 6), (60, 35, 12, 4)]:
        d = np.hypot(y - cy, x - cx)
        chm = np.maximum(chm, np.clip(h * (1 - d / r), 0, None))
    return chm


def test_tree_tops_finds_each_tree() -> None:
    chm = _forest()
    rows, cols, h = tree_tops(chm, res=1.0, min_height=5)
    found = sorted(zip(rows.tolist(), cols.tolist(), np.round(h).tolist(), strict=True))
    assert found == [(20, 20, 30.0), (20, 50, 20.0), (60, 35, 12.0)]


def test_crowns_and_geodata() -> None:
    chm = _forest()
    rows, cols, _ = tree_tops(chm, res=1.0, min_height=5)
    labels = crowns(chm, rows, cols, height_fraction=0.3)
    assert set(np.unique(labels)) == {0, 1, 2, 3}
    tf = Affine(1, 0, 1000, 0, -1, 2000)
    tops, crown_gdf = to_geodata(chm, tf, "EPSG:6346", rows, cols, labels)
    assert len(tops) == 3 and len(crown_gdf) == 3
    big = crown_gdf.sort_values("height_m").iloc[-1]
    assert big["height_m"] == 30 and 50 < big["crown_area_m2"] < 250
    assert tops.geometry.iloc[0].x > 1000 and tops.geometry.iloc[0].y < 2000


def test_change_classes() -> None:
    before = np.array([[20, 20, 1, 20, np.nan]], dtype="float32")
    after = np.array([[2, 21, 8, 27, 10]], dtype="float32")
    # loss, stable, gain (new canopy), growth, no data
    assert classify(before, after).tolist() == [[2, 1, 3, 4, 0]]


def test_small_change_patches_are_dropped() -> None:
    from chm3dep.change import remove_small_patches

    cls = np.ones((10, 10), dtype="uint8")
    cls[1, 1] = 2  # a single speckle of "loss"
    cls[5:8, 5:8] = 2  # a 9-cell patch of loss
    out = remove_small_patches(cls, min_cells=4)
    assert out[1, 1] == 1 and (out[5:8, 5:8] == 2).all()
