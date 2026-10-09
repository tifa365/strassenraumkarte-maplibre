#!/usr/bin/env python3
"""Benchmark the MapLibre port's vector-tile serving (Martin -> PostGIS).

Builds a fixed tile corpus from web/style.json (the tiles a 1280x800 viewport
would request at each area/zoom), then times it against private Martin
instances so the Martin you already run is left alone:

  uncached  Martin with -C 0: every request runs the PostGIS query (generation cost)
  cached    Martin with its default tile cache: first pass = miss, later = hit

Phases: sequential latency per source/zoom, then concurrent throughput.
Results go to render/benchmarks/mvt-<timestamp>/ (CSV + summary.md).

Usage:
  scripts/bench_mvt.py [--passes 3] [--concurrency 1,8,32] [--zooms 14-18]
                       [--areas werbellinstr,hermannplatz,bridges] [--corpus-only]
                       [--pool-size N] [--out DIR]

Requires martin on PATH and the pipeline DB (data/db_config.sh defaults).
"""
import argparse
import concurrent.futures as cf
import csv
import http.client
import json
import math
import os
import random
import re
import statistics
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
STYLE = ROOT / "web" / "style.json"
MARTIN_CONFIG = ROOT / "render" / "mvt" / "martin-config.yaml"

# Area centres: (name, raster z, x0, y0) of the 3x3 raster-tile blocks that
# scripts/parity_check.py and the comparison page use; centre is the middle tile.
AREAS = {
    "werbellinstr": (17, 70425, 43010),
    "hermannplatz": (17, 70422, 43004),
    "bridges": (17, 70441, 43017),
}
VIEW_W, VIEW_H, TILE = 1280, 800, 512  # CSS px viewport, MapLibre vector tile size


def centre_lonlat(z, x0, y0):
    n = 2 ** z
    cx, cy = x0 + 1.5, y0 + 1.5
    lon = cx / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * cy / n))))
    return lon, lat


def lonlat_to_world(lon, lat, z):
    """Fractional tile coordinates at integer zoom z."""
    n = 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def active_sources(style, zoom):
    """Sources MapLibre would request tiles for at `zoom` (visible layer + source zoom range)."""
    used = set()
    for layer in style["layers"]:
        src = layer.get("source")
        if not src or layer.get("layout", {}).get("visibility") == "none":
            continue
        if layer.get("minzoom", 0) <= zoom < layer.get("maxzoom", 25):
            used.add(src)
    out = []
    for name in sorted(used):
        s = style["sources"][name]
        if s.get("minzoom", 0) <= zoom <= s.get("maxzoom", 22):
            out.append(name)
    return out


def build_corpus(style, areas, zooms):
    """List of dicts {url_path, source, z, x, y, area}; tiles shared by areas are kept once."""
    seen, corpus = {}, []
    for area in areas:
        rz, x0, y0 = AREAS[area]
        lon, lat = centre_lonlat(rz, x0, y0)
        for z in zooms:
            fx, fy = lonlat_to_world(lon, lat, z)
            tiles_w, tiles_h = VIEW_W / TILE, VIEW_H / TILE
            xs = range(math.floor(fx - tiles_w / 2), math.floor(fx + tiles_w / 2) + 1)
            ys = range(math.floor(fy - tiles_h / 2), math.floor(fy + tiles_h / 2) + 1)
            for src in active_sources(style, z):
                tpl = urlsplit(style["sources"][src]["tiles"][0]).path  # /<table>/{z}/{x}/{y}
                for x in xs:
                    for y in ys:
                        path = tpl.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))
                        if path in seen:
                            continue
                        seen[path] = True
                        corpus.append({"path": path, "source": src, "z": z, "x": x, "y": y, "area": area})
    return corpus


