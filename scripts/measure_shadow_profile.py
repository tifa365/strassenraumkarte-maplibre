#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy", "scipy"]
# ///
"""Building-shadow profile: how much darker the ground is at 1..N px from a building wall.

  ./scripts/measure_shadow_profile.py BLOCK [--sources qgis,b,c,d] [--file name=path ...] [--fit]

Walls and ground come from a reference render with the same geometry (the 2024 original tiles
for the QGIS render, the D plate for the MapLibre variants; --mask overrides), never from the
measured image, whose shadow would otherwise select the samples. For each compass side (direction from the nearest building pixel) and distance
the table gives far-ground brightness minus brightness there (0-255 levels) per source.
--fit fits, per source, a shadow model to the NE/SW/side profiles: a Gaussian-blurred
silhouette (sigma, in px and ground metres) shifted NE by an offset, with a gain (QGIS-style
spread: alpha = min(1, gain x blurred)) and an effective opacity on a Multiply of #232323.
--file adds a capture (same block and size) under a name, e.g. --file d2=.cache/compare/d/x.png
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage, optimize, special

ROOT = Path(__file__).resolve().parents[1]
IMG = ROOT / "docs" / "compare" / "img"
DISTANCES = (1, 2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 20)
SHADOW_GREY = 35 / 255  # #232323


def masks(reference: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(buildings, ground) from a reference render that shares the measured image's geometry.

    Buildings are the flat 202 grey (the QGIS project's fill; 194 in QGIS's own render), ground
    the flat 235/237 grey with a tolerance that keeps the reference's own lightly shaded ground.
    The reference is never the image being measured, or its shadow would select the samples.
    """
    flat = (np.abs(reference[..., 0] - reference[..., 1]) < 3) & (np.abs(reference[..., 1] - reference[..., 2]) < 3)
    grey = reference.mean(-1)
    level = max((194, 202), key=lambda v: (flat & (np.abs(grey - v) < 2.5)).sum())
    buildings = ndimage.binary_opening(flat & (np.abs(grey - level) < 2.5), iterations=2)
    ground_level = max((235, 237), key=lambda v: (flat & (np.abs(grey - v) < 1.5)).sum())
    ground = flat & (grey <= ground_level + 3) & (grey >= ground_level - 8) & ~ndimage.binary_dilation(buildings, iterations=1)
    return buildings, ground


def profile(rgb: np.ndarray, reference: np.ndarray, distances: list[int]) -> tuple[dict[str, list[float | None]], float, list[tuple[float, float, float]]]:
    buildings, ground = masks(reference)
    grey = rgb.mean(-1)
    dist, (iy, ix) = ndimage.distance_transform_edt(~buildings, return_indices=True)
    yy, xx = np.indices(buildings.shape)
    dx, dy = xx - ix, yy - iy
    norm = np.hypot(dx, dy)
    norm[norm == 0] = 1
    along = (dx - dy) / (norm * math.sqrt(2))  # +1 towards north-east, -1 towards south-west
    sides = {"NE": along > 0.7, "SW": along < -0.7, "side": np.abs(along) < 0.3, "all": np.ones_like(buildings)}
    far = ground & (dist > 30)
    base = float(grey[far].mean())
    table: dict[str, list[float | None]] = {}
    samples: list[tuple[float, float, float]] = []  # (distance, NE component -1/0/1, darkening) for the fit
    for name, mask in sides.items():
        row: list[float | None] = []
        for d in distances:
            sel = ground & mask & (dist > d - 0.5) & (dist <= d + 0.5)
            if sel.sum() < 80:
                row.append(None)
                continue
            value = base - float(grey[sel].mean())
            row.append(value)
            if name != "all" and d <= 16:
                samples.append((d, {"NE": 1, "SW": -1, "side": 0}[name], value))
        table[name] = row
    return table, base, samples


def model(p: np.ndarray, d: np.ndarray, s: np.ndarray) -> np.ndarray:
    sigma, offset, gain, plateau = p
    blurred = 0.5 * special.erfc((d - s * offset) / (sigma * math.sqrt(2)))
    return plateau * np.clip(gain * blurred, 0, 1)


def fit(samples: list[tuple[float, float, float]], base: float) -> dict[str, float]:
    d = np.array([x[0] for x in samples], float)
    s = np.array([x[1] for x in samples], float)
    y = np.array([x[2] for x in samples], float)
    best = None
    for sigma0 in (1, 2, 4, 8):
        for gain0 in (1, 4, 16):
            r = optimize.least_squares(lambda p: model(p, d, s) - y, [sigma0, 1, gain0, 20], bounds=([0.3, -5, 1, 0.5], [30, 15, 500, 150]))
            if best is None or r.cost < best.cost:
                best = r
    sigma, offset, gain, plateau = best.x
    return {"sigma_px": sigma, "offset_px": offset, "gain": gain, "plateau": plateau,
            "opacity": plateau / (base * (1 - SHADOW_GREY)), "rms": math.sqrt(2 * best.cost / len(y))}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("block")
    parser.add_argument("--sources", default="qgis,b,c,d")
    parser.add_argument("--file", action="append", default=[], help="name=path of an extra capture")
    parser.add_argument("--max", type=int, default=20)
    parser.add_argument("--fit", action="store_true")
    parser.add_argument("--mask", default="", help="reference render for walls and ground (default: the original tiles "
                        "for qgis/original, the D plate for everything else)")
    args = parser.parse_args()
    images = {s: IMG / f"{args.block}-{s}.jpg" for s in args.sources.split(",") if s}
    for spec in args.file:
        name, path = spec.split("=", 1)
        images[name] = Path(path)
    images = {k: v for k, v in images.items() if v.exists()}
    zoom = int(args.block.rsplit("-z", 1)[1]) if "-z" in args.block else 17
    metres_per_px = 40075016.686 * math.cos(math.radians(52.5)) / (256 * 2 ** zoom)
    distances = [d for d in DISTANCES if d <= args.max]

    def reference(name: str) -> np.ndarray:
        path = Path(args.mask) if args.mask else IMG / f"{args.block}-{'original' if name in ('qgis', 'original') else 'd'}.jpg"
        return np.asarray(Image.open(path).convert("RGB")).astype(float)
    results = {name: profile(np.asarray(Image.open(path).convert("RGB")).astype(float), reference(name), distances)
               for name, path in images.items()}
    print(f"{args.block} (z{zoom}, {metres_per_px:.3f} m/px): darkening in levels at px from the wall; far ground " +
          ", ".join(f"{k} {r[1]:.1f}" for k, r in results.items()))
    print(f"{'side':5s}{'source':9s}" + "".join(f"{d:6d}" for d in distances) + "   sum")
    for side in ("NE", "SW", "side", "all"):
        for name, (table, _, _) in results.items():
            row = table[side]
            print(f"{side:5s}{name:9s}" + "".join("     -" if v is None else f"{v:6.1f}" for v in row) +
                  f"  {sum(v for v in row if v is not None):5.0f}")
    if args.fit:
        print("\nfit: blurred silhouette, sigma / offset NE / gain / opacity (Multiply of #232323)")
        for name, (_, base, samples) in results.items():
            f = fit(samples, base)
            print(f"  {name:9s} sigma {f['sigma_px']:5.2f} px = {f['sigma_px'] * metres_per_px:5.2f} m   offset {f['offset_px']:5.2f} px = {f['offset_px'] * metres_per_px:5.2f} m"
                  f"   gain {f['gain']:5.1f}   opacity {f['opacity']:.3f}   (plateau {f['plateau']:.1f} levels, rms {f['rms']:.2f})")


if __name__ == "__main__":
    main()
