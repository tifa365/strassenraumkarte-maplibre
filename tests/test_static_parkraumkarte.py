"""scripts/build_static_parkraumkarte.py: the style and page of the static copy."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_static_parkraumkarte", Path(__file__).resolve().parents[1] / "scripts" / "build_static_parkraumkarte.py")
static = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(static)

STYLE = {
    "sources": {
        "building": {"type": "vector", "tiles": ["http://x/building/{z}/{x}/{y}"], "minzoom": 12, "maxzoom": 20, "attribution": "© OSM"},
        "landuse": {"type": "vector", "tiles": ["http://x/landuse/{z}/{x}/{y}"], "minzoom": 9, "maxzoom": 20},
        "highway": {"type": "vector", "tiles": ["http://x/highway/{z}/{x}/{y}"], "minzoom": 14, "maxzoom": 20},
        "housenumber": {"type": "vector", "tiles": ["http://x/housenumber/{z}/{x}/{y}"], "minzoom": 17, "maxzoom": 20},
        "luftbild": {"type": "raster", "tiles": ["/luftbild/{z}/{x}/{y}.jpg"]},
        "parkingmap_points": {"type": "geojson", "data": "/data/parkingmap_points.geojson"},
    },
    "layers": [
        {"id": "background", "type": "background"},
        {"id": "aerial", "type": "raster", "source": "luftbild"},
        {"id": "buildings", "type": "fill", "source": "building", "source-layer": "building"},
        {"id": "landuse", "type": "fill", "source": "landuse", "source-layer": "landuse", "minzoom": 13},
        {"id": "roads", "type": "line", "source": "highway", "source-layer": "highway"},
        {"id": "numbers", "type": "symbol", "source": "housenumber", "source-layer": "housenumber"},
        {"id": "discs", "type": "circle", "source": "parkingmap_points"},
    ],
}


def test_static_style_folds_the_tile_sources_into_two_and_drops_the_aerial_image():
    style = static.static_style(STYLE)
    assert set(style["sources"]) == {"base", "detail", "parkingmap_points"}
    assert style["sources"]["base"]["tiles"] == ["/tiles/base/{z}/{x}/{y}.pbf.gz"]
    assert (style["sources"]["base"]["minzoom"], style["sources"]["detail"]["minzoom"]) == (12, 14)
    assert style["sources"]["detail"]["maxzoom"] == static.MAX_ZOOM
    assert static.static_style(STYLE, "11.5,48.1,11.6,48.2")["sources"]["base"]["bounds"] == [11.5, 48.1, 11.6, 48.2]
    by_id = {layer["id"]: layer for layer in style["layers"]}
    assert "aerial" not in by_id
    assert (by_id["buildings"]["source"], by_id["roads"]["source"], by_id["discs"]["source"]) == ("base", "detail", "parkingmap_points")
    assert by_id["buildings"]["source-layer"] == "building"            # the table name stays the layer inside the tile


def test_static_style_keeps_the_zoom_a_layer_was_served_from():
    by_id = {layer["id"]: layer for layer in static.static_style(STYLE)["layers"]}
    assert "minzoom" not in by_id["buildings"]       # its source started at the static source's zoom
    assert by_id["landuse"]["minzoom"] == 13          # the layer's own limit
    assert "minzoom" not in by_id["roads"]
    assert by_id["numbers"]["minzoom"] == 17          # its old source only served it from zoom 17
    assert STYLE["layers"][5].get("minzoom") is None  # the input is not changed


def test_tile_path_flips_the_row_from_tms_to_xyz():
    assert static.tile_path(0, 0, 0) == "0/0/0"
    assert static.tile_path(2, 1, 0) == "2/1/3"      # the southernmost TMS row is the last XYZ row
    assert static.tile_path(16, 34880, 42776) == f"16/34880/{2 ** 16 - 1 - 42776}"


def test_static_page_names_its_variant_on_the_html_tag():
    page = static.static_page('<!doctype html>\n<html lang="en">\n<head><title>Straßenraumkarte — MapLibre vector port</title></head></html>')
    assert '<html lang="de" data-variant="p" data-static>' in page and "Parkraumkarte München" in page
    with pytest.raises(ValueError):
        static.static_page("<body></body>")