def start_martin(port, cache_mb, pool_size, workers):
    """Start a private Martin on `port`; returns (Popen, tmp config path)."""
    env = {k: v for k, v in os.environ.items()}
    db = {
        "DB_USER": env.get("DB_USER", "postgres"), "DB_HOST": env.get("DB_HOST", "localhost"),
        "DB_PORT": env.get("DB_PORT", "5433"), "DB_NAME": env.get("DB_NAME", "strassenraumkarte"),
    }
    conn = f"postgres://{db['DB_USER']}@{db['DB_HOST']}:{db['DB_PORT']}/{db['DB_NAME']}"
    text = MARTIN_CONFIG.read_text()
    text = re.sub(r"^(\s*connection_string:).*$", rf"\1 {conn}", text, flags=re.M)
    text = re.sub(r"^listen_addresses:.*$", f"listen_addresses: 127.0.0.1:{port}", text, flags=re.M)
    cfg = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
    cfg.write(text)
    cfg.close()
    cmd = ["martin", "--config", cfg.name, "-C", str(cache_mb), "-p", str(pool_size)]
    if workers:
        cmd += ["-W", str(workers)]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/health")
            if c.getresponse().status == 200:
                return proc, cfg.name
        except OSError:
            time.sleep(0.3)
        if proc.poll() is not None:
            break
    proc.kill()
    raise SystemExit(f"Martin failed to start on :{port}")


class Fetcher(threading.local):
    """One keep-alive connection per thread, sending Accept-Encoding: gzip like a browser."""
    def get(self, port, path):
        if not hasattr(self, "conn") or self.port != port:
            self.conn, self.port = http.client.HTTPConnection("127.0.0.1", port, timeout=60), port
        t0 = time.perf_counter()
        try:
            self.conn.request("GET", path, headers={"Accept-Encoding": "gzip"})
            r = self.conn.getresponse()
            body = r.read()
            status = r.status
        except (OSError, http.client.HTTPException):
            self.conn.close()
            del self.conn
            return None, 0, (time.perf_counter() - t0) * 1000
        return status, len(body), (time.perf_counter() - t0) * 1000


FETCH = Fetcher()


def run_sequential(port, corpus, label, rows):
    for t in corpus:
        status, size, ms = FETCH.get(port, t["path"])
        rows.append({"phase": label, "source": t["source"], "z": t["z"], "x": t["x"], "y": t["y"],
                     "status": status, "bytes": size, "ms": round(ms, 2)})


def run_concurrent(port, corpus, workers, repeats=3):
    work = [t for _ in range(repeats) for t in random.sample(corpus, len(corpus))]
    lat, errs = [], 0
    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(workers) as ex:
        for status, _, ms in ex.map(lambda t: FETCH.get(port, t["path"]), work):
            lat.append(ms)
            errs += status not in (200, 204)
    wall = time.perf_counter() - t0
    lat.sort()
    pct = lambda p: lat[min(len(lat) - 1, int(len(lat) * p))]
    return {"workers": workers, "requests": len(work), "rps": round(len(work) / wall, 1),
            "p50": round(pct(.5), 1), "p95": round(pct(.95), 1), "p99": round(pct(.99), 1), "errors": errs}


def pct_of(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(len(vals) * p))]


