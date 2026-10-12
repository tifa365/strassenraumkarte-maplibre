#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow", "numpy"]
# ///
"""Score each comparison image against the QGIS reference (docs/compare/data.json).

  ./scripts/score_variants.py [--write]

Per block and source, against QGIS (CIE76 Delta E in Lab):
- dE      mean over all pixels (sensitive to sub-pixel offsets of thin lines and icons)
- dE 4x4  mean after averaging 4x4 pixel cells: tone, which is what shadows and glows change
- <=2.3   share of pixels within a just-noticeable difference
- dE fx   dE 4x4 over the cells where A (no effects) differs from QGIS by more than 2.3: the
          places effects change, so the variants separate there instead of averaging over the image
Pixels where the source is blank (outside the original's extent) are skipped.
--write stores the means across blocks in data.json ("results", "facts") for the page.
Numbers rank variants; they do not replace looking at the plates.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
COMPARE = ROOT / "docs" / "compare"


def to_lab(rgb: np.ndarray) -> np.ndarray:
    c = rgb / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]]).T
    xyz /= np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], axis=-1)


def cells(rgb: np.ndarray, n: int = 4) -> np.ndarray:
    h, w = rgb.shape[0] // n * n, rgb.shape[1] // n * n
    return rgb[:h, :w].reshape(h // n, n, w // n, n, 3).mean(axis=(1, 3))


def cell_delta(reference: np.ndarray, image: np.ndarray) -> np.ndarray:
    return np.linalg.norm(to_lab(cells(reference)) - to_lab(cells(image)), axis=-1)


def score(reference: np.ndarray, image: np.ndarray, valid: np.ndarray, effect_cells: np.ndarray | None = None) -> dict[str, float]:
    d = np.linalg.norm(to_lab(reference) - to_lab(image), axis=-1)
    d_cells = cell_delta(reference, image)
    valid_cells = cells(np.repeat(valid[..., None], 3, axis=-1).astype(float))[..., 0] > 0.99
    result = {"dE": round(float(d[valid].mean()), 2), "dE 4x4": round(float(d_cells[valid_cells].mean()), 2),
              "<=2.3": round(float((d[valid] <= 2.3).mean()), 3)}
    if effect_cells is not None and (effect_cells & valid_cells).sum() > 50:
        result["dE fx"] = round(float(d_cells[effect_cells & valid_cells].mean()), 2)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    data = json.loads((COMPARE / "data.json").read_text())
    per_source: dict[str, list[dict[str, float]]] = {}
    print(f"{'block':28s} {'source':10s} {'dE':>6} {'dE 4x4':>7} {'<=2.3':>7} {'dE fx':>6}")
    for block_id in data["order"]:
        images = data["blocks"][block_id]["images"]
        if "qgis" not in images:
            continue
        reference = np.asarray(Image.open(COMPARE / images["qgis"]).convert("RGB")).astype(float)
        effect_cells = None
        if "a" in images and (COMPARE / images["a"]).exists():
            today = np.asarray(Image.open(COMPARE / images["a"]).convert("RGB")).astype(float)
            effect_cells = cell_delta(reference, today) > 2.3
        for source, path in images.items():
            if source == "qgis" or not (COMPARE / path).exists():
                continue
            image = np.asarray(Image.open(COMPARE / path).convert("RGB")).astype(float)
            valid = np.any(np.abs(image - 237) > 3, axis=-1) if source == "original" else np.ones(image.shape[:2], bool)
            if valid.sum() < 1000:  # e.g. the original tiles outside their extent: nothing to compare
                continue
            result = score(reference, image, valid, effect_cells)
            per_source.setdefault(source, []).append(result)
            print(f"{block_id:28s} {source:10s} {result['dE']:6.2f} {result['dE 4x4']:7.2f} {result['<=2.3']:7.1%} {result.get('dE fx', float('nan')):6.2f}")
    print("\nmean over blocks:")
    means = {}
    for source, rows in per_source.items():
        keys = [k for k in rows[0] if any(k in r for r in rows)]
        means[source] = {k: round(float(np.mean([r[k] for r in rows if k in r])), 3) for k in keys} | {"blocks": len(rows)}
        m = means[source]
        print(f"  {data['labels'].get(source, source):24s} dE {m['dE']:.2f}  dE 4x4 {m['dE 4x4']:.2f}  <=2.3 {m['<=2.3']:.1%}  dE fx {m.get('dE fx', float('nan')):.2f}  ({m['blocks']} blocks)")
    if args.write:
        data["results"] = means
        data["facts"] = {f"{data['labels'].get(k, k)}: dE 4x4 to QGIS": f"{v['dE 4x4']:.2f}" + (f" (effects {v['dE fx']:.2f})" if "dE fx" in v else "")
                         for k, v in means.items()}
        (COMPARE / "data.json").write_text(json.dumps(data, indent=1) + "\n")


if __name__ == "__main__":
    main()
