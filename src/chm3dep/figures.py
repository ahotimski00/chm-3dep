"""README figures: CHM map, height histogram, comparison scatter, bias by stratum, difference map.

Colors follow one rule per job: canopy height is magnitude (one green ramp, light to dark),
differences are polarity (blue to red through gray), and references are identities (fixed
categorical order, direct labels, never more than three per panel).
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import geopandas as gpd  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import rasterio  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402

SURFACE = "#fcfcfb"
TEXT = "#0b0b0b"
TEXT_2 = "#52514e"
GRID = "#e4e3df"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]  # categorical slots 1 to 3 (validated all-pairs)
CANOPY = LinearSegmentedColormap.from_list(
    "canopy", ["#f3f6ec", "#cfe3b4", "#93c47d", "#4f9a5a", "#226b3d", "#0b3d23"]
)
BLUES = LinearSegmentedColormap.from_list("blues", ["#cde2fb", "#6da7ec", "#256abf", "#0d366b"])
DIVERGING = LinearSegmentedColormap.from_list(
    "div", ["#1c5cab", "#86b6ef", "#f0efec", "#f19a9a", "#b42a2a"]
)
LABELS = {
    "meta_v2": "Meta/WRI v2",
    "meta_v1": "Meta/WRI v1",
    "eth": "ETH 2020",
}


def _label(ref: str) -> str:
    if ref.startswith("neon_"):
        return f"NEON lidar {ref.split('_')[1]}"
    return LABELS.get(ref, ref)


def _style() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE,
            "savefig.facecolor": SURFACE,
            "axes.edgecolor": GRID,
            "axes.labelcolor": TEXT_2,
            "axes.titlecolor": TEXT,
            "axes.titlesize": 12,
            "axes.titleweight": "semibold",
            "axes.titlelocation": "left",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.color": GRID,
            "grid.linewidth": 0.8,
            "xtick.color": TEXT_2,
            "ytick.color": TEXT_2,
            "font.size": 10,
            "legend.frameon": False,
        }
    )


def _read(path: Path) -> tuple[np.ndarray, rasterio.Affine, object]:
    with rasterio.open(path) as src:
        return src.read(1, masked=True).astype("float32").filled(np.nan), src.transform, src.crs


def chm_map(build_dir: Path, aoi: Path, out: Path, title: str) -> Path:
    _style()
    chm, tf, crs = _read(build_dir / "chm.tif")
    h, w = chm.shape
    extent = (tf.c, tf.c + tf.a * w, tf.f + tf.e * h, tf.f)
    fig, ax = plt.subplots(figsize=(9, 7.2))
    im = ax.imshow(chm, cmap=CANOPY, vmin=0, vmax=45, extent=extent, interpolation="nearest")
    gpd.read_file(aoi).to_crs(crs).boundary.plot(ax=ax, color=TEXT_2, linewidth=0.8)
    ax.set_axis_off()
    ax.set_title(title, pad=10)
    # 1 km scale bar, bottom left
    x0, y0 = extent[0] + 200, extent[2] + 200
    ax.plot([x0, x0 + 1000], [y0, y0], color=TEXT, linewidth=2, solid_capstyle="butt")
    ax.text(x0 + 500, y0 + 80, "1 km", ha="center", va="bottom", color=TEXT, fontsize=9)
    cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02, extend="max")
    cb.set_label("height above ground (m)", color=TEXT_2)
    cb.outline.set_visible(False)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def height_histogram(build_dir: Path, out: Path, threshold: float = 2.0) -> Path:
    """Heights of canopy cells only; the open share is stated, not drawn, so it does not
    flatten the forest's profile."""
    _style()
    chm, tf, _ = _read(build_dir / "chm.tif")
    h = chm[np.isfinite(chm)]
    canopy = h[h > threshold]
    cell_ha = tf.a * tf.a / 1e4
    fig, ax = plt.subplots(figsize=(8, 4))
    bins = np.arange(threshold, 51, 1)
    counts, edges = np.histogram(canopy, bins=bins)
    ax.bar(
        edges[:-1],
        100 * counts / canopy.size,
        width=0.85,
        align="edge",
        color=SERIES[0],
        linewidth=0,
    )
    med, p95 = np.median(canopy), np.percentile(canopy, 95)
    ax.axvline(med, color=TEXT_2, linewidth=1, linestyle=(0, (3, 3)))
    ax.text(
        med + 0.5,
        ax.get_ylim()[1] * 0.97,
        f"median {med:.1f} m",
        color=TEXT_2,
        fontsize=9,
        va="top",
    )
    ax.text(
        0.99,
        0.97,
        f"canopy cover {100 * canopy.size / h.size:.0f}% of {h.size * cell_ha:,.0f} ha\n"
        f"95th percentile {p95:.1f} m\n"
        f"not shown: {100 * (1 - canopy.size / h.size):.0f}% of the area under "
        f"{threshold:g} m\n(fields, lawns, gaps)",
        transform=ax.transAxes,
        ha="right",
        va="top",
        color=TEXT,
        fontsize=9,
    )
    ax.set_xlabel("canopy height (m), 1 m cells taller than 2 m")
    ax.set_ylabel("share of canopy area (%)")
    ax.set_title("Height distribution of the canopy")
    ax.set_xlim(0, 50)
    ax.grid(axis="x", visible=False)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def comparison_scatter(build_dir: Path, out: Path) -> Path:
    """Small multiples, one per reference: 10 m canopy top height, ours vs theirs."""
    _style()
    s10 = pd.read_csv(build_dir / "validation" / "samples_10m.csv")
    refs = list(dict.fromkeys(s10["ref"]))
    fig, axes = plt.subplots(1, len(refs), figsize=(4.2 * len(refs), 4.4), squeeze=False)
    for ax, ref in zip(axes[0], refs, strict=True):
        g = s10[s10["ref"] == ref]
        ax.hexbin(
            g["ours"],
            g["value"],
            gridsize=40,
            extent=(0, 50, 0, 50),
            cmap=BLUES,
            mincnt=1,
            linewidths=0,
            bins="log",  # open fields pile up at 0 m; a log scale keeps the forest visible
        )
        ax.plot([0, 50], [0, 50], color=TEXT_2, linewidth=1, linestyle=(0, (3, 3)))
        d = g["value"] - g["ours"]
        r = np.corrcoef(g["ours"], g["value"])[0, 1]
        ax.text(
            0.03,
            0.97,
            f"bias {d.mean():+.1f} m\nRMSE {np.sqrt((d**2).mean()):.1f} m\nr {r:.2f}, n {len(g):,}",
            transform=ax.transAxes,
            va="top",
            color=TEXT,
            fontsize=9,
        )
        ax.set_xlim(0, 50)
        ax.set_ylim(0, 50)
        ax.set_aspect("equal")
        ax.set_title(_label(ref))
        ax.set_xlabel("3DEP lidar, p95 of 10 m block (m)")
    axes[0][0].set_ylabel("reference (m)")
    fig.suptitle(
        "Canopy top height on random 10 m blocks (dashed line: 1 to 1)",
        x=0.01,
        ha="left",
        color=TEXT_2,
        fontsize=10,
    )
    fig.tight_layout()
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def bias_by_stratum(build_dir: Path, out: Path, scale: str = "10 m p95") -> Path:
    """Dot plot of bias per stratum; one color per reference (at most three)."""
    _style()
    df = pd.read_csv(build_dir / "validation" / "metrics_by_stratum.csv")
    df = df[(df["scale"] == scale) & (df["n"] >= 30)]
    refs = list(dict.fromkeys(df["reference"]))[:3]
    order: list[tuple[str, str]] = []
    for stratum in ("slope_class", "edge_class", "height_class"):
        levels = list(dict.fromkeys(df[df["stratum"] == stratum]["level"]))
        order += [(stratum, lv) for lv in levels]
    y = {k: i for i, k in enumerate(reversed(order))}
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(order) + 1.4))
    ax.axvline(0, color=TEXT_2, linewidth=1)
    offsets = np.linspace(-0.18, 0.18, len(refs)) if len(refs) > 1 else [0.0]
    for color, off, ref in zip(SERIES, offsets, refs, strict=False):
        g = df[df["reference"] == ref]
        ys = [y[(s, lv)] + off for s, lv in zip(g["stratum"], g["level"], strict=True)]
        ax.scatter(
            g["bias"],
            ys,
            s=46,
            color=color,
            edgecolor=SURFACE,
            linewidth=1.5,
            label=_label(ref),
            zorder=3,
        )
    names = {"slope_class": "slope", "edge_class": "canopy", "height_class": "stand height"}
    ax.set_yticks(list(y.values()))
    ax.set_yticklabels([f"{names[s]}: {lv}" for s, lv in y])
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("bias, reference minus 3DEP (m)")
    ax.set_title(f"Where the products disagree ({scale})")
    ax.legend(loc="lower right", fontsize=9)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def difference_map(build_dir: Path, aoi: Path, ref: str, out: Path, limit: float = 15) -> Path:
    _style()
    diff, tf, crs = _read(build_dir / "validation" / f"diff_{ref}_10m.tif")
    h, w = diff.shape
    extent = (tf.c, tf.c + tf.a * w, tf.f + tf.e * h, tf.f)
    fig, ax = plt.subplots(figsize=(9, 7.2))
    im = ax.imshow(
        diff,
        cmap=DIVERGING,
        norm=TwoSlopeNorm(0, -limit, limit),
        extent=extent,
        interpolation="nearest",
    )
    gpd.read_file(aoi).to_crs(crs).boundary.plot(ax=ax, color=TEXT_2, linewidth=0.8)
    ax.set_axis_off()
    ax.set_title(f"{_label(ref)} minus 3DEP lidar, canopy top height per 10 m block", pad=10)
    cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02, extend="both")
    cb.set_label("difference (m): red = reference taller, blue = shorter", color=TEXT_2)
    cb.outline.set_visible(False)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def make_all(build_dir: Path, aoi: Path, out_dir: Path, title: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = [
        chm_map(build_dir, aoi, out_dir / "chm_map.png", title),
        height_histogram(build_dir, out_dir / "height_histogram.png"),
    ]
    vdir = build_dir / "validation"
    if (vdir / "samples_10m.csv").exists():
        files.append(comparison_scatter(build_dir, out_dir / "comparison_scatter.png"))
        files.append(bias_by_stratum(build_dir, out_dir / "bias_by_stratum.png"))
        report = json.loads((vdir / "validation.json").read_text())
        refs = [r["reference"] for r in report["overall"]]
        pick = "meta_v2" if "meta_v2" in refs else (refs[0] if refs else None)
        if pick and (vdir / f"diff_{pick}_10m.tif").exists():
            files.append(difference_map(build_dir, aoi, pick, out_dir / f"diff_{pick}.png"))
    return files


def tree_detail(build_dir: Path, out: Path, x: float, y: float, half: float = 100.0) -> Path:
    """Close-up of the CHM with detected crowns and tree tops around (x, y) in the CHM's CRS."""
    _style()
    from rasterio.windows import from_bounds

    b = (x - half, y - half, x + half, y + half)
    with rasterio.open(build_dir / "chm.tif") as src:
        win = from_bounds(*b, transform=src.transform)
        chm = src.read(1, window=win, masked=True).astype("float32").filled(np.nan)
    tops = gpd.read_file(build_dir / "trees.gpkg", layer="tree_tops", bbox=b)
    crowns = gpd.read_file(build_dir / "trees.gpkg", layer="crowns", bbox=b)
    fig, ax = plt.subplots(figsize=(7, 7))
    ax.imshow(
        chm, cmap=CANOPY, vmin=0, vmax=45, extent=(b[0], b[2], b[1], b[3]), interpolation="nearest"
    )
    crowns.boundary.plot(ax=ax, color=SURFACE, linewidth=0.7)
    ax.scatter(tops.geometry.x, tops.geometry.y, s=10, color=TEXT, linewidths=0)
    ax.set_xlim(b[0], b[2])
    ax.set_ylim(b[1], b[3])
    ax.set_axis_off()
    ax.set_title(f"Tree tops and crowns, {2 * half:.0f} m square ({len(tops)} tops)", pad=8)
    ax.plot([b[0] + 10, b[0] + 60], [b[1] + 10, b[1] + 10], color=TEXT, linewidth=2)
    ax.text(b[0] + 35, b[1] + 13, "50 m", ha="center", va="bottom", fontsize=9, color=TEXT)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def change_map(change_dir: Path, aoi: Path, out: Path, title: str) -> Path:
    """Change classes (loss, new canopy, growth, stable) with a legend."""
    _style()
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Patch

    from .change import CHANGE_CLASSES, CHANGE_COLORS

    with rasterio.open(change_dir / "change_class.tif") as src:
        cls = src.read(1)
        tf, crs = src.transform, src.crs
    h, w = cls.shape
    extent = (tf.c, tf.c + tf.a * w, tf.f + tf.e * h, tf.f)
    colors = [
        (r / 255, g / 255, b / 255, a / 255)
        for r, g, b, a in (CHANGE_COLORS[i] for i in range(len(CHANGE_CLASSES)))
    ]
    fig, ax = plt.subplots(figsize=(9, 7.2))
    ax.imshow(
        cls,
        cmap=ListedColormap(colors),
        vmin=0,
        vmax=len(colors) - 1,
        extent=extent,
        interpolation="nearest",
    )
    gpd.read_file(aoi).to_crs(crs).boundary.plot(ax=ax, color=TEXT_2, linewidth=0.8)
    ax.set_axis_off()
    ax.set_title(title, pad=10)
    summary = json.loads((change_dir / "change.json").read_text())
    labels = {
        2: f"canopy loss, drop over 5 m ({summary['loss_ha']:.0f} ha)",
        3: f"new canopy, rise over 5 m from open ({summary['gain_ha']:.0f} ha)",
        4: f"growth, rise over 5 m in canopy ({summary['growth_ha']:.0f} ha)",
        1: "no change beyond 5 m",
    }
    handles = [Patch(facecolor=colors[k], edgecolor=GRID, label=v) for k, v in labels.items()]
    ax.legend(
        handles=handles,
        loc="lower left",
        fontsize=9,
        frameon=True,
        facecolor=SURFACE,
        edgecolor=GRID,
    )
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


RISK = LinearSegmentedColormap.from_list(  # one hue, light to dark: risk is a magnitude
    "risk", ["#fde3cf", "#f6a46b", "#e3642a", "#b13c0e", "#6e2205"]
)
STRIKE_COLOR = "#6250d6"  # categorical slot 7 (violet): strike cells are an identity


def hillshade(
    dem: np.ndarray, res: float, azimuth: float = 315, altitude: float = 45
) -> np.ndarray:
    """Shaded relief (0 to 1) from an elevation grid with square cells of `res` meters."""
    z = np.where(np.isfinite(dem), dem, np.nanmean(dem))
    dzdy, dzdx = np.gradient(z, res)
    slope = np.arctan(np.hypot(dzdx, dzdy))
    aspect = np.arctan2(-dzdx, dzdy)
    az, alt = np.radians(360 - azimuth + 90), np.radians(altitude)
    shade = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
    return np.clip(shade, 0, 1)


def _strike_layers(
    ax: plt.Axes, shade: np.ndarray, chm: np.ndarray, strike: np.ndarray, extent: tuple
) -> None:
    """Hillshade, canopy and strike cells, with no-data areas left blank."""
    gray = plt.get_cmap("gray").copy()
    gray.set_bad(SURFACE)
    ax.imshow(
        np.ma.masked_invalid(shade),
        cmap=gray,
        vmin=0,
        vmax=1,
        extent=extent,
        interpolation="bilinear",
    )
    ax.imshow(
        np.ma.masked_where(~(chm >= 2), chm),
        cmap=CANOPY,
        vmin=0,
        vmax=45,
        alpha=0.55,
        extent=extent,
        interpolation="nearest",
    )
    one = LinearSegmentedColormap.from_list("strike", [STRIKE_COLOR, STRIKE_COLOR])
    ax.imshow(
        np.ma.masked_where(~strike, strike.astype(float)),
        cmap=one,
        vmin=0,
        vmax=1,
        extent=extent,
        interpolation="nearest",
    )


def strike_map(build_dir: Path, strike_dir: Path, out: Path, title: str, credit: str) -> Path:
    """Segments colored by risk over a hillshade, plus a close-up of the riskiest segment."""
    _style()
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import Normalize
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch, Rectangle
    from rasterio.windows import from_bounds

    segs = gpd.read_parquet(strike_dir / "segments.parquet")
    with rasterio.open(strike_dir / "strike_excess.tif") as src:
        excess = src.read(1, masked=True).filled(np.nan)
        tf, b = src.transform, src.bounds
    layers = {}
    for name in ("dtm", "chm"):
        with rasterio.open(build_dir / f"{name}.tif") as src:
            win = from_bounds(b.left, b.bottom, b.right, b.top, src.transform)
            layers[name] = (
                src.read(1, window=win, boundless=True, masked=True, out_shape=excess.shape)
                .astype("float32")
                .filled(np.nan)
            )
    dtm, chm = layers["dtm"], layers["chm"]
    shade = np.where(np.isfinite(dtm), hillshade(dtm, tf.a), np.nan)
    strike = np.isfinite(excess)
    extent = (b.left, b.right, b.bottom, b.top)
    width, height = b.right - b.left, b.top - b.bottom

    # Main map on the left, a close-up of the riskiest segment on the right.
    aspect = height / width
    fig = plt.figure(figsize=(12, max(5.5, min(10.0, 7.6 * aspect + 1.6))))
    grid = fig.add_gridspec(1, 2, width_ratios=[2.4, 1], wspace=0.06)
    ax = fig.add_subplot(grid[0])
    ins = fig.add_subplot(grid[1])
    _strike_layers(ax, shade, chm, strike, extent)
    norm = Normalize(0, 100)
    unscored = segs[~segs["scored"]]
    if len(unscored):
        unscored.plot(ax=ax, color=TEXT_2, linewidth=1.5, linestyle=(0, (2, 2)))
    scored = segs[segs["scored"]]
    scored.plot(ax=ax, color=SURFACE, linewidth=4.5)  # a halo so colors read over any ground
    scored.plot(ax=ax, column="risk", cmap=RISK, norm=norm, linewidth=2.8)
    ax.set_xlim(b.left, b.right)
    ax.set_ylim(b.bottom, b.top)
    ax.set_axis_off()
    ax.set_title(title, pad=10)
    bar = 500 if width > 1500 else 100
    x0, y0 = b.right - 0.04 * width - bar, b.bottom + 0.04 * height
    ax.plot([x0, x0 + bar], [y0, y0], color=TEXT, linewidth=2, solid_capstyle="butt")
    ax.text(
        x0 + bar / 2,
        y0 + 0.012 * height,
        f"{bar} m",
        ha="center",
        va="bottom",
        fontsize=9,
        color=TEXT,
    )

    # Close-up: strike cells and the tops of strike trees around the riskiest segment.
    ins.set_axis_off()
    if len(scored):
        top = scored.loc[scored["risk"].idxmax()]
        cx, cy = top.geometry.centroid.x, top.geometry.centroid.y
        gb = top.geometry.bounds
        half = max(90.0, 0.65 * max(gb[2] - gb[0], gb[3] - gb[1]))
        ib = (cx - half, cy - half, cx + half, cy + half)
        ax.add_patch(
            Rectangle((ib[0], ib[1]), 2 * half, 2 * half, fill=False, edgecolor=TEXT, linewidth=1.2)
        )
        _strike_layers(ins, shade, chm, strike, extent)
        segs.plot(ax=ins, color=SURFACE, linewidth=3.5)
        segs.plot(ax=ins, column="risk", cmap=RISK, norm=norm, linewidth=2)
        trees_path = strike_dir / "strike_trees.geojson"
        if trees_path.exists():
            trees = gpd.read_file(trees_path).to_crs(segs.crs).cx[ib[0] : ib[2], ib[1] : ib[3]]
            ins.scatter(
                trees.geometry.x, trees.geometry.y, s=10, color=TEXT, linewidths=0, zorder=5
            )
        ins.set_xlim(ib[0], ib[2])
        ins.set_ylim(ib[1], ib[3])
        ins.set_aspect("equal")
        ins.set_axis_on()
        ins.set_xticks([])
        ins.set_yticks([])
        ins.set_xlabel("")
        ins.set_ylabel("")
        ins.grid(False)
        for spine in ins.spines.values():
            spine.set_visible(True)
            spine.set_edgecolor(TEXT)
        ins.set_title(
            f"Close-up (boxed): riskiest segment\nscore {top['risk']:.0f}, "
            f"{int(top['strike_trees'])} strike trees, {2 * half:.0f} m across",
            fontsize=9,
            loc="left",
            fontweight="normal",
        )
        handles = [
            Patch(facecolor=STRIKE_COLOR, label="strike cells: tall enough\nto reach the line"),
            Line2D(
                [], [], marker="o", color=TEXT, linestyle="", markersize=4, label="strike tree tops"
            ),
        ]
        if len(unscored):
            handles.append(
                Line2D(
                    [],
                    [],
                    color=TEXT_2,
                    linestyle=(0, (2, 2)),
                    linewidth=1.5,
                    label="not scored (little lidar)",
                )
            )
        ins.legend(
            handles=handles,
            loc="upper left",
            bbox_to_anchor=(0, -0.04),
            fontsize=8.5,
            frameon=False,
        )

    cb = fig.colorbar(
        ScalarMappable(norm=norm, cmap=RISK),
        ax=ax,
        orientation="horizontal",
        fraction=0.035,
        pad=0.02,
        aspect=40,
    )
    cb.set_label("segment risk score (0 to 100)", color=TEXT_2)
    cb.outline.set_visible(False)
    fig.text(
        0.01,
        0.005,
        f"Lidar: USGS 3DEP. {credit}. Screening only, not validated against outage records.",
        fontsize=7.5,
        color=TEXT_2,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out
