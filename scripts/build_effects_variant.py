#!/usr/bin/env python3
"""Build an effects variant of the style from web/style.json (variant A).

  scripts/build_effects_variant.py b      -> web/style.b.json

Variant B: stock MapLibre 6.13, every QGIS effect in docs/effects_catalogue.json emulated with
what the style spec offers (see docs/MAPLIBRE_EFFECTS_COMPARISON.md):

- polygon drop shadows, inner shadows and glows: blurred line bands along the ring
  (outside, inside or under the fill), map-anchored translate for the QGIS offset;
  shadow-only symbols (QGIS draw mode 1) add a translated fill under the band
- line drop shadows: the line again, wider by the blur, blurred and translated, underneath
- symbol and circle shadows: pre-blurred silhouettes from web/sprite-fx (build_effect_sprites.py)
  with icon-translate anchored to the map, so the offset ignores each icon's rotation
- Screen / Multiply blends: white-alpha / black-alpha sprite variants
- layer opacity: fill-layer-opacity / line-layer-opacity (flatten, then fade) on fill and line layers

Every effect value comes from the catalogue by key; each generated layer is tagged with the keys
it implements, so scripts/audit_effects.py can check coverage. QGIS units: MapUnit = Web-Mercator
metres (ground metres x MERCATOR_SCALE), MM at 96 dpi (one MapLibre CSS px = one raster px).
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

import effect_tags
import thin_lines
from effects import PX_PER_M, _metres, _scaled, _translate

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MM_PX = 96 / 25.4
GENERATED = "strassenraumkarte:variant-generated"
KEEP_OPACITY = "strassenraumkarte:keep-opacity"  # index.html: do not force opacity 1 inside an opacity group
# Opacity factors tuned against QGIS pixels on top of the QGIS layer opacity (build_maplibre_strata.py):
# leave these layers per-feature so the tuning keeps meaning.
TUNED_OPACITY = {"landscape-ticks", "landscape-way-base"}
# Exact (flattened) layer opacity costs an offscreen pass per layer (MapLibre's own fill-/line-layer-opacity
# too): measured 4 -> ~50 ms per frame at z17 for the ~600 affected layers. Only where features overlap
# does flattening change the picture - tree crowns, and cars and trunks with their shadows. Everything
# else keeps the per-feature opacity of the stock style (tagged approx).
FLATTENED_OPACITY = {"tree crown|opacity", "parking cars|opacity", "trunk|opacity"}


# ---------------------------------------------------------------- catalogue and units

# What QGIS draws for an effect is not what its parameters say. The building drop shadow (blur 2,
# distance 1 map units, opacity 0.4, under a fill with symbol alpha 0.7) measured on QGIS 4.2.1
# renders of Hermannplatz at z19 (scripts/measure_shadow_profile.py --fit): a silhouette blurred with
# sigma 0.8 m, pushed out so that its 50 % line lies 1.0 m outside the wall (gain 4.4 in our shadow
# model: alpha = min(1, gain x blurred)), offset only 0.2 m to the north-east, at an effective
# opacity of 0.10 (Multiply). The entries below replace the catalogue's values for the renderers
# (blur = 2 sigma, spread = (gain - 1) sigma / 2), in map units like the catalogue, trimmed once
# against captures of the three variants (same script, same block). Measured for buildings only;
# whether QGIS's other drop shadows deviate the same way is not known.
MERCATOR_SCALE = 1.6417  # map units per ground metre (effects.py)
CALIBRATED: dict[str, dict[str, Any]] = {
    "building_parts_dissolved_height|*|0|dropShadow": {
        "blur": 1.5 * MERCATOR_SCALE, "spread": 0.9 * MERCATOR_SCALE, "distance": 0.2 * MERCATOR_SCALE,
        "angle": 40.0, "opacity": 0.10,
        # QGIS's shadow also fades as the map zooms out (plateau 20 levels at raster z19, 13 at z18 and
        # z17), which a ground-metre model does not: opacity by MapLibre zoom (raster zoom - 1).
        "opacity_zoom": [[16, 0.06], [17, 0.065], [18, 0.10]],
    },
}


def opacity_expression(effect: dict[str, Any]) -> Any:
    """The effect's opacity, zoom-interpolated when calibrated so (CALIBRATED opacity_zoom)."""
    if "opacity_zoom" in effect:
        return ["interpolate", ["linear"], ["zoom"], *(v for z, o in effect["opacity_zoom"] for v in (z, o))]
    return round(effect.get("opacity", 1), 4)


class Catalogue:
    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text())
        self.effects: dict[str, dict[str, Any]] = {}
        for entry in data["entries"]:
            for effect in entry["renderer_effects"]:
                self.effects[effect["key"]] = effect
            for symbol in entry["symbol_effects"]:
                for effect in symbol["effects"]:
                    self.effects[effect["key"]] = {**effect, "draws_source": symbol["draws_source"]}
            for burst in entry["shapeburst"]:
                self.effects[burst["key"]] = burst
        self.keys = {k for entry in data["entries"] for k in entry["keys"]}
        for key, measured in CALIBRATED.items():
            self.effects[key] = {**self.effects[key], **measured, "calibrated": True}

    def __getitem__(self, key: str) -> dict[str, Any]:
        if key not in self.effects:
            raise KeyError(f"not in catalogue: {key}")
        return self.effects[key]


def _erfc_inv(y: float) -> float:
    """Inverse of erfc on (0, 2) by bisection (no scipy here)."""
    lo, hi = -6.0, 6.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if math.erfc(mid) > y:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def px(value: float, unit: str) -> Any:
    """A QGIS length as MapLibre px: zoom-scaled for map units, constant for mm."""
    if unit == "MapUnit":
        return _scaled(_metres(value))
    if unit == "MM":
        return round(value * MM_PX, 4)
    if unit in ("Pixel", "RenderMetersInMapUnits"):
        return value
    raise ValueError(f"unit {unit}")


def times(value: Any, factor: float) -> Any:
    """Multiply a number or a zoom interpolation's outputs."""
    if isinstance(value, (int, float)):
        return round(value * factor, 5)
    if isinstance(value, list) and value[:1] == ["interpolate"]:
        head, stops = value[:3], value[3:]
        return head + [v if i % 2 == 0 else times(v, factor) for i, v in enumerate(stops)]
    return ["*", factor, value]


def ppm(zoom: float) -> float:
    (z0, p0), (z1, p1) = PX_PER_M
    return p0 * 2 ** (zoom - z0) if z1 != z0 else p0


