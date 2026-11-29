"""scripts/build_parkingmap_points.py: OSM lots and Parkraumwende's list as one set of disc points."""
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "build_parkingmap_points", Path(__file__).resolve().parents[1] / "scripts" / "build_parkingmap_points.py")
points = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(points)

LOT = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [11.6, 48.13]},
       "properties": {"osm_type": "W", "osm_id": 5, "parking_type": "rooftop", "capacity": 12, "estimated": True}}
ROW = {"ID": "7", "Name": "Welfenhöfe", "Typ": "Tiefgarage", "Plätze": "897", "Status": "aktiv",
       "Latitude": "48.12", "Longitude": "11.59", "Quelle": "Recherche"}


def test_build_marks_each_point_with_its_origin_and_kind():
    collection = points.build([LOT], [ROW, {**ROW, "ID": "8", "Quelle": points.CITY_GARAGE_SOURCE}])
    found = [(f["properties"]["origin"], f["properties"]["kind"]) for f in collection["features"]]
    # an OSM parking type without a letter of its own counts as a surface lot
    assert found == [("osm", "surface"), ("parkraumwende", "underground"), ("city", "underground")]
    osm, listed, _ = collection["features"]
    assert osm["properties"]["capacity"] == 12 and osm["properties"]["estimated"] is True
    assert listed["properties"]["capacity"] == 897 and listed["properties"]["estimated"] is False
    assert osm["geometry"] == LOT["geometry"]


def test_build_without_the_list_keeps_the_osm_lots():
    assert [f["properties"]["origin"] for f in points.build([LOT], [])["features"]] == ["osm"]


def at(east_m: float, origin: str, kind: str, **properties) -> dict:
    """A disc point `east_m` metres east of a fixed spot."""
    lon = 11.6 + east_m / (111320 * 0.6676)        # cos(48.13 deg)
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, 48.13]},
            "properties": {"origin": origin, "kind": kind, **properties}}


def test_link_twins_pairs_a_list_entry_with_the_osm_point_of_its_kind_nearby():
    listed = at(0, "city", "multi-storey", name="Salvatorgarage", capacity=452)
    osm = at(20, "osm", "multi-storey", osm_type="W", osm_id=91908412, capacity=452, estimated=False)
    other_kind = at(5, "osm", "surface", osm_type="W", osm_id=1)
    far = at(60, "osm", "multi-storey", osm_type="W", osm_id=2)
    assert points.link_twins([listed, osm, other_kind, far]) == 1
    assert listed["properties"]["twins"] == [{"origin": "osm", "capacity": 452, "estimated": False, "osm_type": "W", "osm_id": 91908412}]
    assert osm["properties"]["twins"] == [{"origin": "city", "name": "Salvatorgarage", "capacity": 452}]
    # the pair counts as one object in a cluster; everything else as one each
    assert [f["properties"]["unit"] for f in (listed, osm, other_kind, far)] == [1, 0, 1, 1]
    assert "twins" not in other_kind["properties"] and "twins" not in far["properties"]
    # both say 452: the list entry is marked as agreeing with OSM
    assert listed["properties"]["agrees"] is True and "agrees" not in osm["properties"]


def test_link_twins_marks_agreement_only_for_identical_known_counts():
    for theirs, ours in ((271, 270), (300, None), (None, None)):
        listed = at(0, "city", "underground", **({"capacity": theirs} if theirs else {}))
        osm = at(10, "osm", "underground", osm_type="N", osm_id=1, **({"capacity": ours} if ours else {}))
        assert points.link_twins([listed, osm]) == 1
        assert "agrees" not in listed["properties"]


def test_link_twins_gives_an_osm_point_to_the_closer_of_two_list_entries():
    near, further = at(10, "parkraumwende", "underground", id=1), at(30, "city", "underground", id=2)
    osm = at(0, "osm", "underground", osm_type="N", osm_id=7)
    assert points.link_twins([further, near, osm]) == 1
    assert osm["properties"]["twins"] == [{"origin": "parkraumwende", "id": 1}]
    assert "twins" not in further["properties"]