def table(rows, header):
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def summarize(rows, phase):
    sel = [r for r in rows if r["phase"] == phase and r["status"] in (200, 204)]
    by_src, by_z = defaultdict(list), defaultdict(list)
    for r in sel:
        by_src[r["source"]].append(r)
        by_z[r["z"]].append(r)
    src_rows = sorted(((s, len(v), round(statistics.median(x["ms"] for x in v), 1),
                        round(pct_of([x["ms"] for x in v], .95), 1), round(max(x["ms"] for x in v), 1),
                        round(statistics.mean(x["bytes"] for x in v) / 1024, 1))
                       for s, v in by_src.items()), key=lambda r: -r[3])
    z_rows = [(z, len(v), round(statistics.median(x["ms"] for x in v), 1),
               round(pct_of([x["ms"] for x in v], .95), 1), round(sum(x["bytes"] for x in v) / 1024))
              for z, v in sorted(by_z.items())]
    return src_rows, z_rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("--concurrency", default="1,8,32")
    ap.add_argument("--zooms", default="14-18", help="MapLibre zooms, e.g. 14-18 or 15,17")
    ap.add_argument("--areas", default=",".join(AREAS))
    ap.add_argument("--corpus-only", action="store_true")
    ap.add_argument("--pool-size", type=int, default=20, help="Martin Postgres pool size (default 20)")
    ap.add_argument("--workers", type=int, default=0, help="Martin web workers (0 = default)")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    zs = [int(z) for part in a.zooms.split(",") for z in
          (range(int(part.split("-")[0]), int(part.split("-")[1]) + 1) if "-" in part else [part])]
    style = json.loads(STYLE.read_text())
    corpus = build_corpus(style, a.areas.split(","), zs)
    out = Path(a.out) if a.out else ROOT / "render" / "benchmarks" / ("mvt-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "corpus.json").write_text(json.dumps(corpus))
    per_z = defaultdict(int)
    for t in corpus:
        per_z[t["z"]] += 1
    print(f"corpus: {len(corpus)} tile requests; per zoom {dict(sorted(per_z.items()))}")
    if a.corpus_only:
        return

    rows, conc = [], {}
    procs = []
    try:
        # Uncached: every request is a PostGIS query.
        p, cfg = start_martin(3100, 0, a.pool_size, a.workers)
        procs.append((p, cfg))
        run_sequential(3100, corpus, "warmup", [])  # fills Postgres/OS caches, discarded
        for i in range(a.passes):
            run_sequential(3100, corpus, "uncached", rows)
        for w in map(int, a.concurrency.split(",")):
            conc[("uncached", w)] = run_concurrent(3100, corpus, w)
            print("uncached", conc[("uncached", w)])

        # Cached: pass 1 = cache miss (generation), later passes = hits.
        p, cfg = start_martin(3101, 512, a.pool_size, a.workers)
        procs.append((p, cfg))
        run_sequential(3101, corpus, "cache-miss", rows)
        for i in range(a.passes):
            run_sequential(3101, corpus, "cache-hit", rows)
        for w in map(int, a.concurrency.split(",")):
            conc[("cache-hit", w)] = run_concurrent(3101, corpus, w)
            print("cache-hit", conc[("cache-hit", w)])
    finally:
        for p, cfg in procs:
            p.terminate()
            os.unlink(cfg)

    with open(out / "tiles.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    md = [f"# MVT serving benchmark ({datetime.now():%Y-%m-%d %H:%M})", "",
          f"Corpus: {len(corpus)} tiles, areas {a.areas}, MapLibre z{zs[0]}-{zs[-1]}, Martin pool {a.pool_size}. "
          "Latencies in ms, full body received, gzip accepted.", ""]
    for phase, title in (("uncached", "Uncached (PostGIS query per request)"),
                         ("cache-miss", "Cache miss (first request through cached Martin)"),
                         ("cache-hit", "Cache hit")):
        src_rows, z_rows = summarize(rows, phase)
        md += [f"## {title}: by zoom", table(z_rows, ["z", "n", "p50", "p95", "total KiB/pass*"]), "",
               f"## {title}: by source (sorted by p95)",
               table(src_rows[:20], ["source", "n", "p50", "p95", "max", "mean KiB"]), ""]
    md += ["## Concurrency", table([(k[0], k[1], v["requests"], v["rps"], v["p50"], v["p95"], v["p99"], v["errors"])
                                    for k, v in conc.items()],
                                   ["mode", "workers", "requests", "req/s", "p50", "p95", "p99", "errors"]), "",
           "*total KiB summed over all passes of that phase."]
    bad = [r for r in rows if r["status"] not in (200, 204)]
    md += ["", f"Non-200/204 responses: {len(bad)}"]
    (out / "summary.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
