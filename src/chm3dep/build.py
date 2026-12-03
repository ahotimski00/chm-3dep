"""Build a canopy height model for an AOI.

Steps: pick a 3DEP source -> split the AOI into tiles -> run the PDAL pipeline per tile
(in parallel) -> mosaic -> fill empty cells and pits -> write COGs and derived products.
"""

from __future__ import annotations

import json
import logging
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import geopandas as gpd
import numpy as np
import pdal
import rasterio
from affine import Affine
from rasterio.features import rasterize
from rasterio.merge import merge

from . import __version__
from .geo import (
    WGS84,
    Bounds,
    Tile,
    aoi_in,
    load_aoi,
    local_epsg,
    make_tiles,
    snap_bounds,
    transform_bounds,
)
from .pipeline import NODATA, PointOptions, reader_stage, tile_pipeline, to_json
from .products import (
    CLASS_NODATA,
    DEFAULT_BREAKS,
    canopy_cover,
    class_colormap,
    class_labels,
    grid_units,
    height_classes,
    overall_summary,
    zonal_summary,
)
from .raster import fill_gaps, fill_pits, mask_outside, write_cog
from .sources import (
    EptSource,
    find_sources,
    load_ept_index,
    match_workunit,
    pick_source,
    wesm_workunits,
    year_from_name,
)

log = logging.getLogger(__name__)


class DownloadTooLarge(RuntimeError):
    """The estimated download is over the limit and the user has not confirmed it."""


@dataclass
class BuildConfig:
    aoi: Path
    out_dir: Path | None = None
    res: float = 1.0
    source: str | None = None  # EPT dataset name, URL to an ept.json, or a local LAS/LAZ/COPC file
    year: int | None = None
    tile_size: float = 1000.0
    buffer: float = 20.0  # meters of extra points around each tile for ground interpolation
    points: PointOptions = field(default_factory=PointOptions)
    workers: int = 4
    max_download_gb: float = 2.0
    assume_yes: bool = False
    gap_distance: float = 3.0  # fill empty CHM cells up to this many cells from data
    pit_threshold: float = 2.0
    cover_threshold: float = 2.0
    breaks: tuple[float, ...] = DEFAULT_BREAKS
    grid_size: float = 100.0  # summary grid cell size in meters (100 m = 1 ha)
    units: Path | None = None  # optional polygons (management units) to summarize
    unit_id: str | None = None
    exclude: tuple[Path, ...] = ()  # polygons that are not vegetation (buildings, towers)
    exclude_buffer: float = 1.0  # meters added around excluded polygons (roof overhangs)
    cache_dir: Path = Path("data")
    keep_tiles: bool = False


@dataclass(frozen=True)
class ResolvedSource:
    name: str
    location: str  # URL or file path given to the PDAL reader
    native_epsg: int | None  # CRS for reader bounds (EPT and COPC); None reads whole files
    est_bytes: int
    year: int | None
    ept: EptSource | None = None
    workunit: dict[str, object] | None = None


@dataclass
class BuildResult:
    out_dir: Path
    files: dict[str, Path]
    summary: dict[str, object]


def ept_epsg(url: str) -> int:
    """Horizontal EPSG code of an EPT dataset, from its ept.json."""
    with urllib.request.urlopen(url, timeout=60) as r:
        srs = json.load(r).get("srs", {})
    if srs.get("authority", "").upper() == "EPSG" and srs.get("horizontal"):
        return int(srs["horizontal"])
    raise ValueError(f"Cannot tell the CRS of {url}")


