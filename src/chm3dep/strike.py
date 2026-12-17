"""Strike trees along power lines, and a simple per-segment risk score.

A strike tree is vegetation tall enough to reach a power line if it falls toward it. With the
default flat geometry, a tree of height h whose base is a horizontal distance d from the line
reaches it when

    h > d + clearance

which treats the wire as if it were at ground level (a conservative screen). With a conductor
height H set, the falling tree's top sweeps a circle of radius h around its base, so it reaches a
wire at height H when

    h > sqrt(d^2 + H^2) + clearance

Each CHM cell within `buffer` meters of a line is tested this way (cells under `min_height` are
not trees). Cells closer than `wire_zone` meters to a line, or within `tower_radius` of a known
tower or pole, are left out: 3DEP does not classify wires and towers in most projects, so their
returns would read as tall trees right at the line.

Lines are split into segments of about `segment_length` meters, each cell and each detected tree
top is assigned to its nearest segment, and every segment gets:

- strike_trees: detected tree tops that pass the test
- strike_cells / strike_area_m2: CHM cells that pass the test
- max_excess_m, mean_excess_m: how far strike cells overshoot the height they need
- canopy_pct: share of the segment's corridor with canopy (cells at or above `canopy_height`)
- coverage: share of the corridor that has CHM data

Risk score, 0 to 100:

    risk = 100 * (w_trees  * min(1, strike_trees_per_100m / tree_ref)
                + w_excess * min(1, max_excess_m / excess_ref)
                + w_canopy * canopy_pct / 100)

with default weights 0.5, 0.3 and 0.2, tree_ref = 20 strike trees per 100 m and excess_ref =
20 m. Segments with less than `min_coverage` of their corridor covered by the CHM get no score.
The score ranks segments against each other; it is not a probability of failure.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from affine import Affine
from rasterio.features import geometry_mask
from rasterio.transform import xy
from shapely.ops import substring

from .trees import tree_tops


@dataclass(frozen=True)
class StrikeParams:
    buffer: float = 30.0  # meters either side of the line that are searched
    clearance: float = 0.0  # extra meters a tree must exceed beyond the distance to the line
    min_height: float = 5.0  # shortest vegetation that counts as a tree (m)
    conductor_height: float | None = None  # wire height (m); None = flat, conservative screen
    segment_length: float = 100.0  # target segment length (m)
    canopy_height: float = 2.0  # height that counts as canopy for canopy_pct (m)
    min_coverage: float = 0.5  # share of a corridor that needs CHM data to be scored
    wire_zone: float = 0.0  # ignore cells this close to the line: lidar there sees conductors
    tower_radius: float = 10.0  # ignore cells this close to a known tower or pole (m)
    tree_ref: float = 20.0  # strike trees per 100 m that score full marks
    excess_ref: float = 20.0  # meters of excess height that score full marks
    w_trees: float = 0.5
    w_excess: float = 0.3
    w_canopy: float = 0.2

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def required_height(
    dist: np.ndarray, clearance: float = 0.0, conductor_height: float | None = None
) -> np.ndarray:
    """Height a tree at horizontal distance `dist` needs to reach the line when it falls."""
    d = np.asarray(dist, dtype="float64")
    if conductor_height is None:
        return d + clearance
    return np.hypot(d, conductor_height) + clearance


def excess_height(height: np.ndarray, dist: np.ndarray, p: StrikeParams) -> np.ndarray:
    """Meters by which a tree overshoots the height it needs to reach the line."""
    return np.asarray(height, dtype="float64") - required_height(
        dist, p.clearance, p.conductor_height
    )


def is_strike(height: np.ndarray, dist: np.ndarray, p: StrikeParams) -> np.ndarray:
    """True where vegetation is a tree, inside the buffer, and tall enough to reach the line."""
    h = np.asarray(height, dtype="float64")
    d = np.asarray(dist, dtype="float64")
    return (h >= p.min_height) & (d <= p.buffer) & (excess_height(h, d, p) > 0)


def split_lines(lines: gpd.GeoDataFrame, length: float) -> gpd.GeoDataFrame:
    """Split each line into equal pieces of about `length` meters (projected CRS)."""
    parts = lines.explode(index_parts=False).reset_index(drop=True)
    rows: list[dict[str, object]] = []
    per_line: dict[str, int] = {}
    for _, line in parts.iterrows():
        geom = line.geometry
        if geom is None or geom.is_empty or geom.length < 1:
            continue
        n = max(1, round(geom.length / length))
        step = geom.length / n
        base = {k: line[k] for k in parts.columns if k != "geometry"}
        lid = str(base.get("line_id", "line"))
        for i in range(n):
            k = per_line.get(lid, 0)  # counts across all parts of a multi-part line
            per_line[lid] = k + 1
            piece = substring(geom, i * step, (i + 1) * step)
            rows.append(
                {
                    **base,
                    "segment_id": f"{lid}#{k:03d}",
                    "seg_index": i,
                    "length_m": round(piece.length, 1),
                    "geometry": piece,
                }
            )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=lines.crs)


def corridor_cells(
    chm: np.ndarray, transform: Affine, lines: shapely.Geometry, buffer: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Rows, columns, cell-center points and exact distances (m) of CHM cells near the lines."""
    near = geometry_mask(
        [lines.buffer(buffer)], out_shape=chm.shape, transform=transform, invert=True
    )
    rows, cols = np.nonzero(near & np.isfinite(chm))
    xs, ys = xy(transform, rows, cols, offset="center")
    pts = shapely.points(np.asarray(xs), np.asarray(ys))
    return rows, cols, pts, shapely.distance(pts, lines)


