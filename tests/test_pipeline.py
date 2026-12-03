from __future__ import annotations

import json

from chm3dep.pipeline import (
    NOISE_EXPRESSION,
    PointOptions,
    bounds_str,
    grid_shape,
    reader_stage,
    tile_pipeline,
    to_json,
)


def test_reader_choice() -> None:
    ept = reader_stage("https://x/ept.json", (1, 2, 3, 4), ept_resolution=0.5)
    assert ept == {
        "type": "readers.ept",
        "filename": "https://x/ept.json",
        "requests": 4,
        "bounds": "([1, 3], [2, 4])",
        "resolution": 0.5,
    }
    assert reader_stage("a.copc.laz", (1, 2, 3, 4))["type"] == "readers.copc"
    assert reader_stage("a.laz", (1, 2, 3, 4)) == {"type": "readers.las", "filename": "a.laz"}


def test_tile_pipeline_order_and_options() -> None:
    stages = tile_pipeline(
        "s.laz",
        6346,
        (-20, -20, 120, 120),
        (0, 0, 100, 100),
        1.0,
        "c.tif",
        "d.tif",
        PointOptions(hag="nn", max_height=55),
    )
    types = [s["type"] for s in stages]
    assert types == [
        "readers.las",
        "filters.reprojection",
        "filters.crop",
        "filters.expression",
        "filters.outlier",
        "filters.expression",
        "filters.hag_nn",
        "filters.expression",
        "filters.assign",
        "writers.gdal",
        "writers.gdal",
    ]
    assert stages[1]["out_srs"] == "EPSG:6346"
    assert stages[2]["bounds"] == bounds_str((-20, -20, 120, 120))
    assert stages[3]["expression"] == NOISE_EXPRESSION
    assert "HeightAboveGround <= 55" in stages[7]["expression"]
    chm, dtm = stages[-2:]
    assert chm["binmode"] is True and chm["dimension"] == "HeightAboveGround"
    assert (chm["origin_x"], chm["origin_y"], chm["width"], chm["height"]) == (0, 0, 100, 100)
    assert dtm["where"] == "Classification == 2" and dtm["dimension"] == "Z"
    json.loads(to_json(stages))  # serializable


def test_outlier_filter_can_be_skipped() -> None:
    stages = tile_pipeline(
        "s.laz",
        6346,
        (0, 0, 1, 1),
        (0, 0, 1, 1),
        1.0,
        "c",
        "d",
        PointOptions(remove_outliers=False),
    )
    assert "filters.outlier" not in [s["type"] for s in stages]


def test_grid_shape() -> None:
    assert grid_shape((0, 0, 1000, 500), 1.0) == (1000, 500)
    assert grid_shape((0, 0, 1000, 500), 2.0) == (500, 250)


def test_tile_job_round_trips_through_json() -> None:
    from chm3dep.build import TileJob, _job_from_json, _job_to_json
    from chm3dep.geo import Tile

    job = TileJob(
        Tile(1, 2, (0.0, 0.0, 10.0, 10.0)),
        "x/ept.json",
        3857,
        6346,
        20.0,
        1.0,
        PointOptions(hag="nn", ept_resolution=0.5),
        "/tmp/t",
    )
    assert _job_from_json(_job_to_json(job)) == job
