"""Public reference layers: building footprints to exclude, and canopy products to validate against.

Every function reads only the AOI window where the server allows it (COGs over HTTP) and caches
downloads under the cache folder.
"""

from __future__ import annotations

import json
import logging
import math
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from affine import Affine
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import reproject
from shapely.geometry.base import BaseGeometry

from .geo import WGS84

log = logging.getLogger(__name__)

USA_STRUCTURES_URL = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "USA_Structures_View/FeatureServer/0/query"
)
META_BASE = "https://dataforgood-fb-data.s3.amazonaws.com/forests"
META_PRODUCTS = {
    # name: (path prefix, quadkey zoom, imagery credit)
    "meta_v2": ("v2/global/dinov3_global_chm_v2_ml3", 10, "Vantor"),
    "meta_v1": ("v1/alsgedi_global_v6_float", 9, "Maxar"),
}
ETH_BASE = (
    "https://libdrive.ethz.ch/public.php/dav/files/cO8or7iOe5dT2Rt/3deg_cogs/"
    "ETH_GlobalCanopyHeight_10m_2020_{tile}_Map.tif"
)
NEON_API = "https://data.neonscience.org/api/v0"
NEON_CHM_PRODUCT = "DP3.30015.001"

# GDAL settings for reading COGs over HTTP: no directory listings, merge adjacent ranges.
HTTP_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "VSI_CACHE": "TRUE",
    "GDAL_HTTP_MAX_RETRY": "4",
    "GDAL_HTTP_RETRY_DELAY": "2",
}


def _get_json(url: str, timeout: float = 120.0, headers: dict[str, str] | None = None) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "chm3dep", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


class NeonTokenMissing(RuntimeError):
    """NEON data downloads need a personal API token (free account, required since 2026)."""


def neon_headers() -> dict[str, str]:
    """NEON API token header from the NEON_TOKEN environment variable."""
    token = os.environ.get("NEON_TOKEN", "").strip()
    if not token:
        raise NeonTokenMissing(
            "NEON downloads need a personal API token. Create a free account at "
            "https://data.neonscience.org, generate a token on the My Account page, and set "
            "it with: export NEON_TOKEN=..."
        )
    return {"X-API-Token": token}


# --- Structures to exclude ------------------------------------------------------------------


def fetch_structures(aoi_wgs84: BaseGeometry) -> gpd.GeoDataFrame:
    """FEMA/ORNL USA Structures footprints (buildings over 450 sq ft, CC BY 4.0) in the AOI."""
    xmin, ymin, xmax, ymax = aoi_wgs84.bounds
    frames = []
    offset = 0
    while True:
        q = {
            "geometry": f"{xmin},{ymin},{xmax},{ymax}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "BUILD_ID,SOURCE,IMAGE_DATE",
            "outSR": "4326",
            "resultOffset": offset,
            "resultRecordCount": 1000,
            "f": "geojson",
        }
        page = _get_json(USA_STRUCTURES_URL + "?" + urllib.parse.urlencode(q))
        feats = page.get("features", [])
        if not feats:
            break
        frames.append(gpd.GeoDataFrame.from_features(feats, crs=WGS84))
        if len(feats) < 1000:
            break
        offset += len(feats)
    if not frames:
        return gpd.GeoDataFrame(geometry=[], crs=WGS84)
    g = gpd.pd.concat(frames, ignore_index=True)
    if "IMAGE_DATE" in g:  # epoch milliseconds -> ISO date of the imagery the footprint came from
        g["IMAGE_DATE"] = gpd.pd.to_datetime(g["IMAGE_DATE"], unit="ms").dt.strftime("%Y-%m-%d")
    return g[g.intersects(aoi_wgs84)].reset_index(drop=True)


# --- Canopy products ------------------------------------------------------------------------


@dataclass(frozen=True)
class Grid:
    """The target grid every reference is resampled onto."""

    transform: Affine
    width: int
    height: int
    crs: object

    @property
    def shape(self) -> tuple[int, int]:
        return self.height, self.width

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        t = self.transform
        return t.c, t.f + t.e * self.height, t.c + t.a * self.width, t.f

    @classmethod
    def from_raster(cls, path: str | Path) -> Grid:
        with rasterio.open(path) as src:
            return cls(src.transform, src.width, src.height, src.crs)

    def coarsen(self, factor: int) -> Grid:
        return Grid(
            self.transform @ Affine.scale(factor),
            math.ceil(self.width / factor),
            math.ceil(self.height / factor),
            self.crs,
        )


def warp_to_grid(
    sources: list[str],
    grid: Grid,
    resampling: Resampling = Resampling.bilinear,
    nodata: float | None = None,
) -> np.ndarray:
    """Read one or more rasters (local or /vsicurl/) onto `grid`, returning float32 with NaN.

    Uses a WarpedVRT so remote COGs only send the blocks under the grid.
    """
    out = np.full(grid.shape, np.nan, dtype="float32")
    with rasterio.Env(**HTTP_ENV):
        for s in sources:
            with rasterio.open(s) as src:
                nd = nodata if nodata is not None else src.nodata
                with WarpedVRT(
                    src,
                    crs=grid.crs,
                    transform=grid.transform,
                    width=grid.width,
                    height=grid.height,
                    resampling=resampling,
                    src_nodata=nd,
                    nodata=nd if nd is not None else -9999,
                ) as vrt:
                    arr = vrt.read(1, masked=True).astype("float32").filled(np.nan)
            out = np.where(np.isfinite(arr), arr, out)
    return out