def resolve_source(cfg: BuildConfig, aoi_wgs84: object, search_wgs84: object) -> ResolvedSource:
    s = cfg.source
    if s and Path(s).exists():  # local file: read whole, cropped after reprojection
        path = Path(s)
        return ResolvedSource(
            path.stem, str(path), None, path.stat().st_size, year_from_name(path.stem)
        )
    if s and s.startswith("http"):
        name = s.rstrip("/").split("/")[-2] if s.endswith("ept.json") else s.split("/")[-1]
        return ResolvedSource(
            name, s, ept_epsg(s) if s.endswith("ept.json") else None, 0, year_from_name(name)
        )
    index = load_ept_index(cfg.cache_dir)
    found = find_sources(search_wgs84, index)  # type: ignore[arg-type]
    for f in found:
        log.info(
            "  available: %-40s year %s, %.0f%% of AOI, ~%.1f pts/m2, ~%.2f GB",
            f.name,
            f.year,
            100 * f.coverage,
            f.density,
            f.est_bytes / 1e9,
        )
    ept = pick_source(found, name=s, year=cfg.year)
    try:
        workunit = match_workunit(ept.name, wesm_workunits(aoi_wgs84))  # type: ignore[arg-type]
    except OSError as e:  # WESM is metadata only; carry on without it
        log.warning("Could not reach USGS WESM for acquisition dates: %s", e)
        workunit = None
    return ResolvedSource(
        ept.name, ept.url, ept_epsg(ept.url), ept.est_bytes, ept.year, ept, workunit
    )


@dataclass(frozen=True)
class TileJob:
    tile: Tile
    location: str
    native_epsg: int | None
    out_epsg: int
    buffer: float
    res: float
    opts: PointOptions
    tile_dir: str


@dataclass(frozen=True)
class TileResult:
    name: str
    chm: str
    dtm: str
    points: int
    seconds: float


def run_tile(job: TileJob) -> TileResult:
    """Run the PDAL pipeline for one tile, reusing earlier outputs when they exist.

    Rasters are written under temporary names and renamed at the end, so an interrupted run
    never leaves a half-written tile that a rerun would mistake for a finished one.
    """
    t = job.tile
    chm = f"{job.tile_dir}/{t.name}_chm.tif"
    dtm = f"{job.tile_dir}/{t.name}_dtm.tif"
    if Path(chm).exists() and Path(dtm).exists():
        return TileResult(t.name, chm, dtm, -1, 0.0)
    crop = t.buffered(job.buffer)
    read_bounds: Bounds | None = None
    if job.native_epsg:
        # A few extra meters so reprojection rounding never trims the crop window.
        pad = (crop[0] - 5, crop[1] - 5, crop[2] + 5, crop[3] + 5)
        read_bounds = transform_bounds(pad, job.out_epsg, job.native_epsg)
    tmp_chm, tmp_dtm = chm + ".part.tif", dtm + ".part.tif"
    stages = tile_pipeline(
        job.location,
        job.out_epsg,
        crop,
        t.bounds,
        job.res,
        tmp_chm,
        tmp_dtm,
        job.opts,
        read_bounds,
    )
    start = time.time()
    n = pdal.Pipeline(to_json(stages)).execute()
    Path(tmp_dtm).rename(dtm)
    Path(tmp_chm).rename(chm)
    return TileResult(t.name, chm, dtm, int(n), time.time() - start)


def _job_to_json(job: TileJob) -> str:
    return json.dumps(asdict(job))


def _job_from_json(text: str) -> TileJob:
    d = json.loads(text)
    t = d.pop("tile")
    tile = Tile(t["col"], t["row"], tuple(t["bounds"]))
    return TileJob(tile=tile, opts=PointOptions(**d.pop("opts")), **d)


def _pdal_exe() -> str:
    exe = Path(sys.executable).parent / "pdal"
    return str(exe) if exe.exists() else (shutil.which("pdal") or "pdal")


