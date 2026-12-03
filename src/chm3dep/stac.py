"""STAC metadata for build outputs.

STAC (SpatioTemporal Asset Catalog) is a JSON standard that describes geospatial files: where
they are, what area and dates they cover, their projection, and what each file is. A catalog
makes the outputs searchable by tools such as pystac, QGIS, and STAC browsers, and gives the
Restoration Ecology Assistant a standard way to find a site's canopy layers.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import geopandas as gpd
import pystac
import rasterio
from pystac.extensions.projection import ProjectionExtension
from shapely.geometry import mapping

from . import __version__

ASSETS = {
    # file name: (title, media type, roles)
    "chm.tif": ("Canopy height model (m above ground)", pystac.MediaType.COG, ["data"]),
    "chm_unfilled.tif": ("CHM before gap and pit filling", pystac.MediaType.COG, ["data"]),
    "dtm.tif": ("Ground elevation from lidar ground points", pystac.MediaType.COG, ["data"]),
    "density.tif": (
        "Point density: all points and ground points per m2",
        pystac.MediaType.COG,
        ["metadata"],
    ),
    "height_classes.tif": ("Height classes", pystac.MediaType.COG, ["data"]),
    "canopy_cover_10m.tif": (
        "Canopy cover, percent of 1 m cells over 2 m",
        pystac.MediaType.COG,
        ["data"],
    ),
    "summary_grid.gpkg": (
        "Height and cover statistics per 1 ha cell",
        pystac.MediaType.GEOPACKAGE,
        ["data"],
    ),
    "trees.gpkg": ("Tree tops and crown outlines", pystac.MediaType.GEOPACKAGE, ["data"]),
    "summary.json": (
        "Build summary: source, parameters, statistics",
        pystac.MediaType.JSON,
        ["metadata"],
    ),
}


def _date(text: object, end: bool = False) -> datetime | None:
    if not text:
        return None
    d = datetime.strptime(str(text)[:10], "%Y-%m-%d")
    if end:
        d = d.replace(hour=23, minute=59, second=59)
    return d.replace(tzinfo=UTC)


def build_item(build_dir: Path, item_id: str) -> pystac.Item:
    summary = json.loads((build_dir / "summary.json").read_text())
    aoi = gpd.read_file(summary["aoi"]).to_crs(4326).geometry.union_all()
    wesm = summary["source"].get("wesm") or {}
    start = _date(wesm.get("collect_start"))
    end = _date(wesm.get("collect_end"), end=True)
    year = summary["source"].get("year")
    if start is None and year:
        start, end = _date(f"{year}-01-01"), _date(f"{year}-12-31", end=True)
    item = pystac.Item(
        id=item_id,
        geometry=mapping(aoi),
        bbox=list(aoi.bounds),
        datetime=None,
        start_datetime=start,
        end_datetime=end,
        properties={
            "title": f"Canopy height model, {summary['source']['name']}",
            "gsd": summary["resolution_m"],
            "instruments": ["lidar"],
            "chm3dep:source": summary["source"]["name"],
            "chm3dep:quality_level": wesm.get("ql"),
            "chm3dep:stats": summary["stats"],
            "processing:software": {"chm3dep": __version__, **summary["software"]},
            "license": "CC-BY-4.0",
        },
    )
    with rasterio.open(build_dir / "chm.tif") as src:
        proj = ProjectionExtension.ext(item, add_if_missing=True)
        proj.apply(
            code=f"EPSG:{src.crs.to_epsg()}",
            shape=[src.height, src.width],
            transform=list(src.transform)[:6],
            bbox=list(src.bounds),
        )
    for name, (title, media, roles) in ASSETS.items():
        path = build_dir / name
        if path.exists():
            item.add_asset(
                name.split(".")[0],
                pystac.Asset(str(path.resolve()), title=title, media_type=media, roles=roles),
            )
    for cover in sorted(build_dir.glob("canopy_cover_*m.tif")):
        if cover.name not in ASSETS:
            item.add_asset(
                cover.stem,
                pystac.Asset(
                    str(cover.resolve()),
                    title="Canopy cover",
                    media_type=pystac.MediaType.COG,
                    roles=["data"],
                ),
            )
    item.add_link(pystac.Link("via", summary["source"]["location"], title="3DEP point cloud"))
    if wesm.get("metadata_link"):
        item.add_link(
            pystac.Link("describedby", wesm["metadata_link"], title="USGS lidar project metadata")
        )
    return item


def build_catalog(
    builds: dict[str, Path], out_dir: Path, collection_id: str, description: str
) -> Path:
    """Write a self-contained STAC collection with one item per build; returns collection.json."""
    items = [build_item(path, item_id) for item_id, path in builds.items()]
    starts = [i.common_metadata.start_datetime for i in items if i.common_metadata.start_datetime]
    ends = [i.common_metadata.end_datetime for i in items if i.common_metadata.end_datetime]
    extent = pystac.Extent(
        pystac.SpatialExtent([list(_union_bbox([i.bbox for i in items if i.bbox]))]),
        pystac.TemporalExtent([[min(starts), max(ends)]]),
    )
    coll = pystac.Collection(
        id=collection_id,
        description=description,
        extent=extent,
        license="CC-BY-4.0",
        title="Canopy height models from USGS 3DEP lidar",
        providers=[
            pystac.Provider(
                "U.S. Geological Survey 3D Elevation Program",
                roles=[pystac.ProviderRole.PRODUCER, pystac.ProviderRole.LICENSOR],
                url="https://www.usgs.gov/3d-elevation-program",
            ),
            pystac.Provider("chm3dep", roles=[pystac.ProviderRole.PROCESSOR]),
        ],
    )
    for item in items:
        coll.add_item(item)
    out_dir.mkdir(parents=True, exist_ok=True)
    coll.normalize_hrefs(str(out_dir.resolve()))
    coll.make_all_asset_hrefs_relative()
    coll.save(catalog_type=pystac.CatalogType.SELF_CONTAINED)
    return out_dir / "collection.json"


def _union_bbox(boxes: list[list[float]]) -> tuple[float, float, float, float]:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )
