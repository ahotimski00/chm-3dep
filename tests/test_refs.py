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
