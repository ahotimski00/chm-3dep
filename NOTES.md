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