def nearest_segment(points: np.ndarray, segments: gpd.GeoDataFrame) -> np.ndarray:
    """Index (into `segments`) of the nearest segment to each point."""
    if len(points) == 0:
        return np.array([], dtype=int)
    tree = shapely.STRtree(segments.geometry.values)
    src, idx = tree.query_nearest(points, all_matches=False)
    out = np.empty(len(points), dtype=int)
    out[src] = idx
    return out


def risk_score(
    trees_per_100m: np.ndarray, max_excess: np.ndarray, canopy_pct: np.ndarray, p: StrikeParams
) -> np.ndarray:
    """The 0 to 100 score described in the module docstring."""
    t = np.minimum(1.0, np.asarray(trees_per_100m, dtype="float64") / p.tree_ref)
    e = np.minimum(1.0, np.asarray(max_excess, dtype="float64") / p.excess_ref)
    c = np.clip(np.asarray(canopy_pct, dtype="float64") / 100.0, 0, 1)
    return 100.0 * (p.w_trees * t + p.w_excess * e + p.w_canopy * c)


@dataclass
class StrikeResult:
    segments: gpd.GeoDataFrame
    excess: np.ndarray  # excess height of strike cells (m), NaN elsewhere, on the CHM grid
    tops: gpd.GeoDataFrame  # tree tops within the buffer, with distance and strike flag


