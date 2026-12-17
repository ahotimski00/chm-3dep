"""Quick check: public power line data near an AOI, and how much of it the AOI's CHM covers.

Prints counts, km inside the AOI and the nearest distance per kind and voltage for
OpenStreetMap (ODbL) and the archived HIFLD transmission lines (US government work).
Writes nothing. Usage: python scripts/power_lines_check.py [aoi/scbi.geojson] [--margin-m 1000]
"""

from __future__ import annotations

import argparse
from pathlib import Path

import geopandas as gpd

from chm3dep.geo import WGS84, local_epsg
from chm3dep.lines import hifld_lines, osm_lines


def report(lines: gpd.GeoDataFrame, aoi_utm: gpd.GeoSeries, epsg: int) -> None:
    if lines.empty:
        print("  none")
        return
    utm = lines.to_crs(epsg)
    poly = aoi_utm.union_all()
    utm["km_in_aoi"] = utm.geometry.intersection(poly).length / 1000
    utm["nearest_m"] = utm.geometry.distance(poly).round(0)
    out = utm.groupby(["kind", "voltage"], dropna=False).agg(
        ways=("line_id", "count"), km_in_aoi=("km_in_aoi", "sum"), nearest_m=("nearest_m", "min")
    )
    print(out.round(2).to_string())


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("aoi", nargs="?", default="aoi/scbi.geojson")
    p.add_argument("--margin-m", type=float, default=1000.0)
    a = p.parse_args()
    aoi = gpd.read_file(Path(a.aoi))
    epsg = local_epsg(aoi)
    aoi_utm = aoi.to_crs(epsg).geometry
    bbox = tuple(aoi_utm.buffer(a.margin_m).to_crs(WGS84).total_bounds)
    print(f"OpenStreetMap (ODbL), AOI bbox + {a.margin_m:g} m:")
    report(osm_lines(bbox), aoi_utm, epsg)
    print("HIFLD transmission lines, archived copy (US government work):")
    report(hifld_lines(bbox), aoi_utm, epsg)


if __name__ == "__main__":
    main()