def quadkeys(bounds_wgs84: tuple[float, float, float, float], zoom: int) -> list[str]:
    """Bing/Web Mercator quadkeys of the tiles covering a lon/lat box (Meta's tile names)."""

    def tile_xy(lon: float, lat: float) -> tuple[int, int]:
        s = math.sin(math.radians(lat))
        n = 2**zoom
        x = int((lon + 180) / 360 * n)
        y = int((0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n)
        return x, y

    xmin, ymin, xmax, ymax = bounds_wgs84
    x0, y1 = tile_xy(xmin, ymin)
    x1, y0 = tile_xy(xmax, ymax)
    keys = []
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            q = ""
            for i in range(zoom, 0, -1):
                m = 1 << (i - 1)
                q += str((1 if tx & m else 0) + (2 if ty & m else 0))
            keys.append(q)
    return keys


def meta_urls(product: str, bounds_wgs84: tuple[float, float, float, float]) -> list[str]:
    prefix, zoom, _ = META_PRODUCTS[product]
    return [f"/vsicurl/{META_BASE}/{prefix}/chm/{k}.tif" for k in quadkeys(bounds_wgs84, zoom)]


def meta_dates(product: str, bounds_wgs84: tuple[float, float, float, float]) -> list[str]:
    """Imagery acquisition dates Meta reports for the source imagery under the AOI."""
    prefix, zoom, _ = META_PRODUCTS[product]
    dates: set[str] = set()
    for k in quadkeys(bounds_wgs84, zoom):
        try:
            g = gpd.read_file(f"{META_BASE}/{prefix}/metadata/{k}.geojson")
        except Exception as e:  # metadata is optional context
            log.warning("No Meta metadata for %s: %s", k, e)
            continue
        from shapely.geometry import box

        hit = g[g.intersects(box(*bounds_wgs84))]
        dates |= {str(d) for d in hit.get("acq_date", [])}
    return sorted(dates)


def eth_urls(bounds_wgs84: tuple[float, float, float, float]) -> list[str]:
    """ETH Global Canopy Height 2020 tiles (3 x 3 degrees, named by lower-left corner)."""
    xmin, ymin, xmax, ymax = bounds_wgs84
    urls = []
    for lat in range(int(math.floor(ymin / 3) * 3), int(math.floor(ymax / 3) * 3) + 1, 3):
        for lon in range(int(math.floor(xmin / 3) * 3), int(math.floor(xmax / 3) * 3) + 1, 3):
            ns = f"N{lat:02d}" if lat >= 0 else f"S{-lat:02d}"
            ew = f"E{lon:03d}" if lon >= 0 else f"W{-lon:03d}"
            urls.append("/vsicurl/" + ETH_BASE.format(tile=ns + ew))
    return urls


def neon_chm_tiles(
    site: str, year: int, bounds_utm: tuple[float, float, float, float], cache_dir: Path
) -> list[str]:
    """Download NEON lidar CHM tiles (1 km, 1 m cells) that overlap the AOI for one year."""
    product = _get_json(f"{NEON_API}/products/{NEON_CHM_PRODUCT}")["data"]
    months: list[str] = next(
        (s["availableMonths"] for s in product["siteCodes"] if s["siteCode"] == site), []
    )
    month = next((m for m in sorted(months) if m.startswith(str(year))), None)
    if month is None:
        raise LookupError(f"No NEON CHM for {site} in {year}. Available: {sorted(months)}")
    headers = neon_headers()
    url = f"{NEON_API}/data/{NEON_CHM_PRODUCT}/{site}/{month}"
    files = _get_json(url, headers=headers)["data"]["files"]
    xmin, ymin, xmax, ymax = bounds_utm
    out_dir = cache_dir / "neon" / site / month
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in files:
        name = f["name"]
        if not name.endswith("_CHM.tif"):
            continue
        parts = name.split("_")  # NEON_D02_SCBI_DP3_747000_4308000_CHM.tif
        e, n = float(parts[4]), float(parts[5])
        if e + 1000 < xmin or e > xmax or n + 1000 < ymin or n > ymax:
            continue
        path = out_dir / name
        if not path.exists():
            req = urllib.request.Request(f["url"], headers={"User-Agent": "chm3dep", **headers})
            with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as fh:
                fh.write(r.read())
        paths.append(str(path))
    log.info("NEON %s %s: %d CHM tiles", site, month, len(paths))
    return paths


def warp_array(
    arr: np.ndarray,
    src_transform: Affine,
    src_crs: object,
    grid: Grid,
    resampling: Resampling = Resampling.bilinear,
) -> np.ndarray:
    """Resample an in-memory array onto `grid`."""
    out = np.full(grid.shape, np.nan, dtype="float32")
    reproject(
        arr.astype("float32"),
        out,
        src_transform=src_transform,
        src_crs=src_crs,
        dst_transform=grid.transform,
        dst_crs=grid.crs,
        resampling=resampling,
        src_nodata=np.nan,
        dst_nodata=np.nan,
    )
    return out
