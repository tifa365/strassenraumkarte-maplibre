# MVT serving benchmark (2026-10-09 18:23)

Corpus: 5796 tiles, areas werbellinstr,hermannplatz,bridges, MapLibre z14-18, Martin pool 20. Latencies in ms, full body received, gzip accepted.

## Uncached (PostGIS query per request): by zoom
| z | n | p50 | p95 | total KiB/pass* |
|---|---|---|---|---|
| 14 | 2970 | 1.4 | 41.4 | 28447 |
| 15 | 3240 | 0.7 | 9.4 | 10903 |
| 16 | 4140 | 0.5 | 3.6 | 6075 |
| 17 | 3726 | 0.5 | 2.2 | 2054 |
| 18 | 3312 | 0.4 | 1.6 | 820 |

## Uncached (PostGIS query per request): by source (sorted by p95)
| source | n | p50 | p95 | max | mean KiB |
|---|---|---|---|---|---|
| tree | 381 | 1.7 | 94.3 | 279.1 | 16.7 |
| railway_ties | 381 | 0.4 | 83.0 | 294.4 | 10.7 |
| parking_cars | 381 | 2.3 | 80.3 | 124.9 | 10.9 |
| building_outline | 381 | 1.7 | 42.2 | 72.9 | 6.4 |
| building_lines | 243 | 2.0 | 36.4 | 64.0 | 4.6 |
| highway_area | 381 | 1.6 | 29.4 | 47.2 | 7.3 |
| highway | 381 | 1.6 | 24.0 | 39.4 | 11.0 |
| building_parts_dissolved_height | 381 | 2.1 | 17.1 | 36.1 | 7.8 |
| barrier_way_marker_polygons | 381 | 1.9 | 14.8 | 30.6 | 2.3 |
| feature_node | 381 | 1.2 | 13.1 | 47.4 | 8.5 |
| landuse | 381 | 1.3 | 10.5 | 24.2 | 6.1 |
| landuse_texture | 381 | 1.1 | 8.5 | 18.4 | 3.9 |
| tactile_paving | 381 | 0.9 | 7.9 | 18.2 | 1.3 |
| barrier_way | 381 | 1.0 | 7.3 | 21.0 | 5.3 |
| barrier_node | 381 | 0.8 | 6.1 | 13.4 | 3.7 |
| road_marking_way | 381 | 0.7 | 5.2 | 9.3 | 3.2 |
| building_height_step | 381 | 0.8 | 4.9 | 10.7 | 3.6 |
| highway_hashes | 381 | 1.1 | 4.9 | 22.2 | 0.9 |
| highway_area_outline | 381 | 0.8 | 4.2 | 8.6 | 2.8 |
| road_marking_polygon | 381 | 0.6 | 3.7 | 8.5 | 1.2 |

## Cache miss (first request through cached Martin): by zoom
| z | n | p50 | p95 | total KiB/pass* |
|---|---|---|---|---|
| 14 | 990 | 1.4 | 28.4 | 9630 |
| 15 | 1080 | 0.7 | 17.0 | 3657 |
| 16 | 1380 | 0.5 | 3.7 | 2040 |
| 17 | 1242 | 0.5 | 1.5 | 685 |
| 18 | 1104 | 0.4 | 1.1 | 273 |

## Cache miss (first request through cached Martin): by source (sorted by p95)
| source | n | p50 | p95 | max | mean KiB |
|---|---|---|---|---|---|
| railway_ties | 127 | 0.4 | 45.8 | 152.6 | 10.5 |
| tree | 127 | 1.1 | 43.0 | 106.3 | 17.1 |
| parking_cars | 127 | 2.9 | 34.1 | 71.4 | 12.4 |
| building_outline | 127 | 1.5 | 26.4 | 41.0 | 6.4 |
| building_parts_dissolved_height | 127 | 1.8 | 26.0 | 38.8 | 7.8 |
| barrier_way_marker_polygons | 127 | 1.7 | 23.1 | 92.9 | 2.3 |
| feature_node | 127 | 0.9 | 22.8 | 95.6 | 8.5 |
| barrier_node | 127 | 0.6 | 20.7 | 44.8 | 3.7 |
| highway_area | 127 | 1.6 | 19.6 | 26.3 | 7.3 |
| landuse | 127 | 1.0 | 19.1 | 22.0 | 6.1 |
| building_lines | 81 | 1.5 | 18.8 | 49.4 | 4.9 |
| highway_hashes | 127 | 0.9 | 17.8 | 22.7 | 0.9 |
| building_height_step | 127 | 0.7 | 17.6 | 28.7 | 3.6 |
| highway | 127 | 1.3 | 17.6 | 133.0 | 11.1 |
| road_marking_way | 127 | 0.8 | 16.6 | 24.6 | 3.1 |
| barrier_way | 127 | 0.7 | 15.6 | 19.5 | 5.3 |
| landuse_texture | 127 | 1.0 | 15.5 | 19.2 | 3.9 |
| tactile_paving | 127 | 1.0 | 15.1 | 16.8 | 1.3 |
| highway_service | 127 | 0.7 | 15.0 | 23.0 | 1.8 |
| separation | 127 | 0.4 | 13.9 | 21.2 | 0.4 |

