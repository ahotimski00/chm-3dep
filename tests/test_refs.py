from __future__ import annotations

import numpy as np
import pytest
from affine import Affine

from chm3dep.refs import Grid, eth_urls, meta_urls, quadkeys, warp_array

SCBI = (-78.1808, 38.8639, -78.1179, 38.9057)


def test_quadkeys_match_meta_tile_names() -> None:
    assert quadkeys(SCBI, 10) == ["0320100223"]
    assert quadkeys(SCBI, 9) == ["032010022"]
    assert len(quadkeys((-78.5, 38.5, -77.5, 39.5), 10)) > 1


def test_product_urls() -> None:
    assert meta_urls("meta_v2", SCBI) == [
        "/vsicurl/https://dataforgood-fb-data.s3.amazonaws.com/forests/"
        "v2/global/dinov3_global_chm_v2_ml3/chm/0320100223.tif"
    ]
    (eth,) = eth_urls(SCBI)
    assert eth.endswith("ETH_GlobalCanopyHeight_10m_2020_N36W081_Map.tif")
    assert eth_urls((10.1, -2.5, 10.2, -2.4))[0].endswith("_S03E009_Map.tif")


def test_grid_coarsen_and_warp() -> None:
    g = Grid(Affine(1, 0, 0, 0, -1, 100), 100, 100, "EPSG:6346")
    assert g.bounds == (0, 0, 100, 100)
    c = g.coarsen(10)
    assert c.shape == (10, 10) and c.transform.a == 10
    a = np.full((100, 100), 7.0, dtype="float32")
    out = warp_array(a, g.transform, g.crs, c)
    assert np.allclose(out, 7.0)


@pytest.mark.network
def test_meta_v2_is_readable() -> None:
    import rasterio

    from chm3dep.refs import HTTP_ENV

    with rasterio.Env(**HTTP_ENV), rasterio.open(meta_urls("meta_v2", SCBI)[0]) as src:
        assert src.crs.to_epsg() == 3857 and src.dtypes[0] == "uint8"


def test_ept_node_bounds_and_keys() -> None:
    from chm3dep.ept_mirror import node_bounds, parse_key

    cube = (0.0, 0.0, 0.0, 800.0, 800.0, 800.0)
    assert node_bounds((0, 0, 0, 0), cube) == (0.0, 0.0, 800.0, 800.0)
    assert node_bounds((1, 1, 0, 1), cube) == (400.0, 0.0, 800.0, 400.0)
    assert node_bounds(parse_key("3-7-7-0"), cube) == (700.0, 700.0, 800.0, 800.0)


def test_stac_item_from_sample_build(sample_build, tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json

    from chm3dep.stac import build_catalog

    out = build_catalog({"test-2020": sample_build.out_dir}, tmp_path / "stac", "t", "test")
    coll = json.loads(out.read_text())
    item = json.loads((tmp_path / "stac" / "test-2020" / "test-2020.json").read_text())
    assert coll["type"] == "Collection" and item["properties"]["proj:code"] == "EPSG:6346"
    assert item["assets"]["chm"]["href"].endswith("chm.tif")
    assert not item["assets"]["chm"]["href"].startswith("/")  # relative, portable


def test_polygon_filter_skips_nodes_outside_a_thin_corridor() -> None:
    from shapely.geometry import LineString
    from shapely.prepared import prep

    from chm3dep.ept_mirror import node_overlaps

    cube = (0.0, 0.0, 0.0, 800.0, 800.0, 800.0)
    corridor = LineString([(0, 0), (800, 800)]).buffer(20)  # a diagonal strip
    bounds = corridor.bounds  # its bounding box is the whole cube
    corner = (3, 7, 0, 0)  # 100 m square at the far bottom-right corner, away from the strip
    on_line = (3, 3, 3, 0)
    assert node_overlaps(corner, cube, bounds)  # bounding box alone keeps it
    assert not node_overlaps(corner, cube, bounds, prep(corridor))
    assert node_overlaps(on_line, cube, bounds, prep(corridor))
