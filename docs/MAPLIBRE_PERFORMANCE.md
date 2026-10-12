# MapLibre port: performance

Measured 2026-10-09 on an Apple M1 laptop, with everything on one machine (PostGIS 5433, Martin 1.14,
static server, headless Chrome for Testing). There is no real network in between, so the numbers show
what the software costs, not what a visitor on 4G would see. Sizes (the transfer figures) carry over to
real networks; times don't.

## Short answer

| Question | Result |
|---|---|
| How long does Martin take to produce a tile? | **Median 0.4–1.4 ms, p95 1.6–41 ms** (z18 → z14), straight from PostGIS with no cache. Worst single tile: 294 ms (`railway_ties`, z14). |
| How many tiles per second can it serve? | **~3,400 tiles/s uncached, ~11,000/s cached** on this machine, 0 errors at 32 concurrent clients. |
| How fast does a map view appear? | **0.4–0.9 s at z16–18, 1.0–1.3 s at z15, up to 3.8 s at z14**, on a first visit (GPU). Revisiting a view takes ~0.37 s, which is mostly MapLibre's 300 ms fade. |
| How fast does the page start? | **~1.7 s** to the first drawn map on a fast local link (style loaded after 1.6 s). |
| Smoothness | **60 fps** (the display limit) while panning and zooming on the M1 GPU. With software GL (no GPU) it drops to 2–3 fps. |
| Compared with the raster tiles? | Serving is the same order of magnitude (raster 0.2 ms/tile, ~3,000/s). Rendering is not comparable: QGIS needs **0.18–0.27 s per tile** (4–6 tiles/s per process), MapLibre needs none up front. |

