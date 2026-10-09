#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy"]
# ///
"""Derive effect sprites from web/sprite{,@2x}.{png,json} into web/sprite-fx{,@2x}.{png,json}.

Stock MapLibre cannot blur or blend an icon, so variant B pre-computes what QGIS does to it:

- shadow-b<blur>-<icon>: the icon's silhouette in black, Gaussian-blurred by the QGIS drop-shadow
  blur (map units -> ground metres -> sprite pixels), padded so the blur is not cut off. Drawn
  below the icon with icon-translate (map-anchored, so the offset ignores the icon's rotation,
  like a QGIS renderer-level shadow).
- screen-<icon>: QGIS composites the icon with Screen. Screen with colour c gives
  d + c(1 - d), which is normal blending of white at alpha c: white RGB, alpha = luminance x alpha.

Icons keep their pixelRatio and centre, so the layer's icon-size and anchor work unchanged.
Referenced in the style as "fx:<id>" (a second sprite sheet with id "fx").

Usage: ./scripts/build_effect_sprites.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MERCATOR_SCALE = 1.6417  # QGIS map units per ground metre at Berlin (effects.py)


def logical_px_per_metre_car(_name: str, _entry: dict) -> float:
    return 25 / 2.4  # parking-cars icon-size: ppm * 2.4 / 25 -> 25 sprite px per 2.4 m


def crown_px_per_metre(diameter_m: float):
    # tree-crown icon-size: ppm * diameter / full-size width; band images keep that logical width
    def f(name: str, entry: dict) -> float:
        full = 203 if "needleleaved" in name else 339
        return full / diameter_m
    return f


# (id prefix, which icons, logical px per ground metre, QGIS blur in map units)
SHADOWS = (
    ("shadow-b0.8", lambda n: n.startswith("parking-car-"), logical_px_per_metre_car, 0.8),   # parking cars
    ("shadow-b3", lambda n: n.startswith("tree-"), crown_px_per_metre(7.0), 3.0),             # tree crown, natural=tree
    ("shadow-b1.5", lambda n: n.startswith("tree-"), crown_px_per_metre(4.5), 1.5),           # natural=shrub
)
SCREEN: tuple[str, ...] = ()  # none left: the manhole Screen blend is switched off in QGIS


def shadow(icon: Image.Image, sigma: float) -> Image.Image:
    pad = math.ceil(3 * sigma) + 1
    alpha = Image.new("L", (icon.width + 2 * pad, icon.height + 2 * pad), 0)
    alpha.paste(icon.getchannel("A"), (pad, pad))
    alpha = alpha.filter(ImageFilter.GaussianBlur(sigma)) if sigma > 0.05 else alpha
    out = Image.new("RGBA", alpha.size, (0, 0, 0, 0))
    out.putalpha(alpha)
    return out


def screen(icon: Image.Image) -> Image.Image:
    rgba = np.asarray(icon.convert("RGBA")).astype(np.float64) / 255
    lum = rgba[..., 0] * 0.2126 + rgba[..., 1] * 0.7152 + rgba[..., 2] * 0.0722
    out = np.zeros_like(rgba)
    out[..., :3] = 1
    out[..., 3] = lum * rgba[..., 3]
    return Image.fromarray((out * 255).round().astype("uint8"), "RGBA")


def pack(images: dict[str, tuple[Image.Image, float]]) -> tuple[Image.Image, dict]:
    """Shelf packing, tallest first, 2 px gutter."""
    order = sorted(images, key=lambda k: -images[k][0].height)
    width = max(1024, max(i.width for i, _ in images.values()) + 4)
    x = y = shelf = 0
    index = {}
    for key in order:
        image, ratio = images[key]
        if x + image.width + 2 > width:
            x, y, shelf = 0, y + shelf + 2, 0
        index[key] = {"x": x, "y": y, "width": image.width, "height": image.height, "pixelRatio": ratio, "sdf": False}
        x += image.width + 2
        shelf = max(shelf, image.height)
    sheet = Image.new("RGBA", (width, y + shelf), (0, 0, 0, 0))
    for key, entry in index.items():
        sheet.paste(images[key][0], (entry["x"], entry["y"]))
    return sheet, index


def build(suffix: str) -> int:
    sheet = Image.open(WEB / f"sprite{suffix}.png").convert("RGBA")
    meta = json.loads((WEB / f"sprite{suffix}.json").read_text())
    images: dict[str, tuple[Image.Image, float]] = {}
    for name, entry in meta.items():
        icon = sheet.crop((entry["x"], entry["y"], entry["x"] + entry["width"], entry["y"] + entry["height"]))
        for prefix, wanted, px_per_m, blur_mu in SHADOWS:
            if wanted(name):
                # QGIS's blur level is a radius; a Gaussian with sigma = radius / 2 matches its falloff.
                sigma = blur_mu / MERCATOR_SCALE * px_per_m(name, entry) * entry["pixelRatio"] / 2
                images[f"{prefix}-{name}"] = (shadow(icon, sigma), entry["pixelRatio"])
        if name in SCREEN:
            images[f"screen-{name}"] = (screen(icon), entry["pixelRatio"])
    out, index = pack(images)
    out.save(WEB / f"sprite-fx{suffix}.png", optimize=True)
    (WEB / f"sprite-fx{suffix}.json").write_text(json.dumps(index, separators=(",", ":"), sort_keys=True) + "\n")
    print(f"web/sprite-fx{suffix}.png: {len(index)} images, {out.width}x{out.height}")
    return len(index)


if __name__ == "__main__":
    build("")
    build("@2x")
