from __future__ import annotations

import logging
from pathlib import Path

import pytest

from chm3dep.build import BuildConfig, BuildResult, build
from chm3dep.pipeline import PointOptions

DATA = Path(__file__).parent / "data"
ROOT = Path(__file__).parent.parent
SAMPLE_LAZ = DATA / "scbi_sample_2020.laz"  # 240 m square of VA_NShenandoah_1_2020, EPSG:3857
TEST_AOI = DATA / "test_aoi.geojson"  # 200 m square around the NEON SCBI tower
TOWER = ROOT / "aoi" / "scbi_tower.geojson"


def _build(out: Path, tile_size: float, exclude: tuple[Path, ...] = ()) -> BuildResult:
    logging.getLogger("chm3dep").setLevel(logging.WARNING)
    cfg = BuildConfig(
        aoi=TEST_AOI,
        out_dir=out,
        res=1.0,
        source=str(SAMPLE_LAZ),
        tile_size=tile_size,
        workers=1,
        points=PointOptions(),
        grid_size=50.0,
        exclude=exclude,
    )
    return build(cfg)


@pytest.fixture(scope="session")
def sample_build(tmp_path_factory: pytest.TempPathFactory) -> BuildResult:
    """One end-to-end build of the test square in a single tile, with the tower excluded."""
    return _build(tmp_path_factory.mktemp("single"), tile_size=300, exclude=(TOWER,))


@pytest.fixture(scope="session")
def tiled_build(tmp_path_factory: pytest.TempPathFactory) -> BuildResult:
    """The same square split into 4 tiles, to check that tile seams do not show."""
    return _build(tmp_path_factory.mktemp("tiled"), tile_size=120, exclude=(TOWER,))
