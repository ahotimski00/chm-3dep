"""Finding 3DEP point cloud sources for an AOI.

The main source is the public Entwine Point Tile (EPT) bucket on AWS, which PDAL reads with
`readers.ept`: only the octree nodes that overlap the AOI are downloaded. An index of every EPT
dataset (with footprints) is published in the hobuinc/usgs-lidar repository and refreshed daily.
Acquisition dates and quality levels come from USGS WESM (Work unit Extent Spatial Metadata).
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

import geopandas as gpd
from shapely.geometry.base import BaseGeometry

from .geo import EQUAL_AREA, WGS84

EPT_INDEX_URL = (
    "https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/boundaries/resources.geojson"
)
WESM_QUERY_URL = (
    "https://index.nationalmap.gov/arcgis/rest/services/3DEPElevationIndex/MapServer/24/query"
)
# Rough transfer size per point for EPT/LAZ data, calibrated on 3DEP QL1/QL2 tiles (8 to 11 B).
BYTES_PER_POINT = 10


@dataclass(frozen=True)
class EptSource:
    """One EPT dataset that overlaps the AOI."""

    name: str
    url: str
    points: int
    coverage: float  # share of the AOI inside the dataset footprint, 0 to 1
    density: float  # average points per square meter over the whole dataset
    est_points: int  # expected points inside the (buffered) AOI
    year: int | None

    @property
    def est_bytes(self) -> int:
        return self.est_points * BYTES_PER_POINT

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "est_bytes": self.est_bytes}


def year_from_name(name: str) -> int | None:
    """Best guess at the acquisition year from a 3DEP dataset name.

    Names carry a year ('VA_NShenandoah_1_2020') or, for newer work units, a delivery code
    ('CA_SierraNevada_14_B22'); WESM dates are authoritative.
    """
    years = [int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", name)]
    if years:
        return min(years)  # 'USGS_LPC_X_2016_LAS_2018': the first year is the flight
    m = re.search(r"_[A-Z](\d{2})$", name)
    return 2000 + int(m.group(1)) if m else None


def load_ept_index(cache_dir: Path, max_age_days: float = 7.0) -> gpd.GeoDataFrame:
    """Download (or reuse a cached copy of) the EPT dataset index."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "ept_resources.geojson"
    stale = not path.exists() or (time.time() - path.stat().st_mtime) > max_age_days * 86400
    if stale:
        urllib.request.urlretrieve(EPT_INDEX_URL, path)
    gdf = gpd.read_file(path)
    if gdf.crs is None:
        gdf = gdf.set_crs(WGS84)
    return gdf


def find_sources(aoi_wgs84: BaseGeometry, index: gpd.GeoDataFrame) -> list[EptSource]:
    """EPT datasets overlapping the AOI, newest first."""
    hits = index[index.intersects(aoi_wgs84)]
    if hits.empty:
        return []
    aoi_ea = gpd.GeoSeries([aoi_wgs84], crs=WGS84).to_crs(EQUAL_AREA).iloc[0]
    out = []
    for _, row in hits.to_crs(EQUAL_AREA).iterrows():
        footprint = row.geometry
        overlap = footprint.intersection(aoi_ea).area
        density = float(row["count"]) / footprint.area if footprint.area else 0.0
        out.append(
            EptSource(
                name=row["name"],
                url=row["url"],
                points=int(row["count"]),
                coverage=overlap / aoi_ea.area if aoi_ea.area else 0.0,
                density=density,
                est_points=int(density * overlap),
                year=year_from_name(row["name"]),
            )
        )
    return sorted(out, key=lambda s: (s.year or 0, s.coverage), reverse=True)


def pick_source(
    sources: list[EptSource], name: str | None = None, year: int | None = None
) -> EptSource:
    """Choose a dataset by exact name, by year, or the newest one with the best coverage."""
    if not sources:
        raise LookupError("No 3DEP EPT dataset covers this AOI (try the USGS TNM tiles instead).")
    if name:
        for s in sources:
            if s.name == name:
                return s
        raise LookupError(f"{name!r} does not cover the AOI. Options: {[s.name for s in sources]}")
    if year is not None:
        matches = [s for s in sources if s.year == year]
        if not matches:
            raise LookupError(f"No EPT dataset from {year}. Options: {[s.name for s in sources]}")
        return max(matches, key=lambda s: s.coverage)
    good = [s for s in sources if s.coverage >= 0.95] or sources
    return good[0]


def wesm_workunits(aoi_wgs84: BaseGeometry, timeout: float = 60.0) -> list[dict[str, object]]:
    """USGS WESM work units (acquisition dates, quality level) intersecting the AOI's bbox."""
    xmin, ymin, xmax, ymax = aoi_wgs84.bounds
    q = {
        "geometry": json.dumps({"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}),
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "workunit,project,collect_start,collect_end,ql,lpc_category,metadata_link",
        "returnGeometry": "false",
        "f": "json",
    }
    url = WESM_QUERY_URL + "?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        feats = json.load(r).get("features", [])
    rows = []
    for f in feats:
        a = dict(f["attributes"])
        for k in ("collect_start", "collect_end"):
            if isinstance(a.get(k), (int, float)):
                a[k] = time.strftime("%Y-%m-%d", time.gmtime(a[k] / 1000))
        rows.append(a)
    return sorted(rows, key=lambda a: str(a.get("collect_start")))


def match_workunit(
    source_name: str, workunits: list[dict[str, object]]
) -> dict[str, object] | None:
    """Pair an EPT dataset with its WESM work unit by name (EPT names follow work units)."""

    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    def core(s: str) -> str:
        """Project name without wrappers, years and delivery codes."""
        s = re.sub(r"^USGS_LPC_", "", s, flags=re.IGNORECASE)
        s = re.sub(r"_LAS_\d{4}$", "", s, flags=re.IGNORECASE)
        s = re.sub(r"_[A-Z]\d{2}$", "", s)
        s = re.sub(r"_(?:19|20)\d{2}(?=_|$)", "", s)
        return norm(s)

    target = norm(source_name)
    for wu in workunits:
        if norm(str(wu.get("workunit", ""))) == target:
            return wu
    # Older EPT names differ slightly ('VA-WV_ShenandoahValley_2011' vs
    # 'VA_WV_SHENANDOAHVALLEY_2011', 'USGS_LPC_..._LAS_2018' wrappers); fall back to containment.
    for wu in workunits:
        w = norm(str(wu.get("workunit", "")))
        if w and (w in target or target in w):
            return wu
    # Same project, different year label ('USGS_LPC_VA_Shenandoah_2013_LAS_2015' is WESM's
    # 'VA_Shenandoah_2014'): match on the core name and take the closest year.
    year = year_from_name(source_name) or 0
    same_core = [wu for wu in workunits if core(str(wu.get("workunit", ""))) == core(source_name)]
    if same_core:
        return min(same_core, key=lambda wu: abs(int(str(wu.get("collect_start", "0"))[:4]) - year))
    same_year = [wu for wu in workunits if str(wu.get("collect_start", ""))[:4] == str(year)]
    return same_year[0] if len(same_year) == 1 else None
