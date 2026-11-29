#!/usr/bin/env python3
"""A static copy of the Parkraumkarte for a plain file host (GitHub Pages).

  DB_NAME=strassenraumkarte_muc python3 scripts/build_static_parkraumkarte.py [--out dist/parkraumkarte]

The live page needs two running programs: the tile server (Martin on PostGIS) and the preview
server with its aerial-image relay. A file host has neither, so this script freezes the pilot area:

  * tiles: martin-cp copies the vector tiles of the bbox into two archives, which are unpacked to
    tiles/{base,detail}/{z}/{x}/{y}.pbf.gz. "base" holds the tables the style uses from zoom 12,
    "detail" the ones it uses from zoom 14, so the overview tiles stay small. Zoom 16 is the deepest
    level stored; closer in the map enlarges those tiles (10 cm per tile unit).
  * style: every vector source of web/style.parkingmap.json becomes one of the two static sources;
    a layer keeps the zoom from which its old source served it. The aerial image is left out.
  * page: web/index.html with <html data-variant="p" data-static>, the MapLibre build, the sprites
    and the disc points.

The files are gzipped as stored; the page unpacks them (protocol "srkgz" in web/index.html).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
STYLE = WEB / "style.parkingmap.json"
MARTIN_CONFIG = ROOT / "render" / "mvt" / "martin-config.yaml"
PILOT_BBOX = "11.5645,48.1044,11.6295,48.1476"   # the bbox the Munich pilot was processed with
MAX_ZOOM = 16                                     # deepest stored level
GROUPS = {"base": 12, "detail": 14}               # static source -> first stored zoom
STATIC_KEY = "strassenraumkarte:static"
LIB = "vendor/maplibre-gl/6.13.0"
SPRITES = ("sprite.json", "sprite.png", "sprite@2x.json", "sprite@2x.png")
POINTS = "data/parkingmap_points.geojson"


def group_of(source: dict) -> str:
    """The static source a vector source of the live style goes into, by the zoom it starts at."""
    return "base" if source.get("minzoom", 0) <= GROUPS["base"] else "detail"


def static_style(style: dict, bbox: str = PILOT_BBOX) -> dict:
    """The style with its vector sources folded into the static ones and without the aerial image.

    The sources carry the bbox as bounds, so the map does not ask for tiles that were never stored.
    """
    out = json.loads(json.dumps(style))
    old = out["sources"]
    vector = {name: s for name, s in old.items() if s["type"] == "vector"}
    attribution = next((s["attribution"] for s in vector.values() if s.get("attribution")), "")
    sources = {name: s for name, s in old.items() if s["type"] != "vector" and name != "luftbild"}
    for group, first_zoom in GROUPS.items():
        sources[group] = {"type": "vector", "tiles": [f"/tiles/{group}/{{z}}/{{x}}/{{y}}.pbf.gz"],
                          "minzoom": first_zoom, "maxzoom": MAX_ZOOM, "bounds": [float(v) for v in bbox.split(",")],
                          "attribution": attribution}
    layers = []
    for layer in out["layers"]:
        name = layer.get("source")
        if name == "luftbild":
            continue
        if name in vector:
            group = group_of(vector[name])
            # the old source did not serve this layer below its own minzoom; keep that
            starts = max(layer.get("minzoom", 0), vector[name].get("minzoom", 0))
            layer = {**layer, "source": group}
            if starts > GROUPS[group]:
                layer["minzoom"] = starts
        layers.append(layer)
    out["sources"], out["layers"] = sources, layers
    out.setdefault("metadata", {})[STATIC_KEY] = {"min_zoom": GROUPS["base"] - 1, "max_stored_zoom": MAX_ZOOM, "bbox": bbox}
    return out


def tile_path(zoom: int, column: int, tms_row: int) -> str:
    """z/x/y of an MBTiles row (rows count from the south, XYZ from the north)."""
    return f"{zoom}/{column}/{2 ** zoom - 1 - tms_row}"


def unpack(archive: Path, target: Path) -> tuple[int, int]:
    """Write the tiles of an MBTiles archive as {z}/{x}/{y}.pbf.gz; return (tiles, bytes). Empty tiles are skipped."""
    count = size = 0
    with sqlite3.connect(archive) as db:
        for zoom, column, row, data in db.execute("SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles"):
            if not data:
                continue
            path = target / f"{tile_path(zoom, column, row)}.pbf.gz"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            count, size = count + 1, size + len(data)
    return count, size


def copy_tiles(sources: list[str], first_zoom: int, bbox: str, archive: Path) -> None:
    env = os.environ
    connection = (f"postgres://{env.get('DB_USER', 'postgres')}@{env.get('DB_HOST', 'localhost')}:"
                  f"{env.get('DB_PORT', '5433')}/{env.get('DB_NAME', 'strassenraumkarte')}")
    config = re.sub(r"(?m)^(\s*connection_string:).*$", rf"\1 {connection}", MARTIN_CONFIG.read_text(encoding="utf-8"))
    config = re.sub(r"(?m)^listen_addresses:.*\n", "", config)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as handle:
        handle.write(config)
    try:
        subprocess.run(["martin-cp", "--config", handle.name, "--source", ",".join(sources), "--output-file", str(archive),
                        "--mbtiles-type", "flat", "--bbox", bbox, "--min-zoom", str(first_zoom), "--max-zoom", str(MAX_ZOOM),
                        "--encoding", "gzip"], check=True, capture_output=True, text=True)
    finally:
        os.unlink(handle.name)


def static_page(html: str) -> str:
    """The page marked as the static Parkraumkarte."""
    marked, count = re.subn(r"<html[^>]*>", '<html lang="de" data-variant="p" data-static>', html, count=1)
    if count != 1:
        raise ValueError("no <html> tag found")
    return marked.replace("<title>Straßenraumkarte — MapLibre vector port</title>", "<title>Parkraumkarte München (Pilot)</title>")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "parkraumkarte")
    parser.add_argument("--bbox", default=PILOT_BBOX)
    args = parser.parse_args()
    style = json.loads(STYLE.read_text(encoding="utf-8"))
    out: Path = args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as work:
        for group, first_zoom in GROUPS.items():
            names = [n for n, s in style["sources"].items() if s["type"] == "vector" and group_of(s) == group]
            archive = Path(work) / f"{group}.mbtiles"
            copy_tiles(names, first_zoom, args.bbox, archive)
            count, size = unpack(archive, out / "tiles" / group)
            print(f"tiles/{group}: {len(names)} tables, {count} tiles, {size / 1e6:.1f} MB")
    (out / "style.parkingmap.json").write_text(json.dumps(static_style(style, args.bbox), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / "index.html").write_text(static_page((WEB / "index.html").read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copytree(WEB / LIB, out / LIB)
    for name in SPRITES:
        shutil.copy2(WEB / name, out / name)
    (out / POINTS).parent.mkdir(parents=True)
    shutil.copy2(WEB / POINTS, out / POINTS)
    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"{out}: {sum(1 for f in out.rglob('*') if f.is_file())} files, {total / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
