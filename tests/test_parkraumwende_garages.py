"""scripts/build_parkraumwende_garages.py: list entries -> GeoJSON points."""
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "build_parkraumwende_garages", Path(__file__).resolve().parents[1] / "scripts" / "build_parkraumwende_garages.py")
garages = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(garages)

ROW = {"ID": "7", "Name": "Welfenhöfe", "Typ": "Tiefgarage", "Bewirtschaftungsart": "Dauerparken", "Plätze": "897",
       "Status": "aktiv", "Straße": "Welfenstr.", "Hausnummer": "22", "Latitude": "48.1200000000",
       "Longitude": "11.5900000000", "URL 1": "https://example.org", "Quelle": "Recherche",
       "Aktualisiert am": "2025-04-25 14:13:41"}


def test_feature_carries_kind_capacity_and_address():
    f = garages.feature(ROW)
    assert f["geometry"] == {"type": "Point", "coordinates": [11.59, 48.12]}
    assert f["properties"] == {"id": 7, "name": "Welfenhöfe", "kind": "underground", "typ": "Tiefgarage",
                               "use": "Dauerparken", "address": "Welfenstr. 22", "status": "aktiv",
                               "source": "Recherche", "url": "https://example.org", "updated": "2025-04-25",
                               "capacity": 897}


def test_entries_without_a_count_have_no_capacity_and_closed_or_unlocated_ones_are_dropped():
    assert "capacity" not in garages.feature({**ROW, "Plätze": ""})["properties"]
    assert garages.feature({**ROW, "Status": "geschlossen"}) is None
    assert garages.feature({**ROW, "Latitude": ""}) is None
    assert len(garages.build([ROW, {**ROW, "Status": "geschlossen"}])["features"]) == 1
