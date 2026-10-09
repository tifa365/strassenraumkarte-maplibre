#!/usr/bin/env python3
"""Extract every visible QGIS paint effect, layer blend mode, layer opacity and
ShapeburstFill from the project into a catalogue the MapLibre variants are held to.

Only effectively enabled layers count (the layer and all parent groups checked).
The 7 "highway (layered)" copies of a layer share one entry; `copies` says how many
enabled copies exist. Each effect keeps its owner: `renderer` (applied once to the
whole layer's output) or `symbol` (per feature, on one symbol layer), the category
value or rule it belongs to, and whether the source is drawn at all.

Usage:
  scripts/qgis_effects.py [--project style/strassenraumkarte.qgz] [--out docs/effects_catalogue.json]
"""
from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from audit_maplibre_parity import direct_options, effectively_enabled_qgis_layers, load_qgis_project, table_name

ROOT = Path(__file__).resolve().parents[1]

# Two different enums: a layer's <blendMode> is QgsPainting::BlendMode, an effect's
# blend_mode is QPainter::CompositionMode.
LAYER_BLEND = {"0": "normal", "2": "screen", "6": "multiply"}
EFFECT_BLEND = {"0": "normal", "13": "multiply", "14": "screen"}
EFFECT_KEYS = {
    "blur_level": ("blur", float), "blur_unit": ("blur_unit", str),
    "offset_angle": ("angle", float), "offset_distance": ("distance", float), "offset_unit": ("distance_unit", str),
    "color": ("color", str), "opacity": ("opacity", float), "blend_mode": ("blend", str),
    "spread": ("spread", float), "spread_unit": ("spread_unit", str), "draw_mode": ("draw_mode", int),
}


def rgba(value: str) -> str:
    """'35,35,35,255,rgb:...' -> '#232323' (alpha kept as #rrggbbaa when < 255)."""
    r, g, b, a = (int(v) for v in value.split(",")[:4])
    return f"#{r:02x}{g:02x}{b:02x}" + (f"{a:02x}" if a < 255 else "")


def effect_params(effect: ET.Element) -> dict[str, Any]:
    options = direct_options(effect)
    params: dict[str, Any] = {}
    for key, (name, cast) in EFFECT_KEYS.items():
        if key in options and options[key] != "":
            params[name] = cast(options[key])
    if "distance" in params and abs(params["distance"]) < 1e-9:
        params["distance"] = 0.0  # QGIS stores 5.55e-17 for "no offset"
    if "color" in params:
        params["color"] = rgba(params["color"])
    if "blend" in params:
        params["blend"] = EFFECT_BLEND.get(params["blend"], f"qpainter-{params['blend']}")
    # Glows take their colour from a colour ramp or single colour; single colour is color1.
    if effect.get("type") in {"outerGlow", "innerGlow"} and "single_color" in options:
        params["color"] = rgba(options["single_color"])
    return params


def enabled_effects(owner: ET.Element) -> tuple[list[dict[str, Any]], bool]:
    """Effects of the effect stack directly on `owner`, and whether the source is drawn."""
    stack = owner.find("effect[@type='effectStack']")
    # The stack's on/off switch is an XML attribute (enabled="0"), not one of its options.
    if stack is None or stack.get("enabled", "1") not in {"1", "true"} \
            or direct_options(stack).get("enabled", "1") not in {"1", "true"}:
        return [], True
    effects, draws_source = [], True
    for effect in stack.findall("effect"):
        kind = effect.get("type", "")
        enabled = direct_options(effect).get("enabled") == "1"
        if kind == "drawSource":
            draws_source = enabled
            # The source itself composited with a blend mode (e.g. Multiply road textures).
            blend = direct_options(effect).get("blend_mode", "0")
            if enabled and blend != "0":
                params = effect_params(effect)
                effects.append({"type": "sourceBlend", "blend": params["blend"], "opacity": params.get("opacity", 1.0)})
        elif enabled:
            effects.append({"type": kind, **effect_params(effect)})
    for effect in effects:  # draw_mode 1 = render the effect only
        if effect.get("draw_mode") == 1:
            draws_source = False
    return effects, draws_source


def symbol_selectors(renderer: ET.Element) -> list[tuple[str, dict[str, Any]]]:
    """(symbol name, selector) for every symbol the renderer uses."""
    kind = renderer.get("type")
    if kind == "categorizedSymbol":
        return [(c.get("symbol", ""), {"attribute": renderer.get("attr"), "value": c.get("value"), "render": c.get("render", "true")})
                for c in renderer.findall("categories/category")]
    if kind == "graduatedSymbol":
        return [(r.get("symbol", ""), {"attribute": renderer.get("attr"), "range": [r.get("lower"), r.get("upper")]})
                for r in renderer.findall("ranges/range")]
    if kind == "RuleRenderer":
        return [(r.get("symbol", ""), {"rule": r.get("label"), "filter": r.get("filter"), "scale": [r.get("scalemindenom"), r.get("scalemaxdenom")]})
                for r in renderer.iter("rule") if r.get("symbol") is not None and r.get("active", "1") != "0"]
    return [(s.get("name", ""), {}) for s in renderer.findall("symbols/symbol")]


