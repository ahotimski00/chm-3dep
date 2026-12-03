from __future__ import annotations

import geopandas as gpd
import pytest
from shapely.geometry import box

from chm3dep.geo import make_tiles, snap_bounds, utm_epsg
from chm3dep.sources import find_sources, match_workunit, pick_source, year_from_name


@pytest.mark.parametrize(
    ("lon", "lat", "epsg"),
    [(-78.14, 38.89, 6346), (-119.26, 37.03, 6340), (-81.43, 28.12, 6346), (2.35, 48.85, 32631)],
)
def test_utm_epsg(lon: float, lat: float, epsg: int) -> None:
    assert utm_epsg(lon, lat) == epsg


def test_snap_bounds_expands_to_grid() -> None:
    assert snap_bounds((10.2, 20.7, 30.1, 40.0), 1.0) == (10.0, 20.0, 31.0, 40.0)
    assert snap_bounds((10.2, 20.7, 30.1, 40.0), 5.0) == (10.0, 20.0, 35.0, 40.0)


def test_make_tiles_skips_tiles_outside_aoi() -> None:
    aoi = box(0, 0, 2500, 900).union(box(0, 900, 400, 2000))  # an L shape
    tiles = make_tiles(aoi, 1000, 1.0)
    names = {t.name for t in tiles}
    assert names == {"c000_r000", "c001_r000", "c002_r000", "c000_r001"}
    assert tiles[0].bounds == (0, 0, 1000, 1000)
    assert tiles[0].buffered(20) == (-20, -20, 1020, 1020)
    with pytest.raises(ValueError):
        make_tiles(aoi, 1000, 3.0)


@pytest.mark.parametrize(
    ("name", "year"),
    [
        ("VA_NShenandoah_1_2020", 2020),
        ("VA-WV_ShenandoahValley_2011", 2011),
        ("USGS_LPC_VA_FEMA_R3_Southwest_B_2016_LAS_2018", 2016),
        ("CA_SierraNevada_14_B22", 2022),
        ("AK_EMRI_1_D24", 2024),
        ("NoYearHere", None),
    ],
)
def test_year_from_name(name: str, year: int | None) -> None:
    assert year_from_name(name) == year


def _index() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "name": ["Old_2011", "New_2020", "Elsewhere_2022"],
            "count": [1_000_000, 4_000_000, 9],
            "url": ["u1/ept.json", "u2/ept.json", "u3/ept.json"],
        },
        geometry=[box(-78.3, 38.8, -78.0, 39.0), box(-78.3, 38.8, -78.0, 39.0), box(0, 0, 1, 1)],
        crs=4326,
    )


def test_find_and_pick_sources() -> None:
    aoi = box(-78.18, 38.86, -78.12, 38.91)
    found = find_sources(aoi, _index())
    assert [s.name for s in found] == ["New_2020", "Old_2011"]  # newest first, no outsiders
    assert found[0].coverage == pytest.approx(1.0)
    assert found[0].est_points == pytest.approx(
        4_000_000 * aoi.area / box(-78.3, 38.8, -78.0, 39.0).area, rel=0.05
    )
    assert pick_source(found).name == "New_2020"
    assert pick_source(found, year=2011).name == "Old_2011"
    assert pick_source(found, name="Old_2011").name == "Old_2011"
    with pytest.raises(LookupError):
        pick_source(found, year=1999)
    with pytest.raises(LookupError):
        pick_source([])


def test_match_workunit_handles_name_variants() -> None:
    wus = [
        {"workunit": "VA_WV_SHENANDOAHVALLEY_2011", "collect_start": "2011-03-01"},
        {"workunit": "VA_NShenandoah_1_2020", "collect_start": "2020-11-29"},
        {"workunit": "VA_Shenandoah_2014", "collect_start": "2014-01-18"},
    ]
    assert match_workunit("VA_NShenandoah_1_2020", wus) == wus[1]
    assert match_workunit("VA-WV_ShenandoahValley_2011", wus) == wus[0]
    assert match_workunit("USGS_LPC_VA_Shenandoah_2013_LAS_2015", wus) == wus[2]
    assert match_workunit("Unrelated_1999", wus) is None
