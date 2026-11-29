#!/usr/bin/env python3
"""Parkraumwende München's garage list -> web/data/parkraumwende_garagen.geojson.

  python3 scripts/build_parkraumwende_garages.py [--source data/munich/parkraumwende_parkraummap.csv]

The list (data.parkraumwende.de, CC BY 4.0) holds underground garages, multi-storey car parks and
open-air spaces collected by hand; OpenStreetMap knows few of the underground ones as areas. The
Parkraumkarte draws them as points of their own (scripts/build_parkingmap_style.py). Entries marked
closed and entries without coordinates are left out.
"""
import argparse
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "munich" / "parkraumwende_parkraummap.csv"
OUT = ROOT / "web" / "data" / "parkraumwende_garagen.geojson"
KINDS = {"Tiefgarage": "underground", "Parkhaus": "multi-storey", "Außenstellplatz": "surface"}
CLOSED = "geschlossen"


def number(text: str) -> float | None:
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def feature(row: dict[str, str]) -> dict | None:
    """One list entry as a GeoJSON point, or None when it cannot or should not be drawn."""
    lat, lon = number(row.get("Latitude", "")), number(row.get("Longitude", ""))
    if lat is None or lon is None or row.get("Status") == CLOSED:
        return None
    spaces = number(row.get("Plätze", ""))
    address = " ".join(v for v in (row.get("Straße", ""), row.get("Hausnummer", "")) if v)
    properties = {
        "id": int(row["ID"]), "name": row.get("Name", ""), "kind": KINDS.get(row.get("Typ", ""), "unknown"),
        "typ": row.get("Typ", ""), "use": row.get("Bewirtschaftungsart", ""), "address": address,
        "status": row.get("Status", ""), "source": row.get("Quelle", ""), "url": row.get("URL 1", ""),
        "updated": row.get("Aktualisiert am", "")[:10],
    }
    if spaces:
        properties["capacity"] = int(spaces)
    return {"type": "Feature", "properties": {k: v for k, v in properties.items() if v != ""},
            "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]}}


def build(rows: list[dict[str, str]]) -> dict:
    return {"type": "FeatureCollection", "features": [f for f in map(feature, rows) if f]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    with args.source.open(encoding="utf-8-sig", newline="") as handle:
        collection = build(list(csv.DictReader(handle, delimiter=";")))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(collection, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    kinds = {}
    for f in collection["features"]:
        kinds[f["properties"]["kind"]] = kinds.get(f["properties"]["kind"], 0) + 1
    print(f"{args.out}: {len(collection['features'])} entries {kinds}")


if __name__ == "__main__":
    main()