**The server is not the bottleneck.** What slows the first visit is what the browser has to download and parse:
a 3.5 MB `style.json` and, above all, the sprite sheets. On a high-DPI display the sprites cost 16 MB, and in
the run below 48 MB of sprite traffic (see [Findings](#findings)).

## What was measured and how

Three scripts, all in `scripts/`, results in `render/benchmarks/`:

- `bench_mvt.py` builds a tile list from `web/style.json` (only sources with a visible layer at that zoom),
  then times it against private Martin instances on ports 3100/3101, so a Martin you already run is not
  touched. Viewport 1280×800 → ~12 vector tiles of 512 px per source; 3 areas (Werbellinstraße,
  Hermannplatz, Brücken, as in `parity_check.py`) × MapLibre z14–18 = **5,796 tile requests**.
  - *uncached*: Martin started with `-C 0`, so every request runs the PostGIS query. (Verified: 10 identical
    requests cost ~10× the database transactions with `-C 0`, versus once with the cache on.) Postgres'
    own buffers are warm: one untimed pass runs first.
  - *cache miss / cache hit*: Martin with a 512 MB cache; the first pass misses, later passes hit.
  - Requests send `Accept-Encoding: gzip` like a browser; latency is time until the whole body arrived.
- `bench_maplibre_client.js` drives the real `web/index.html` in headless Chrome: cold load, time from
  camera jump until all maps are loaded, frame intervals during a 4 s pan and a 4 s zoom, and the
  GPU-synced cost of a frame (`BENCH_ONLY=redraw`; `BENCH_ONLY=profile` for where it goes).
  Run with `--gpu` (Metal, the realistic case) and without (SwiftShader software GL, a worst case).
- `bench_raster.py` times the existing raster tiles for the same viewports via `render/preview_server.py`.
  The QGIS render speed comes from `render/full-berlin-z16-18/.render-completions.jsonl`
  (4,574 metatiles, one worker).

Reproduce:

```bash
render/serve_mvt.sh &                       # Martin on :3000 (the style's tile URL)
python3 -m http.server 8080 --directory web &
python3 scripts/bench_mvt.py                # ~2.5 min
node scripts/bench_maplibre_client.js --gpu # ~1 min; add --dpr 2 for retina
PREVIEW_TILES_DIR=render/full-berlin-z16-18 PREVIEW_PORT=8001 render/preview_server.py &
(cd scripts && python3 bench_raster.py --port 8001)
```

## Tile generation (Martin → PostGIS)

Per request, sequential, 3 passes; milliseconds.

| MapLibre z | tiles | uncached p50 | uncached p95 | cache hit p50 | cache hit p95 |
|---|---|---|---|---|---|
| 14 | 2,970 | 1.4 | 41.4 | 0.2 | 3.4 |
| 15 | 3,240 | 0.7 | 9.4 | 0.1 | 1.2 |
| 16 | 4,140 | 0.5 | 3.6 | 0.1 | 0.5 |
| 17 | 3,726 | 0.5 | 2.2 | 0.1 | 0.2 |
| 18 | 3,312 | 0.4 | 1.6 | 0.1 | 0.1 |

(36% of the requested tiles are empty, which is why the medians are so low; p95 shows the tiles with content.)

Slowest sources uncached (p95 over all zooms, ms): `tree` 94, `railway_ties` 83, `parking_cars` 80,
`building_outline` 42, `building_lines` 36, `highway_area` 29, `highway` 24. All of them have GiST indexes.
The cost is the amount of data at low zoom, not missing indexes: the z14 tile `railway_ties/14/8804/5374`
is 322 KB and takes ~270 ms.

Throughput (random order, 17,388 requests per row):

| mode | clients | requests/s | p50 ms | p95 ms | p99 ms | errors |
|---|---|---|---|---|---|---|
| uncached | 1 | 443 | 0.6 | 7.2 | 32.5 | 0 |
| uncached | 8 | 3,321 | 0.6 | 8.9 | 31.2 | 0 |
| uncached | 32 | 3,400 | 3.8 | 24.0 | 130.1 | 0 |
| cache hit | 1 | 2,581 | 0.2 | 1.2 | 4.2 | 0 |
| cache hit | 8 | 10,273 | 0.5 | 1.9 | 5.7 | 0 |
| cache hit | 32 | 11,017 | 2.1 | 7.4 | 14.5 | 0 |

Uncached throughput stops growing at 8 clients: that is where the 20-connection Postgres pool and the
machine's cores run out. A cache hit costs a tenth of that, so the cache buys capacity rather than latency.

## In the browser

First visit to a view (3 areas per zoom, HTTP cache off, GPU), from camera jump until every map has its
tiles and has stopped moving:

| MapLibre z | time to drawn | tile requests | tile transfer |
|---|---|---|---|
| 14 | 1.8–3.8 s | 276–414 | 2.2–4.6 MB |
| 15 | 1.0–1.3 s | 276–414 | 1.0–1.6 MB |
| 16 | 0.8–1.1 s | 423–564 | 0.6–1.2 MB |
| 17 | 0.6–0.8 s | 423 | 0.2–0.4 MB |
| 18 | 0.4–0.7 s | 376 | 0.1–0.2 MB |

Revisiting the same view takes 0.37 s at every zoom; that is the 300 ms fade, so drawing itself is cheap on a GPU.
Counts include all stacked maps. The 400+ requests per view come from ~40 sources × ~10 tiles.

Cold start of `index.html` (first-time visitor, empty cache; median of 3): map object 0.6–1.3 s,
style parsed 1.6–2.7 s, **first drawn map 1.7–2.8 s**. Transfer on that visit:

| Resource | DPR 1 | DPR 2 (retina) |
|---|---|---|
| `style.json` | 3.5 MB | 3.5 MB |
| sprites | 4.8 MB | **48 MB** |
| tiles at z15 start view | 1.4 MB | 1.4 MB |
| MapLibre + fonts + rest | 0.3 MB | 0.3 MB |

Frame times (GPU, 4 s linear pan at z17 and zoom z16→18): 60 fps, p99 16.8 ms, no frame over 50 ms.
This is capped by the display refresh, so it shows there is no jank but not how much headroom is left.
With software GL the same moves run at 2–3 fps (p95 0.6–0.8 s per frame) and a z17 view needs 1.2 s even when
every tile is already in memory. A machine without a working GPU path will feel like that.

## Effect variants (2026-10-12)

The four effect variants (`index.html?variant=a|b|c|d`, see `MAPLIBRE_EFFECTS_COMPARISON.md`) were
measured with `BENCH_ONLY=redraw node scripts/bench_maplibre_client.js --gpu --variant X`: a
synchronous redraw of every canvas, waited for on the GPU, median of 30 frames after 10 warm-up
frames, at MapLibre z15 and z17, 1280×800, DPR 1, M1.

**Measuring note.** Chrome's `gl.finish()` does not wait for the GPU on the Metal backend: it returns
once the commands are handed to the GPU process, which queues about 20 frames before it blocks.
Timed that way, the first 20 synchronous frames of C and D looked like 5–10 ms and the later ones
like 45–65 ms (the earlier "bimodal" D numbers). The benchmark now ends every frame with a 1×1
`readPixels`, which really waits; it costs about 5 ms of its own on this machine, included in every
number below. `BENCH_ONLY=profile` adds GL-call counts per frame and a per-layer timing (each
drawing layer synced on its own) that ranks layers; `EXT_disjoint_timer_query_webgl2` is unusable
here (it reports whole command buffers).

Milliseconds per frame, GPU-synced (the ~5 ms readback included); before = the state of 2026-10-09
measured the same way at Hermannplatz:

| | Werbellinstr. z15 | Werbellinstr. z17 | Hermannplatz z15 | Hermannplatz z17 | before, Hermannplatz z15 / z17 |
|---|---|---|---|---|---|
| A today | 13.7 | 13.2 | 19.5 | 12.1 | – |
| B stock emulation | 14.7 | 13.9 | 21.3 | 12.6 | – |
| C custom layers | 13.3 | 12.5 | 17.5 | 11.8 | 60 / 48 |
| D patched renderer | 25.0 | 20.5 | 28.5 | 16.2 | 96 / 70 |

What changed (commit "Speed up the C and D effect variants"):

- Both blur shaders ran a fixed 97-iteration loop per pixel whatever the blur; the loop bound is
  now a uniform (3 sigma), and blurs with sigma above 3 texels run on a 1/2 … 1/16 target.
- Every pass is scissored to the effect's screen rectangle (C: the triangulated geometry's bounding
  box; D: the bounding box of the bucket's vertices per tile, computed once from the uploaded
  arrays), grown by the blur's reach and the shadow offset. Small features (shelters, toilets,
  fountains, piers) cost a few pixels instead of five full-screen passes.