def plus(width: Any, extra_m: float | None = None, extra_px: float = 0) -> Any:
    """A line width plus extra ground metres (zoom-scaled) and/or constant px."""
    def extra(zoom: float) -> float:
        return (extra_m or 0) * ppm(zoom) + extra_px
    if isinstance(width, (int, float)):
        if extra_m:
            return ["interpolate", ["exponential", 2], ["zoom"]] + [
                v for z, _ in PX_PER_M for v in (z, round(width + extra(z), 5))]
        return round(width + extra_px, 5)
    if isinstance(width, list) and width[:1] == ["interpolate"] and width[2] == ["zoom"]:
        head, stops = width[:3], width[3:]
        out = list(head)
        for zoom, value in zip(stops[0::2], stops[1::2]):
            add = round(extra(zoom), 5)
            out += [zoom, round(value + add, 5) if isinstance(value, (int, float)) else ["+", value, add]]
        return out
    raise ValueError(f"cannot widen {json.dumps(width)[:80]}")


def ink_preserving_opacity(width: Any, blur: float, unit: str, opacity: float) -> Any:
    """Opacity for a blurred copy of a line so it carries no more ink than the line itself.

    A blur spreads a line's ink, it does not add any. MapLibre's line-blur is a linear ramp: a
    line of width w + 2b with blur 2b has alpha min(1, (w/2 + b - |d|) / 2b), so its ink is
    (w/2 + b)^2 / 2b where the source line's is w. Scale by 2bw / (w/2 + b)^2 (at most 1).
    Hairlines (fences at w < 1 px) thus cast a faint shadow, as QGIS's blur does.
    """
    def factor(w: Any, b: float) -> Any:
        if isinstance(w, (int, float)):
            return round(opacity * min(1.0, 2 * b * w / (w / 2 + b) ** 2), 5) if b > 0 else opacity
        return ["*", opacity, ["min", 1, ["/", ["*", 2 * b, w], ["^", ["+", ["/", w, 2], b], 2]]]]

    def blur_px(zoom: float) -> float:
        return _metres(blur) * ppm(zoom) if unit == "MapUnit" else blur * MM_PX
    if isinstance(width, list) and width[:1] == ["interpolate"] and width[2] == ["zoom"]:
        head, stops = width[:3], width[3:]
        out = list(head)
        for zoom, w in zip(stops[0::2], stops[1::2]):
            out += [zoom, factor(w, blur_px(zoom))]
        return out
    if isinstance(width, (int, float)):
        return ["interpolate", ["exponential", 2], ["zoom"]] + [v for z, _ in PX_PER_M for v in (z, factor(width, blur_px(z)))]
    raise ValueError(f"cannot derive ink for width {json.dumps(width)[:80]}")


def translate(effect: dict[str, Any]) -> Any | None:
    distance = effect.get("distance", 0)
    if not distance:
        return None
    unit = effect.get("distance_unit", "MapUnit")
    if unit == "MapUnit":
        return _translate(_metres(distance), effect.get("angle", 0))
    d = distance * MM_PX
    angle = math.radians(effect.get("angle", 0))
    return ["literal", [round(math.sin(angle) * d, 4), round(-math.cos(angle) * d, 4)]]


def rgba(color: str) -> str:
    return color[:7]


# ---------------------------------------------------------------- style surgery

