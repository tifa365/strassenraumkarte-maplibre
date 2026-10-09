#!/usr/bin/env python3
"""Choose comparison areas so every QGIS effect with Berlin data is visible somewhere.

Lays a grid of NX x NY raster tiles at zoom Z over the data, counts per block which
catalogue items have features in it (ITEMS: table + SQL filter per item group), keeps the
fixed parity areas and adds blocks greedily until every item that has data anywhere is
covered. Writes docs/compare/areas.json, which build_compare_images.py reads.

Usage: scripts/find_compare_areas.py [--z 17] [--nx 6] [--ny 3] [--max-extra 6] [--min-count 2]
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORLD = 20037508.342789244

# (item group, table, SQL filter). Groups are what the catalogue keys refer to.
ITEMS: tuple[tuple[str, str, str], ...] = (
    ("building shadow", "building_parts_dissolved_height", "true"),
    ("fence shadow", "barrier_way", "barrier = 'fence'"),
    ("bridge shade", "bridge_shade", "true"),
    *((f"feature_polygon {c}", "feature_polygon", f"class = '{c}'")
      for c in ("fountain", "mast", "pier", "shelter", "chimney", "toilets", "waste_disposal")),
    ("feature_polygon recycling", "feature_polygon", "class = 'recycling' AND ST_Area(geom) < 150"),
    ("feature_way pier", "feature_way", "class = 'pier'"),
    ("manhole (screen)", "feature_node", "class = 'manhole'"),
    *((f"landuse {c}", "landuse", f"class = '{c}'")
      for c in ("forest", "wood", "trees", "shrub", "shrubbery", "swimming_pool", "scrub", "dog_park", "construction")),
    ("landuse surface (multiply)", "landuse", "surface IS NOT NULL"),
    ("pitch surface (multiply)", "pitch", "surface IS NOT NULL"),
    ("pitch markings", "pitch_markings", "true"),
    ("sandpit", "playground_polygon", "playground = 'sandpit'"),
    ("parked cars", "parking_cars", "true"),
    ("tree crown", "tree", "\"natural\" = 'tree'"),
    ("shrub crown", "tree", "\"natural\" = 'shrub'"),
    ("water", "water_body_dissolved", "true"),
    ("carriageway shade", "highway_area", "\"area:highway\" IN ('primary','secondary','tertiary','residential','unclassified')"),
    *((f"road {s}", "highway_area", f"surface = '{s}'") for s in ("asphalt", "concrete", "concrete:plates", "paving_stones", "sett")),
    ("railway ties", "railway_ties", "true"),
    ("separation", "separation", "true"),
    ("landscape_way", "landscape_way", "true"),
    ("road markings", "road_marking_way", "true"),
)
# Fixed areas (scripts/parity_check.py blocks, widened to NX x NY around the same centre).
FIXED = {
    "werbellinstr": (17, 70425, 43010),
    "hermannplatz": (17, 70422, 43004),
    "bridges": (17, 70441, 43017),
}


def psql(sql: str) -> list[list[str]]:
    import os
    cmd = ["psql", "-U", os.environ.get("DB_USER", "postgres"), "-h", os.environ.get("DB_HOST", "localhost"),
           "-p", os.environ.get("DB_PORT", "5433"), "-d", os.environ.get("DB_NAME", "strassenraumkarte"),
           "-v", "ON_ERROR_STOP=1", "-AtF,", "-c", sql]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return list(csv.reader(io.StringIO(out)))


def block_counts(z: int, nx: int, ny: int) -> dict[tuple[int, int], dict[str, int]]:
    tile = 2 * WORLD / 2 ** z
    bw, bh = tile * nx, tile * ny
    parts = []
    for name, table, where in ITEMS:
        # Each feature counts in the block of its point on surface (cheap and good enough here).
        parts.append(
            f"SELECT '{name.replace(chr(39), chr(39) * 2)}' AS item, "
            f"floor((ST_X(p) + {WORLD}) / {bw})::int AS bx, floor(({WORLD} - ST_Y(p)) / {bh})::int AS by, count(*) "
            f"FROM (SELECT ST_PointOnSurface(geom) AS p FROM {table} WHERE {where} AND geom IS NOT NULL AND NOT ST_IsEmpty(geom)) s "
            f"GROUP BY 1, 2, 3")
    counts: dict[tuple[int, int], dict[str, int]] = {}
    for item, bx, by, n in psql(" UNION ALL ".join(parts)):
        counts.setdefault((int(bx), int(by)), {})[item] = int(n)
    return counts


def lonlat(z: int, x: float, y: float) -> tuple[float, float]:
    n = 2 ** z
    return x / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--z", type=int, default=17)
    ap.add_argument("--nx", type=int, default=6)
    ap.add_argument("--ny", type=int, default=3)
    ap.add_argument("--max-extra", type=int, default=6)
    ap.add_argument("--min-count", type=int, default=2, help="features an item needs in a block to count as visible")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "compare" / "areas.json")
    a = ap.parse_args()

    counts = block_counts(a.z, a.nx, a.ny)
    present = lambda block: {i for i, n in counts.get(block, {}).items() if n >= a.min_count}
    everywhere = {i for c in counts.values() for i, n in c.items() if n >= a.min_count}

    areas, covered = [], set()
    for name, (z, x0, y0) in FIXED.items():
        cx, cy = x0 + 1.5, y0 + 1.5  # centre of the 3x3 parity block
        bx0, by0 = round(cx - a.nx / 2), round(cy - a.ny / 2)
        # Count with the grid block that contains the centre (approximate for fixed areas).
        items = present((int(cx // a.nx), int(cy // a.ny)))
        areas.append({"id": name, "z": a.z, "x0": bx0, "y0": by0, "nx": a.nx, "ny": a.ny, "fixed": True, "items": sorted(items)})
        covered |= items
    for _ in range(a.max_extra):
        best = max(counts, key=lambda b: (len(present(b) - covered), len(present(b))))
        gain = present(best) - covered
        if not gain:
            break
        bx, by = best
        lon, lat = lonlat(a.z, (bx + 0.5) * a.nx, (by + 0.5) * a.ny)
        areas.append({"id": f"area-{lat:.4f}-{lon:.4f}", "z": a.z, "x0": bx * a.nx, "y0": by * a.ny,
                      "nx": a.nx, "ny": a.ny, "fixed": False, "items": sorted(present(best)), "adds": sorted(gain)})
        covered |= gain
    # Rare items (e.g. 4 masts in Berlin): accept a single feature for whatever is still uncovered.
    rare = lambda block: {i for i in counts.get(block, {}) if i not in covered}
    while any(rare(b) for b in counts) and len(areas) < len(FIXED) + a.max_extra + 2:
        best = max(counts, key=lambda b: (len(rare(b)), len(present(b))))
        gain = rare(best)
        bx, by = best
        lon, lat = lonlat(a.z, (bx + 0.5) * a.nx, (by + 0.5) * a.ny)
        areas.append({"id": f"area-{lat:.4f}-{lon:.4f}", "z": a.z, "x0": bx * a.nx, "y0": by * a.ny,
                      "nx": a.nx, "ny": a.ny, "fixed": False, "items": sorted(set(counts[best])), "adds": sorted(gain)})
        covered |= gain
    missing = sorted(i for i, *_ in ITEMS if i not in covered)
    result = {"z": a.z, "nx": a.nx, "ny": a.ny, "min_count": a.min_count, "areas": areas,
              "uncovered": missing,
              "no_data": sorted(i for i, *_ in ITEMS if not any(i in c for c in counts.values()))}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=1) + "\n")
    for area in areas:
        lon, lat = lonlat(area["z"], area["x0"] + area["nx"] / 2, area["y0"] + area["ny"] / 2)
        print(f"{area['id']:<26} z{area['z']} {area['x0']},{area['y0']} ({lat:.5f}, {lon:.5f}) "
              f"{len(area['items'])} items" + (f", adds: {', '.join(area['adds'])}" if area.get("adds") else ""))
    print(f"uncovered: {missing or 'none'}; no data anywhere: {result['no_data'] or 'none'}")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
