#!/usr/bin/env python3
"""All disc points of the Parkraumkarte in one file -> web/data/parkingmap_points.geojson.

  python3 scripts/build_parkingmap_points.py

The map clusters its discs: where several would overlap they merge into one disc with their
number, which splits up again as one zooms in. Clustering works on one set of points, so the
two kinds of discs are written into one GeoJSON file:

  * the OSM lots and garages: one point per lot from the PostGIS table parkingmap_lot_labels
    (data/build_parkingmap.sh), origin "osm";
  * Parkraumwende München's list (data/munich/parkraumwende_parkraummap.csv, CC BY 4.0): origin
    "city" for the entries it took from the city's open data, "parkraumwende" for the rest.

Every point has: origin, kind (underground | multi-storey | surface | unknown), capacity (when
known), estimated, unit.

One garage is often known to two sources. link_twins() pairs a list entry with the nearest OSM
point of the same kind within MATCH_M. Nothing is hidden on the strength of that guess: both keep
their disc, each gets "twins" (the other record, for the popup), and the OSM one gets unit 0 so the
pair counts as one object in a cluster (every other point has unit 1). Where both give the same
number of spaces the list entry is marked "agrees". The database is the one of data/db_config.sh (DB_NAME, DB_HOST, DB_PORT, DB_USER).
"""
import argparse
import csv
import importlib.util
import json
import math
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "data" / "parkingmap_points.geojson"
CITY_GARAGE_SOURCE = "OpenData LHM"     # "Quelle" of the list's entries taken from the city
OSM_KINDS = ("underground", "multi-storey", "surface")
MATCH_M = 40.0                          # a list entry and an OSM point of the same kind this close are one garage

_spec = importlib.util.spec_from_file_location("build_parkraumwende_garages", Path(__file__).with_name("build_parkraumwende_garages.py"))
garages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(garages)

LOTS_SQL = """
SELECT json_build_object(
  'type', 'Feature',
  'geometry', json_build_object('type', 'Point', 'coordinates',
      json_build_array(round(ST_X(g)::numeric, 6), round(ST_Y(g)::numeric, 6))),
  'properties', json_strip_nulls(json_build_object(
      'osm_type', osm_type, 'osm_id', osm_id, 'parking_type', parking_type, 'access', access,
      'name', name, 'capacity', capacity, 'estimated', estimated)))
FROM (SELECT *, ST_Transform(geom, 4326) AS g FROM parkingmap_lot_labels ORDER BY id) q
"""


def osm_point(feature: dict) -> dict:
    """A lot from the database as a disc point: origin "osm", kind from OSM parking=*."""
    p = feature["properties"]
    kind = p.get("parking_type") if p.get("parking_type") in OSM_KINDS else "surface"
    return {**feature, "properties": {**p, "origin": "osm", "kind": kind}}


def list_point(feature: dict) -> dict:
    """An entry of Parkraumwende's list as a disc point: origin by where the entry comes from."""
    p = feature["properties"]
    origin = "city" if p.get("source") == CITY_GARAGE_SOURCE else "parkraumwende"
    return {**feature, "properties": {**p, "origin": origin, "estimated": False}}


def read_lots() -> list[dict]:
    env = os.environ
    command = ["psql", "--no-psqlrc", "-X", "-At", "-v", "ON_ERROR_STOP=1",
               "-h", env.get("DB_HOST", "localhost"), "-p", env.get("DB_PORT", "5433"),
               "-U", env.get("DB_USER", "postgres"), "-d", env.get("DB_NAME", "strassenraumkarte"), "-c", LOTS_SQL]
    out = subprocess.run(command, text=True, check=True, capture_output=True).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def distance_m(a: list[float], b: list[float]) -> float:
    """Ground distance of two lon/lat points; exact enough for a few dozen metres."""
    east = math.radians(b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2))
    north = math.radians(b[1] - a[1])
    return 6371008.8 * math.hypot(east, north)


def twin_of(feature: dict) -> dict:
    """What one record says about a garage, as shown in the other record's popup."""
    p = feature["properties"]
    keys = ("origin", "name", "capacity", "estimated", "osm_type", "osm_id", "id")
    return {k: p[k] for k in keys if p.get(k) is not None}


def link_twins(points: list[dict]) -> int:
    """Pair each list entry with the nearest OSM point of its kind within MATCH_M; return the pairs linked.

    Closest pairs first, each point in one pair at most. Sets `unit` on every point (0 on a paired OSM
    point, else 1) and `twins` on both members of a pair.
    """
    for f in points:
        f["properties"]["unit"] = 1
    osm = [f for f in points if f["properties"]["origin"] == "osm"]
    listed = [f for f in points if f["properties"]["origin"] != "osm"]
    candidates = sorted(
        ((distance_m(a["geometry"]["coordinates"], b["geometry"]["coordinates"]), i, j)
         for i, a in enumerate(listed) for j, b in enumerate(osm) if a["properties"]["kind"] == b["properties"]["kind"]),
        key=lambda c: c[0])
    used_listed, used_osm = set(), set()
    for distance, i, j in candidates:
        if distance > MATCH_M:
            break
        if i in used_listed or j in used_osm:
            continue
        used_listed.add(i); used_osm.add(j)
        a, b = listed[i], osm[j]
        a["properties"]["twins"], b["properties"]["twins"] = [twin_of(b)], [twin_of(a)]
        b["properties"]["unit"] = 0
        # same figure in both: the map prints it once, at the OSM lot, and "= OSM" at the list entry
        count = a["properties"].get("capacity")
        if count is not None and count == b["properties"].get("capacity"):
            a["properties"]["agrees"] = True
    return len(used_listed)


def build(lots: list[dict], list_rows: list[dict[str, str]]) -> dict:
    points = [osm_point(f) for f in lots] + [list_point(f) for f in garages.build(list_rows)["features"]]
    return {"type": "FeatureCollection", "features": points, "twin_pairs": link_twins(points)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", type=Path, default=garages.SOURCE, help="Parkraumwende's CSV; left out if the file is missing")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    rows = []
    if args.list.exists():
        with args.list.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle, delimiter=";"))
    collection = build(read_lots(), rows)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(collection, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    origins = {}
    for f in collection["features"]:
        origins[f["properties"]["origin"]] = origins.get(f["properties"]["origin"], 0) + 1
    print(f"{args.out}: {len(collection['features'])} points {origins}, {collection['twin_pairs']} garages linked across sources")


if __name__ == "__main__":
    main()