class Builder:
    def __init__(self, style: dict[str, Any], catalogue: Catalogue) -> None:
        self.style = style
        self.cat = catalogue
        self.inserts: list[tuple[str, str, dict[str, Any]]] = []  # (anchor id, before|after, layer)
        self.cannot: dict[str, str] = {}

    def copies(self, base: str) -> list[dict[str, Any]]:
        """Every stratum copy of a layer (or the layer itself)."""
        found = [l for l in self.style["layers"] if effect_tags.base_id(l) == base]
        if not found:
            raise KeyError(f"no layer {base}")
        return found

    def add(self, anchor: dict[str, Any], where: str, layer: dict[str, Any], keys: dict[str, str],
            extra_filter: Any = None) -> None:
        layer = copy.deepcopy(layer)
        base = effect_tags.base_id(anchor)
        layer["id"] = f"{layer['id']}@{base}{anchor['id'][len(base):]}"  # one effect can serve several layers
        filters = [f for f in (anchor.get("filter"), extra_filter) if f is not None]
        if filters:
            layer["filter"] = filters[0] if len(filters) == 1 else ["all", *filters]
        for key in ("minzoom", "maxzoom"):
            if key in anchor and key not in layer:
                layer[key] = anchor[key]
        meta = layer.setdefault("metadata", {})
        meta[GENERATED] = True
        for key in ("strassenraumkarte:stratum", "strassenraumkarte:group-opacity"):
            if key in anchor.get("metadata", {}):
                meta[key] = anchor["metadata"][key]
        if "strassenraumkarte:group-opacity" in meta:
            meta[KEEP_OPACITY] = True
        effect_tags.tag(layer, keys)
        self.inserts.append((anchor["id"], where, layer))

    def for_copies(self, base: str, where: str, make: Callable[[dict[str, Any]], dict[str, Any]],
                   keys: dict[str, str], extra_filter: Any = None) -> None:
        for anchor in self.copies(base):
            self.add(anchor, where, make(anchor), keys, extra_filter)

    def apply_inserts(self) -> None:
        before, after = defaultdict(list), defaultdict(list)
        for anchor, where, layer in self.inserts:
            (before if where == "before" else after)[anchor].append(layer)
        layers = []
        for layer in self.style["layers"]:
            layers += before[layer["id"]] + [layer] + after[layer["id"]]
        self.style["layers"] = layers

    # -- emulation primitives ------------------------------------------------------

    @staticmethod
    def source_of(anchor: dict[str, Any]) -> dict[str, Any]:
        return {"source": anchor["source"], "source-layer": anchor.get("source-layer", anchor["source"])}

    def ring_band(self, id_: str, anchor: dict[str, Any], effect: dict[str, Any], side: str,
                  opacity: float | None = None, color: str | None = None) -> dict[str, Any]:
        """A blurred band along polygon rings. side: under (centred on the ring, the fill hides the
        inner half), outside, inside. MVT exterior rings have the outside left (negative offset)."""
        unit = effect.get("blur_unit", "MapUnit")
        blur = effect.get("blur", 0)
        spread = effect.get("spread", 0) if effect["type"].endswith("Glow") else 0
        band = blur + spread
        paint: dict[str, Any] = {
            "line-color": color or rgba(effect.get("color", "#000000")),
            "line-opacity": round(opacity if opacity is not None else effect.get("opacity", 1), 4),
        }
        if side == "under":
            paint["line-width"] = px(2 * blur, unit)
            paint["line-blur"] = px(2 * blur, unit)
        else:
            paint["line-width"] = px(band, unit)
            paint["line-blur"] = px(blur, unit)
            paint["line-offset"] = px(band / 2 * (-1 if side == "outside" else 1), unit)
        if (t := translate(effect)) is not None:
            paint["line-translate"] = t
            paint["line-translate-anchor"] = "map"
        return {"id": id_, "type": "line", **self.source_of(anchor), "layout": {"line-join": "round"}, "paint": paint}

    def silhouette(self, id_: str, anchor: dict[str, Any], effect: dict[str, Any]) -> dict[str, Any]:
        """The shape itself at shadow opacity, translated (QGIS draw mode 1: shadow only)."""
        paint: dict[str, Any] = {"fill-color": rgba(effect.get("color", "#000000")),
                                 "fill-opacity": round(effect.get("opacity", 1), 4), "fill-antialias": False}
        if (t := translate(effect)) is not None:
            paint["fill-translate"] = t
            paint["fill-translate-anchor"] = "map"
        return {"id": id_, "type": "fill", **self.source_of(anchor), "paint": paint}

    def polygon_effect(self, key: str, base: str, extra_filter: Any = None, opacity_scale: float = 1.0) -> None:
        """Any QGIS polygon effect on the polygons drawn by layer `base`."""
        effect = self.cat[key]
        kind = effect["type"]
        name = "fx-" + key.replace("|", "-").replace(" ", "_").replace("(", "").replace(")", "").replace("*", "all")
        tag = {key: "approx"}
        if kind == "dropShadow":
            # 0.75: a linear blur ramp falls off faster than QGIS's blur (calibrated in effects.py)
            op = effect.get("opacity", 1) * opacity_scale
            if not effect.get("draws_source", True):
                self.for_copies(base, "before", lambda a: self.silhouette(name + "-fill", a, {**effect, "opacity": op}),
                                tag, extra_filter)
                self.for_copies(base, "before", lambda a: self.ring_band(name, a, effect, "outside", op * 0.5), tag, extra_filter)
            else:
                self.for_copies(base, "before", lambda a: self.ring_band(name, a, effect, "under", op * 0.75), tag, extra_filter)
        elif kind == "innerShadow":
            self.for_copies(base, "after", lambda a: self.ring_band(name, a, effect, "inside",
                                                                    effect.get("opacity", 1) * 0.75 * opacity_scale),
                            tag, extra_filter)
        elif kind == "innerGlow":
            self.for_copies(base, "after", lambda a: self.ring_band(name, a, effect, "inside"), tag, extra_filter)
        elif kind == "outerGlow":
            self.for_copies(base, "after", lambda a: self.ring_band(name, a, effect, "outside"), tag, extra_filter)
        else:
            raise ValueError(kind)

    def calibrated_building_shadow_line(self) -> None:
        """A's building-shadow line (effects.py) with the measured QGIS profile (CALIBRATED).

        MapLibre's line-blur ramps alpha from 0 at the edge to 1 `blur` px inward, so a line of width w
        centred on the outline is solid out to w/2 - blur and fades to nothing at w/2: the 50 % line
        sits at w/2 - blur/2. QGIS: solid to 0.6 m, 50 % at 1.0 m, gone by 1.6 m.
        """
        measured = self.cat["building_parts_dissolved_height|*|0|dropShadow"]
        sigma_m = _metres(measured["blur"]) / 2
        gain = 1 + 2 * _metres(measured["spread"]) / sigma_m
        # alpha = min(1, gain x 0.5 erfc(d / (sigma sqrt 2))): solid where erfc >= 2 / gain, faint below 0.2 / gain
        solid_m = sigma_m * math.sqrt(2) * _erfc_inv(2 / gain)
        zero_m = sigma_m * math.sqrt(2) * _erfc_inv(0.2 / gain)
        for layer in self.style["layers"]:
            if effect_tags.base_id(layer) == "building-shadow":
                layer["paint"].update({
                    "line-opacity": opacity_expression(measured),
                    "line-width": _scaled(2 * zero_m), "line-blur": _scaled(zero_m - solid_m),
                    "line-translate": _translate(_metres(measured["distance"]), measured["angle"]),
                    "line-translate-anchor": "map",
                })

    def line_shadow(self, key: str, base: str, extra_filter: Any = None) -> None:
        effect = self.cat[key]
        unit = effect.get("blur_unit", "MapUnit")
        blur = effect.get("blur", 0)
        name = "fx-" + key.replace("|", "-").replace(" ", "_").replace("(", "").replace(")", "")

        def make(anchor: dict[str, Any]) -> dict[str, Any]:
            width = anchor["paint"]["line-width"]
            if unit == "MapUnit":
                wider = plus(width, extra_m=2 * _metres(blur))
            else:
                wider = plus(width, extra_px=2 * blur * MM_PX)
            paint = {"line-color": rgba(effect.get("color", "#000000")),
                     "line-opacity": ink_preserving_opacity(width, blur, unit, effect.get("opacity", 1)),
                     "line-width": wider, "line-blur": px(2 * blur, unit)}
            if (t := translate(effect)) is not None:
                paint["line-translate"] = t
                paint["line-translate-anchor"] = "map"
            layout = {k: v for k, v in anchor.get("layout", {}).items() if k in ("line-cap", "line-join")}
            return {"id": name, "type": "line", **self.source_of(anchor), "layout": layout, "paint": paint}
        self.for_copies(base, "before", make, {key: "approx"}, extra_filter)

    def icon_shadow(self, key: str, base: str, sprite_prefix: str, extra_filter: Any = None,
                    opacity: float | None = None) -> None:
        effect = self.cat[key]
        name = "fx-" + key.replace("|", "-").replace(" ", "_").replace("(", "").replace(")", "")

        def rename(expression: Any) -> Any:
            if isinstance(expression, str):
                return f"fx:{sprite_prefix}-{expression}"
            if isinstance(expression, list):
                if expression[:1] == ["get"]:
                    return ["concat", f"fx:{sprite_prefix}-", expression]
                if expression[:1] == ["match"]:  # input stays, outputs renamed
                    return expression[:2] + [rename(v) if i % 2 == 1 or i == len(expression[2:]) - 1 else v
                                             for i, v in enumerate(expression[2:])]
                if expression[:1] == ["step"]:
                    return expression[:2] + [rename(v) if i % 2 == 0 else v for i, v in enumerate(expression[2:])]
                if expression[:1] == ["image"]:
                    return ["image", rename(expression[1])]
            raise ValueError(f"cannot rename icon expression {json.dumps(expression)[:80]}")

        def make(anchor: dict[str, Any]) -> dict[str, Any]:
            layout = {k: v for k, v in anchor["layout"].items() if k.startswith("icon-") or k == "symbol-sort-key"}
            layout["icon-image"] = rename(anchor["layout"]["icon-image"])
            layout["icon-allow-overlap"] = True
            layout["icon-ignore-placement"] = True
            paint: dict[str, Any] = {"icon-opacity": round(opacity if opacity is not None else effect.get("opacity", 1), 4)}
            if (t := translate(effect)) is not None:
                paint["icon-translate"] = t
                paint["icon-translate-anchor"] = "map"
            return {"id": name, "type": "symbol", **self.source_of(anchor), "layout": layout, "paint": paint}
        self.for_copies(base, "before", make, {key: "approx"}, extra_filter)

    def circle_shadow(self, key: str, base: str) -> None:
        effect = self.cat[key]
        blur_m = _metres(effect.get("blur", 0))
        name = "fx-" + key.replace("|", "-").replace(" ", "_")

        def make(anchor: dict[str, Any]) -> dict[str, Any]:
            radius = anchor["paint"]["circle-radius"]
            paint = {"circle-color": rgba(effect.get("color", "#000000")),
                     "circle-opacity": round(effect.get("opacity", 1), 4),
                     "circle-radius": plus(radius, extra_m=blur_m), "circle-blur": 0.6,
                     "circle-pitch-alignment": "map"}
            if (t := translate(effect)) is not None:
                paint["circle-translate"] = t
                paint["circle-translate-anchor"] = "map"
            return {"id": name, "type": "circle", **self.source_of(anchor), "paint": paint}
        self.for_copies(base, "before", make, {key: "approx"})

    # -- variant B -----------------------------------------------------------------

    def native_layer_opacity(self) -> None:
        """fill-/line-layer-opacity instead of the factor multiplied into each feature."""
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for layer in self.style["layers"]:
            meta = layer.get("metadata", {})
            factor = meta.get(thin_lines.LAYER_FACTOR_KEY)
            if factor is None or layer["type"] not in ("fill", "line") or effect_tags.base_id(layer) in TUNED_OPACITY:
                continue
            opacity_keys = [k for k in meta.get(effect_tags.EFFECT_KEY, {}) if k.endswith("|opacity") and k in FLATTENED_OPACITY]
            for key in opacity_keys:
                groups[(key, meta.get("strassenraumkarte:stratum", ""))].append(layer)
        for (key, _stratum), layers in groups.items():
            # one MapLibre layer per QGIS layer and stratum flattens exactly what QGIS flattens
            fidelity = "native" if len(layers) == 1 else "approx"
            for layer in layers:
                meta, paint = layer["metadata"], layer.setdefault("paint", {})
                factor = meta.pop(thin_lines.LAYER_FACTOR_KEY)
                if layer["type"] == "fill":
                    paint["fill-opacity"] = meta.get("strassenraumkarte:opacity-base", 1)
                else:
                    paint["line-opacity"] = meta.get(thin_lines.BASE_OPACITY_KEY, 1)
                    thin_lines.compensate(layer)
                paint[f"{layer['type']}-layer-opacity"] = factor
                meta["strassenraumkarte:layer-opacity"] = factor
                meta[effect_tags.EFFECT_KEY][key] = fidelity

    def multiply_sprites(self) -> None:
        """Landuse and pitch surface textures: the black-alpha Multiply sprites the road textures use."""
        families = {"surface-concrete-": "surface-concrete-multiply-", "surface-paving-stones-": "surface-paving-stones-multiply-",
                    "surface-sett-11-": "surface-sett-11-multiply-", "surface-sett-6-": "surface-sett-6-multiply-",
                    "surface-sett-8_5-": "surface-sett-8_5-multiply-"}

        def swap(value: Any) -> Any:
            if isinstance(value, str):
                for plain, multiply in families.items():
                    if value.startswith(plain) and "multiply" not in value:
                        return multiply + value[len(plain):]
                return value
            if isinstance(value, list):
                return [swap(v) for v in value]
            return value
        sprites = json.loads((WEB / "sprite.json").read_text())
        for layer in self.style["layers"]:
            base = effect_tags.base_id(layer)
            if not base.startswith(("landuse-surface-", "pitch-surface-")) or "fill-pattern" not in layer.get("paint", {}):
                continue
            swapped = swap(layer["paint"]["fill-pattern"])
            names = [v for v in json.dumps(swapped).split('"') if "multiply" in v]
            if swapped != layer["paint"]["fill-pattern"] and all(any(s.startswith(n.split("-r")[0]) for s in sprites) for n in names):
                layer["paint"]["fill-pattern"] = swapped

    def water(self) -> None:
        burst, depth = "water body|*|2|shapeburst", "water body (depth effect)|*|0|shapeburst"
        # ShapeburstFill white 20 % at the shore fading to 0 over 3 map units: an inner glow band
        b = self.cat[burst]
        glow = {"type": "innerGlow", "blur": float(b["max_distance"]), "blur_unit": b.get("distance_unit") or "MapUnit",
                "spread": 0, "color": "#ffffff", "opacity": 0.2}
        self.for_copies("water-fill", "after", lambda w: self.ring_band("fx-water-shapeburst", w, glow, "inside"), {burst: "approx"})
        # Depth effect (transparent at the shore to blue 100 mm, about 380 px, inland; layer opacity 0.15):
        # stock MapLibre cannot clip a line band to its polygon, so a 380 px inner band spills across
        # narrow rivers onto the buildings beside them. On Berlin's waters QGIS's ramp stays nearly
        # transparent at these zooms; leave it out rather than draw it wrongly.
        for key in ("water body (depth effect)|*|0|shapeburst", "water body (depth effect)|opacity"):
            self.cannot[key] = ("stock MapLibre cannot clip a 100 mm (about 380 px) inner gradient to the polygon; "
                                "it would spill across narrow waters (QGIS's ramp stays nearly transparent there)")

    def variant_b(self) -> None:
        c = ["get", "class"]
        self.native_layer_opacity()
        self.multiply_sprites()
        self.calibrated_building_shadow_line()
        # lines
        for base in ("feature-way-pier", "feature-way-lines", "feature-way-bus-platform"):
            self.line_shadow("feature_way (background)|renderer|dropShadow", base)
        # feature polygons
        for cls in ("chimney", "toilets", "waste_disposal", "recycling"):
            self.polygon_effect(f"feature_polygon (middleground)|{cls}|0|dropShadow", "feature-polygon-middle-fill", ["==", c, cls])
        for cls in ("mast", "shelter", "pier"):
            self.polygon_effect(f"feature_polygon (background)|{cls}|0|dropShadow", "feature-polygon-background-fill", ["==", c, cls])
        self.polygon_effect("feature_polygon (background)|fountain|0|innerShadow", "feature-polygon-background-fill", ["==", c, "fountain"])
        # landuse
        for cls in ("forest", "wood", "trees", "shrub", "shrubbery", "tundra"):
            self.polygon_effect(f"landuse|{cls}|0|dropShadow", "landuse-fill", ["==", c, cls])
        self.polygon_effect("landuse|glacier|0|innerGlow", "landuse-fill", ["==", c, "glacier"])
        self.polygon_effect("landuse|swimming_pool|0|innerShadow", "landuse-fill", ["==", c, "swimming_pool"])
        self.polygon_effect("scrub (width shade)|scrub|0|dropShadow", "landuse-scrub-fill")
        self.polygon_effect("sandpit|renderer|innerShadow", "playground-sandpit-pattern")
        # bridge shade: QGIS draws only the blurred shadow of the shrunken bridge polygons
        self.polygon_effect("bridge_shade|renderer|dropShadow", "bridge-shade-fill")
        for anchor in self.copies("bridge-shade-fill"):
            anchor.setdefault("layout", {})["visibility"] = "none"
        self.water()
        # symbols and circles
        # QGIS fades cars and their shadow together by the layer opacity (0.67); in B the cars carry
        # that 0.67 per icon, so the shadow gets it too.
        self.icon_shadow("parking cars|renderer|dropShadow", "parking-cars", "shadow-b0.8",
                         opacity=self.cat["parking cars|renderer|dropShadow"]["opacity"] * 0.67)
        self.icon_shadow("tree crown|tree|0|dropShadow", "tree-crown", "shadow-b3", ["==", ["get", "natural"], "tree"])
        self.icon_shadow("tree crown|shrub|0|dropShadow", "tree-crown", "shadow-b1.5", ["==", ["get", "natural"], "shrub"])
        self.circle_shadow("trunk|renderer|dropShadow", "tree-trunk")
        self.cannot["dog park|opacity"] = "the dog-park paw pattern itself is not ported (README: not ported)"
        self.apply_inserts()
        # Multiple sprite sheets: "default" keeps the existing image names, "fx" holds the effect sprites.
        self.style["sprite"] = [{"id": "default", "url": self.style["sprite"]}, {"id": "fx", "url": "sprite-fx"}] \
            if isinstance(self.style["sprite"], str) else self.style["sprite"]
        meta = self.style.setdefault("metadata", {})
        meta[effect_tags.CANNOT_KEY] = self.cannot
        meta["strassenraumkarte:variant"] = "b"


