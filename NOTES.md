# NOTES

## Current goal
Canopy height model and forest structure pipeline from USGS 3DEP lidar (PDAL), demonstrated
on SCBI (Front Royal, VA). Repo: https://github.com/ahotimski00/chm-3dep, map on GitHub Pages
from `docs/`.

## Decisions
- Source: public 3DEP EPT bucket on AWS. Nodes under the AOI are mirrored to `data/ept/`
  with retries (`ept_mirror.py`) because `readers.ept` does not retry and the home connection
  drops TLS handshakes. Download size comes from hierarchy point counts (about 6 bytes per
  point); stop above 2 GB unless `--yes`.
- CHM method: point-level height above ground (`filters.hag_delaunay`), max per 1 m cell with
  `binmode`, gap fill within 3 cells, selective pit fill (cell over 2 m below all but two of
  its 8 neighbors).
- Processing CRS: NAD83(2011) UTM for the AOI's zone (EPSG:6346 for SCBI). EPT data is
  EPSG:3857.
- Structures: FEMA/ORNL USA Structures footprints plus the NEON tower (`aoi/`) set to 0 m.
- Change: 5 m cells, block max, 5 m thresholds, 200 m2 minimum patch. 2011 built at 2 m.
- Validation: 10 m p95 is the headline scale; 1 m also reported.

## Done (2026-12-03)
- 2020 and 2011 builds, validation vs Meta v1/v2 and ETH, figures, trees, change, STAC,
  web map, README, 48 tests.

## Done (2026-12-15)
- Web map Compare view (`#compare`): VBMP spring 2011 and spring 2022 leaf-off photos from
  VGIN's cached tile service, split by a draggable, keyboard-operable divider, with optional
  change classes on top. VGIN asks for credit ("Virginia Geographic Information Network,
  Commonwealth of Virginia"); it is on the map and in the README. VBMP covers SCBI in 2011,
  2015, 2018 and 2022 only.
- `scripts/capture_map.mjs`: repeatable 1280x800 screenshot of the live map with headless
  Chrome (used for the portfolio thumbnail).
- `scripts/find_change_patches.py`: largest loss and gain patches with lon/lat.

## Next
- NEON validation needs a NEON account token (`NEON_TOKEN`); then rerun `chm validate` with
  `neon_2019,neon_2021` and add results to the README.
- Lidar cover metric from first returns (share above 2 m), closer to field cover.
- Whole-tile (TNM LAZ) fallback for surveys not in the EPT bucket, such as
  `VA_Central_1_D24` (QL1, spring 2025).

## Known issues
- This Mac: 8 GB RAM. Keep `--workers` at 3 or fewer; swap fills the disk.
- 2011 survey has no points over the south tip of the property.
- Tree detection is unvalidated (needs NEON stem data).

## Done (2026-12-17): strike-tree screening
- `chm lines` (OSM power lines and towers via Overpass, with server fallback; HIFLD archive as an
  option), `chm corridor` (a stretch of line plus a buffer, to build a CHM for), `chm strike`
  (strike cells and trees, 100 m segments, 0 to 100 risk score, GeoParquet/GeoJSON, map).
- EPT mirror filters nodes by the AOI polygon, not just its bounding box; `chm build --dry-run`
  reports the download first. Caches are now per source and AOI (`data/ept/<source>/<aoi>/`);
  the older SCBI cache at `data/ept/<source>/` is unused and can be deleted.
- Score references set to 20 strike trees per 100 m and 20 m excess (10 and 10 saturated).
- 3DEP leaves wires and towers unclassified: the 500 kV corridor needs `--wire-zone 15` and OSM
  tower masking (`scripts/corridor_profile.py` shows the wire band). The 34.5 kV line needs none.
- OSM data is ODbL: scored segment files stay in `outputs/`; only map images are committed.

## Next (strike trees)
- Compare segment scores with outage or trimming records (not validated yet).
- Detect wires from the point cloud (linear, isolated returns) instead of a fixed wire zone.