def score_lines(
    chm: np.ndarray,
    transform: Affine,
    crs: object,
    lines: gpd.GeoDataFrame,
    p: StrikeParams,
    tops: gpd.GeoDataFrame | None = None,
    towers: gpd.GeoDataFrame | None = None,
) -> StrikeResult:
    """Find strike cells and trees along `lines` and score each segment.

    `chm` is canopy height in meters (NaN = no data) on `transform`, in `crs`. `tops` are tree
    tops (points with `height_m`); when None they are detected on `chm` with the default
    variable-window method. `towers` are tower or pole points; cells within `tower_radius` of
    them, and cells within `wire_zone` of a line, are left out, because 3DEP does not classify
    wires and structures and they would read as tall trees right at the line.
    """
    lines = lines.to_crs(crs)
    segs = split_lines(lines, p.segment_length)
    if segs.empty:
        raise ValueError("No line segments to score")
    union = shapely.union_all(segs.geometry.values)
    cell_area = abs(transform.a * transform.e)

    rows, cols, pts, dist = corridor_cells(chm, transform, union, p.buffer)
    structures = None
    if towers is not None and len(towers):
        structures = shapely.union_all(towers.to_crs(crs).geometry.buffer(p.tower_radius).values)
    keep = dist >= p.wire_zone
    if structures is not None:
        keep &= ~shapely.intersects(pts, structures)
    rows, cols, pts, dist = rows[keep], cols[keep], pts[keep], dist[keep]
    h = chm[rows, cols].astype("float64")
    seg = nearest_segment(pts, segs)
    strike = is_strike(h, dist, p)
    exc = excess_height(h, dist, p)

    excess = np.full(chm.shape, np.nan, dtype="float32")
    excess[rows[strike], cols[strike]] = exc[strike]

    if tops is None:
        r, c, th = tree_tops(chm, transform.a, p.min_height)
        tx, ty = xy(transform, r, c, offset="center")
        tops = gpd.GeoDataFrame({"height_m": th}, geometry=shapely.points(tx, ty), crs=crs)
    tops = tops.to_crs(crs)
    tops = tops[tops.geometry.intersects(union.buffer(p.buffer))].copy()
    tdist = shapely.distance(tops.geometry.values, union)
    tkeep = tdist >= p.wire_zone
    if structures is not None:
        tkeep &= ~shapely.intersects(tops.geometry.values, structures)
    tops, tdist = tops[tkeep].copy(), tdist[tkeep]
    tops["dist_m"] = np.round(tdist, 2)
    tops["strike"] = is_strike(tops["height_m"].to_numpy(), tdist, p)
    tops["excess_m"] = np.round(excess_height(tops["height_m"].to_numpy(), tdist, p), 2)
    tops["segment_id"] = (
        segs["segment_id"].to_numpy()[nearest_segment(tops.geometry.values, segs)]
        if len(tops)
        else []
    )

    cells = pd.DataFrame(
        {"seg": seg, "h": h, "strike": strike, "exc": np.where(strike, exc, np.nan)}
    )
    g = cells.groupby("seg")
    stats = pd.DataFrame(
        {
            "n_cells": g.size(),
            "strike_cells": g["strike"].sum(),
            "max_excess_m": g["exc"].max(),
            "mean_excess_m": g["exc"].mean(),
            "canopy_pct": 100 * g["h"].apply(lambda v: float(np.mean(v >= p.canopy_height))),
        }
    ).reindex(range(len(segs)))
    out = segs.copy()
    out["n_cells"] = stats["n_cells"].fillna(0).astype(int).to_numpy()
    out["strike_cells"] = stats["strike_cells"].fillna(0).astype(int).to_numpy()
    out["strike_area_m2"] = (out["strike_cells"] * cell_area).round(1)
    out["max_excess_m"] = stats["max_excess_m"].fillna(0).round(2).to_numpy()
    out["mean_excess_m"] = stats["mean_excess_m"].fillna(0).round(2).to_numpy()
    out["canopy_pct"] = stats["canopy_pct"].fillna(0).round(1).to_numpy()
    counts = tops[tops["strike"]].groupby("segment_id").size()
    out["strike_trees"] = out["segment_id"].map(counts).fillna(0).astype(int)
    out["strike_trees_per_100m"] = (100 * out["strike_trees"] / out["length_m"]).round(2)
    expected = 2 * (p.buffer - p.wire_zone) * out["length_m"] / cell_area
    out["coverage"] = np.clip(out["n_cells"] / expected, 0, 1).round(3)
    score = risk_score(out["strike_trees_per_100m"], out["max_excess_m"], out["canopy_pct"], p)
    out["risk"] = np.where(out["coverage"] >= p.min_coverage, np.round(score, 1), np.nan)
    out["scored"] = out["coverage"] >= p.min_coverage
    return StrikeResult(out, excess, tops.reset_index(drop=True))


def summarize(segments: gpd.GeoDataFrame) -> dict[str, float]:
    """Headline numbers across segments."""
    s = segments[segments["scored"]]
    return {
        "segments": int(len(segments)),
        "scored_segments": int(len(s)),
        "line_km": round(float(segments["length_m"].sum()) / 1000, 2),
        "strike_trees": int(segments["strike_trees"].sum()),
        "segments_with_strike_trees": int((s["strike_trees"] > 0).sum()),
        "mean_risk": round(float(s["risk"].mean()), 1) if len(s) else math.nan,
        "max_risk": round(float(s["risk"].max()), 1) if len(s) else math.nan,
    }
