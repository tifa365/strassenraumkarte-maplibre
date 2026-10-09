#!/usr/bin/env python3
"""Baseline for bench_mvt.py: serve the pre-rendered raster tiles for the same viewports.

Starts nothing itself; point it at a render/preview_server.py (or any static tile server):
  PREVIEW_TILES_DIR=render/full-berlin-z16-18 PREVIEW_PORT=8001 render/preview_server.py &
  scripts/bench_raster.py --port 8001

The viewport (1280x800 CSS px) covers 5x4 raster tiles of 256 px; raster zoom z matches
MapLibre zoom z-1 (same ground resolution), so z16-18 here compares with MapLibre z15-17.
"""
import argparse
import json
import math
import statistics as st
from collections import defaultdict

import bench_mvt as b

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8001)
ap.add_argument("--zooms", default="16,17,18")
ap.add_argument("--ext", default="jpg")
ap.add_argument("--passes", type=int, default=3)
ap.add_argument("--concurrency", default="1,8,32")
a = ap.parse_args()

corpus = []
for area, (rz, x0, y0) in b.AREAS.items():
    lon, lat = b.centre_lonlat(rz, x0, y0)
    for z in map(int, a.zooms.split(",")):
        fx, fy = b.lonlat_to_world(lon, lat, z)
        for x in range(math.floor(fx - 2.5), math.floor(fx + 2.5) + 1):
            for y in range(math.floor(fy - 2), math.floor(fy + 2) + 1):
                corpus.append({"path": f"/{z}/{x}/{y}.{a.ext}", "source": "raster", "z": z, "x": x, "y": y, "area": area})
print(f"raster corpus: {len(corpus)} tiles")
rows = []
b.run_sequential(a.port, corpus, "warmup", [])
for _ in range(a.passes):
    b.run_sequential(a.port, corpus, "raster", rows)
missing = sum(r["status"] != 200 for r in rows)
by = defaultdict(list)
for r in rows:
    by[r["z"]].append(r)
print(f"non-200: {missing}")
for z, v in sorted(by.items()):
    ms = [r["ms"] for r in v]
    per_view = sum(r["bytes"] for r in v) / a.passes / 3 / 1024  # 3 areas
    print(f"z{z}: n={len(v)} p50={st.median(ms):.1f} p95={b.pct_of(ms, .95):.1f} max={max(ms):.1f} ms; ~{per_view:.0f} KiB per viewport")
for w in map(int, a.concurrency.split(",")):
    print("conc", json.dumps(b.run_concurrent(a.port, corpus, w)))
