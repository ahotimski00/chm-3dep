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
    url: str, bounds: Bounds, dest: Path, workers: int = 4, max_bytes: float | None = None
) -> MirrorResult:
    """Mirror every EPT node overlapping `bounds` (in the dataset's CRS) into `dest`.

    The hierarchy files (a few KB each) list every node's point count, so the download size is
    known before any point data moves; `max_bytes` stops the mirror there if it is too big.
    Whole nodes are copied, including the parts of coarse nodes that reach past the AOI, so the
    download is larger than the AOI's own share of points.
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

    # Walk the hierarchy, keeping overlapping nodes and fetching sub-hierarchies as needed.
    wanted: dict[Key, int] = {}
    pending = ["0-0-0-0"]
    while pending:
        name = pending.pop()
        hpath = dest / "ept-hierarchy" / f"{name}.json"
        if not hpath.exists():
            _write_atomic(hpath, _get(session, f"{base}/ept-hierarchy/{name}.json"))
        for k, count in json.loads(hpath.read_text()).items():
            key = parse_key(k)
            if not _overlaps(node_bounds(key, cube), bounds):
                continue
            if count == -1:
                pending.append(k)
            elif count > 0:
                wanted[key] = int(count)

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
    return MirrorResult(ept_path, len(keys), sum(wanted.values()), downloaded, total)