# ---------------------------------------------------------------- variant D (patched renderer)

EFFECT_OF = "strassenraumkarte:effect-of"  # an effect-only copy of this layer id
OPACITY_FACTOR = "strassenraumkarte:qgis-layer-opacity-pending"
MODES = {"dropShadow": "drop", "innerShadow": "inner", "outerGlow": "outer-glow", "innerGlow": "inner-glow"}


class BuilderD(Builder):
    """Variant D: MapLibre 6.13 with web/maplibre/patches (layer blend, draw-source, layer shadows).

    Every QGIS effect is drawn by the renderer from the layer's own rendered alpha. A QGIS layer
    with several effects becomes the layer plus one effect-only copy per further effect
    ({type}-layer-draw-source: false), drop shadows and outer glows below it, inner ones above.
    """

    def shadow_paint(self, t: str, effect: dict[str, Any], zoom_blur: Any = None) -> dict[str, Any]:
        unit = effect.get("blur_unit", "MapUnit")
        paint: dict[str, Any] = {
            f"{t}-layer-shadow-mode": MODES[effect["type"]],
            f"{t}-layer-shadow-color": rgba(effect.get("color", "#000000")),
            f"{t}-layer-shadow-opacity": opacity_expression(effect),
            f"{t}-layer-shadow-blur": zoom_blur if zoom_blur is not None else px(effect.get("blur", 0), unit),
            # QGIS shadows multiply, glows blend normally (catalogue "blend"); glows built here default to normal
            f"{t}-layer-shadow-blend": "multiply" if effect.get("blend", "normal" if effect["type"].endswith("Glow") else "multiply") == "multiply" else "normal",
        }
        if effect.get("spread"):
            paint[f"{t}-layer-shadow-spread"] = px(effect["spread"], effect.get("spread_unit", "MapUnit"))
        if (tr := translate(effect)) is not None:
            paint[f"{t}-layer-shadow-translate"] = tr
        return paint

    def effect_copy(self, key: str, base: str, extra_filter: Any = None, fidelity: str = "native",
                    layer_opacity: float | None = None, zoom_blur: Any = None) -> None:
        effect = self.cat[key]
        where = "after" if effect["type"] in ("innerShadow", "innerGlow") else "before"
        name = "fx-" + key.replace("|", "-").replace(" ", "_").replace("(", "").replace(")", "").replace("*", "all")

        def make(anchor: dict[str, Any]) -> dict[str, Any]:
            t = anchor["type"]
            layer = {k: copy.deepcopy(v) for k, v in anchor.items() if k not in ("id", "filter", "metadata", "minzoom", "maxzoom")}
            layer["id"] = name
            layer["paint"] = {**layer.get("paint", {}), f"{t}-layer-draw-source": False, **self.shadow_paint(t, effect, zoom_blur)}
            if layer_opacity is not None:
                layer["paint"][f"{t}-layer-opacity"] = layer_opacity
            if t == "symbol":  # the copy only casts the icon's shadow
                layer["layout"] = {k: v for k, v in layer.get("layout", {}).items() if not k.startswith("text-")}
            layer["metadata"] = {EFFECT_OF: anchor["id"]}
            return layer
        self.for_copies(base, where, make, {key: fidelity}, extra_filter)

    def effect_on(self, key: str, base: str, fidelity: str = "native", draw_source: bool = True, zoom_blur: Any = None) -> None:
        """The effect on the layer itself (its only effect, or QGIS draws only the effect)."""
        effect = self.cat[key]
        for layer in self.copies(base):
            t = layer["type"]
            layer["paint"].update(self.shadow_paint(t, effect, zoom_blur))
            if not draw_source:
                layer["paint"][f"{t}-layer-draw-source"] = False
            effect_tags.tag(layer, {key: fidelity})

    def layer_groups(self) -> None:
        """QGIS layer opacity as a layer group: the QGIS layer's style layers in one stratum plus the
        effect copies made from them are drawn into one image and faded once, as QGIS does."""
        layers = self.style["layers"]
        index = {l["id"]: i for i, l in enumerate(layers)}
        members: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        factors: dict[tuple[str, str], float] = {}
        for layer in layers:
            meta = layer.get("metadata", {})
            for key in [k for k in meta.get(effect_tags.EFFECT_KEY, {}) if k.endswith("|opacity")]:
                if meta.get(GENERATED) and EFFECT_OF not in meta:
                    continue  # stand-alone effect layers (carriageway, water depth) carry their own opacity
                if OPACITY_FACTOR not in meta:
                    continue  # hand-tuned per-feature opacity (TUNED_OPACITY) stays as it is
                group = (key, meta.get("strassenraumkarte:stratum", ""))
                members[group].append(layer)
                factors[group] = meta.pop(OPACITY_FACTOR)
        by_id = {l["id"]: l for l in layers}
        for group, found in members.items():
            for layer in list(found):  # effect copies of members join the group
                for other in layers:
                    if other.get("metadata", {}).get(EFFECT_OF) == layer["id"] and other not in found:
                        found.append(other)
            positions = sorted(index[l["id"]] for l in found)
            contiguous = positions[-1] - positions[0] + 1 == len(positions)
            name = f"{group[0].removesuffix('|opacity')}|{group[1]}"
            for layer in found:
                t = layer["type"]
                layer["paint"][f"{t}-layer-group"] = name
                layer["paint"][f"{t}-layer-group-opacity"] = factors[group]
                layer["paint"].pop(f"{t}-layer-opacity", None)
                tags = layer.setdefault("metadata", {}).setdefault(effect_tags.EFFECT_KEY, {})
                if group[0] in tags or EFFECT_OF not in layer["metadata"]:
                    tags[group[0]] = "native" if contiguous else "approx"
        del by_id

    def merge_effect_copies(self) -> None:
        """Effect copies of the same layer with identical effect settings differ only in their class
        filter (QGIS has one symbol per category): merge them into one copy with a combined filter,
        so the renderer pays the offscreen passes once instead of once per class."""
        def signature(layer: dict[str, Any]) -> str:
            meta = layer.get("metadata", {})
            return json.dumps([meta.get(EFFECT_OF), layer["type"], layer.get("source"), layer.get("paint"),
                               layer.get("layout"), layer.get("minzoom"), layer.get("maxzoom")], sort_keys=True)
        merged: list[dict[str, Any]] = []
        run: list[dict[str, Any]] = []  # consecutive copies of one layer (one side of it)

        def flush() -> None:
            # within a run the copies are independent effects of the same layer: their order does not matter
            by_signature: dict[str, dict[str, Any]] = {}
            for layer in run:
                key = signature(layer)
                if key not in by_signature:
                    by_signature[key] = layer
                    merged.append(layer)
                    continue
                first = by_signature[key]
                if first.get("filter") is not None and layer.get("filter") is not None:
                    first["filter"] = ["any", first["filter"], layer["filter"]]
                else:
                    first.pop("filter", None)
                effect_tags.tag(first, layer.get("metadata", {}).get(effect_tags.EFFECT_KEY, {}))
                first["id"] = first["id"].split("+")[0] + "+merged"
            run.clear()

        for layer in self.style["layers"]:
            of = layer.get("metadata", {}).get(EFFECT_OF)
            if of is None or (run and run[0]["metadata"][EFFECT_OF] != of):
                flush()
            if of is None:
                merged.append(layer)
            else:
                run.append(layer)
        flush()
        before = len(self.style["layers"])
        self.style["layers"] = merged
        self.merged_away = before - len(merged)

    def remove(self, *bases: str) -> None:
        self.style["layers"] = [l for l in self.style["layers"] if effect_tags.base_id(l) not in bases]

    def native_layer_opacity_all(self) -> None:
        """Layer opacity for fill, line, symbol and circle layers (symbol/circle need the patch)."""
        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for layer in self.style["layers"]:
            meta = layer.get("metadata", {})
            for key in [k for k in meta.get(effect_tags.EFFECT_KEY, {}) if k.endswith("|opacity") and k in FLATTENED_OPACITY]:
                groups[(key, meta.get("strassenraumkarte:stratum", ""))].append(layer)
        for (key, _), layers in groups.items():
            fidelity = "native" if len(layers) == 1 else "approx"
            for layer in layers:
                meta, paint, t = layer["metadata"], layer.setdefault("paint", {}), layer["type"]
                factor = meta.pop(thin_lines.LAYER_FACTOR_KEY, None)
                if factor is None:  # tree crowns (group-opacity) and parking cars (icon opacity)
                    factor = meta.pop("strassenraumkarte:group-opacity", None) or (0.67 if key == "parking cars|opacity" else None)
                    # the per-icon opacity was the stock stand-in (crowns: forced to 1 inside the
                    # opacity canvas in index.html); the layer opacity replaces it
                    paint["icon-opacity"] = 1
                if factor is None or effect_tags.base_id(layer) in TUNED_OPACITY:
                    continue
                if t == "fill":
                    paint["fill-opacity"] = meta.get("strassenraumkarte:opacity-base", paint.get("fill-opacity", 1))
                elif t == "line":
                    paint["line-opacity"] = meta.get(thin_lines.BASE_OPACITY_KEY, 1)
                    thin_lines.compensate(layer)
                meta[OPACITY_FACTOR] = factor  # applied as a layer group in layer_groups()
                meta[effect_tags.EFFECT_KEY][key] = fidelity

    def carriageway_blur(self) -> tuple[Any, dict[str, str]]:
        """QGIS has one carriageway layer per zoom (z14..z20, each with its scale band and blur in mm)."""
        import qgis_scale
        from audit_maplibre_parity import effectively_enabled_qgis_layers, load_qgis_project
        root = load_qgis_project(ROOT / "style" / "strassenraumkarte.qgz")
        stops: dict[float, float] = {}
        for layer in effectively_enabled_qgis_layers(root):
            name = layer.findtext("layername", "")
            if name in {f"z{z}" for z in range(14, 21)}:
                low = qgis_scale.zoom_at_scale(float(layer.get("minScale"))) - 1  # raster -> MapLibre zoom
                stops[round(low, 3)] = self.cat[f"{name}|renderer|innerShadow"]["blur"] * MM_PX
        zooms = sorted(stops)
        expression: list[Any] = ["step", ["zoom"], round(stops[zooms[0]], 3)]
        for z in zooms[1:]:
            expression += [z, round(stops[z], 3)]
        keys = {f"z{z}|renderer|innerShadow": "native" for z in range(14, 21)} | {f"z{z}|opacity": "native" for z in range(14, 21)}
        return expression, keys

    def variant_d(self) -> None:
        c, cls = ["get", "class"], lambda v: ["==", ["get", "class"], v]
        # today's emulations go: line-layer shadows, hand-written road edges, black multiply sprites
        self.remove("building-shadow", "building-step-shadow", "building-step-shadow-soft", "landuse-glow",
                    "landuse-glow-scrub", "highway-area-edge-shade", "highway-area-edge-shade-2")
        self.native_layer_opacity_all()
        # Multiply road and surface textures: original textures, layer blend
        for layer in self.style["layers"]:
            base = effect_tags.base_id(layer)
            pattern = layer.get("paint", {}).get("fill-pattern")
            if base.startswith("highway-area-surface-") and pattern is not None:
                layer["paint"]["fill-pattern"] = json.loads(json.dumps(pattern).replace("-multiply-", "-"))
                layer["paint"]["fill-layer-blend"] = "multiply"
                tags = layer["metadata"].get(effect_tags.EFFECT_KEY, {})
                layer["metadata"][effect_tags.EFFECT_KEY] = {k: "native" for k in tags}
            if base.startswith(("landuse-surface-", "pitch-surface-")) and pattern is not None:
                layer["paint"]["fill-layer-blend"] = "multiply"
                key = "landuse surface|blend" if base.startswith("landuse") else "pitch surface|blend"
                layer["metadata"].setdefault(effect_tags.EFFECT_KEY, {})[key] = "native"
        # carriageway inner shadow: one layer on highway_area, blur stepping like QGIS's z14..z20 layers
        blur, keys = self.carriageway_blur()
        roads = ["primary", "primary_link", "secondary", "secondary_link", "tertiary", "tertiary_link",
                 "residential", "unclassified", "road", "bus_bay", "turning_circle", "turning_loop"]
        area = ["get", "area:highway"]
        carriageway = ["any", ["match", area, roads, True, False],
                       ["all", ["==", area, "parking"], ["match", c, roads, True, False]]]
        z17 = self.cat["z17|renderer|innerShadow"]

        def edge(anchor: dict[str, Any]) -> dict[str, Any]:
            return {"id": "fx-carriageway-inner-shadow", "type": "fill", **self.source_of(anchor),
                    "paint": {"fill-color": "#232323", "fill-layer-draw-source": False, "fill-layer-opacity": 0.67,
                              **self.shadow_paint("fill", z17, blur)}}
        self.for_copies("highway-area-fill", "after", edge, keys, carriageway)
        # buildings (QGIS orders parts by height so taller parts shade lower ones: approx)
        self.effect_copy("building_parts_dissolved_height|*|0|dropShadow", "building-fill", fidelity="approx")
        # lines
        for base in ("feature-way-pier", "feature-way-lines", "feature-way-bus-platform"):
            self.effect_copy("feature_way (background)|renderer|dropShadow", base, fidelity="approx")
        # feature polygons
        for k in ("chimney", "toilets", "waste_disposal", "recycling"):
            self.effect_copy(f"feature_polygon (middleground)|{k}|0|dropShadow", "feature-polygon-middle-fill", cls(k))
        for k in ("mast", "shelter", "pier"):
            self.effect_copy(f"feature_polygon (background)|{k}|0|dropShadow", "feature-polygon-background-fill", cls(k))
        self.effect_copy("feature_polygon (background)|fountain|0|innerShadow", "feature-polygon-background-fill", cls("fountain"))
        # landuse: per class, as QGIS's categorized symbols
        for k in ("forest", "wood", "trees", "shrub", "shrubbery", "tundra"):
            self.effect_copy(f"landuse|{k}|0|dropShadow", "landuse-fill", cls(k))
            self.effect_copy(f"landuse|{k}|0|outerGlow", "landuse-fill", cls(k))
        self.effect_copy("landuse|glacier|0|innerGlow", "landuse-fill", cls("glacier"))
        self.effect_copy("landuse|swimming_pool|0|innerShadow", "landuse-fill", cls("swimming_pool"))
        self.effect_copy("scrub (width shade)|scrub|0|dropShadow", "landuse-scrub-fill")
        self.effect_copy("scrub (width shade)|scrub|0|outerGlow", "landuse-scrub-fill")
        self.effect_copy("sandpit|renderer|innerShadow", "playground-polygon-fill", ["==", ["get", "playground"], "sandpit"])
        self.effect_on("bridge_shade|renderer|dropShadow", "bridge-shade-fill", draw_source=False)
        # water: the white ShapeburstFill as an inner glow, the depth gradient
        b = self.cat["water body|*|2|shapeburst"]
        self.cat.effects["water body|*|2|shapeburst"] = {**b, "type": "innerGlow", "blur": float(b["max_distance"]),
                                                         "blur_unit": b.get("distance_unit") or "MapUnit", "color": "#ffffff", "opacity": 0.2}
        self.effect_copy("water body|*|2|shapeburst", "water-fill", fidelity="approx")
        d = self.cat["water body (depth effect)|*|0|shapeburst"]
        depth = {"type": "innerGlow", "blur": float(d["max_distance"]), "blur_unit": "MM", "color": "#cac7ed", "opacity": 1}

        def deep(anchor: dict[str, Any]) -> dict[str, Any]:
            return {"id": "fx-water-depth", "type": "fill", **self.source_of(anchor),
                    "paint": {"fill-color": "#0000cd", "fill-layer-opacity": 0.15, **self.shadow_paint("fill", depth)}}
        self.for_copies("water-fill", "after", deep, {"water body (depth effect)|*|0|shapeburst": "approx",
                                                      "water body (depth effect)|opacity": "approx"})
        # symbols and circles: the renderer-level layer opacity applies to icon and shadow alike
        self.effect_copy("parking cars|renderer|dropShadow", "parking-cars")
        self.effect_copy("tree crown|tree|0|dropShadow", "tree-crown", ["==", ["get", "natural"], "tree"])
        self.effect_copy("tree crown|shrub|0|dropShadow", "tree-crown", ["==", ["get", "natural"], "shrub"])
        self.effect_copy("trunk|renderer|dropShadow", "tree-trunk")
        self.cannot["dog park|opacity"] = "the dog-park paw pattern itself is not ported (README: not ported)"
        self.apply_inserts()
        self.merge_effect_copies()
        self.layer_groups()
        meta = self.style.setdefault("metadata", {})
        meta[effect_tags.CANNOT_KEY] = self.cannot
        meta["strassenraumkarte:variant"] = "d"


