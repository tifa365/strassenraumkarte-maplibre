"""Link style layers to the QGIS effect catalogue (docs/effects_catalogue.json).

A layer that implements a catalogue item carries
``metadata["strassenraumkarte:qgis-effect"] = {key: "native" | "approx"}``;
scripts/audit_effects.py checks every catalogue item against these tags.

`STOCK_TAGS` covers the hand-written approximations of the stock style (variant A).
Generated layers are tagged where they are generated (effects.py, layer_opacity.py).
"""

from __future__ import annotations

from typing import Any

EFFECT_KEY = "strassenraumkarte:qgis-effect"
CANNOT_KEY = "strassenraumkarte:effects-cannot"
FIDELITIES = ("native", "approx")

# The z14-z20 carriageway inner shadows and their 0.67 layer opacity, one key pair per zoom layer.
_CARRIAGEWAY = {f"z{z}|renderer|innerShadow": "approx" for z in range(14, 21)} | {
    f"z{z}|opacity": "approx" for z in range(14, 21)}

# base layer id (before "--stratum-") -> {catalogue key: fidelity}
STOCK_TAGS: dict[str, dict[str, str]] = {
    # two offset, blurred black lines inside the carriageway outline (hand-written)
    "highway-area-edge-shade": _CARRIAGEWAY,
    "highway-area-edge-shade-2": _CARRIAGEWAY,
    # Multiply of the road textures as black-alpha sprites (MAPLIBRE_PARITY.md "Multiply-blended road textures")
    "highway-area-surface-concrete": {"highway_area|concrete|0|sourceBlend": "approx",
                                      "highway_area|concrete:plates|0|sourceBlend": "approx"},
    "highway-area-surface-paving-stones": {"highway_area|paving_stones|0|sourceBlend": "approx"},
    "highway-area-surface-sett-5cm": {"highway_area|sett|0|sourceBlend": "approx"},
    "highway-area-surface-sett-10cm": {"highway_area|sett|0|sourceBlend": "approx"},
    "highway-area-surface-sett-default": {"highway_area|sett|0|sourceBlend": "approx"},
    # asphalt keeps its plain texture at 0.06 (dark, within dE 0.6 of QGIS)
    "highway-area-surface-asphalt": {"highway_area|asphalt|0|sourceBlend": "approx"},
    # tree crowns sit on their own canvas faded by CSS opacity: flattened, then faded, as in QGIS
    "tree-crown": {"tree crown|opacity": "native"},
    # per-icon opacity: overlapping cars darken each other, QGIS fades the flattened layer
    "parking-cars": {"parking cars|opacity": "approx"},
}

# Landuse and pitch surface textures are drawn with normal blending at low opacity, where QGIS
# multiplies the whole layer.
for _prefix, _key in (("landuse-surface-", "landuse surface|blend"), ("pitch-surface-", "pitch surface|blend")):
    STOCK_TAGS[_prefix] = {_key: "approx"}


def base_id(layer: dict[str, Any]) -> str:
    return layer["id"].split("--stratum-")[0]


def tag(layer: dict[str, Any], keys: dict[str, str]) -> None:
    """Merge {key: fidelity} into the layer's effect tags (native wins over approx)."""
    tags = layer.setdefault("metadata", {}).get(EFFECT_KEY)
    if not isinstance(tags, dict):
        tags = {}
    for key, fidelity in keys.items():
        if fidelity not in FIDELITIES:
            raise ValueError(f"{layer['id']}: fidelity {fidelity!r} for {key}")
        if tags.get(key) != "native":
            tags[key] = fidelity
    layer["metadata"][EFFECT_KEY] = tags


def stock_tags_for(layer: dict[str, Any]) -> dict[str, str]:
    base = base_id(layer)
    if base in STOCK_TAGS:
        return STOCK_TAGS[base]
    for prefix in ("landuse-surface-", "pitch-surface-"):
        if base.startswith(prefix) and layer.get("type") == "fill" and "fill-pattern" in layer.get("paint", {}):
            return STOCK_TAGS[prefix]
    return {}


def apply_stock(style: dict[str, Any]) -> None:
    for layer in style["layers"]:
        keys = stock_tags_for(layer)
        if keys:
            tag(layer, keys)
