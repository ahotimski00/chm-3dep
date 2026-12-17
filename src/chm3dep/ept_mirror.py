"""Copy the part of a remote EPT dataset that covers an AOI to a local folder.

An Entwine Point Tile (EPT) dataset is an octree: the root cube (`ept.json` bounds) is split
into 8 children, each child into 8 more, and so on. Every node is one LAZ file under
`ept-data/` named depth-x-y-z, and `ept-hierarchy/` JSON files list which nodes exist and how
many points each holds (-1 means "see the next hierarchy file"). Only nodes whose cube overlaps
the AOI are needed, at every depth.

PDAL's `readers.ept` can stream those nodes itself, but it does not retry failed requests, and
one dropped connection aborts the read. This module downloads the same nodes with retries and
resumable writes, then PDAL reads the local copy with the same `readers.ept` stage.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep
from urllib3.util.retry import Retry

from .geo import Bounds

log = logging.getLogger(__name__)

Key = tuple[int, int, int, int]  # depth, x, y, z
# Measured on VA_NShenandoah_1_2020 (QL2): 1.00 GB for 165.7 million points in LAZ nodes.
BYTES_PER_POINT = 6.0


class MirrorTooLarge(RuntimeError):
    """The nodes under the AOI add up to more than the allowed download."""


def _session(pool: int) -> requests.Session:
    s = requests.Session()
    retry = Retry(
        total=10,
        connect=10,
        read=10,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool, pool_maxsize=pool)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers["User-Agent"] = "chm3dep"
    return s


def node_bounds(key: Key, cube: tuple[float, ...]) -> Bounds:
    """2D bounds of an octree node, given the root cube (xmin, ymin, zmin, xmax, ymax, zmax)."""
    d, x, y, _ = key
    size_x = (cube[3] - cube[0]) / 2**d
    size_y = (cube[4] - cube[1]) / 2**d
    return (
        cube[0] + x * size_x,
        cube[1] + y * size_y,
        cube[0] + (x + 1) * size_x,
        cube[1] + (y + 1) * size_y,
    )


def _overlaps(a: Bounds, b: Bounds) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def node_overlaps(key: Key, cube: tuple[float, ...], bounds: Bounds, shape: object = None) -> bool:
    """Whether a node's square overlaps the AOI bounds and, if given, the (prepared) AOI shape."""
    nb = node_bounds(key, cube)
    if not _overlaps(nb, bounds):
        return False
    return shape is None or bool(shape.intersects(box(*nb)))  # type: ignore[attr-defined]


def parse_key(text: str) -> Key:
    d, x, y, z = (int(v) for v in text.split("-"))
    return d, x, y, z


@dataclass
class MirrorResult:
    ept_json: Path
    nodes: int
    points: int
    bytes_downloaded: int
    bytes_total: int
    est_bytes: float = 0.0


def _get(session: requests.Session, url: str, attempts: int = 8) -> bytes:
    """GET with retries, also retrying responses cut short by a dropped connection."""
    for attempt in range(1, attempts + 1):
        try:
            r = session.get(url, timeout=(15, 120))
            r.raise_for_status()
            expected = r.headers.get("Content-Length")
            if expected is not None and int(expected) != len(r.content):
                raise OSError(f"short read {len(r.content)} of {expected} bytes")
            return r.content
        except (requests.RequestException, OSError) as e:
            if attempt == attempts:
                raise
            log.debug("retry %d for %s: %s", attempt, url, e)
            time.sleep(min(30, 2 * attempt))
    raise AssertionError("unreachable")


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.rename(path)


def mirror(
    url: str,
    bounds: Bounds,
    dest: Path,
    workers: int = 4,
    max_bytes: float | None = None,
    polygon: BaseGeometry | None = None,
    dry_run: bool = False,
) -> MirrorResult:
    """Mirror every EPT node overlapping the AOI (in the dataset's CRS) into `dest`.

    Nodes are kept when their square overlaps `bounds`, or, when `polygon` is given, the
    polygon itself, which matters for long thin AOIs such as a power line corridor whose
    bounding box is mostly empty. The hierarchy files (a few KB each) list every node's point
    count, so the download size is known before any point data moves; `max_bytes` stops the
    mirror there if it is too big, and `dry_run` stops it there in any case. Whole nodes are
    copied, including the parts of coarse nodes that reach past the AOI.

    The original hierarchy files are kept in `ept-hierarchy-raw/`; `ept-hierarchy/` gets copies
    trimmed to the kept nodes, so PDAL's reader never asks for a node that was not copied.
    """
    base = url.rsplit("/", 1)[0]
    session = _session(workers)
    dest.mkdir(parents=True, exist_ok=True)
    ept_path = dest / "ept.json"
    if not ept_path.exists():
        _write_atomic(ept_path, _get(session, url))
    meta = json.loads(ept_path.read_text())
    cube = tuple(float(v) for v in meta["bounds"])
    ext = {"laszip": "laz", "binary": "bin", "zstandard": "zst"}[meta.get("dataType", "laszip")]

    shape = prep(polygon) if polygon is not None else None

    def keep(key: Key) -> bool:
        return node_overlaps(key, cube, bounds, shape)

    # Walk the hierarchy, keeping overlapping nodes and fetching sub-hierarchies as needed.
    wanted: dict[Key, int] = {}
    pending = ["0-0-0-0"]
    while pending:
        name = pending.pop()
        raw_path = dest / "ept-hierarchy-raw" / f"{name}.json"
        if not raw_path.exists():
            _write_atomic(raw_path, _get(session, f"{base}/ept-hierarchy/{name}.json"))
        kept: dict[str, int] = {}
        for k, count in json.loads(raw_path.read_text()).items():
            key = parse_key(k)
            if not keep(key):
                continue
            kept[k] = count
            if count == -1:
                pending.append(k)
            elif count > 0:
                wanted[key] = int(count)
        _write_atomic(dest / "ept-hierarchy" / f"{name}.json", json.dumps(kept).encode())

    def fetch(key: Key) -> int:
        name = "-".join(str(v) for v in key)
        path = dest / "ept-data" / f"{name}.{ext}"
        if path.exists():
            return 0
        data = _get(session, f"{base}/ept-data/{name}.{ext}")
        _write_atomic(path, data)
        return len(data)

    keys = sorted(wanted)
    est = sum(wanted.values()) * BYTES_PER_POINT
    if dry_run:
        return MirrorResult(ept_path, len(keys), sum(wanted.values()), 0, 0, est)
    if max_bytes is not None and est > max_bytes:
        raise MirrorTooLarge(
            f"{len(keys)} EPT nodes, about {est / 1e9:.1f} GB, are needed for this AOI "
            f"(limit {max_bytes / 1e9:.1f} GB)."
        )
    log.info(
        "EPT mirror: %d nodes (%s points) overlap the AOI", len(keys), f"{sum(wanted.values()):,}"
    )
    downloaded = 0
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n in pool.map(fetch, keys):
            downloaded += n
            done += 1
            if done % 100 == 0 or done == len(keys):
                log.info(
                    "  %d/%d nodes, %.0f MB downloaded this run", done, len(keys), downloaded / 1e6
                )
    total = sum((dest / "ept-data" / f"{'-'.join(map(str, k))}.{ext}").stat().st_size for k in keys)
    return MirrorResult(ept_path, len(keys), sum(wanted.values()), downloaded, total, est)
