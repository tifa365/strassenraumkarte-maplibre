#!/usr/bin/env python3
"""Build the Parkraumkarte (parking map) style from web/style.json.

  scripts/build_parkingmap_style.py --latitude 48.126 --center 11.597,48.126 -> web/style.parkingmap.json

The parking map is the Straßenraumkarte basemap, muted by a white veil, with three layer groups
on top (tables from data/build_parkingmap.sh, served by Martin):

  density  parkingmap_density_hex   spaces per private car within 350 m, hexagons, raster z15-z16
  lots     parkingmap_lots/_labels  off-street lots and garages with "N" / "~N" (estimated) labels
  lanes    parkingmap_lanes         kerb-side parking lanes by orientation with capacity numbers, raster z17+;
           orange = restricted use (surveyed regulation), red dotted = no stopping, grey dotted =
           parkingmap_nodata (streets without any parking information)

web/style.json is never modified. Its ground-metre sizes are baked for Berlin's latitude
(1/cos(lat) = 1.6417 map units per metre, scripts/effects.py): every literal px-per-metre
operand (0.34385 at z14, 11.0032 at z19) is rescaled to --latitude. Layer zooms follow the
MapLibre convention of this port: style zoom = raster zoom - 1 (docs/MAPLIBRE_PARITY.md).
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BERLIN_MERCATOR_SCALE = 1.641711  # scripts/audit_maplibre_parity.py REFERENCE_LATITUDE
PX_PER_M_LITERALS = (0.34385, 11.0032)
GROUP_KEY = "strassenraumkarte:parkingmap"
# Colour says who the figure comes from, on every layer (kerb lines, areas, discs):
PURPLE = "#7b3fa0"   # City of Munich: surveyed kerb sides (Parkseiten) and the city's open data
ORANGE = "#ff8a00"   # OpenStreetMap: tagged or estimated from the mapped geometry
BLUE = "#1456b8"     # Parkraumwende München: crowdsourcing, adverts, own research
SOURCE_COLOURS = {"city": PURPLE, "osm": ORANGE, "parkraumwende": BLUE}
SOURCE_TEXT = {"city": "#4a2370", "osm": "#6b2d00", "parkraumwende": "#0b2f6b"}   # labels in the same hue, darker
CORE = "#1c1c1a"     # dark core line inside a kerb line: special use (charging, car sharing, disabled, taxi, bus, short-term)
RED = "#c0392b"      # no stopping / no parking (surveyed, 0 spaces)
GREY = "#9a9a9a"     # streets without any parking information
LOT = ORANGE             # parking lots and garages from OSM
LOT_EDGE = "#8f3d00"
# The label under a disc is the same for every data point, whatever its source: it appears at one zoom,
# in one size, and always says something: the number of spaces ("~" = estimated) or UNKNOWN.
COUNT_ZOOM = 14.5
COUNT_SIZE = ["interpolate", ["linear"], ["zoom"], COUNT_ZOOM, 11, 18, 14]
UNKNOWN = "k. A."        # keine Angabe: no count known
COUNT_TEXT = ["case", ["has", "capacity"],
              ["concat", ["case", ["coalesce", ["get", "estimated"], False], "~", ""], ["to-string", ["get", "capacity"]]],
              UNKNOWN]
COUNT_OPACITY = ["case", ["has", "capacity"], 1, 0.75]   # "k. A." a little lighter than a number
# A list entry whose count equals that of its OSM twin (property "agrees", scripts/build_parkingmap_points.py)
# does not repeat the number: the OSM lot prints it. The disc says "confirmed" without words: its rim takes
# the OSM colour instead of white.
IS_CONFIRMED = ["==", ["get", "agrees"], True]
COUNT_TEXT_LIST = ["case", IS_CONFIRMED, "", COUNT_TEXT]
DENSITY_MAX_ZOOM = 16    # the density cells are an overview: drawn below this zoom only (metadata density_max_zoom)
LANE_ZOOM = 16           # kerb lines are drawn from here; web/index.html reads it (metadata lane_zoom) for its zoom hint
LOT_AREA_ZOOM = 16       # below this an OSM lot is a disc (point_layers), from here its real area
# Parkraumwende München's list of garages and car parks (scripts/build_parkraumwende_garages.py): blue discs,
# apart from the orange OSM lots. Underground garages are the bulk of it and hardly exist as areas in OSM.
POINTS = WEB / "data" / "parkingmap_points.geojson"   # scripts/build_parkingmap_points.py
POINT_ZOOM = 12          # discs from here
CLUSTER_RADIUS_PX = 34   # discs closer than this merge into a cluster (a disc is about 24 px across)
CLUSTER_MAX_ZOOM = 15    # from the next zoom on every point stands alone (lots turn into areas at LOT_AREA_ZOOM)
PARKING_LETTERS = {"underground": "TG", "multi-storey": "PH", "surface": "P"}
RESTRICTED_USE = ["charging", "car_sharing", "disabled", "taxi", "bus", "short_term"]
BANDS = {  # spaces per private car within 350 m -> colour (red = deficit, green = surplus)
    "lt050": "#b2182b", "050_075": "#ef8a62", "075_090": "#fddbc7",
    "090_110": "#f7f7f7", "110_125": "#d9ef8b", "gt125": "#4dac26",
}
DASH = {"parallel": [4, 1.5], "diagonal": [2, 1.5], "perpendicular": [1, 1.5]}


def rescale(node: Any, factor: float) -> Any:
    """Multiply every px-per-metre literal in a style expression tree by factor."""
    if isinstance(node, list):
        return [rescale(x, factor) for x in node]
    if isinstance(node, dict):
        return {k: rescale(v, factor) for k, v in node.items()}
    if isinstance(node, float) and any(math.isclose(node, lit, rel_tol=1e-6) for lit in PX_PER_M_LITERALS):
        return round(node * factor, 5)
    return node


def tile_source(base: str, table: str) -> dict[str, Any]:
    return {"type": "vector", "tiles": [f"{base}/{table}/{{z}}/{{x}}/{{y}}"], "minzoom": 12, "maxzoom": 20,
            "attribution": "© <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap</a> contributors, "
                           "Statistik: Landeshauptstadt München (opendata.muenchen.de, dl-de/by-2.0)"}


def parking_layers() -> list[dict[str, Any]]:
    def layer(id_: str, group: str, **kw: Any) -> dict[str, Any]:
        return {"id": f"parkingmap-{id_}", "metadata": {GROUP_KEY: group}, **kw}

    band_colour = ["match", ["get", "band"], *[v for k, c in BANDS.items() for v in (k, c)], "rgba(0,0,0,0)"]
    # an area says what it is and how many spaces it has: "P ~107", "PH ~388", "TG 120"; "P k. A."
    # when no count is known. The letter comes from OSM parking=* (parking_type), in the letters of the
    # Parkraumwende discs; other values (rooftop, garage_boxes, ...) read as P.
    letter = ["match", ["get", "parking_type"], *[v for k, c in PARKING_LETTERS.items() for v in (k, c)], "P"]
    capacity_text = ["concat", letter,
                     ["case", ["has", "capacity"],
                      ["concat", " ", ["case", ["coalesce", ["get", "estimated"], False], "~", ""], ["to-string", ["get", "capacity"]]],
                      " " + UNKNOWN]]
    layers = [
        layer("density-fill", "density", type="fill", source="parkingmap_density_hex",
              **{"source-layer": "parkingmap_density_hex"}, maxzoom=DENSITY_MAX_ZOOM,
              layout={"visibility": "none"},   # off until switched on in the menu; hidden here, not after loading, so they never flash up
              paint={"fill-color": band_colour, "fill-opacity": 0.55}),
        layer("density-outline", "density", type="line", source="parkingmap_density_hex",
              **{"source-layer": "parkingmap_density_hex"}, maxzoom=DENSITY_MAX_ZOOM,
              layout={"visibility": "none"},
              paint={"line-color": "#ffffff", "line-width": 0.6, "line-opacity": 0.6}),
        layer("lots-fill", "lots", type="fill", source="parkingmap_lots", **{"source-layer": "parkingmap_lots"},
              minzoom=LOT_AREA_ZOOM, filter=["!=", ["get", "parking_type"], "underground"],
              paint={"fill-color": LOT, "fill-opacity": 0.85}),
        layer("lots-outline", "lots", type="line", source="parkingmap_lots", **{"source-layer": "parkingmap_lots"},
              minzoom=LOT_AREA_ZOOM, filter=["!", ["in", ["get", "parking_type"], ["literal", ["underground", "multi-storey"]]]],
              paint={"line-color": LOT_EDGE, "line-width": ["interpolate", ["linear"], ["zoom"], 14, 1, 18, 2.2]}),
        layer("lots-outline-covered", "lots", type="line", source="parkingmap_lots",
              **{"source-layer": "parkingmap_lots"}, minzoom=LOT_AREA_ZOOM,
              filter=["in", ["get", "parking_type"], ["literal", ["underground", "multi-storey"]]],
              paint={"line-color": LOT_EDGE, "line-width": ["interpolate", ["linear"], ["zoom"], 14, 1.2, 18, 2.6],
                     "line-dasharray": [3, 2]}),
        layer("lot-labels", "lots", type="symbol", source="parkingmap_lot_labels",
              **{"source-layer": "parkingmap_lot_labels"}, minzoom=LOT_AREA_ZOOM,   # with the areas
              layout={"text-field": capacity_text, "text-font": ["Noto Sans Regular"],
                      "text-size": ["interpolate", ["linear"], ["zoom"], LOT_AREA_ZOOM, 13, 18, 16],
                      "text-allow-overlap": False},
              paint={"text-color": "#1c1c1a", "text-halo-color": "#ffffff", "text-halo-width": 2}),
    ]
    # Parking lanes come in three selectable sources (web/index.html radio, one group visible at a time):
    #   lanes      merged: OSM-derived sides, surveyed numbers and regulations where the survey covers them,
    #              survey-only sides added (capacity_source / source_type say which)
    #   lanes_osm  OSM only: the *_osm columns, survey-only sides and survey overrides ignored
    #   survey     the city's Parkseiten as published, one line per surveyed kerb side
    thin = ["interpolate", ["exponential", 2], ["zoom"], 16, 1.2, 19, 2.5]
    wide = ["interpolate", ["exponential", 2], ["zoom"], 16, 2.5, 19, 6]
    core = ["interpolate", ["exponential", 2], ["zoom"], 16, 0.8, 19, 1.8]
    text_size = ["interpolate", ["linear"], ["zoom"], 16, 10, 19, 13]
    label_layout = {"symbol-placement": "line-center", "text-font": ["Noto Sans Regular"], "text-size": text_size,
                    "text-rotation-alignment": "map", "text-pitch-alignment": "map", "text-offset": [0, -0.9],
                    "text-max-angle": 30}
    sources = {
        "lanes": dict(table="parkingmap_lanes", cls="condition_class", total="way_capacity", visible=False,   # off until switched on in the menu
                      extra=[], label_extra=[["==", ["get", "label"], True]],
                      nodata=["!=", ["get", "surveyed"], True]),
        "lanes_osm": dict(table="parkingmap_lanes", cls="condition_class_osm", total="way_capacity_osm", visible=False,
                          extra=[["!=", ["get", "source_type"], "parkseite"]],
                          label_extra=[["==", ["get", "label"], True], ["!=", ["get", "source_type"], "parkseite"]],
                          nodata=None),
        "survey": dict(table="parkingmap_survey", cls="condition_class", total="capacity", visible=False,
                       extra=[], label_extra=[], nodata=None),
    }
    for group, src in sources.items():
        vis = {"visibility": "visible" if src["visible"] else "none"}
        tbl = src["table"]; sl = {"source-layer": tbl}
        # combined view: the city's where the surveyed number or the surveyed line is used, else OSM's
        if group == "lanes":
            from_city = ["any", ["==", ["get", "capacity_source"], "survey"], ["==", ["get", "source_type"], "parkseite"]]
            colour = ["case", from_city, PURPLE, ORANGE]
            text_colour = ["case", from_city, SOURCE_TEXT["city"], SOURCE_TEXT["osm"]]
        else:
            colour = PURPLE if group == "survey" else ORANGE
            text_colour = SOURCE_TEXT["city" if group == "survey" else "osm"]
        special_use = ["in", ["coalesce", ["get", src["cls"]], ""], ["literal", RESTRICTED_USE]]
        if src["nodata"] is not None or group == "lanes_osm":
            layers.append(layer(f"{group}-nodata", group, type="line", source="parkingmap_nodata",
                                **{"source-layer": "parkingmap_nodata"}, minzoom=LANE_ZOOM,
                                **({"filter": src["nodata"]} if src["nodata"] else {}), layout=dict(vis),
                                paint={"line-color": GREY, "line-dasharray": [1, 2], "line-width": thin, "line-opacity": 0.8}))
        layers.append(layer(f"{group}-nostopping", group, type="line", source=tbl, **sl, minzoom=LANE_ZOOM,
                            filter=["all", ["==", ["get", "position"], "no"], *src["extra"]], layout=dict(vis),
                            paint={"line-color": RED, "line-dasharray": [1, 2], "line-width": thin, "line-opacity": 0.9}))
        if group == "survey":  # orientation is not surveyed: one dash pattern
            orientations = {"all": DASH["parallel"]}
        else:
            orientations = DASH
        for orientation, dash in orientations.items():
            flt = [">", ["get", "capacity"], 0] if group == "survey" else [">", ["get", "capacity"], 0]
            of = [] if orientation == "all" else [["==", ["get", "orientation"], orientation]]
            layers.append(layer(f"{group}-{orientation}", group, type="line", source=tbl, **sl, minzoom=LANE_ZOOM,
                                filter=["all", flt, *of, *src["extra"]], layout={"line-cap": "butt", **vis},
                                paint={"line-color": colour, "line-opacity": 0.9, "line-dasharray": dash, "line-width": wide}))
        # special use is a thin dark line along the middle of the kerb line, whatever its source colour
        layers.append(layer(f"{group}-special", group, type="line", source=tbl, **sl, minzoom=LANE_ZOOM,
                            filter=["all", [">", ["get", "capacity"], 0], special_use, *src["extra"]], layout={"line-cap": "butt", **vis},
                            paint={"line-color": CORE, "line-width": core}))
        total = ["get", src["total"]]
        for suffix, minzoom, cond in (("", LANE_ZOOM, [">=", total, 8]), ("-small", LANE_ZOOM + 1, ["<", total, 8])):
            layers.append(layer(f"{group}-capacity{suffix}", group, type="symbol", source=tbl, **sl, minzoom=minzoom,
                                filter=["all", *src["label_extra"], [">", total, 0], cond],
                                layout={**label_layout, "text-field": ["to-string", total], **vis},
                                paint={"text-color": text_colour, "text-halo-color": "#ffffff", "text-halo-width": 1.5}))
    return layers


def point_layers() -> list[dict[str, Any]]:
    """The discs: every OSM lot and every entry of Parkraumwende's list, clustered.

    Discs that would overlap merge into one cluster showing how many they are; zooming in splits it up
    again (clustering of the GeoJSON source, see build()). The cluster symbol is drawn by the page. A single disc carries its letter and,
    from COUNT_ZOOM, its number of spaces underneath. A disc keeps its size on screen at every zoom.
    An OSM lot stops being a disc at LOT_AREA_ZOOM, where its real area is drawn instead.
    """
    origin = ["get", "origin"]
    colour = ["match", origin, "city", PURPLE, "parkraumwende", BLUE, ORANGE]
    text_colour = ["match", origin, "city", SOURCE_TEXT["city"], "parkraumwende", SOURCE_TEXT["parkraumwende"], SOURCE_TEXT["osm"]]
    letter = ["match", ["get", "kind"], *[v for k, c in PARKING_LETTERS.items() for v in (k, c)], "?"]
    single = ["!", ["has", "point_count"]]
    is_osm = ["==", origin, "osm"]
    common = {"source": "parkingmap_points", "metadata": {GROUP_KEY: "points"}, "minzoom": POINT_ZOOM}
    radius = ["interpolate", ["linear"], ["zoom"], 12, 12, 15, 11, 18, 13]
    layers: list[dict[str, Any]] = []
    # two sets of the same three layers: the OSM lots end where their areas begin, the others stay
    for name, flt, extra in (("osm", ["all", single, is_osm], {"maxzoom": LOT_AREA_ZOOM}),
                             ("list", ["all", single, ["!", is_osm]], {})):
        layers += [
            {"id": f"parkingmap-points-{name}-disc", "type": "circle", **common, **extra, "filter": flt,
             "paint": {"circle-color": colour, "circle-radius": radius,
                       "circle-stroke-color": ["case", IS_CONFIRMED, ORANGE, "#ffffff"],
                       "circle-stroke-width": ["case", IS_CONFIRMED, 3.5, 2]}},
            {"id": f"parkingmap-points-{name}-letter", "type": "symbol", **common, **extra, "filter": flt,
             "layout": {"text-field": letter, "text-font": ["Noto Sans Regular"],
                        # two letters must fit the disc (diameter 22-26 px)
                        "text-size": ["interpolate", ["linear"], ["zoom"], 12, 10.5, 15, 10, 18, 12],
                        "text-allow-overlap": True, "text-ignore-placement": True},
             "paint": {"text-color": "#ffffff"}},
            {"id": f"parkingmap-points-{name}-capacity", "type": "symbol", **common, **extra, "minzoom": COUNT_ZOOM, "filter": flt,
             "layout": {"text-field": COUNT_TEXT if name == "osm" else COUNT_TEXT_LIST, "text-font": ["Noto Sans Regular"],
                        "text-size": COUNT_SIZE, "text-anchor": "top", "text-offset": [0, 1.4], "text-allow-overlap": False},
             "paint": {"text-color": text_colour, "text-opacity": COUNT_OPACITY, "text-halo-color": "#ffffff", "text-halo-width": 2}},
        ]
    # Clusters are not drawn here: web/index.html draws each as a ring showing the shares of the sources
    # in it (clusterProperties n_city / n_parkraumwende / n_osm of the source, see build()).
    return layers


def build(style: dict[str, Any], latitude: float, center: list[float], zoom: float, veil: float) -> dict[str, Any]:
    scale = 1 / math.cos(math.radians(latitude))
    factor = scale / BERLIN_MERCATOR_SCALE
    out = rescale(style, factor)
    out["name"] = "Straßenraumkarte – Parkraumkarte"
    out["center"], out["zoom"] = center, zoom
    out["metadata"] = {**out.get("metadata", {}), GROUP_KEY: {
        "latitude": latitude, "mercator_scale": round(scale, 5), "px_per_m_factor": round(factor, 5),
        "groups": ["density", "lots", "points", "lanes", "lanes_osm", "survey", "luftbild", "cars"],
        "source_colours": SOURCE_COLOURS, "lane_zoom": LANE_ZOOM, "density_max_zoom": DENSITY_MAX_ZOOM,
        "lane_sources": {"lanes": "OSM + Stadt (kombiniert)", "survey": "nur amtliche Parkseiten", "lanes_osm": "nur OSM"}, "bands": BANDS, "dash": DASH, "veil_opacity": veil,
        "colours": {"special_use_core": CORE, "no_stopping": RED, "no_data": GREY}}}
    base = next(iter(style["sources"].values()))["tiles"][0].split("/{z}")[0].rsplit("/", 1)[0]
    for table in ("parkingmap_density_hex", "parkingmap_lots", "parkingmap_lot_labels", "parkingmap_lanes", "parkingmap_nodata", "parkingmap_survey"):
        out["sources"][table] = tile_source(base, table)
    out["sources"]["parkingmap_veil"] = {"type": "geojson", "data": {"type": "Feature", "properties": {}, "geometry": {
        "type": "Polygon", "coordinates": [[[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]]]}}}
    # Aerial imagery for comparison (toggle in index.html): Bavarian DOP20 WMS, 20 cm, CC BY 4.0 LDBV,
    # served as 512 px Web Mercator tiles under the parking layers; hidden until switched on.
    # The WMS answers single requests after 20-70 s now and then, which leaves holes in the picture,
    # so the tiles go through the relay of render/serve_web.py (short timeout, retries, disk cache).
    # The path is relative; web/index.html puts the page's origin in front.
    # 512 px tiles need a quarter of the requests; zoom 18 at 512 px is the image's native 20 cm,
    # deeper zooms enlarge those tiles instead of asking the server for more.
    out["sources"]["luftbild"] = {
        "type": "raster", "tileSize": 512, "minzoom": 12, "maxzoom": 18,
        "tiles": ["/luftbild/{z}/{x}/{y}.jpg"],
        "attribution": "Luftbild: <a href=\"https://geodaten.bayern.de/opengeodata/\">Bayerische Vermessungsverwaltung</a>, "
                       "DOP20, CC BY 4.0"}
    luftbild_layer = {"id": "parkingmap-luftbild", "type": "raster", "source": "luftbild",
                      "metadata": {GROUP_KEY: "luftbild"}, "layout": {"visibility": "none"},
                      "paint": {"raster-opacity": 1}}
    # the Straßenraumkarte's own parked cars stay in the style, hidden; the "Straßenraumkarte" background
    # option of index.html shows them so the drawn cars can be compared with the parking lanes
    basemap = []
    for l in out["layers"]:
        if (l.get("metadata") or {}).get("strassenraumkarte:effect-generated"):
            continue
        if l["id"] == "parking-cars":
            l = {**l, "metadata": {**l.get("metadata", {}), GROUP_KEY: "cars"}, "layout": {**l.get("layout", {}), "visibility": "none"}}
        basemap.append(l)
    first_label = next((i for i, l in enumerate(basemap) if l["id"].startswith("label-")), len(basemap))
    veil_layer = {"id": "parkingmap-veil", "type": "fill", "source": "parkingmap_veil", "metadata": {GROUP_KEY: "veil"},
                  "paint": {"fill-color": "#ffffff", "fill-opacity": veil}}
    first_after_background = 1 if basemap and basemap[0]["type"] == "background" else 0
    basemap = basemap[:first_after_background] + [luftbild_layer] + basemap[first_after_background:]
    first_label += 1
    out["layers"] = basemap[:first_label] + [veil_layer] + parking_layers() + basemap[first_label:]
    has_list = False
    if POINTS.exists():
        origins = {f["properties"]["origin"] for f in json.loads(POINTS.read_text(encoding="utf-8"))["features"]}
        has_list = bool(origins - {"osm"})
        count = lambda key: ["+", ["case", ["==", ["get", "origin"], key], 1, 0]]
        # the path is relative; web/index.html puts the page's origin in front
        out["sources"]["parkingmap_points"] = {
            "type": "geojson", "data": "/" + POINTS.relative_to(WEB).as_posix(),
            "cluster": True, "clusterRadius": CLUSTER_RADIUS_PX, "clusterMaxZoom": CLUSTER_MAX_ZOOM,
            "clusterProperties": {"n_city": count("city"), "n_parkraumwende": count("parkraumwende"), "n_osm": count("osm"),
                                  # a garage known to two sources is two points but one object (unit 0 on its OSM twin)
                                  "n_objects": ["+", ["coalesce", ["get", "unit"], 1]],
                                  # for a cluster that is one garage seen by two sources: its letter and its count
                                  "n_underground": ["+", ["case", ["==", ["get", "kind"], "underground"], 1, 0]],
                                  "n_multistorey": ["+", ["case", ["==", ["get", "kind"], "multi-storey"], 1, 0]],
                                  "capacity_max": ["max", ["coalesce", ["get", "capacity"], 0]]},
            "attribution": "Tiefgaragen und Parkhäuser: <a href=\"https://data.parkraumwende.de/\">Parkraumwende München</a>, CC BY 4.0"
                           if has_list else ""}
        out["layers"] += point_layers()
    out["metadata"][GROUP_KEY]["has_list"] = has_list
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--latitude", type=float, default=48.126, help="map latitude for ground-metre sizes")
    parser.add_argument("--center", default="11.597,48.126", help="initial lon,lat")
    parser.add_argument("--zoom", type=float, default=13, help="initial MapLibre zoom (raster zoom - 1)")
    parser.add_argument("--veil", type=float, default=0.55, help="white veil opacity over the basemap")
    parser.add_argument("--source", type=Path, default=WEB / "style.json")
    parser.add_argument("--out", type=Path, default=WEB / "style.parkingmap.json")
    args = parser.parse_args()
    style = json.loads(args.source.read_text(encoding="utf-8"))
    center = [float(x) for x in args.center.split(",")]
    out = build(style, args.latitude, center, args.zoom, args.veil)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    n = sum(1 for l in out["layers"] if (l.get("metadata") or {}).get(GROUP_KEY))
    print(f"{args.out}: {len(out['layers'])} layers ({n} parking map), px/m factor "
          f"{out['metadata'][GROUP_KEY]['px_per_m_factor']} for latitude {args.latitude}")


if __name__ == "__main__":
    main()