- C drew the silhouette twice (offset and unoffset); it draws it once and applies the offset in
  the composite. C also read six GL state parameters per effect (synchronous round trips); it
  assumes the canvas target now (no terrain).
- D no longer re-renders the tile clipping masks after every composite (the main target's stencil
  is untouched, so its bookkeeping is saved and restored), and tells the driver which attachments
  it need not keep.
- C re-triangulated every effect after every pan (150–290 ms on the first frame after `moveend`).
  It now rebuilds only when a tile arrived, the tile zoom changed or the view left the tiles of the
  last build, shares one unfiltered `querySourceFeatures` per source layer between the effects
  (filters are evaluated in `web/effects/index.js`), and waits until all tiles are loaded. A
  rebuild after a pan of a viewport width costs ~15 ms at z17 and 50–70 ms at z15; small pans none.

What remains: D composites 22 layers at z17 and 44 at z15 at Hermannplatz (the 14 effects plus the
layers whose QGIS opacity or blend mode it reproduces exactly); each full-screen composite is a
scratch clear, a draw, up to two blur passes and one or two composite passes, about 0.3 ms on the
M1. C's style approximates those opacity and blend layers per feature, as A does, so it only pays
for the effects. Lower resolutions for the blur were tried and rejected: no measurable gain and a
wider calibrated building shadow at z19.

