"""Command line interface: `chm sources`, `chm build`, and analysis commands."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from .pipeline import PointOptions
from .products import DEFAULT_BREAKS


def _breaks(text: str) -> tuple[float, ...]:
    return tuple(float(v) for v in text.split(","))


def cmd_sources(args: argparse.Namespace) -> int:
    from .geo import WGS84, aoi_in, load_aoi
    from .sources import find_sources, load_ept_index, match_workunit, wesm_workunits

    aoi = load_aoi(args.aoi)
    aoi_wgs = aoi_in(aoi, WGS84)
    found = find_sources(aoi_wgs, load_ept_index(Path(args.cache_dir)))
    workunits = wesm_workunits(aoi_wgs)
    print("EPT datasets (stream only the AOI with readers.ept):")
    for s in found:
        wu = match_workunit(s.name, workunits) or {}
        print(
            f"  {s.name:<40} {wu.get('collect_start', '?')} to {wu.get('collect_end', '?')}  "
            f"{wu.get('ql', '?'):<6} {100 * s.coverage:5.1f}% of AOI  "
            f"~{s.density:.1f} pts/m2  ~{s.est_bytes / 1e9:.2f} GB"
        )
    ept_names = {s.name for s in found}
    missing = [w for w in workunits if not any(match_workunit(n, [w]) for n in ept_names)]
    if missing:
        print("USGS work units not in the EPT bucket (whole LAZ tiles from TNM only):")
        for w in missing:
            print(f"  {w['workunit']:<40} {w['collect_start']} to {w['collect_end']}  {w['ql']}")
    return 0


def cmd_structures(args: argparse.Namespace) -> int:
    from .geo import WGS84, aoi_in, load_aoi
    from .refs import fetch_structures

    g = fetch_structures(aoi_in(load_aoi(args.aoi), WGS84))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    g.to_file(args.out, driver="GeoJSON")
    print(f"{len(g)} USA Structures footprints (FEMA/ORNL, CC BY 4.0) -> {args.out}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    from .geo import WGS84, aoi_in, load_aoi
    from .validate import validate

    build_dir = Path(args.build)
    bounds = aoi_in(load_aoi(args.aoi), WGS84).bounds
    report = validate(
        build_dir / "chm.tif",
        build_dir / "dtm.tif",
        build_dir / "validation",
        [r.strip() for r in args.refs.split(",") if r.strip()],
        bounds,
        cache_dir=Path(args.cache_dir),
        neon_site=args.neon_site,
        n_1m=args.n,
        n_10m=args.n10,
        seed=args.seed,
    )
    rows = report["overall"]
    assert isinstance(rows, list)
    print(f"{'reference':<12} {'scale':<9} {'n':>5} {'bias':>6} {'MAE':>6} {'RMSE':>6} {'r':>5}")
    for m in rows:
        print(
            f"{m['reference']:<12} {m['scale']:<9} {m['n']:>5} {m['bias']:>6.2f} "
            f"{m['mae']:>6.2f} {m['rmse']:>6.2f} {m['r']:>5.2f}"
        )
    print(f"Details in {build_dir / 'validation'}")
    return 0


def cmd_figures(args: argparse.Namespace) -> int:
    from .figures import make_all

    for f in make_all(Path(args.build), Path(args.aoi), Path(args.out), args.title):
        print(f)
    return 0


def cmd_trees(args: argparse.Namespace) -> int:
    from .raster import read_band
    from .trees import crown_width_conifer, crown_width_deciduous, crowns, to_geodata, tree_tops

    chm, tf, crs = read_band(Path(args.build) / "chm.tif")
    width = crown_width_conifer if args.forest == "conifer" else crown_width_deciduous
    rows, cols, h = tree_tops(
        chm, tf.a, args.min_height, crown_width=width, window_scale=args.window_scale
    )
    labels = crowns(chm, rows, cols, height_fraction=args.crown_fraction)
    tops, crown_gdf = to_geodata(chm, tf, crs, rows, cols, labels)
    out = Path(args.build) / "trees.gpkg"
    tops.to_file(out, layer="tree_tops", driver="GPKG")
    crown_gdf.to_file(out, layer="crowns", driver="GPKG")
    area_ha = float(np.isfinite(chm).sum()) * tf.a * tf.a / 1e4
    summary = {
        "trees": int(len(tops)),
        "trees_per_ha": round(len(tops) / area_ha, 1),
        "median_height_m": round(float(np.median(h)), 1) if len(h) else None,
        "median_crown_diameter_m": round(float(crown_gdf["crown_diameter_m"].median()), 1),
        "parameters": {
            "min_height": args.min_height,
            "forest": args.forest,
            "window_scale": args.window_scale,
            "crown_fraction": args.crown_fraction,
        },
    }
    (Path(args.build) / "trees.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    print(f"  {out} (layers tree_tops, crowns)")
    return 0


def cmd_change(args: argparse.Namespace) -> int:
    from .change import CHANGE_CLASSES, CHANGE_COLORS, change
    from .raster import write_cog

    r = change(
        str(Path(args.before) / "chm.tif"),
        str(Path(args.after) / "chm.tif"),
        args.res,
        args.loss,
        args.gain,
        args.min_patch,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tags = {"BEFORE": args.before, "AFTER": args.after}
    write_cog(
        out / "change_m.tif",
        r.diff,
        r.grid.transform,
        r.grid.crs,
        tags=tags,
        descriptions=["canopy height change, after minus before (m)"],
    )
    write_cog(
        out / "change_class.tif",
        r.classes,
        r.grid.transform,
        r.grid.crs,
        dtype="uint8",
        nodata=0,
        resampling="mode",
        colormap=CHANGE_COLORS,
        tags={**tags, "CLASSES": json.dumps(CHANGE_CLASSES)},
    )
    (out / "change.json").write_text(json.dumps(r.summary, indent=2))
    print(json.dumps(r.summary, indent=2))
    return 0


def cmd_stac(args: argparse.Namespace) -> int:
    from .stac import build_catalog

    builds = {}
    for spec in args.item:
        item_id, _, path = spec.partition("=")
        builds[item_id] = Path(path)
    print(build_catalog(builds, Path(args.out), args.id, args.description))
    return 0


def cmd_web(args: argparse.Namespace) -> int:
    from .web import export_boundary, export_web_chm, export_web_classes

    out = Path(args.out)
    print(export_web_chm(Path(args.build) / "chm.tif", out / "chm_3857.tif", args.res))
    print(export_boundary(Path(args.aoi), out / "boundary.geojson"))
    summary = json.loads((Path(args.build) / "summary.json").read_text())
    viewer = {
        "stats": summary["stats"],
        "source": summary["source"]["name"],
        "wesm": summary["source"].get("wesm"),
        "resolution_m": summary["resolution_m"],
    }
    if args.change:
        viewer["change"] = json.loads((Path(args.change) / "change.json").read_text())
    (out / "summary.json").write_text(json.dumps(viewer, indent=2, default=str))
    if args.change:
        change_tif = Path(args.change) / "change_class.tif"
        print(export_web_classes(change_tif, out / "change_3857.tif", nodata=0))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    from .build import BuildConfig, DownloadTooLarge, build

    cfg = BuildConfig(
        aoi=Path(args.aoi),
        out_dir=Path(args.out) if args.out else None,
        res=args.res,
        source=args.source,
        year=args.year,
        tile_size=args.tile_size,
        buffer=args.buffer,
        points=PointOptions(
            hag=args.hag,
            max_height=args.max_height,
            remove_outliers=not args.keep_outliers,
            ept_resolution=args.ept_resolution,
        ),
        workers=args.workers,
        max_download_gb=args.max_download_gb,
        assume_yes=args.yes,
        pit_threshold=args.pit_threshold,
        cover_threshold=args.cover_threshold,
        breaks=args.breaks,
        grid_size=args.grid_size,
        units=Path(args.units) if args.units else None,
        unit_id=args.unit_id,
        exclude=tuple(Path(p) for p in args.exclude or ()),
        cache_dir=Path(args.cache_dir),
        keep_tiles=args.keep_tiles,
        download_workers=args.download_workers,
    )
    try:
        result = build(cfg)
    except DownloadTooLarge as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result.summary["stats"], indent=2))
    for k, v in result.files.items():
        print(f"  {k:<16} {v}")
    return 0


def make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chm", description=__doc__)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--cache-dir", default="data", help="where downloads are cached")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sources", help="list 3DEP point clouds covering an AOI")
    s.add_argument("--aoi", required=True, help="AOI polygon file (GeoJSON, GeoPackage, ...)")
    s.set_defaults(func=cmd_sources)

    st = sub.add_parser("structures", help="download building footprints to exclude")
    st.add_argument("--aoi", required=True, help="AOI polygon file")
    st.add_argument("--out", required=True, help="output GeoJSON")
    st.set_defaults(func=cmd_structures)

    v = sub.add_parser("validate", help="compare a CHM with reference canopy height products")
    v.add_argument("--build", required=True, help="output folder of `chm build`")
    v.add_argument("--aoi", required=True, help="AOI polygon file")
    v.add_argument(
        "--refs",
        default="meta_v2,eth",
        help="comma separated: neon_<year>, meta_v2, meta_v1, eth (default meta_v2,eth)",
    )
    v.add_argument("--neon-site", help="NEON site code for neon_<year> references, e.g. SCBI")
    v.add_argument("--n", type=int, default=5000, help="random 1 m cells to sample")
    v.add_argument("--n10", type=int, default=2000, help="random 10 m blocks to sample")
    v.add_argument("--seed", type=int, default=42)
    v.set_defaults(func=cmd_validate)

    f = sub.add_parser("figures", help="make README figures from a build (and its validation)")
    f.add_argument("--build", required=True, help="output folder of `chm build`")
    f.add_argument("--aoi", required=True, help="AOI polygon file")
    f.add_argument("--out", default="docs/figures", help="folder for PNGs")
    f.add_argument("--title", default="Canopy height model", help="map title")
    f.set_defaults(func=cmd_figures)

    t = sub.add_parser("trees", help="tree tops (local maxima) and crown outlines")
    t.add_argument("--build", required=True, help="output folder of `chm build`")
    t.add_argument("--min-height", type=float, default=5.0, help="shortest tree top (m)")
    t.add_argument(
        "--forest",
        choices=["deciduous", "conifer"],
        default="deciduous",
        help="crown width allometry (Popescu and Wynne 2004)",
    )
    t.add_argument(
        "--window-scale",
        type=float,
        default=0.5,
        help="search window as a share of predicted crown width",
    )
    t.add_argument(
        "--crown-fraction",
        type=float,
        default=0.5,
        help="crown cells must be at least this share of the top's height",
    )
    t.set_defaults(func=cmd_trees)

    c = sub.add_parser("change", help="canopy height change between two builds")
    c.add_argument("--before", required=True, help="earlier build folder")
    c.add_argument("--after", required=True, help="later build folder")
    c.add_argument("--out", required=True, help="output folder")
    c.add_argument(
        "--res", type=float, default=5.0, help="comparison cell size in meters (default 5)"
    )
    c.add_argument("--loss", type=float, default=5.0, help="drop in meters that counts as loss")
    c.add_argument("--gain", type=float, default=5.0, help="rise in meters that counts as gain")
    c.add_argument(
        "--min-patch",
        type=float,
        default=200.0,
        help="smallest change patch to keep, in square meters (minimum mapping unit)",
    )
    c.set_defaults(func=cmd_change)

    sc = sub.add_parser("stac", help="write a STAC collection describing build outputs")
    sc.add_argument(
        "--item", action="append", required=True, help="ITEM_ID=BUILD_FOLDER (repeatable)"
    )
    sc.add_argument("--out", default="outputs/stac", help="catalog folder")
    sc.add_argument("--id", default="chm-3dep", help="collection id")
    sc.add_argument("--description", default="Canopy height models from USGS 3DEP lidar.")
    sc.set_defaults(func=cmd_stac)

    w = sub.add_parser("web", help="export small Web Mercator COGs for the static map")
    w.add_argument("--build", required=True, help="output folder of `chm build`")
    w.add_argument("--aoi", required=True, help="AOI polygon file")
    w.add_argument("--change", help="output folder of `chm change` (optional)")
    w.add_argument("--out", default="docs/data", help="folder served with the web map")
    w.add_argument("--res", type=float, default=1.25, help="cell size in EPSG:3857 units")
    w.set_defaults(func=cmd_web)

    b = sub.add_parser("build", help="build a CHM and structure products for an AOI")
    b.add_argument("--aoi", required=True, help="AOI polygon file")
    b.add_argument("--res", type=float, default=1.0, help="cell size in meters (default 1)")
    b.add_argument("--out", help="output folder (default outputs/<aoi>_<year>)")
    b.add_argument("--source", help="EPT dataset name, ept.json URL, or local LAS/LAZ/COPC file")
    b.add_argument("--year", type=int, help="pick the EPT dataset from this year")
    b.add_argument("--tile-size", type=float, default=1000.0, help="tile edge in meters")
    b.add_argument("--buffer", type=float, default=20.0, help="tile overlap in meters")
    b.add_argument(
        "--hag",
        choices=["delaunay", "nn"],
        default="delaunay",
        help="height above ground method (default delaunay)",
    )
    b.add_argument("--max-height", type=float, default=60.0, help="drop points taller than this")
    b.add_argument("--keep-outliers", action="store_true", help="skip the outlier filter")
    b.add_argument(
        "--ept-resolution",
        type=float,
        help="thin EPT reads to this point spacing in meters (smaller download)",
    )
    b.add_argument(
        "--pit-threshold",
        type=float,
        default=2.0,
        help="meters below the local median that count as a pit",
    )
    b.add_argument(
        "--cover-threshold", type=float, default=2.0, help="height in meters that counts as canopy"
    )
    b.add_argument(
        "--breaks",
        type=_breaks,
        default=DEFAULT_BREAKS,
        help="height class breaks, comma separated (default 2,5,15,25,35)",
    )
    b.add_argument("--grid-size", type=float, default=100.0, help="summary grid cell in meters")
    b.add_argument("--units", help="polygons to summarize (management units)")
    b.add_argument("--unit-id", help="ID column in --units")
    b.add_argument(
        "--exclude",
        action="append",
        help="polygons that are not vegetation, set to 0 m (repeatable)",
    )
    b.add_argument("--workers", type=int, default=4, help="parallel tiles")
    b.add_argument("--download-workers", type=int, default=4, help="parallel EPT downloads")
    b.add_argument(
        "--max-download-gb",
        type=float,
        default=2.0,
        help="stop before downloads larger than this (default 2)",
    )
    b.add_argument("--yes", action="store_true", help="go ahead even above the download limit")
    b.add_argument("--keep-tiles", action="store_true", help="keep per-tile rasters")
    b.set_defaults(func=cmd_build)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
