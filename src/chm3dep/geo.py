"""Coordinate helpers: loading an AOI, choosing a local UTM zone, and tiling."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
from pyproj import Transformer
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

WGS84 = 4326
WEB_MERCATOR = 3857
EQUAL_AREA = 6933  # WGS 84 / NSIDC EASE-Grid 2.0 Global, for area estimates anywhere

Bounds = tuple[float, float, float, float]  # xmin, ymin, xmax, ymax


def utm_epsg(lon: float, lat: float) -> int:
    """EPSG code of the UTM zone containing a point.

    Uses NAD83(2011) UTM (EPSG:6330 to 6348, zones 1N to 19N), the datum 3DEP is delivered in,
    and falls back to WGS 84 UTM outside those zones.
    """
    zone = min(max(int(math.floor((lon + 180.0) / 6.0)) + 1, 1), 60)
    if lat >= 0 and zone <= 19:
        return 6329 + zone
    return (32600 if lat >= 0 else 32700) + zone


def load_aoi(path: str | Path) -> gpd.GeoDataFrame:
    """Read an AOI file and dissolve it to one feature. Files without a CRS are taken as WGS 84."""
    gdf = gpd.read_file(path)
    if gdf.empty:
        raise ValueError(f"AOI file has no features: {path}")
    if gdf.crs is None:
        gdf = gdf.set_crs(WGS84)
    return gpd.GeoDataFrame(geometry=[gdf.geometry.union_all()], crs=gdf.crs)


def aoi_in(aoi: gpd.GeoDataFrame, epsg: int) -> BaseGeometry:
    """The AOI as a single shapely geometry in the given CRS."""
    return aoi.to_crs(epsg).geometry.iloc[0]


def local_epsg(aoi: gpd.GeoDataFrame) -> int:
    """UTM zone for the AOI's centroid."""
    c = aoi.to_crs(WGS84).geometry.iloc[0].centroid
    return utm_epsg(c.x, c.y)


def snap_bounds(bounds: Bounds, res: float) -> Bounds:
    """Expand bounds outward to whole multiples of the cell size so grids line up."""
    xmin, ymin, xmax, ymax = bounds
    return (
        math.floor(xmin / res) * res,
        math.floor(ymin / res) * res,
        math.ceil(xmax / res) * res,
        math.ceil(ymax / res) * res,
    )


def transform_bounds(bounds: Bounds, src: int, dst: int) -> Bounds:
    """Reproject a bounding box, sampling its edges so curved edges stay inside the result."""
    t = Transformer.from_crs(src, dst, always_xy=True)
    return tuple(t.transform_bounds(*bounds, densify_pts=21))  # type: ignore[return-value]


@dataclass(frozen=True)
class Tile:
    """One processing tile in the projected CRS. Rasters cover `bounds` exactly."""

    col: int
    row: int
    bounds: Bounds

    @property
    def name(self) -> str:
        return f"c{self.col:03d}_r{self.row:03d}"

    def buffered(self, distance: float) -> Bounds:
        xmin, ymin, xmax, ymax = self.bounds
        return (xmin - distance, ymin - distance, xmax + distance, ymax + distance)


def make_tiles(aoi: BaseGeometry, tile_size: float, res: float) -> list[Tile]:
    """Square tiles on a grid aligned to `res`, keeping only tiles that touch the AOI."""
    if tile_size % res:
        raise ValueError("tile_size must be a whole multiple of res")
    xmin, ymin, xmax, ymax = snap_bounds(aoi.bounds, res)
    ncols = max(1, math.ceil((xmax - xmin) / tile_size))
    nrows = max(1, math.ceil((ymax - ymin) / tile_size))
    tiles = []
    for row in range(nrows):
        for col in range(ncols):
            x0 = xmin + col * tile_size
            y0 = ymin + row * tile_size
            b = (x0, y0, min(x0 + tile_size, xmax), min(y0 + tile_size, ymax))
            if box(*b).intersects(aoi):
                tiles.append(Tile(col, row, b))
    return tiles