def fetch_tile(job: TileJob, cache_dir: Path, attempts: int = 6) -> Path:
    """Download one buffered tile of points from an EPT/COPC source into a local LAZ file.

    Runs in its own `pdal` process with retries, and writes under a temporary name, so a dropped
    connection costs one retry, not the build. Later runs reuse the cached file.
    """
    assert job.native_epsg, "fetch_tile needs a source CRS"
    out = cache_dir / f"{job.tile.name}_r{job.res:g}_b{job.buffer:g}.laz"
    if out.exists():
        return out
    cache_dir.mkdir(parents=True, exist_ok=True)
    crop = job.tile.buffered(job.buffer)
    pad = (crop[0] - 5, crop[1] - 5, crop[2] + 5, crop[3] + 5)
    read_bounds = transform_bounds(pad, job.out_epsg, job.native_epsg)
    part = out.with_name(out.stem + ".part.laz")
    stages = [
        reader_stage(job.location, read_bounds, job.opts.ept_resolution, job.opts.ept_requests),
        {
            "type": "writers.las",
            "filename": str(part),
            "compression": True,
            "minor_version": 4,
            "dataformat_id": 6,
            "a_srs": f"EPSG:{job.native_epsg}",
        },
    ]
    for attempt in range(1, attempts + 1):
        proc = subprocess.run(
            [_pdal_exe(), "pipeline", "--stdin"],
            input=to_json(stages),
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and part.exists():
            part.rename(out)
            return out
        err = (proc.stderr or "").strip().splitlines()
        log.warning(
            "  download of tile %s failed (attempt %d/%d): %s",
            job.tile.name,
            attempt,
            attempts,
            err[-1][:200] if err else proc.returncode,
        )
        time.sleep(5 * attempt)
    raise RuntimeError(f"Could not download tile {job.tile.name} after {attempts} attempts")


def run_tile_isolated(job: TileJob, attempts: int = 4) -> TileResult:
    """Run one tile in its own Python process, retrying on failure.

    PDAL's EPT reader can abort the whole process (not raise) when an HTTP request fails, so
    each tile gets a separate process that can die without taking the build down.
    """
    for attempt in range(1, attempts + 1):
        proc = subprocess.run(
            [sys.executable, "-m", "chm3dep.build"],
            input=_job_to_json(job),
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return TileResult(**json.loads(proc.stdout.strip().splitlines()[-1]))
        err = (proc.stderr or "").strip().splitlines()
        log.warning(
            "  tile %s failed (attempt %d/%d): %s",
            job.tile.name,
            attempt,
            attempts,
            err[-1] if err else proc.returncode,
        )
        time.sleep(5 * attempt)  # transient network errors are the usual cause
    raise RuntimeError(f"Tile {job.tile.name} failed {attempts} times")


def _mosaic(paths: list[str], band: int, bounds: Bounds, res: float) -> tuple[np.ndarray, Affine]:
    arr, transform = merge(paths, bounds=bounds, res=res, indexes=[band], nodata=NODATA)
    out = arr[0].astype("float32")
    out[out == NODATA] = np.nan
    return out, transform


def build(cfg: BuildConfig) -> BuildResult:
    t0 = time.time()
    aoi = load_aoi(cfg.aoi)
    epsg = local_epsg(aoi)
    aoi_utm = aoi_in(aoi, epsg)
    aoi_wgs = aoi_in(aoi, WGS84)
    search_wgs = gpd.GeoSeries([aoi_utm.buffer(cfg.buffer)], crs=epsg).to_crs(WGS84).iloc[0]
    log.info("AOI %s: %.1f ha, processing in EPSG:%d", cfg.aoi, aoi_utm.area / 1e4, epsg)

    src = resolve_source(cfg, aoi_wgs, search_wgs)
    log.info(
        "Source: %s (%s), estimated download %.2f GB", src.name, src.location, src.est_bytes / 1e9
    )
    if src.est_bytes > cfg.max_download_gb * 1e9 and not cfg.assume_yes:
        raise DownloadTooLarge(
            f"{src.name} is about {src.est_bytes / 1e9:.1f} GB for this AOI, over the "
            f"{cfg.max_download_gb:g} GB limit. Use a smaller AOI, thin with --ept-resolution, "
            "or pass --yes to go ahead."
        )

    out_dir = cfg.out_dir or Path("outputs") / f"{Path(cfg.aoi).stem}_{src.year or src.name}"
    tile_dir = out_dir / "tiles"
    tile_dir.mkdir(parents=True, exist_ok=True)
    tiles = make_tiles(aoi_utm, cfg.tile_size, cfg.res)
    jobs = [
        TileJob(
            t, src.location, src.native_epsg, epsg, cfg.buffer, cfg.res, cfg.points, str(tile_dir)
        )
        for t in tiles
    ]
    if src.native_epsg:
        # Phase 1: download each tile's points to a local cache, one tile at a time. Streaming
        # many tiles in parallel straight into PDAL failed on ordinary home connections.
        cache = cfg.cache_dir / "points" / src.name / Path(cfg.aoi).stem
        total = 0
        for i, job in enumerate(jobs, start=1):
            path = fetch_tile(job, cache)
            total += path.stat().st_size
            log.info(
                "  points for tile %s: %.0f MB (%d/%d)",
                job.tile.name,
                path.stat().st_size / 1e6,
                i,
                len(jobs),
            )
            jobs[i - 1] = replace(job, location=str(path), native_epsg=None)
        log.info("Downloaded or reused %.2f GB of points in %s", total / 1e9, cache)
    # Phase 2: process tiles from local files, in parallel.
    log.info("Processing %d tiles of %g m with %d workers", len(jobs), cfg.tile_size, cfg.workers)
    results: list[TileResult] = []

    def report(r: TileResult) -> None:
        results.append(r)
        log.info(
            "  tile %s: %s points in %.0f s (%d/%d)",
            r.name,
            "cached" if r.points < 0 else f"{r.points:,}",
            r.seconds,
            len(results),
            len(jobs),
        )

    if cfg.workers > 1 and len(jobs) > 1:
        with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            futures = [pool.submit(run_tile_isolated, job) for job in jobs]
            for fut in as_completed(futures):
                report(fut.result())
    else:
        for job in jobs:
            report(run_tile(job))
    results.sort(key=lambda r: r.name)

    grid = snap_bounds(aoi_utm.bounds, cfg.res)
    chm_paths = [r.chm for r in results]
    dtm_paths = [r.dtm for r in results]
    chm_raw, transform = _mosaic(chm_paths, 1, grid, cfg.res)
    counts, _ = _mosaic(chm_paths, 2, grid, cfg.res)
    dtm_raw, _ = _mosaic(dtm_paths, 1, grid, cfg.res)
    ground, _ = _mosaic(dtm_paths, 2, grid, cfg.res)
    cell_area = cfg.res * cfg.res
    inside = np.isfinite(mask_outside(np.zeros_like(chm_raw), transform, aoi_utm))

    chm_raw = np.where(inside, chm_raw, np.nan)
    empty_pct = 100 * float(np.mean(~np.isfinite(chm_raw[inside])))
    chm, n_pits = fill_pits(fill_gaps(chm_raw, cfg.gap_distance), cfg.pit_threshold)
    chm = np.where(inside, np.clip(chm, 0, cfg.points.max_height), np.nan)
    excluded = np.zeros(chm.shape, dtype=bool)
    if cfg.exclude:
        shapes = gpd.pd.concat([gpd.read_file(p).to_crs(epsg) for p in cfg.exclude])
        excluded = (
            rasterize(
                [(g, 1) for g in shapes.geometry.buffer(cfg.exclude_buffer) if not g.is_empty],
                out_shape=chm.shape,
                transform=transform,
                fill=0,
                all_touched=True,
                dtype="uint8",
            ).astype(bool)
            & inside
        )
        chm[excluded] = 0.0  # structures are not canopy
        log.info("Set %d cells under %d excluded structures to 0 m", excluded.sum(), len(shapes))
    dtm = np.where(inside, fill_gaps(dtm_raw, 25), np.nan)
    density = np.where(inside, np.nan_to_num(counts) / cell_area, np.nan)
    ground_density = np.where(inside, np.nan_to_num(ground) / cell_area, np.nan)

    acq = src.workunit or {}
    tags = {
        "SOURCE": src.name,
        "SOURCE_URL": src.location,
        "ACQUISITION_START": str(acq.get("collect_start", "")),
        "ACQUISITION_END": str(acq.get("collect_end", "")),
        "QUALITY_LEVEL": str(acq.get("ql", "")),
        "SOFTWARE": f"chm3dep {__version__}, PDAL {pdal.__version__}",
    }
    files: dict[str, Path] = {}
    crs = rasterio.crs.CRS.from_epsg(epsg)
    files["chm"] = write_cog(
        out_dir / "chm.tif",
        chm,
        transform,
        crs,
        descriptions=["canopy height above ground (m)"],
        tags=tags,
    )
    files["chm_unfilled"] = write_cog(
        out_dir / "chm_unfilled.tif",
        chm_raw,
        transform,
        crs,
        descriptions=["max height above ground per cell before gap and pit filling (m)"],
        tags=tags,
    )
    files["dtm"] = write_cog(
        out_dir / "dtm.tif",
        dtm,
        transform,
        crs,
        descriptions=["ground elevation (m, source vertical datum)"],
        tags=tags,
        resampling="bilinear",
    )
    files["density"] = write_cog(
        out_dir / "density.tif",
        [density, ground_density],
        transform,
        crs,
        descriptions=["all points per m2", "ground points per m2"],
        tags=tags,
    )

    classes = height_classes(chm, cfg.breaks)
    files["height_classes"] = write_cog(
        out_dir / "height_classes.tif",
        classes,
        transform,
        crs,
        dtype="uint8",
        nodata=CLASS_NODATA,
        resampling="mode",
        colormap=class_colormap(cfg.breaks),
        tags={**tags, "CLASSES": json.dumps(class_labels(cfg.breaks))},
    )
    factor = max(1, round(10 / cfg.res))
    cover, cover_tf = canopy_cover(chm, transform, cfg.cover_threshold, factor)
    files["canopy_cover"] = write_cog(
        out_dir / f"canopy_cover_{factor * cfg.res:g}m.tif",
        100 * cover,
        cover_tf,
        crs,
        descriptions=[f"canopy cover: percent of cells taller than {cfg.cover_threshold:g} m"],
        tags=tags,
    )

    grid_gdf = grid_units(aoi_utm, crs, cfg.grid_size)
    grid_stats = zonal_summary(chm, transform, grid_gdf, "unit_id", cfg.cover_threshold, cfg.breaks)
    files["summary_grid"] = out_dir / "summary_grid.gpkg"
    grid_stats.to_file(files["summary_grid"], layer=f"grid_{cfg.grid_size:g}m", driver="GPKG")
    grid_stats.drop(columns="geometry").to_csv(out_dir / "summary_grid.csv", index=False)
    if cfg.units:
        units = gpd.read_file(cfg.units).to_crs(epsg)
        id_col = cfg.unit_id or units.columns[0]
        unit_stats = zonal_summary(chm, transform, units, id_col, cfg.cover_threshold, cfg.breaks)
        files["summary_units"] = out_dir / "summary_units.gpkg"
        unit_stats.to_file(files["summary_units"], driver="GPKG")

    summary: dict[str, object] = {
        "aoi": str(cfg.aoi),
        "crs": f"EPSG:{epsg}",
        "resolution_m": cfg.res,
        "source": {
            "name": src.name,
            "location": src.location,
            "year": src.year,
            "wesm": src.workunit,
            "estimated_download_gb": round(src.est_bytes / 1e9, 3),
        },
        "stats": overall_summary(chm, cfg.res, cfg.cover_threshold, cfg.breaks),
        "diagnostics": {
            "tiles": len(results),
            "points_used": int(np.nansum(counts[inside])),
            "mean_point_density_per_m2": round(float(np.nanmean(density)), 2),
            "mean_ground_density_per_m2": round(float(np.nanmean(ground_density)), 2),
            "empty_cells_before_fill_pct": round(empty_pct, 2),
            "empty_cells_after_fill_pct": round(100 * float(np.mean(~np.isfinite(chm[inside]))), 3),
            "pits_filled": n_pits,
            "excluded_structure_cells": int(excluded.sum()),
            "runtime_s": round(time.time() - t0, 1),
        },
        "parameters": {
            k: v
            for k, v in asdict(cfg).items()
            if k not in ("aoi", "out_dir", "cache_dir", "units", "exclude")
        },
        "exclude": [str(p) for p in cfg.exclude],
        "software": {
            "chm3dep": __version__,
            "pdal": pdal.__version__,
            "gdal": rasterio.__gdal_version__,
            "python": platform.python_version(),
        },
    }
    files["summary"] = out_dir / "summary.json"
    files["summary"].write_text(json.dumps(summary, indent=2, default=str))
    if not cfg.keep_tiles:
        for p in tile_dir.glob("*.tif"):
            p.unlink()
        tile_dir.rmdir()
    log.info("Done in %.0f s: %s", time.time() - t0, out_dir)
    return BuildResult(out_dir, files, summary)


def _worker_main() -> None:
    """Entry point for `python -m chm3dep.build`: read a TileJob as JSON on stdin, run it."""
    result = run_tile(_job_from_json(sys.stdin.read()))
    print(json.dumps(asdict(result)))


if __name__ == "__main__":
    _worker_main()
