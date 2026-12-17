# chm-3dep

Canopy height models and forest structure summaries from free USGS 3DEP lidar, built with
PDAL and driven by a small Python CLI. One command turns a boundary file into a 1 m canopy
height map, canopy cover, height classes and per-hectare statistics. Further commands check
the result against global canopy height maps, find individual trees, map change between
two lidar surveys, and flag strike trees (trees tall enough to hit a power line if they fall)
along power line corridors.

```bash
chm build --aoi aoi/scbi.geojson --res 1
```

The example site is the Smithsonian Conservation Biology Institute (SCBI) in Front Royal,
Virginia: 1,239 ha of eastern deciduous forest, old fields and pasture, including a NEON
research site. The [interactive map](https://ahotimski00.github.io/chm-3dep/) shows the canopy
heights over aerial imagery, with a hover readout, the change classes, and a before/after view
of 2011 and 2022 aerial photos ([`docs/index.html`](docs/index.html)).

![Canopy height map of SCBI](docs/figures/chm_map.png)

## Results for SCBI

| | 2020 survey |
|---|---|
| Lidar | `VA_NShenandoah_1_2020`, QL2, flown 29 Nov 2020 to 12 Jan 2021 (leaf-off) |
| Points used | 73.2 million inside the boundary: 5.9 per m², 2.8 of them ground |
| Canopy cover (share of 1 m cells taller than 2 m) | 60% |
| Mean height of canopy cells | 17.2 m |
| 95th percentile / tallest cell | 34.4 m / 49.8 m |
| Height classes (share of area) | under 2 m: 40%, 2 to 5 m: 11%, 5 to 15 m: 17%, 15 to 25 m: 15%, 25 to 35 m: 12%, 35 m and up: 4% |
| Tree tops found | 94,667 (median height 21.3 m, median crown diameter 7.4 m) |
| Empty 1 m cells before filling | 0.4% (0.02% after) |
| Run time | 25 minutes on an 8-core laptop, plus about 3 minutes to download 1.0 GB |

![Height distribution of canopy cells](docs/figures/height_histogram.png)

The canopy has two parts: a young or shrubby layer of 2 to 6 m in old fields and along edges,
and a broad mature canopy of 10 to 35 m. Per-hectare statistics (mean, median, 95th
percentile and maximum height, canopy cover, and share of each height class) are in
`summary_grid.gpkg` and `summary_grid.csv`. The median hectare has 73% canopy cover.

### Individual trees

![Tree tops and crown outlines on a 200 m square](docs/figures/tree_detail.png)

Tree tops are local maxima found with a search window that grows with tree height, because
taller trees have wider crowns (Popescu and Wynne 2004, deciduous allometry). Crowns are grown
outward from each top with a watershed on the CHM. These are dominant and co-dominant trees
seen from above; smaller trees under the canopy are not detected. The tree counts have not
been checked against field data (see Validation).

## Validation

The 3DEP CHM was compared with three global canopy height maps on random samples: 5,000 cells
at 1 m, and 2,000 blocks at 10 m. At 10 m the statistic is the 95th percentile of the 1 m
heights in each block (a "canopy top height"), the fair scale for products made from
satellite imagery. Bias is the product minus the lidar: negative means the product is
shorter.

| Product | Scale | Bias (m) | MAE (m) | RMSE (m) | r |
|---|---|---|---|---|---|
| Meta/WRI canopy height v2 (2026) | 10 m | -4.3 | 5.0 | 6.7 | 0.94 |
| Meta/WRI canopy height v1 (2024) | 10 m | -5.7 | 6.4 | 8.9 | 0.89 |
| ETH Global Canopy Height 2020 | 10 m | +8.5 | 9.7 | 11.6 | 0.82 |
| Meta/WRI v2 | 1 m | +0.8 | 5.6 | 8.6 | 0.70 |
| Meta/WRI v1 | 1 m | +0.2 | 6.0 | 8.8 | 0.68 |

![Lidar vs global products on random 10 m blocks](docs/figures/comparison_scatter.png)

![Bias by slope, canopy position and stand height](docs/figures/bias_by_stratum.png)

Where they disagree most, and why:

- **Tall stands.** Meta v2 is accurate where vegetation is short (bias about 0 m under 5 m)
  but reads 9.1 m short in stands 25 m and taller, and v1 12.6 m short. Models that learn
  height from the texture and shadows of satellite imagery have little to go on once crowns
  close, so they flatten the tallest canopy. Version 2 improves on this but has not solved it.
- **Steep slopes.** Meta v2's shortfall grows from 3.3 m on slopes under 10 degrees to 7.6 m
  over 20 degrees. Lidar measures height straight up from the ground under each point; an
  image of a tilted hillside does not separate tree height from terrain as cleanly. At SCBI the
  steeper ground also carries the oldest, tallest forest, so slope and stand height are
  partly the same effect. Only 68 of the sampled blocks are steeper than 20 degrees.
- **Edges and gaps.** At 1 m, Meta v2 puts 5.4 m of height on cells the lidar sees as open,
  and is 1.7 m short just inside crown edges. A satellite model draws a smooth surface that
  rounds off crowns and fills small gaps. Shifting Meta v2 by 2 m south and 3 m east lowers
  its 1 m RMSE from 8.6 to 8.1 m, a typical registration offset for satellite imagery.
- **Young stands and fields.** ETH reads 14 to 15 m too tall on blocks under 15 m and 13 m
  too tall in open fields, but is close to the lidar (+0.3 m) in stands of 25 m and up. Its
  10 m pixels, trained on 25 m GEDI footprints, spread forest height into neighboring open
  ground and pull everything toward 25 to 35 m.
- **Leaf-off lidar and canopy cover.** Meta's maps (imagery from October 2018) show 70 to 71%
  canopy cover; the December 2020 lidar shows 60%. Without leaves, more pulses reach the
  ground through deciduous crowns, so 1 m cells under thin crowns can read as open. Part of
  the cover gap is that leaf-off effect and part is Meta filling real gaps; telling them
  apart needs leaf-on lidar (see NEON below).

![Meta v2 minus lidar, per 10 m block](docs/figures/diff_meta_v2.png)

**NEON lidar and field data.** NEON flew leaf-on lidar over SCBI in 2019 and 2021, on either
side of this survey, and measures tree heights in field plots every year. Those are the best
references for this site, and `chm validate` supports them (`--refs neon_2019,neon_2021
--neon-site SCBI`), but NEON now requires a free account and a personal API token for
downloads. Set `NEON_TOKEN` to include them; without it they are skipped with a message.

## Change, 2011 to 2020

![Canopy change between the 2011 and 2020 surveys](docs/figures/change_2011_2020.png)

SCBI was also flown in March 2011 (`VA-WV_ShenandoahValley_2011`, leaf-off, about 2.3 points
per m², an older survey that predates 3DEP's quality levels). Both surveys were built with
the same pipeline (2011 at 2 m cells), then compared on 5 m cells using the tallest cell in
each, keeping only patches of 200 m² or more:

| | Area |
|---|---|
| Canopy loss (was 5 m or taller, dropped more than 5 m) | 35 ha |
| New canopy (was under 5 m, rose more than 5 m) | 38 ha |
| Growth within canopy (rose more than 5 m) | 12 ha |
| Median change in stable closed canopy | +1.4 m |

New canopy is concentrated in old fields and along field margins growing in; loss follows
clearings and forest edges. Compared cell by cell at 2 m, the two surveys disagree in
scattered single cells across the whole forest, because a sparse survey and a dense one hit
different crown tops. Coarser cells and a minimum patch size remove that noise. The +1.4 m in
stable canopy over nine years is plausible growth but also includes the sparser 2011 survey
missing some crown tops, which biases change upward. The south tip of the property has no
2011 points and is left out.

To check a patch by eye, open the web map's
[Compare view](https://ahotimski00.github.io/chm-3dep/#compare): Virginia's spring 2011 and
spring 2022 aerial photos sit on either side of a divider you can drag, with the change
classes optionally on top. Both photo years were flown with leaves off, like the lidar;
Virginia did not fly this area between 2018 and 2022, so 2022 is the closest photo after the
December 2020 survey. `scripts/find_change_patches.py` lists the largest loss and gain
patches with their coordinates, to know where to look.

## Vegetation risk along power lines (strike trees)

A strike tree is a tree tall enough to hit a power line if it falls toward it. `chm strike`
finds them in a CHM along a set of power lines, splits the lines into segments of about 100 m,
and gives each segment a 0 to 100 risk score, a map, and GeoParquet and GeoJSON tables.

![Strike-tree risk along SCBI's distribution lines](docs/figures/strike_risk_scbi.png)

### Method

- **Distance to the line.** Every CHM cell within the buffer of a line (30 m by default) gets
  its exact horizontal distance to the line, measured from the cell center.
- **The strike test.** A cell is a strike cell when its height is at least the minimum tree
  height (5 m) and taller than its distance to the line plus a clearance (0 m by default). This
  treats the wire as if it were at ground level, which flags every tree that could reach the
  line's footprint: a conservative screen. With `--conductor-height H`, a tree instead has to
  reach a wire H meters up when it falls, so it needs a height of at least sqrt(d² + H²).
- **Strike trees.** The same test runs on the detected tree tops (`chm trees`), so the count is
  of trees rather than cells.
- **Wires and towers.** 3DEP does not classify wires or towers in most projects, so the lidar
  returns from conductors and lattice towers read as tall "trees" right at the line. Cells
  closer than `--wire-zone` meters to a line, and within `--tower-radius` of a tower or pole
  point from OpenStreetMap, are left out. `scripts/corridor_profile.py` shows where the wires
  sit: in a cleared right-of-way, a band of 15 m+ heights next to the line is the conductors.
- **Segments.** Each line is cut into equal pieces of about 100 m, and every cell and tree top
  is assigned to its nearest segment. Per segment: strike trees, strike cells and their area,
  maximum and mean excess height (how far strike cells overshoot what they need), canopy share
  of the corridor (cells at 2 m or taller), and lidar coverage of the corridor.

### Risk score

```
risk = 100 * ( 0.5 * min(1, strike trees per 100 m / 20)
             + 0.3 * min(1, max excess height / 20 m)
             + 0.2 * canopy share of the corridor )
```

Segments with less than half their corridor covered by lidar get no score. The weights and the
two reference values (20 trees per 100 m, 20 m) are parameters of `StrikeParams`. The reference
values were raised from an initial 10 and 10 because at 10 m, 93% of SCBI's segments hit the
excess cap and the score stopped separating them. The score ranks segments against each other;
it is not a probability of failure.

### Parameters

| Option | Default | Meaning |
|---|---|---|
| `--buffer` | 30 m | distance either side of a line that is searched |
| `--clearance` | 0 m | extra margin a tree must exceed beyond its distance to the line |
| `--min-height` | 5 m | shortest vegetation that counts as a tree |
| `--conductor-height` | none | wire height; none treats the wire as at ground level |
| `--segment` | 100 m | target segment length |
| `--wire-zone` | 0 m | ignore cells this close to a line (where lidar sees the wires) |
| `--towers`, `--tower-radius` | none, 10 m | tower and pole points to mask, and how far around them |

### Two test areas

| | SCBI distribution lines | 500 kV corridor near Front Royal |
|---|---|---|
| Lines (OpenStreetMap) | 2.46 km of 34.5 kV line, 0.62 km of minor line | two 500 kV circuits about 37 m apart (3.9 and 4.0 km), two distribution crossings |
| CHM | the SCBI build (December 2020 survey) | a new 4 km by 170 m corridor build, same survey, 68 MB of lidar, 3 minutes |
| Settings | buffer 30 m, no wire zone | buffer 40 m, wire zone 15 m, 149 OSM towers and poles masked |
| Segments | 30 (all scored) | 85 (77 scored) |
| Strike trees | 340, in 29 of 30 segments | 42, in 17 segments |
| Risk score | mean 53, highest 93 | mean 14, highest 68 |

At SCBI the lines run through forest edges and old fields, and nearly every segment has trees
that could reach them. Along the 500 kV corridor the right-of-way is cleared: heights stay near
0 m out to about 20 m from each circuit, and forest starts about 25 m out, so the circuits
score low and the riskiest segment is a distribution line crossing the corridor through forest.

The two areas need different settings. Near the 34.5 kV line the CHM shows no wire signature
(the 90th percentile height within 4 m of the line is about 3 m), so no wire zone is needed.
Near the 500 kV circuits, 10 to 15% of cells within 10 m of a circuit read over 15 m tall, and a
first run with a 12 m wire zone still found a perfectly straight row of "tree tops" about 13 m
out: the outer conductors. A 15 m wire zone removes them. The buffer is 40 m there because the
trees start at the edge of a wide right-of-way.

![Strike-tree risk along two 500 kV circuits](docs/figures/strike_risk_500kv.png)

### Limitations

- **The lidar is from December 2020.** Trees have grown about six seasons since, and some have
  been cut or have fallen. The scores describe the corridor as it was then.
- **No species, health or lean.** A dead or leaning tree is much more likely to fall than a
  healthy one, and some species fail more often. A CHM sees only height.
- **The line height is assumed.** By default the wire is treated as being at ground level,
  which flags more trees than a real conductor height would. `--conductor-height` uses a fixed
  height for every span, but conductors sag between towers.
- **Wires and towers are masked, not modeled.** Inside the wire zone the method sees nothing,
  so a tree growing up under the conductors would be missed. Towers and poles missing from
  OpenStreetMap can still show up as strike cells.
- **3DEP accuracy.** The survey is QL2: about 10 cm vertical accuracy on open ground and about
  5 points per m². A leaf-off survey can miss the very top of some crowns, and tree heights and
  distances carry errors of about a meter.
- **Line positions.** OpenStreetMap line geometry can be off by a few meters, which shifts every
  distance. OSM voltage tags are incomplete: SCBI's minor line has none.
- **Not validated.** The scores have not yet been compared with outage, inspection or trimming
  records.

### Data

| Data | Use | License |
|---|---|---|
| [OpenStreetMap](https://www.openstreetmap.org/copyright) `power=line`, `power=minor_line`, `power=tower`, `power=pole` via the Overpass API | lines and towers | ODbL: maps credit "© OpenStreetMap contributors"; published data derived from the lines must also be ODbL, so the scored segment files stay in the gitignored `outputs/` folder |
| HIFLD Electric Power Transmission Lines (archived copy, since HIFLD Open shut down in August 2025) | checked in `scripts/power_lines_check.py`; not used for scoring | US government work |
| USGS 3DEP lidar | CHM | public domain |

### Commands

```bash
chm lines --aoi aoi/scbi.geojson --source osm --margin 1500 --out data/lines/scbi_osm.geojson
chm strike --build outputs/scbi_2020 --lines data/lines/scbi_osm.geojson

# The 500 kV corridor: cut it, check the lidar size, build, then score
chm corridor --lines data/lines/scbi_osm.geojson --near aoi/scbi.geojson --voltage 500000 \
  --length 4000 --width 170 --out data/aoi/scbi_500kv.geojson \
  --lines-out data/lines/scbi_500kv_lines.geojson
chm build --aoi data/aoi/scbi_500kv.geojson --year 2020 --dry-run
chm build --aoi data/aoi/scbi_500kv.geojson --year 2020 --out outputs/scbi_500kv_2020
chm lines --aoi data/aoi/scbi_500kv.geojson --margin 100 \
  --out data/lines/scbi_500kv_osm_all.geojson --towers-out data/lines/scbi_500kv_towers.geojson
chm trees --build outputs/scbi_500kv_2020
chm strike --build outputs/scbi_500kv_2020 --lines data/lines/scbi_500kv_lines.geojson \
  --buffer 40 --wire-zone 15 --towers data/lines/scbi_500kv_towers.geojson
```

Each run writes `segments.parquet` and `segments.geojson`, `strike_trees.geojson`,
`strike_excess.tif` (excess height of strike cells) and `summary.json` (parameters, formula and
headline numbers) to `<build>/strike/`.

## What a canopy height model is

An airborne lidar sensor fires hundreds of thousands of laser pulses per second at the
ground and records every echo. Each echo becomes a point with an x, y and elevation, and the
millions of points together are a **point cloud**. Some pulses bounce off leaves and branches
at the top of the canopy; others slip through gaps and reach the ground.

A **canopy height model (CHM)** is a map of how tall the vegetation is: for every grid cell,
the height of the highest point above the ground beneath it. A 30 m oak shows up as 30 m, a
mowed field as 0 m. From a CHM you can measure canopy cover, find gaps, sort stands by height,
and pick out individual trees.

## How it works

```
3DEP point cloud (Entwine Point Tiles on AWS)
  -> copy only the octree nodes under the AOI to a local cache (size checked first, retries)
  -> per 1 km tile, in parallel:
       reproject from Web Mercator to the local UTM zone (NAD83(2011))
       drop noise points (classes 7 and 18, withheld flags) and statistical outliers
       height above ground for every point (Delaunay triangulation of ground points)
       keep heights between -2 m and 60 m
       rasterize: tallest point per 1 m cell (CHM), mean ground elevation (DTM)
  -> mosaic, fill empty cells and pits, set buildings and towers to 0 m
  -> Cloud-Optimized GeoTIFFs, canopy cover, height classes, 1 ha statistics
```

A few lidar ideas the pipeline relies on:

- **Returns and classes.** One pulse can produce several echoes (returns). The first usually
  comes from the top of the canopy, the last often from the ground. 3DEP vendors label each
  point with a classification: 2 is ground, 7 and 18 are noise (birds, haze, sensor glitches).
  Buildings and towers are not classified in this survey, so they are masked with FEMA's USA
  Structures footprints and the NEON tower footprint (the tower showed up as a 52 m "tree").
- **Height above ground.** Instead of subtracting a ground raster from a surface raster, the
  pipeline subtracts the ground elevation at each point's exact position, interpolated from
  a triangle mesh of nearby ground points (PDAL `filters.hag_delaunay`). On slopes this avoids
  the error you get when the highest point in a cell sits uphill of where the ground value was
  taken. Tiles overlap by 20 m so the mesh near tile edges sees ground on both sides, and a
  test checks that seams do not show.
- **Point density and quality level.** 3DEP sets minimum standards: QL2 means at least 2
  pulses per m² and 10 cm vertical accuracy. At 5.9 points per m², most 1 m cells hold
  several points, and 0.4% hold none; those are filled from neighbors within 3 m.
- **Pits.** A cell can read too low when the laser slipped between branches instead of
  hitting the crown top. Cells more than 2 m below all but two of their 8 neighbors are filled
  with the neighbors' median (6% of cells here). Requiring nearly all neighbors to be tall
  keeps the corners of real canopy gaps, which a plain median filter would round off.
- **Entwine Point Tiles (EPT).** The public 3DEP bucket on AWS stores each project as an
  octree of small LAZ files, so a reader can fetch just the nodes under an AOI. The octree's
  index lists the point count of every node, so `chm build` knows the download size before
  any points move and stops above 2 GB unless told otherwise. The 2020 SCBI download was
  1.0 GB: whole coarse nodes are copied, including the parts that reach past the boundary.
- **Leaf-off vs. leaf-on.** 3DEP is flown mainly to map bare ground, so in the East it is
  usually flown in winter with leaves off. Branches still return heights, but fewer pulses
  stop in the canopy, so canopy cover reads lower than in summer and crowns look more
  speckled.

## Data sources

| Data | Used for | Date | License |
|---|---|---|---|
| [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) `VA_NShenandoah_1_2020` (via the [AWS EPT bucket](https://registry.opendata.aws/usgs-lidar/)) | CHM, DTM | 29 Nov 2020 to 12 Jan 2021 | Public domain |
| USGS 3DEP `VA-WV_ShenandoahValley_2011` | 2011 CHM for change | 1 to 9 Mar 2011 | Public domain |
| [USGS WESM](https://www.usgs.gov/3d-elevation-program/3dep-spatial-metadata) | Flight dates and quality levels | Updated daily | Public domain |
| [PAD-US](https://www.usgs.gov/programs/gap-analysis-project/science/pad-us-data-download) (unit "Conservation Research Center") | SCBI boundary (outline only) | Source date 2009 | Public domain |
| [FEMA/ORNL USA Structures](https://www.arcgis.com/home/item.html?id=0ec8512ad21e4bb987d7e848d14e7e24) | Buildings to exclude | Imagery 2021 | CC BY 4.0 |
| [Meta/WRI canopy height v2](https://registry.opendata.aws/dataforgood-fb-forestsv2/) | Validation | Imagery 2018 (source imagery © 2016 Vantor) | CC BY 4.0 |
| [Meta/WRI canopy height v1](https://registry.opendata.aws/dataforgood-fb-forests/) | Validation | Imagery 2018 (source imagery © 2016 Maxar) | CC BY 4.0 |
| [ETH Global Canopy Height 2020](https://doi.org/10.3929/ethz-b-000609802) (Lang et al. 2023) | Validation | 2020 | CC BY 4.0 |
| [NEON](https://data.neonscience.org) DP3.30015.001 (lidar CHM), DP1.10098.001 (tree heights) | Validation, optional | 2019, 2021 | CC BY 4.0 |
| [USGS The National Map imagery](https://basemap.nationalmap.gov) | Web map basemap | | Public domain |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) power lines, towers and poles | Strike-tree screening | Queried December 2026 | ODbL; maps credit "© OpenStreetMap contributors" |
| [Virginia Base Mapping Program](https://vgin.vdem.virginia.gov) orthophotos (VBMP 2011, 2022), via VGIN's tile service | Web map before/after view | Spring 2011, spring 2022 (leaf-off) | Free with credit to the Virginia Geographic Information Network, Commonwealth of Virginia; for general information only |

## Limitations

- **Leaf-off flights** undercount canopy cover in deciduous forest and make crowns porous.
  Heights of the tallest cells hold up better than cover.
- **Acquisition dates differ** between the lidar (December 2020), Meta's imagery (October
  2018) and ETH (2020). Two years of growth is small next to the biases above, but
  disturbance in between would show up as disagreement.
- **Slope** still matters for lidar: on steep ground, a cell's ground height is interpolated
  from points that can be several meters away, and the tallest point in a cell can belong to
  a crown leaning over from upslope.
- **Structures** are masked only where a footprint exists. Power lines, fences and small
  sheds may remain in the CHM as short "vegetation".
- **Change** between surveys of very different density is biased toward growth, and change
  smaller than the 5 m thresholds or 200 m² patches is not mapped.
- **Tree detection** finds canopy trees only and has not been checked against field data.

## Quick start

```bash
# Project-local environment from conda-forge (PDAL is not pip-installable)
CONDA_PKGS_DIRS="$PWD/.conda/pkgs" conda env create -p .conda/env -f environment.yml
.conda/env/bin/python -m pip install --no-build-isolation --no-deps -e .
export PATH="$PWD/.conda/env/bin:$PATH"

chm sources --aoi aoi/scbi.geojson         # which 3DEP surveys cover the AOI, and how big
chm structures --aoi aoi/scbi.geojson --out aoi/scbi_structures.geojson
chm build --aoi aoi/scbi.geojson --res 1 --year 2020 --out outputs/scbi_2020 \
  --exclude aoi/scbi_structures.geojson --exclude aoi/scbi_tower.geojson
chm validate --build outputs/scbi_2020 --aoi aoi/scbi.geojson \
  --refs meta_v2,meta_v1,eth,neon_2019,neon_2021 --neon-site SCBI
chm figures --build outputs/scbi_2020 --aoi aoi/scbi.geojson --title "Canopy height, SCBI"
chm trees --build outputs/scbi_2020
chm build --aoi aoi/scbi.geojson --res 2 --year 2011 --out outputs/scbi_2011 \
  --exclude aoi/scbi_structures.geojson --exclude aoi/scbi_tower.geojson
chm change --before outputs/scbi_2011 --after outputs/scbi_2020 --out outputs/change_2011_2020
chm stac --item scbi-2020=outputs/scbi_2020 --item scbi-2011=outputs/scbi_2011
chm web --build outputs/scbi_2020 --aoi aoi/scbi.geojson --change outputs/change_2011_2020
python scripts/serve_docs.py 8770          # then open http://localhost:8770
```

Any polygon file works as `--aoi`. Use `--units units.gpkg --unit-id NAME` to summarize by
management units instead of (or as well as) the 1 ha grid. Run `chm <command> --help` for
every option.

### Outputs of `chm build`

| File | Contents |
|---|---|
| `chm.tif` | Canopy height (m), gaps and pits filled, structures set to 0 |
| `chm_unfilled.tif` | Tallest point per cell before any filling |
| `dtm.tif` | Ground elevation from lidar ground points |
| `density.tif` | All points and ground points per m² |
| `height_classes.tif` | Height classes with a color table |
| `canopy_cover_10m.tif` | Percent of 1 m cells over 2 m in each 10 m cell |
| `summary_grid.gpkg`, `.csv` | Height and cover statistics per 1 ha cell |
| `summary.json` | Source, flight dates, parameters, statistics, diagnostics |

All rasters are Cloud-Optimized GeoTIFFs in the local UTM zone. `chm stac` writes a STAC
collection (a standard JSON catalog) describing every file, with flight dates and projection.

## Tests

```bash
.conda/env/bin/python -m pytest -m "not network"
```

57 tests run in about 20 seconds. Two of them are end-to-end builds of a 200 m square of real
3DEP points stored in `tests/data` (2.8 MB), one in a single tile and one split into four,
which also checks that tile seams do not show.

## License

Code: MIT (see `LICENSE`). Data sources keep their own terms, listed above. The derived
rasters, tables and figures in this repository are shared under CC BY 4.0; please credit the
sources listed above.
