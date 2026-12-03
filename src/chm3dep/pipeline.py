"""PDAL pipelines, built as plain Python lists of stage dicts and serialized to JSON.

One pipeline processes one tile:

    read (EPT/COPC/LAS) -> reproject to local UTM -> crop to the buffered tile
    -> drop noise (classes 7 and 18, withheld points) -> drop statistical outliers
    -> height above ground (HAG) for every point -> keep plausible heights
    -> rasterize: CHM = max HAG per cell, DTM = mean ground elevation per cell

Keeping the stages as data makes them easy to test without running PDAL.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from .geo import Bounds

Stage = dict[str, Any]

# ASPRS classes 7 (low noise) and 18 (high noise), plus points the vendor flagged as withheld.
NOISE_EXPRESSION = "Classification != 7 && Classification != 18 && Withheld == 0"
NODATA = -9999.0


@dataclass(frozen=True)
class PointOptions:
    """Point cleaning and normalization settings."""

    hag: Literal["delaunay", "nn"] = "delaunay"
    min_height: float = -2.0  # points further below the ground surface are dropped as noise
    max_height: float = 60.0  # taller than any tree at the site: birds, haze, wires
    remove_outliers: bool = True
    outlier_k: int = 8  # neighbors used to judge whether a point is isolated
    outlier_multiplier: float = 3.0  # standard deviations beyond the mean neighbor distance
    ept_resolution: float | None = None  # thin EPT reads to this point spacing (meters)
    ept_requests: int = 4  # concurrent HTTP requests per EPT reader (PDAL's default of 15
    # times several parallel tiles overwhelmed the connection and aborted reads)


def bounds_str(b: Bounds) -> str:
    """PDAL's bounds syntax: ([xmin, xmax], [ymin, ymax])."""
    xmin, ymin, xmax, ymax = b
    return f"([{xmin}, {xmax}], [{ymin}, {ymax}])"


def reader_stage(
    source: str,
    read_bounds: Bounds | None = None,
    ept_resolution: float | None = None,
    ept_requests: int = 4,
) -> Stage:
    """Reader for an EPT dataset (URL to ept.json), a COPC file, or a plain LAS/LAZ file.

    `read_bounds` must be in the source's own CRS (EPSG:3857 for the 3DEP EPT bucket). Only EPT
    and COPC readers can use it to skip data; plain LAS files are read whole and cropped later.
    """
    if source.endswith("ept.json"):
        stage: Stage = {"type": "readers.ept", "filename": source, "requests": ept_requests}
        if read_bounds:
            stage["bounds"] = bounds_str(read_bounds)
        if ept_resolution:
            stage["resolution"] = ept_resolution
        return stage
    if source.endswith(".copc.laz"):
        stage = {"type": "readers.copc", "filename": source}
        if read_bounds:
            stage["bounds"] = bounds_str(read_bounds)
        return stage
    return {"type": "readers.las", "filename": source}


def normalize_stages(out_epsg: int, crop: Bounds, opts: PointOptions) -> list[Stage]:
    """Reproject, clean and height-normalize points. The last stage is tagged 'normalized'."""
    stages: list[Stage] = [
        {"type": "filters.reprojection", "out_srs": f"EPSG:{out_epsg}"},
        {"type": "filters.crop", "bounds": bounds_str(crop)},
        {"type": "filters.expression", "expression": NOISE_EXPRESSION},
    ]
    if opts.remove_outliers:
        stages += [
            {
                "type": "filters.outlier",
                "method": "statistical",
                "mean_k": opts.outlier_k,
                "multiplier": opts.outlier_multiplier,
            },
            # filters.outlier only labels outliers as class 7; this removes them.
            {"type": "filters.expression", "expression": "Classification != 7"},
        ]
    hag: Stage = {"type": f"filters.hag_{opts.hag}"}
    stages += [
        hag,
        {
            "type": "filters.expression",
            "expression": (
                f"HeightAboveGround >= {opts.min_height} && HeightAboveGround <= {opts.max_height}"
            ),
        },
        # Ground points sit a few cm above or below the interpolated surface; floor them at 0.
        {
            "type": "filters.assign",
            "value": ["HeightAboveGround = 0 WHERE HeightAboveGround < 0"],
            "tag": "normalized",
        },
    ]
    return stages


def grid_shape(grid: Bounds, res: float) -> tuple[int, int]:
    """(width, height) in cells of a grid that exactly covers `grid` at `res`."""
    xmin, ymin, xmax, ymax = grid
    return round((xmax - xmin) / res), round((ymax - ymin) / res)


def raster_stages(grid: Bounds, res: float, chm_path: str, dtm_path: str) -> list[Stage]:
    """Rasterize normalized points onto a fixed grid.

    `binmode` makes each point count only in the cell it falls in. PDAL's default instead uses
    every point within res * sqrt(2) of the cell center, which would widen every crown by a cell.
    The writers are chained (PDAL writers pass points through), because a pipeline only runs
    its final stage and whatever feeds it.
    """
    width, height = grid_shape(grid, res)
    common: Stage = {
        "type": "writers.gdal",
        "resolution": res,
        "origin_x": grid[0],
        "origin_y": grid[1],
        "width": width,
        "height": height,
        "binmode": True,
        "data_type": "float32",
        "nodata": NODATA,
        "gdalopts": "COMPRESS=DEFLATE,TILED=YES",
    }
    return [
        # Band 1: tallest point per cell (the CHM). Band 2: number of points per cell.
        {
            **common,
            "filename": chm_path,
            "dimension": "HeightAboveGround",
            "output_type": "max,count",
        },
        # Band 1: mean ground elevation (the DTM). Band 2: ground points per cell.
        {
            **common,
            "filename": dtm_path,
            "dimension": "Z",
            "output_type": "mean,count",
            "where": "Classification == 2",
        },
    ]


def tile_pipeline(
    source: str,
    out_epsg: int,
    crop: Bounds,
    grid: Bounds,
    res: float,
    chm_path: str,
    dtm_path: str,
    opts: PointOptions,
    read_bounds: Bounds | None = None,
) -> list[Stage]:
    """The full pipeline for one tile.

    `crop` is the buffered tile (so ground interpolation near the edge sees neighbors on both
    sides); `grid` is the unbuffered tile that the rasters cover.
    """
    return [
        reader_stage(source, read_bounds, opts.ept_resolution, opts.ept_requests),
        *normalize_stages(out_epsg, crop, opts),
        *raster_stages(grid, res, chm_path, dtm_path),
    ]


def to_json(stages: list[Stage]) -> str:
    return json.dumps(stages, indent=2)
