"""Command line interface: `chm sources`, `chm build`, and analysis commands."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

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