# ---------------------------------------------------------------- variant C (custom layers)

class BuilderC(Builder):
    """Variant C: stock MapLibre 6.13 plus WebGL custom layers (web/effects/index.js).

    Polygon effects are custom layers that triangulate their own copy of the source's features and
    blur the silhouette on the GPU; layer opacity is native for fill/line layers; line, icon and
    circle shadows and the Multiply textures use B's emulations.
    """

    def custom(self, key: str, base: str, extra_filter: Any = None, fidelity: str = "native",
               effect: dict[str, Any] | None = None, blur_steps: list[list[float]] | None = None) -> None:
        effect = effect or self.cat[key]
        inner = effect["type"] in ("innerShadow", "innerGlow")
        unit = effect.get("blur_unit", "MapUnit")
        hexcolor = effect.get("color", "#000000")
        rgb = [int(hexcolor[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        for anchor in self.copies(base):
            filters = [f for f in (anchor.get("filter"), extra_filter) if f is not None]
            spec = {
                "id": "fx-" + key.replace("|", "-").replace(" ", "_").replace("(", "").replace(")", "").replace("*", "all")
                      + "@" + anchor["id"],
                "anchor": anchor["id"], "where": "after" if inner else "before",
                "source": anchor["source"], "sourceLayer": anchor.get("source-layer", anchor["source"]),
                "filter": filters[0] if len(filters) == 1 else (["all", *filters] if filters else None),
                "blur_m": _metres(effect.get("blur", 0)) if unit == "MapUnit" else 0,
                "distance_m": _metres(effect.get("distance", 0)) if effect.get("distance_unit", "MapUnit") == "MapUnit" else 0,
                "angle": effect.get("angle", 0), "color": rgb, "opacity": effect.get("opacity", 1), "inner": inner,
                "blend": "normal" if effect["type"].endswith("Glow") else "multiply",
                "spread_m": _metres(effect.get("spread", 0)),
                "keys": {key: fidelity},
            }
            if "opacity_zoom" in effect:
                spec["opacity_zoom"] = effect["opacity_zoom"]
            if unit == "MM":
                spec["blur_px"] = effect.get("blur", 0) * MM_PX
            if blur_steps:
                spec["blur_px_steps"] = blur_steps
            for k in ("minzoom", "maxzoom"):
                if k in anchor:
                    spec[k] = anchor[k]
            self.custom_specs.append(spec)

    def variant_c(self) -> None:
        self.custom_specs: list[dict[str, Any]] = []
        c, cls = ["get", "class"], lambda v: ["==", ["get", "class"], v]
        # today's polygon emulations make way for the custom layers
        self.remove_layers("building-shadow", "building-step-shadow", "building-step-shadow-soft",
                           "landuse-glow", "landuse-glow-scrub", "highway-area-edge-shade", "highway-area-edge-shade-2")
        self.native_layer_opacity()
        self.multiply_sprites()
        # polygons: custom layers
        self.custom("building_parts_dissolved_height|*|0|dropShadow", "building-fill", fidelity="approx")
        for k in ("chimney", "toilets", "waste_disposal", "recycling"):
            self.custom(f"feature_polygon (middleground)|{k}|0|dropShadow", "feature-polygon-middle-fill", cls(k))
        for k in ("mast", "shelter", "pier"):
            self.custom(f"feature_polygon (background)|{k}|0|dropShadow", "feature-polygon-background-fill", cls(k))
        self.custom("feature_polygon (background)|fountain|0|innerShadow", "feature-polygon-background-fill", cls("fountain"))
        for k in ("forest", "wood", "trees", "shrub", "shrubbery", "tundra"):
            self.custom(f"landuse|{k}|0|dropShadow", "landuse-fill", cls(k))
            self.custom(f"landuse|{k}|0|outerGlow", "landuse-fill", cls(k))
        self.custom("landuse|glacier|0|innerGlow", "landuse-fill", cls("glacier"))
        self.custom("landuse|swimming_pool|0|innerShadow", "landuse-fill", cls("swimming_pool"))
        self.custom("scrub (width shade)|scrub|0|dropShadow", "landuse-scrub-fill")
        self.custom("scrub (width shade)|scrub|0|outerGlow", "landuse-scrub-fill")
        self.custom("sandpit|renderer|innerShadow", "playground-polygon-fill", ["==", ["get", "playground"], "sandpit"])
        self.custom("bridge_shade|renderer|dropShadow", "bridge-shade-fill")
        for anchor in self.copies("bridge-shade-fill"):  # QGIS draws only the shadow
            anchor.setdefault("layout", {})["visibility"] = "none"
        # carriageway inner shadow, blur stepping like QGIS's z14..z20 layers (mm -> px)
        blur, keys = BuilderD.carriageway_blur(self)
        steps = [[float("-inf") if i == 0 else blur[1 + 2 * i - 1], blur[2 + 2 * (i - 1)] if i else blur[2]]
                 for i in range((len(blur) - 1) // 2)]
        steps = [[0, blur[2]]] + [[blur[i], blur[i + 1]] for i in range(3, len(blur), 2)]
        roads = ["primary", "primary_link", "secondary", "secondary_link", "tertiary", "tertiary_link",
                 "residential", "unclassified", "road", "bus_bay", "turning_circle", "turning_loop"]
        area = ["get", "area:highway"]
        carriageway = ["any", ["match", area, roads, True, False],
                       ["all", ["==", area, "parking"], ["match", c, roads, True, False]]]
        z17 = {**self.cat["z17|renderer|innerShadow"], "opacity": 0.67}
        before = len(self.custom_specs)
        self.custom("z17|renderer|innerShadow", "highway-area-fill", carriageway, effect=z17, blur_steps=steps)
        for spec in self.custom_specs[before:]:
            spec["keys"] = keys
        # water: white ShapeburstFill as an inner glow; depth gradient as B (fill + shore glow)
        b = self.cat["water body|*|2|shapeburst"]
        self.custom("water body|*|2|shapeburst", "water-fill", fidelity="approx",
                    effect={"type": "innerGlow", "blur": float(b["max_distance"]), "blur_unit": "MapUnit",
                            "color": "#ffffff", "opacity": 0.2})
        d = self.cat["water body (depth effect)|*|0|shapeburst"]
        fill = {"id": "fx-water-depth", "type": "fill", "paint": {"fill-color": "#0000cd", "fill-opacity": 0.15, "fill-antialias": False}}
        self.for_copies("water-fill", "after", lambda w: {**fill, **self.source_of(w)},
                        {"water body (depth effect)|*|0|shapeburst": "approx", "water body (depth effect)|opacity": "approx"})
        self.custom("water body (depth effect)|*|0|shapeburst", "water-fill", fidelity="approx",
                    effect={"type": "innerGlow", "blur": float(d["max_distance"]), "blur_unit": "MM",
                            "color": "#cac7ed", "opacity": 0.15})
        # lines, icons, circles: B's emulations (a custom layer would need its own line and icon renderer)
        for base in ("feature-way-pier", "feature-way-lines", "feature-way-bus-platform"):
            self.line_shadow("feature_way (background)|renderer|dropShadow", base)
        self.icon_shadow("parking cars|renderer|dropShadow", "parking-cars", "shadow-b0.8",
                         opacity=self.cat["parking cars|renderer|dropShadow"]["opacity"] * 0.67)
        self.icon_shadow("tree crown|tree|0|dropShadow", "tree-crown", "shadow-b3", ["==", ["get", "natural"], "tree"])
        self.icon_shadow("tree crown|shrub|0|dropShadow", "tree-crown", "shadow-b1.5", ["==", ["get", "natural"], "shrub"])
        self.circle_shadow("trunk|renderer|dropShadow", "tree-trunk")
        self.cannot["dog park|opacity"] = "the dog-park paw pattern itself is not ported (README: not ported)"
        self.apply_inserts()
        # the audit reads layer tags; custom layers are not style layers, so record their keys at the top level
        self.style["sprite"] = [{"id": "default", "url": self.style["sprite"]}, {"id": "fx", "url": "sprite-fx"}] \
            if isinstance(self.style["sprite"], str) else self.style["sprite"]
        meta = self.style.setdefault("metadata", {})
        meta["strassenraumkarte:custom-effects"] = self.custom_specs
        meta[effect_tags.CANNOT_KEY] = self.cannot
        meta["strassenraumkarte:variant"] = "c"

    def remove_layers(self, *bases: str) -> None:
        self.style["layers"] = [l for l in self.style["layers"] if effect_tags.base_id(l) not in bases]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("variant", choices=["b", "c", "d"])
    parser.add_argument("--style", type=Path, default=WEB / "style.json")
    parser.add_argument("--catalogue", type=Path, default=ROOT / "docs" / "effects_catalogue.json")
    args = parser.parse_args()
    style = json.loads(args.style.read_text())
    builder = {"c": BuilderC, "d": BuilderD}.get(args.variant, Builder)(style, Catalogue(args.catalogue))
    getattr(builder, f"variant_{args.variant}")()
    out = WEB / f"style.{args.variant}.json"
    out.write_text(json.dumps(style, indent=2) + "\n")
    added = sum(1 for l in style["layers"] if l.get("metadata", {}).get(GENERATED))
    print(f"wrote {out.relative_to(ROOT)}: {len(style['layers'])} layers ({added} effect layers added)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
