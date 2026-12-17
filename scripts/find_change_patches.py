"""List the largest canopy loss and gain patches in a change map, with their centers in lon/lat.

Usage: python scripts/find_change_patches.py [outputs/change_2011_2020] [--top 3]
Useful for picking views to check against aerial photos.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from scipy import ndimage

CLASSES = {2: "canopy loss", 3: "new canopy", 4: "growth"}


def largest_patches(path: Path, top: int) -> list[tuple[str, float, float, float]]:
    """(class name, area in ha, lon, lat) for the biggest patches of each change class."""
    with rasterio.open(path) as src:
        cls = src.read(1)
        tf, crs = src.transform, src.crs
    to_ll = Transformer.from_crs(crs, 4326, always_xy=True)
    cell_ha = abs(tf.a * tf.e) / 1e4
    rows = []
    for code, name in CLASSES.items():
        labels, n = ndimage.label(cls == code, structure=np.ones((3, 3)))
        if n == 0:
            continue
        sizes = np.bincount(labels.ravel())[1:]
        for idx in np.argsort(sizes)[::-1][:top]:
            r, c = ndimage.center_of_mass(labels == idx + 1)
            x, y = tf * (c + 0.5, r + 0.5)
            lon, lat = to_ll.transform(x, y)
            rows.append((name, float(sizes[idx] * cell_ha), lon, lat))
    return rows


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("change_dir", nargs="?", default="outputs/change_2011_2020")
    p.add_argument("--top", type=int, default=3)
    a = p.parse_args()
    for name, ha, lon, lat in largest_patches(Path(a.change_dir) / "change_class.tif", a.top):
        print(f"{name:<12} {ha:5.2f} ha  lon {lon:.5f}  lat {lat:.5f}")


if __name__ == "__main__":
    main()