With the display cap back on (the full benchmark, `--variant c|d --runs 2`): C and D pan at z17 and
zoom z16→18 at 60 fps, p95 16.8 ms, no frame over 50 ms (the 2026-10-09 runs had C at 11 fps and
D at 2 fps). Cold first draw 1.5–2.3 s, as for A.

Software GL (SwiftShader), Hermannplatz z15 / z17, the same measurement: A 754 / 435 ms, B 592 / 370,
C 831 / 442, D 1231 / 668. Nothing is usable without a GPU, as before.

## Against the raster tiles

| | Raster (QGIS) | Vector (MapLibre) |
|---|---|---|
| Time to produce one tile | 0.18–0.27 s CPU (z18–z16), 4–6 tiles/s per worker, 1.2–2.8 GB RSS | 0.4–1.4 ms median |
| Full Berlin z16–18 | 288,437 tiles, 14.8 h render time, 19.3 h wall clock, 2.5 GB | nothing to pre-render; PostGIS holds the data |
| Serving a stored tile | 0.2 ms, ~3,000/s | 0.1–0.2 ms cached, ~11,000/s |
| Data per screen (same ground scale) | 531 / 442 / 372 KiB at z16 / 17 / 18 | 1.0–1.6 MB / 0.6–1.2 MB / 0.2–0.4 MB at z15 / 16 / 17 |
| Needs a GPU in the browser | no | yes |
| Update after a data change | re-render the affected tiles | immediately (Martin cache aside) |

Raster is cheaper to ship per screen up to about MapLibre z16 (raster z17); at z17–18 vector is lighter.

## Findings

1. **Retina visitors download the 16 MB `sprite@2x.png` three times (48 MB).** `web/index.html` stacks three maps
   (one per layer-opacity group) and each one fetches the sprite. Chrome shared the 4.8 MB DPR 1 sprite between
   them, but not the 16 MB one. Fix: share one sprite across the maps, or shrink the sheet (not investigated what
   dominates it). This is the largest single cost for first load.
2. **`style.json` is 3.5 MB** and took ~1 s from map creation to a loaded style on this machine. The static server used
   here (`python3 -m http.server`) does not compress, so the 3.5 MB is the raw size; with gzip on a real host it
   will be much smaller. The parse cost comes from the 657 layers.
3. **z14 is expensive, not slow.** `railway_ties`, `tree`, `parking_cars` and `building_outline` account for most of
   the slow queries and the 2–4.6 MB per screen. Options: raise their `minzoom` (they currently start at the same
   zoom QGIS shows them, so check the visual cost first), thin `railway_ties` below z16, or serve low zooms from a
   simplified table.
4. **The cache is worth turning on in production, not for latency.** It changes 3.4k to 11k tiles/s per instance.
   `render/mvt/martin-config.yaml` sets no cache size; Martin's default is used.
5. **The server was never the weak point at this size.** Uncached p95 is ≤ 3.6 ms for z16–18 and the remaining
   risk is z14–15. Pre-generating PMTiles with `martin-cp` is therefore not necessary unless Postgres should be taken
   off the serving path for another reason (hosting, load).

## Limits of these numbers

- Local loopback, no latency or bandwidth limits: add transfer time for the sizes above on a real connection
  (e.g. 48 MB ≈ 38 s at 10 Mbit/s, 4.8 MB + 3.5 MB ≈ 7 s).
- Postgres and OS caches were warm for the "uncached" rows. A restart or a very large area will cost more.
- One M1 laptop; the DB was only used by the benchmark, with 20 pool connections.
- Frame timing is capped at 60 fps and the browser was headless. Check on real devices before promising smoothness
  on low-end hardware or phones.
- The tile list covers three Berlin areas at z14–18. Dense inner-city areas (Mitte, Kreuzberg) at z14 are likely
  worse than the sample; the 294 ms maximum came from a z14 tile.
- The style loaded and rendered without errors during these runs, but this is a speed test, not a parity test
  (see `MAPLIBRE_PARITY.md`).