def layer_entry(map_layer: ET.Element) -> dict[str, Any] | None:
    renderer = map_layer.find("renderer-v2")
    entry: dict[str, Any] = {
        "layer": map_layer.findtext("layername", ""),
        "table": table_name(map_layer),
        "opacity": float(map_layer.findtext("layerOpacity", "1") or 1),
        "blend": LAYER_BLEND.get(map_layer.findtext("blendMode", "0") or "0", "other"),
        "renderer_effects": [], "symbol_effects": [], "shapeburst": [],
    }
    if renderer is not None:
        effects, draws = enabled_effects(renderer)
        if effects:
            entry["renderer_effects"] = effects
            entry["renderer_draws_source"] = draws
        symbols = {s.get("name", ""): s for s in renderer.findall("symbols/symbol")}
        for name, selector in symbol_selectors(renderer):
            if selector.get("render") == "false" or name not in symbols:
                continue
            for index, symbol_layer in enumerate(symbols[name].findall("layer")):
                if symbol_layer.get("enabled", "1") == "0":
                    continue
                options = direct_options(symbol_layer)
                effects, draws = enabled_effects(symbol_layer)
                base = {"selector": selector, "symbol_layer": index, "class": symbol_layer.get("class"),
                        "fill": rgba(options["color"]) if options.get("color") else None}
                if effects:
                    entry["symbol_effects"].append({**base, "draws_source": draws, "effects": effects})
                if symbol_layer.get("class") == "ShapeburstFill":
                    entry["shapeburst"].append({**base, **{k: options.get(k) for k in (
                        "blur_radius", "max_distance", "distance_unit", "use_whole_shape", "ignore_rings", "color_type")},
                        "color": rgba(options["color"]) if options.get("color") else None,
                        "color2": rgba(options["gradient_color2"]) if options.get("gradient_color2") else None})
    interesting = (entry["renderer_effects"] or entry["symbol_effects"] or entry["shapeburst"]
                   or entry["opacity"] < 1 or entry["blend"] != "normal")
    return entry if interesting else None


def selector_label(selector: dict[str, Any]) -> str:
    if "value" in selector:
        return str(selector["value"])
    if "rule" in selector:
        return str(selector["rule"])
    if "range" in selector:
        return "-".join(str(v) for v in selector["range"])
    return "*"


def assign_keys(item: dict[str, Any]) -> None:
    """Stable keys a style layer names in metadata `strassenraumkarte:qgis-effect`.

    <layer>|opacity, <layer>|blend, <layer>|renderer|<type>[#n],
    <layer>|<selector>|<symbol layer>|<type>[#n], <layer>|<selector>|<symbol layer>|shapeburst
    """
    layer = item["layer"]
    keys: list[str] = []

    def unique(key: str) -> str:
        n, candidate = 1, key
        while candidate in keys:
            n += 1
            candidate = f"{key}#{n}"
        keys.append(candidate)
        return candidate

    if item["opacity"] < 1:
        item["opacity_key"] = unique(f"{layer}|opacity")
    if item["blend"] != "normal":
        item["blend_key"] = unique(f"{layer}|blend")
    for effect in item["renderer_effects"]:
        effect["key"] = unique(f"{layer}|renderer|{effect['type']}")
    for symbol in item["symbol_effects"]:
        for effect in symbol["effects"]:
            effect["key"] = unique(f"{layer}|{selector_label(symbol['selector'])}|{symbol['symbol_layer']}|{effect['type']}")
    for burst in item["shapeburst"]:
        burst["key"] = unique(f"{layer}|{selector_label(burst['selector'])}|{burst['symbol_layer']}|shapeburst")
    item["keys"] = keys


def catalogue_keys(catalogue_json: dict[str, Any]) -> list[str]:
    return [key for item in catalogue_json["entries"] for key in item["keys"]]


def catalogue(project: Path) -> dict[str, Any]:
    root = load_qgis_project(project)
    entries: dict[str, dict[str, Any]] = {}
    for map_layer in effectively_enabled_qgis_layers(root):
        entry = layer_entry(map_layer)
        if entry is None:
            continue
        key = json.dumps({k: v for k, v in entry.items() if k != "layer"}, sort_keys=True) + entry["layer"]
        if key in entries:
            entries[key]["copies"] += 1
        else:
            entries[key] = {**entry, "copies": 1}
    # Layers with effects whose every copy is hidden (a hidden copy of a visible layer, such as the
    # "highway (unlayered)" group, does not count).
    enabled_names = {l.findtext("layername", "") for l in effectively_enabled_qgis_layers(root)}
    excluded = sorted({
        layer.findtext("layername", "")
        for layer in root.findall(".//projectlayers/maplayer")
        if layer.findtext("layername", "") not in enabled_names and layer_entry(layer) is not None
    })
    items = sorted(entries.values(), key=lambda e: (e["layer"], e["table"] or ""))
    for i, item in enumerate(items):
        item["id"] = f"E{i + 1:02d}"
        assign_keys(item)
    return {"project": str(project.relative_to(ROOT)), "entries": items, "excluded_unchecked": excluded}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, default=ROOT / "style" / "strassenraumkarte.qgz")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "effects_catalogue.json")
    args = parser.parse_args()
    result = catalogue(args.project.resolve())
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    n_effects = sum(len(e["renderer_effects"]) + sum(len(s["effects"]) for s in e["symbol_effects"]) for e in result["entries"])
    print(f"{len(catalogue_keys(result))} catalogue items (effects, blend modes, layer opacities, shapeburst fills)")
    print(f"{len(result['entries'])} layers, {n_effects} distinct effects, "
          f"{sum(len(e['shapeburst']) for e in result['entries'])} shapeburst fills; "
          f"excluded (unchecked): {', '.join(result['excluded_unchecked'])}")
    for e in result["entries"]:
        bits = []
        if e["opacity"] < 1: bits.append(f"opacity {e['opacity']}")
        if e["blend"] != "normal": bits.append(e["blend"])
        bits += [f"R:{x['type']}" for x in e["renderer_effects"]]
        bits += [f"S:{x['type']}" for s in e["symbol_effects"] for x in s["effects"]]
        bits += ["shapeburst"] * len(e["shapeburst"])
        print(f"  {e['id']} {e['layer']} [{e['table']}] x{e['copies']}: {', '.join(bits)}")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