## Cache hit: by zoom
| z | n | p50 | p95 | total KiB/pass* |
|---|---|---|---|---|
| 14 | 2970 | 0.2 | 3.4 | 28890 |
| 15 | 3240 | 0.1 | 1.2 | 10971 |
| 16 | 4140 | 0.1 | 0.5 | 6120 |
| 17 | 3726 | 0.1 | 0.2 | 2055 |
| 18 | 3312 | 0.1 | 0.1 | 818 |

## Cache hit: by source (sorted by p95)
| source | n | p50 | p95 | max | mean KiB |
|---|---|---|---|---|---|
| railway_ties | 381 | 0.1 | 9.4 | 41.9 | 10.5 |
| parking_cars | 381 | 0.5 | 6.8 | 13.7 | 12.4 |
| tree | 381 | 0.3 | 6.8 | 30.1 | 17.1 |
| feature_node | 381 | 0.3 | 3.0 | 9.0 | 8.5 |
| highway | 381 | 0.3 | 2.6 | 7.6 | 11.1 |
| highway_area | 381 | 0.2 | 1.9 | 10.7 | 7.3 |
| barrier_node | 381 | 0.2 | 1.6 | 4.1 | 3.7 |
| building_parts_dissolved_height | 381 | 0.2 | 1.3 | 2.6 | 7.8 |
| barrier_way | 381 | 0.1 | 1.2 | 3.2 | 5.3 |
| building_height_step | 381 | 0.2 | 1.2 | 4.0 | 3.6 |
| landuse | 381 | 0.2 | 1.2 | 3.0 | 6.1 |
| building_outline | 381 | 0.2 | 1.0 | 2.5 | 6.4 |
| building_lines | 243 | 0.2 | 0.9 | 1.4 | 4.9 |
| barrier_way_marker_polygons | 381 | 0.1 | 0.8 | 4.1 | 2.3 |
| landuse_texture | 381 | 0.1 | 0.8 | 6.2 | 3.9 |
| road_marking_way | 381 | 0.1 | 0.8 | 1.6 | 3.1 |
| highway_area_outline | 381 | 0.1 | 0.6 | 1.2 | 2.8 |
| road_marking_hatch | 381 | 0.1 | 0.6 | 1.9 | 1.5 |
| highway_hashes | 381 | 0.1 | 0.4 | 0.6 | 0.9 |
| road_marking_node | 381 | 0.1 | 0.4 | 1.2 | 1.1 |

## Concurrency
| mode | workers | requests | req/s | p50 | p95 | p99 | errors |
|---|---|---|---|---|---|---|---|
| uncached | 1 | 17388 | 442.6 | 0.6 | 7.2 | 32.5 | 0 |
| uncached | 8 | 17388 | 3320.7 | 0.6 | 8.9 | 31.2 | 0 |
| uncached | 32 | 17388 | 3400.3 | 3.8 | 24.0 | 130.1 | 0 |
| cache-hit | 1 | 17388 | 2580.7 | 0.2 | 1.2 | 4.2 | 0 |
| cache-hit | 8 | 17388 | 10273.0 | 0.5 | 1.9 | 5.7 | 0 |
| cache-hit | 32 | 17388 | 11016.7 | 2.1 | 7.4 | 14.5 | 0 |

*total KiB summed over all passes of that phase.

Non-200/204 responses: 0
