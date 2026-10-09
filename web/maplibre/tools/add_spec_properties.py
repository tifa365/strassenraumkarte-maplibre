#!/usr/bin/env python3
"""Add the strassenraumkarte layer-effect paint properties to maplibre-style-spec's v8.json.

Run inside a maplibre-style-spec checkout: python3 add_spec_properties.py src/reference/v8.json
Kept as the source of the style-spec patch (web/maplibre/patches/style-spec/), so the
properties are defined in one place rather than hand-edited JSON.
"""
import json
import sys
from collections import OrderedDict

SUPPORT = {"basic functionality": {"js": "6.13.0-srk"}}
ZOOM = {"interpolated": True, "parameters": ["zoom"]}
STEP = {"interpolated": False, "parameters": ["zoom"]}


def props(t: str) -> "OrderedDict[str, dict]":
    out = OrderedDict()
    if t in ("symbol", "circle"):
        out[f"{t}-layer-opacity"] = {
            "type": "number", "default": 1, "minimum": 0, "maximum": 1, "transition": True,
            "doc": f"Opacity applied to the layer as a whole, after it is drawn: overlapping features do not darken each other (as `fill-layer-opacity`).",
            "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-blend"] = {
        "type": "enum", "values": {"normal": {"doc": "Source over."}, "multiply": {"doc": "Darkens: result = source x backdrop."},
                                   "screen": {"doc": "Lightens: result = source + backdrop - source x backdrop."}},
        "default": "normal", "doc": "How the whole layer is composited onto what is below it (QGIS layer blend mode).",
        "sdk-support": SUPPORT, "expression": STEP, "property-type": "data-constant"}
    out[f"{t}-layer-draw-source"] = {
        "type": "boolean", "default": True,
        "doc": "Whether the layer itself is drawn. False draws only its shadow or glow (QGIS effect draw mode \"effect only\").",
        "sdk-support": SUPPORT, "expression": STEP, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-mode"] = {
        "type": "enum", "values": {"none": {"doc": "No effect."}, "drop": {"doc": "Blurred, translated copy of the layer's alpha, drawn below it."},
                                   "inner": {"doc": "Blurred, translated inverse alpha, drawn on top of the layer and masked by it."},
                                   "outer-glow": {"doc": "Blurred, spread alpha drawn below the layer."},
                                   "inner-glow": {"doc": "Blurred, spread inverse alpha drawn on top of the layer, masked by it."}},
        "default": "none", "doc": "A QGIS-style paint effect computed from the rendered layer (all features together).",
        "sdk-support": SUPPORT, "expression": STEP, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-color"] = {"type": "color", "default": "#000000", "transition": True,
        "doc": "Colour of the shadow or glow.", "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-opacity"] = {"type": "number", "default": 1, "minimum": 0, "maximum": 1, "transition": True,
        "doc": "Opacity of the shadow or glow.", "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-blur"] = {"type": "number", "default": 0, "minimum": 0, "units": "pixels", "transition": True,
        "doc": "Blur radius (QGIS blur level); the Gaussian's sigma is half of it.", "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-spread"] = {"type": "number", "default": 0, "minimum": 0, "units": "pixels", "transition": True,
        "doc": "Glow spread: the alpha is grown by this distance before blurring.", "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-translate"] = {"type": "array", "value": "number", "length": 2, "default": [0, 0], "units": "pixels",
        "transition": True, "doc": "Shadow offset [x, y], x east and y south, anchored to the map (it turns with the bearing).",
        "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    out[f"{t}-layer-shadow-blend"] = {
        "type": "enum", "values": {"normal": {"doc": "Source over."}, "multiply": {"doc": "Darkens, as QGIS shadows do."}},
        "default": "multiply", "doc": "How the shadow or glow is composited.", "sdk-support": SUPPORT, "expression": STEP, "property-type": "data-constant"}
    out[f"{t}-layer-group"] = {"type": "string", "default": "",
        "doc": "Consecutive layers with the same non-empty group are drawn into one offscreen image and composited once, "
               "with the first layer's `*-layer-group-opacity` (a QGIS layer drawn by several style layers). "
               "Each member keeps its own effects, blend and layer opacity inside the group.",
        "sdk-support": SUPPORT, "expression": STEP, "property-type": "data-constant"}
    out[f"{t}-layer-group-opacity"] = {"type": "number", "default": 1, "minimum": 0, "maximum": 1, "transition": True,
        "doc": "Opacity of the whole group, read from its first layer.", "sdk-support": SUPPORT, "expression": ZOOM, "property-type": "data-constant"}
    return out


def section_end(text: str, key: str) -> int:
    """Index of the closing brace of the top-level object `key` (string-aware brace matching)."""
    start = text.index(f'"{key}": {{') + len(f'"{key}": ')
    depth, i, in_string = 0, start, False
    while True:
        ch = text[i]
        if in_string:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1


def main() -> None:
    """Insert the properties as text at the end of each paint_* section; the rest stays byte-identical."""
    path = sys.argv[1]
    text = open(path).read()
    existing = json.loads(text)
    for t in ("fill", "line", "symbol", "circle"):
        new = [(n, d) for n, d in props(t).items() if n not in existing[f"paint_{t}"]]
        end = section_end(text, f"paint_{t}")
        body = text[:end].rstrip()
        indent = " " * 4
        snippet = "".join(
            ",\n" + indent + json.dumps(n) + ": " + json.dumps(d, indent=2).replace("\n", "\n" + indent)
            for n, d in new)
        text = body + snippet + "\n  " + text[end:]
    json.loads(text)  # still valid JSON
    open(path, "w").write(text)


if __name__ == "__main__":
    main()
