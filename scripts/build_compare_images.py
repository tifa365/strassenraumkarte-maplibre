#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow"]
# ///
"""Build the swipe page's images: QGIS, the original tiles and each MapLibre variant
for every area in docs/compare/areas.json, all at the same raster-tile pixel size.

  ./scripts/build_compare_images.py [--sources qgis,original,a,b,c,d] [--areas id,...] [--force]

- qgis      render/render_tiles.sh --advanced-effects on the label-free project copy
            (scripts/make_unlabelled_project.py), one output directory per block
- original  https://tiles.osm-berlin.org/strassenraumkarte (published, keeps its labels)
- a b c d   scripts/capture_maplibre_block.js --variant X --no-labels (web/ on :8080, Martin on :3000)

Raw renders are cached in .cache/compare/; JPEGs go to docs/compare/img/<block>-<source>.jpg
and the block list to docs/compare/data.json, which docs/compare/index.html reads.
Extra zooms (--extra-zooms) are centred on the same point as the area's z17 block.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache" / "compare"
IMG = ROOT / "docs" / "compare" / "img"
TILE = 256
UA = "strassenraumkarte-compare (local dev)"
VARIANTS = ("a", "b", "c", "d")
LABELS = {"qgis": "QGIS", "original": "Original (2024)", "a": "A · today", "b": "B · stock emulation",
          "c": "C · custom layers", "d": "D · patched renderer"}


def lonlat(z: int, x: float, y: float) -> tuple[float, float]:
    n = 2 ** z
    return x / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))


def blocks(areas: dict, extra: dict[str, list[int]]) -> list[dict]:
    result = []
    for area in areas["areas"]:
        result.append({**area, "block": area["id"] if area["z"] == 17 else f"{area['id']}-z{area['z']}"})
        lon, lat = lonlat(area["z"], area["x0"] + area["nx"] / 2, area["y0"] + area["ny"] / 2)
        for z in extra.get(area["id"], []):
            n = 2 ** z
            fx = (lon + 180) / 360 * n
            fy = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
            result.append({**area, "z": z, "x0": round(fx - area["nx"] / 2), "y0": round(fy - area["ny"] / 2),
                           "block": f"{area['id']}-z{z}"})
    return result


def bbox(b: dict) -> str:
    west, north = lonlat(b["z"], b["x0"], b["y0"])
    east, south = lonlat(b["z"], b["x0"] + b["nx"], b["y0"] + b["ny"])
    return f"{west + 1e-6:.7f},{south + 1e-6:.7f},{east - 1e-6:.7f},{north - 1e-6:.7f}"


def tiles(b: dict, root: Path, ext: str) -> list[tuple[int, int, Path]]:
    return [(i, j, root / str(b["z"]) / str(b["x0"] + i) / f"{b['y0'] + j}.{ext}")
            for i in range(b["nx"]) for j in range(b["ny"])]


def stitch(b: dict, root: Path, ext: str) -> Image.Image:
    image = Image.new("RGB", (b["nx"] * TILE, b["ny"] * TILE), (237, 237, 237))
    for i, j, path in tiles(b, root, ext):
        if path.exists():
            image.paste(Image.open(path).convert("RGB"), (i * TILE, j * TILE))
    return image


def render_qgis(b: dict, force: bool) -> Image.Image | None:
    out = CACHE / "qgis" / b["block"]
    if force or not all(p.exists() for *_, p in tiles(b, out, "png")):
        project = ROOT / "style" / "strassenraumkarte.unlabelled.qgz"
        if not project.exists():
            subprocess.run([sys.executable, str(ROOT / "scripts" / "make_unlabelled_project.py")], check=True)
        # QGIS 4.2.1 sometimes fails a metatile ("QPainter::begin: Paint device returned engine == 0");
        # resume with smaller metatiles, which a fresh generation directory requires.
        for attempt, metatile in ((1, 8), (2, 8), (3, 2), (4, 1)):
            if attempt == 3:
                import shutil
                shutil.rmtree(out, ignore_errors=True)
            command = [str(ROOT / "render" / "render_tiles.sh"), "--project", str(project), "--bbox", bbox(b),
                       "--zmin", str(b["z"]), "--zmax", str(b["z"]), "--format", "png", "--advanced-effects",
                       "--metatile", str(metatile), "--out", str(out)] + (["--resume"] if attempt in (2, 4) else [])
            log = subprocess.run(command, capture_output=True, text=True)
            if all(p.exists() for *_, p in tiles(b, out, "png")):
                break
        else:
            print(f"  QGIS render of {b['block']} incomplete:\n{log.stdout[-800:]}{log.stderr[-800:]}", flush=True)
            return None
    return stitch(b, out, "png")


def fetch_original(b: dict) -> Image.Image | None:
    root = CACHE / "original"
    for _, _, path in tiles(b, root, "jpg"):
        if path.exists():
            continue
        z, x, y = path.parts[-3], path.parts[-2], path.stem
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            request = urllib.request.Request(f"https://tiles.osm-berlin.org/strassenraumkarte/{z}/{x}/{y}.jpg",
                                             headers={"User-Agent": UA})
            path.write_bytes(urllib.request.urlopen(request, timeout=30).read())
        except Exception as error:  # noqa: BLE001 - outside the original's extent the block stays blank
            print(f"  original {z}/{x}/{y} unavailable: {error}", flush=True)
        time.sleep(0.2)
    if not any(path.exists() for *_, path in tiles(b, root, "jpg")):
        return None  # outside the original's zoom range or extent
    return stitch(b, root, "jpg")


def capture(b: dict, variant: str, force: bool) -> Image.Image | None:
    out = CACHE / variant / f"{b['block']}.png"
    if force or not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        command = ["node", str(ROOT / "scripts" / "capture_maplibre_block.js"), str(b["z"]), str(b["x0"]),
                   str(b["y0"]), str(b["nx"]), str(b["ny"]), str(out), "--variant", variant, "--no-labels",
                   # QGIS 4.2.1 hangs on the water ShapeburstFills, so the reference renderer (xyz_tiles.py)
                   # always disables them; leave their emulations out so like is compared with like
                   "--skip", "shapeburst"]
        result = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
        if result.returncode:
            print(f"  capture {variant}/{b['block']} failed:\n{result.stdout[-600:]}{result.stderr[-600:]}", flush=True)
            return None
    return Image.open(out).convert("RGB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sources", default="qgis,original,a")
    parser.add_argument("--areas", default="", help="comma-separated area ids (default: all)")
    parser.add_argument("--extra-zooms", default="hermannplatz:14,15,16,18,19,20",
                        help="area:z,z;area:z,... blocks at other zooms, centred like the area")
    parser.add_argument("--force", action="store_true", help="re-render even if cached")
    parser.add_argument("--quality", type=int, default=88)
    args = parser.parse_args()

    areas = json.loads((ROOT / "docs" / "compare" / "areas.json").read_text())
    extra = {spec.split(":")[0]: [int(z) for z in spec.split(":")[1].split(",")]
             for spec in args.extra_zooms.split(";") if spec}
    selected = [b for b in blocks(areas, extra) if not args.areas or b["id"] in args.areas.split(",")]
    sources = args.sources.split(",")
    IMG.mkdir(parents=True, exist_ok=True)

    data_path = ROOT / "docs" / "compare" / "data.json"
    data = json.loads(data_path.read_text()) if data_path.exists() else {"blocks": {}}
    for b in selected:
        print(f"{b['block']} (z{b['z']} {b['x0']},{b['y0']} {b['nx']}x{b['ny']})", flush=True)
        entry = data["blocks"].setdefault(b["block"], {})
        entry.update({k: b[k] for k in ("id", "z", "x0", "y0", "nx", "ny", "items")})
        entry.setdefault("images", {})
        for source in sources:
            image = (render_qgis(b, args.force) if source == "qgis" else fetch_original(b) if source == "original"
                     else capture(b, source, args.force) if source in VARIANTS else sys.exit(f"unknown source {source}"))
            if image is None:
                entry["images"].pop(source, None)
                continue
            if image.size != (b["nx"] * TILE, b["ny"] * TILE):
                sys.exit(f"{source}/{b['block']}: size {image.size}, expected {(b['nx'] * TILE, b['ny'] * TILE)}")
            name = f"{b['block']}-{source}.jpg"
            image.save(IMG / name, quality=args.quality, optimize=True)
            entry["images"][source] = f"img/{name}"
            print(f"  {source}: {name}", flush=True)
    data["labels"] = LABELS
    # page order: every known block, in area order with its extra zooms (a partial run keeps the others)
    default_extra = {spec.split(":")[0]: [int(z) for z in spec.split(":")[1].split(",")]
                     for spec in parser.get_default("extra_zooms").split(";") if spec}
    data["order"] = [b["block"] for b in blocks(areas, default_extra | extra) if b["block"] in data["blocks"]]
    data_path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {data_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
