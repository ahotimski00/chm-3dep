"""Strike-tree geometry on a tiny synthetic CHM: a straight line and a few trees placed at known
distances from it."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pytest
import shapely
from affine import Affine
from rasterio.transform import xy
from shapely.geometry import LineString

from chm3dep.strike import (
    StrikeParams,
    is_strike,
    nearest_segment,
    required_height,
    risk_score,
    score_lines,
    split_lines,
)

TF = Affine(1, 0, 0, 0, -1, 100)  # 1 m cells, 100 x 100 m, top-left corner at (0, 100)
CRS = "EPSG:6346"
LINE = gpd.GeoDataFrame(
    {"line_id": ["L1"]}, geometry=[LineString([(50, 0), (50, 100)])], crs=CRS
)  # runs south to north through x = 50


def _forest() -> tuple[np.ndarray, gpd.GeoDataFrame]:
    """Bare ground with four 'trees' (single cells) at known distances from the line."""
    chm = np.zeros((100, 100), dtype="float32")
    trees = [  # (row, col, height): distance to the line is |col + 0.5 - 50|
        (50, 60, 12.0),  # 10.5 m away, 12 m tall: reaches the line
        (50, 75, 20.0),  # 25.5 m away, 20 m tall: falls short
        (20, 75, 30.0),  # 25.5 m away, 30 m tall: reaches it
        (50, 85, 50.0),  # 35.5 m away: outside a 30 m buffer, ignored however tall
        (80, 52, 4.0),  # 2.5 m away but under the 5 m minimum: not a tree
    ]
    for r, c, h in trees:
        chm[r, c] = h
    xs, ys = xy(TF, [t[0] for t in trees], [t[1] for t in trees], offset="center")
    tops = gpd.GeoDataFrame(
        {"height_m": [t[2] for t in trees]}, geometry=shapely.points(xs, ys), crs=CRS
    )
    return chm, tops


def test_required_height() -> None:
    assert required_height(np.array([10.0]), 0)[0] == 10
    assert required_height(np.array([10.0]), 2)[0] == 12
    # Falling toward a wire 15 m up: the top must reach sqrt(10^2 + 15^2) = 18.03 m.
    assert required_height(np.array([10.0]), 0, 15)[0] == pytest.approx(18.03, abs=0.01)


def test_is_strike_rules() -> None:
    p = StrikeParams(buffer=30, clearance=0, min_height=5)
    h = np.array([12, 20, 30, 50, 4, 10.4])
    d = np.array([10.5, 25.5, 25.5, 35.5, 2.5, 10.5])
    assert is_strike(h, d, p).tolist() == [True, False, True, False, False, False]
    assert is_strike(h, d, StrikeParams(clearance=3)).tolist()[:3] == [False, False, True]


def test_split_lines_into_equal_segments() -> None:
    line = gpd.GeoDataFrame(
        {"line_id": ["A", "B"]},
        geometry=[LineString([(0, 0), (300, 0)]), LineString([(0, 10), (340, 10)])],
        crs=CRS,
    )
    segs = split_lines(line, 100)
    assert segs.groupby("line_id").size().to_dict() == {"A": 3, "B": 3}
    assert segs[segs.line_id == "A"]["length_m"].tolist() == [100.0, 100.0, 100.0]
    assert segs[segs.line_id == "B"]["length_m"].iloc[0] == pytest.approx(113.3, abs=0.1)
    assert segs["segment_id"].is_unique


def test_nearest_segment() -> None:
    segs = split_lines(LINE, 50)  # y 0 to 50, then y 50 to 100
    pts = shapely.points([45, 60], [10, 90])
    assert nearest_segment(pts, segs).tolist() == [0, 1]


def test_score_lines_counts_and_excess() -> None:
    chm, tops = _forest()
    r = score_lines(chm, TF, CRS, LINE, StrikeParams(segment_length=50), tops)
    s = r.segments.set_index("seg_index")
    assert s["strike_trees"].tolist() == [1, 1]  # one reaching tree in each half
    assert s["strike_cells"].sum() == 2
    assert s.loc[0, "max_excess_m"] == pytest.approx(1.5)  # 12 - 10.5
    assert s.loc[1, "max_excess_m"] == pytest.approx(4.5)  # 30 - 25.5
    assert (s["coverage"] > 0.95).all() and s["scored"].all()
    assert np.isfinite(r.excess).sum() == 2
    assert r.tops["strike"].sum() == 2


def test_clearance_and_conductor_height_change_the_answer() -> None:
    chm, tops = _forest()
    with_clearance = score_lines(
        chm, TF, CRS, LINE, StrikeParams(segment_length=50, clearance=3), tops
    )
    assert with_clearance.segments["strike_trees"].tolist() == [0, 1]
    wire_15m = score_lines(
        chm, TF, CRS, LINE, StrikeParams(segment_length=50, conductor_height=15), tops
    )
    # 12 m at 10.5 m needs 18.3 m; 30 m at 25.5 m needs 29.6 m.
    assert wire_15m.segments["strike_trees"].tolist() == [0, 1]


def test_segments_without_chm_are_not_scored() -> None:
    chm, tops = _forest()
    chm[50:, :] = np.nan  # no data for the southern half (rows 50 to 99 are y 0 to 50)
    r = score_lines(chm, TF, CRS, LINE, StrikeParams(segment_length=50), tops)
    s = r.segments.set_index("seg_index")
    assert not s.loc[0, "scored"] and np.isnan(s.loc[0, "risk"])
    assert s.loc[1, "scored"] and np.isfinite(s.loc[1, "risk"])


def test_risk_score_range_and_formula() -> None:
    p = StrikeParams()
    assert risk_score(np.array([0]), np.array([0]), np.array([0]), p)[0] == 0
    assert risk_score(np.array([50]), np.array([40]), np.array([100]), p)[0] == 100
    # Defaults (refs 20 and 20): 10 trees per 100 m, 10 m excess, 50% canopy
    # -> 100 * (0.5*0.5 + 0.3*0.5 + 0.2*0.5) = 50
    assert risk_score(np.array([10]), np.array([10]), np.array([50]), p)[0] == pytest.approx(50)
    q = StrikeParams(tree_ref=10, excess_ref=10, w_trees=1, w_excess=0, w_canopy=0)
    assert risk_score(np.array([5]), np.array([99]), np.array([99]), q)[0] == pytest.approx(50)


def test_wire_zone_and_towers_are_left_out() -> None:
    chm, tops = _forest()
    chm[60, 50] = 25.0  # a "tree" right under the wire: really a conductor or tower return
    base = score_lines(chm, TF, CRS, LINE, StrikeParams(segment_length=50))
    assert base.segments["strike_cells"].sum() == 3
    zoned = score_lines(chm, TF, CRS, LINE, StrikeParams(segment_length=50, wire_zone=3))
    assert zoned.segments["strike_cells"].sum() == 2  # the 0.5 m cell is inside the wire zone
    x, y = xy(TF, 60, 50, offset="center")
    tower = gpd.GeoDataFrame(geometry=shapely.points([x], [y]), crs=CRS)
    masked = score_lines(chm, TF, CRS, LINE, StrikeParams(segment_length=50), towers=tower)
    assert masked.segments["strike_cells"].sum() == 2
    # Coverage accounts for the excluded wire zone instead of counting it as missing data.
    assert (zoned.segments["coverage"] > 0.95).all()
