"""Power line data for an AOI, and line corridors to build a CHM for.

Sources:
- OpenStreetMap `power=line` and `power=minor_line` ways, via the public Overpass API.
  License: ODbL. Maps need "(c) OpenStreetMap contributors"; published data derived from the
  lines must also be ODbL.
- HIFLD Electric Power Transmission Lines (69 kV and up), via the archived copy that Esri's
  Federal User Community hosts since HIFLD Open shut down in August 2025. A US government work.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points, substring

from .geo import WGS84

log = logging.getLogger(__name__)

# Public Overpass servers, tried in order: the main one is often overloaded, and some mirrors
# answer with an HTML error page instead of JSON, so every answer is checked.
OVERPASS_SERVERS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
USER_AGENT = "chm3dep/0.1 (power line corridor screening; github.com/ahotimski00/chm-3dep)"
HIFLD_ARCHIVE = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "US_Electric_Power_Transmission_Lines/FeatureServer/0/query"
)
OSM_CREDIT = "Power lines (c) OpenStreetMap contributors, ODbL"
HIFLD_CREDIT = "Power lines: HIFLD Electric Power Transmission Lines (archived copy)"


def _get_json(req: urllib.request.Request | str, tries: int = 4) -> dict:
    """Fetch JSON, retrying the public servers' occasional 429/502/503/504 answers."""
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503, 504) or attempt == tries:
                raise
            log.warning("Server answered %s, retrying in %d s", e.code, 10 * attempt)
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def overpass(query: str, rounds: int = 2) -> dict:
    """Run an Overpass query, trying each public server until one returns valid JSON."""
    errors = []
    for attempt in range(rounds):
        for url in OVERPASS_SERVERS:
            req = urllib.request.Request(
                url,
                data=urllib.parse.urlencode({"data": query}).encode(),
                headers={"User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    answer = json.loads(r.read())
                if "elements" in answer:
                    return answer
                errors.append(f"{url}: no elements in answer")
            except (OSError, ValueError) as e:  # HTTP errors, timeouts, HTML instead of JSON
                errors.append(f"{url}: {e}")
            log.warning("Overpass server failed (%s), trying the next one", errors[-1][:120])
        time.sleep(15 * (attempt + 1))
    raise RuntimeError("All Overpass servers failed: " + "; ".join(errors[-3:]))


def osm_lines(bbox: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    """OSM power=line and power=minor_line ways in a lon/lat bbox (west, south, east, north)."""
    w, s, e, n = bbox
    q = f"""[out:json][timeout:60];
    (way["power"~"^(line|minor_line)$"]({s},{w},{n},{e}););
    out tags geom;"""
    rows = []
    for el in overpass(q)["elements"]:
        coords = [(p["lon"], p["lat"]) for p in el.get("geometry", [])]
        if len(coords) < 2:
            continue
        tags = el.get("tags", {})
        rows.append(
            {
                "line_id": f"osm/way/{el['id']}",
                "kind": tags.get("power"),
                "voltage": tags.get("voltage"),
                "operator": tags.get("operator"),
                "name": tags.get("name"),
                "source": "OpenStreetMap",
                "geometry": LineString(coords),
            }
        )
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=WGS84)


def hifld_lines(bbox: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    """HIFLD transmission lines (archived copy) in a lon/lat bbox (west, south, east, north)."""
    q = {
        "geometry": ",".join(f"{v:.6f}" for v in bbox),
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "ID,VOLTAGE,VOLT_CLASS,OWNER",
        "outSR": "4326",
        "f": "geojson",
    }
    feats = _get_json(HIFLD_ARCHIVE + "?" + urllib.parse.urlencode(q))["features"]
    g = gpd.GeoDataFrame.from_features(feats, crs=WGS84)
    if g.empty:
        return g
    volts = g["VOLTAGE"].where(g["VOLTAGE"] > 0)
    return gpd.GeoDataFrame(
        {
            "line_id": "hifld/" + g["ID"].astype(str),
            "kind": "line",
            "voltage": (volts * 1000).astype("Int64").astype(str).replace("<NA>", None),
            "operator": g["OWNER"].replace("NOT AVAILABLE", None),
            "name": None,
            "source": "HIFLD",
            "geometry": g.geometry,
        },
        crs=WGS84,
    )


def corridor(
    lines: gpd.GeoDataFrame,
    near: BaseGeometry,
    length: float,
    width: float,
    voltage: str | None = None,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """A stretch of power line and the corridor polygon around it.

    Picks the line (optionally only those with this `voltage` tag) that passes closest to
    `near`, takes `length` meters of it centered on the closest point, and buffers it by
    `width` / 2. All lines that fall inside the corridor are returned, clipped to it, so
    parallel circuits on the same right-of-way are kept. Inputs and outputs share the CRS of
    `lines`, which must be projected in meters.
    """
    pool = lines if voltage is None else lines[lines["voltage"] == voltage]
    if pool.empty:
        raise ValueError(f"No line with voltage {voltage!r}")
    dist = pool.geometry.distance(near)
    best = pool.loc[dist.idxmin()]
    geom = best.geometry
    if geom.geom_type == "MultiLineString":
        geom = min(geom.geoms, key=lambda g: g.distance(near))
    at = geom.project(nearest_points(geom, near)[0])  # meters along the line, closest to `near`
    start = float(np.clip(at - length / 2, 0, max(0.0, geom.length - length)))
    stretch = substring(geom, start, min(geom.length, start + length))
    poly = stretch.buffer(width / 2, cap_style="flat")
    area = gpd.GeoDataFrame(
        {
            "name": [f"{best.get('voltage') or 'unknown'} V line corridor"],
            "length_m": [round(stretch.length, 1)],
            "width_m": [width],
        },
        geometry=[poly],
        crs=lines.crs,
    )
    inside = lines[lines.intersects(poly)].copy()
    inside["geometry"] = inside.geometry.intersection(poly)
    inside = inside[~inside.geometry.is_empty & (inside.geometry.length > 1)]
    return area, inside.reset_index(drop=True)


def osm_towers(bbox: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    """OSM power=tower and power=pole nodes in a lon/lat bbox (west, south, east, north)."""
    w, s, e, n = bbox
    q = f"""[out:json][timeout:60];
    (node["power"~"^(tower|pole)$"]({s},{w},{n},{e}););
    out;"""
    rows = [
        {
            "tower_id": f"osm/node/{el['id']}",
            "kind": el.get("tags", {}).get("power"),
            "source": "OpenStreetMap",
            "geometry": Point(el["lon"], el["lat"]),
        }
        for el in overpass(q)["elements"]
        if "lon" in el
    ]
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=WGS84)
