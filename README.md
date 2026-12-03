# chm-3dep

Canopy height models and forest structure summaries from free USGS 3DEP lidar, built with
PDAL and driven by a small Python CLI. One command turns a boundary file into a 1 m canopy
height map, canopy cover, height classes, per-hectare statistics, and an accuracy check
against global canopy height products.

```bash
chm build --aoi aoi/scbi.geojson --res 1
```

The example site is the Smithsonian Conservation Biology Institute (SCBI) in Front Royal,
Virginia: about 1,240 ha of mostly eastern deciduous forest with a NEON research site.

![Canopy height map of SCBI](docs/figures/chm_map.png)

<!-- RESULTS -->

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
3DEP point cloud (EPT on AWS)
  -> copy only the octree nodes under the AOI to a local cache (with retries)
  -> per 1 km tile, in parallel:
       reproject to the local UTM zone (NAD83(2011))
       drop noise points (classes 7 and 18, withheld flags) and statistical outliers
       height above ground for every point (Delaunay triangulation of ground points)
       keep heights between -2 m and 60 m
       rasterize: tallest point per 1 m cell (CHM), mean ground elevation (DTM)
  -> mosaic, fill empty cells and pits, set buildings and towers to 0 m
  -> Cloud-Optimized GeoTIFFs, canopy cover, height classes, 1 ha statistics
```

A few lidar ideas the pipeline relies on:

- **Returns.** One pulse can produce several echoes (returns). The first usually comes from
  the top of the canopy, the last often from the ground. 3DEP vendors label each point with a
  **classification**: 2 is ground, 7 and 18 are noise (birds, haze, sensor glitches).
- **Height above ground (HAG).** Instead of subtracting a ground raster from a surface raster,
  the pipeline subtracts the ground elevation at each point's exact position, interpolated
  from a triangle mesh of nearby ground points (PDAL `filters.hag_delaunay`). On slopes this
  avoids the error you get when the highest point in a cell sits uphill of where the ground
  value was taken.
- **Point density and quality level.** 3DEP sets minimum standards: QL2 means at least 2
  pulses per square meter and 10 cm vertical accuracy. The 2020 SCBI flight averages about
  7 points per square meter, enough for 1 m cells.
- **Pits.** A cell can read too low when the laser slipped between branches instead of
  hitting the crown top. Cells more than 2 m below nearly all of their 8 neighbors are filled
  with the neighbors' median; real canopy gaps, which are several cells wide, are left alone.
- **EPT (Entwine Point Tiles).** The public 3DEP bucket on AWS stores each project as an
  octree of small LAZ files, so a reader can fetch just the nodes under an AOI instead of
  whole tiles. `chm build` reads the octree's index first and knows the download size before
  any points move.
- **Leaf-off vs. leaf-on.** 3DEP is flown mainly to map bare ground, so in the East it is
  usually flown in winter with leaves off. Branches still return heights, but fewer pulses
  stop in the canopy, so canopy cover reads lower than in summer.

<!-- METHOD-DETAILS -->

## Quick start

```bash
# Project-local environment from conda-forge (PDAL is not pip-installable)
CONDA_PKGS_DIRS="$PWD/.conda/pkgs" conda env create -p .conda/env -f environment.yml
.conda/env/bin/python -m pip install --no-build-isolation --no-deps -e .
export PATH="$PWD/.conda/env/bin:$PATH"

chm sources --aoi aoi/scbi.geojson                    # which 3DEP flights cover the AOI
chm structures --aoi aoi/scbi.geojson --out aoi/scbi_structures.geojson
chm build --aoi aoi/scbi.geojson --res 1 --year 2020 \
  --exclude aoi/scbi_structures.geojson --exclude aoi/scbi_tower.geojson
chm validate --build outputs/scbi_2020 --aoi aoi/scbi.geojson \
  --refs meta_v2,meta_v1,eth,neon_2019,neon_2021 --neon-site SCBI
chm figures --build outputs/scbi_2020 --aoi aoi/scbi.geojson --title "Canopy height, SCBI"
chm trees --build outputs/scbi_2020
```

`chm build` stops before downloading more than 2 GB unless you pass `--yes`.
Run `chm <command> --help` for every option.

## Tests

```bash
.conda/env/bin/python -m pytest -m "not network"
```

The suite runs in about 20 seconds. Most of that is two end-to-end builds of a 200 m square
of real 3DEP points stored in `tests/data` (2.8 MB), one in a single tile and one split into
four, which also checks that tile seams do not show.

## License

Code: MIT (see `LICENSE`). Data sources keep their own terms, listed above. The derived
rasters and tables in this repository are shared under CC BY 4.0.
