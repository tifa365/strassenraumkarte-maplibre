#!/usr/bin/env python3
"""Check a MapLibre style against the QGIS effect catalogue (docs/effects_catalogue.json).

Every catalogue item must be accounted for, in one of these ways:
  native  a layer's `strassenraumkarte:qgis-effect` map has {key: "native"}
          (renders the QGIS effect itself, or something with the same result)
  approx  the same with "approx" (an emulation)
  cannot  the style's top-level metadata `strassenraumkarte:effects-cannot` maps the key to a reason
Anything else is reported as missing. Keys a style names that the catalogue does not
know are reported too (typos, or a catalogue that is out of date).

Usage:
  scripts/audit_effects.py web/style.json [--catalogue docs/effects_catalogue.json]
                           [--require-complete] [--json OUT]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from qgis_effects import catalogue_keys

ROOT = Path(__file__).resolve().parents[1]
EFFECT_KEY = "strassenraumkarte:qgis-effect"
FIDELITY_KEY = "strassenraumkarte:effect-fidelity"
CANNOT_KEY = "strassenraumkarte:effects-cannot"
STATUSES = ("native", "approx", "cannot", "missing")


def implemented(style: dict[str, Any]) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    """key -> {fidelity: [layer ids]}, plus layers whose fidelity value is invalid."""
    by_key: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    invalid = []
    for layer in style["layers"]:
        meta = layer.get("metadata", {})
        tags = meta.get(EFFECT_KEY)
        if not tags:
            continue
        if not isinstance(tags, dict):  # a bare key or list: fidelity from FIDELITY_KEY
            fidelity = meta.get(FIDELITY_KEY, "approx")
            tags = {key: fidelity for key in ([tags] if isinstance(tags, str) else tags)}
        for key, fidelity in tags.items():
            if fidelity not in ("native", "approx"):
                invalid.append(layer["id"])
                continue
            by_key[key][fidelity].append(layer["id"])
    # variant C: effects drawn by custom layers are listed in the style metadata, not as style layers
    for spec in style.get("metadata", {}).get("strassenraumkarte:custom-effects", []):
        for key, fidelity in spec.get("keys", {}).items():
            by_key[key][fidelity].append(spec["id"])
    return by_key, invalid


def audit(style: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    by_key, invalid = implemented(style)
    cannot = style.get("metadata", {}).get(CANNOT_KEY, {})
    rows = []
    for key in keys:
        found = by_key.get(key, {})
        if found.get("native"):
            status, layers = "native", found["native"] + found.get("approx", [])
        elif found.get("approx"):
            status, layers = "approx", found["approx"]
        elif key in cannot:
            status, layers = "cannot", []
        else:
            status, layers = "missing", []
        rows.append({"key": key, "status": status, "layers": layers, "reason": cannot.get(key)})
    known = set(keys)
    return {
        "rows": rows,
        "counts": {s: sum(r["status"] == s for r in rows) for s in STATUSES},
        "unknown_keys": sorted({k for k in by_key if k not in known} | {k for k in cannot if k not in known}),
        "invalid_fidelity": invalid,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("style", type=Path)
    parser.add_argument("--catalogue", type=Path, default=ROOT / "docs" / "effects_catalogue.json")
    parser.add_argument("--require-complete", action="store_true", help="exit 1 if any item is missing")
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    args = parser.parse_args()

    keys = catalogue_keys(json.loads(args.catalogue.read_text()))
    report = audit(json.loads(args.style.read_text()), keys)
    if not args.quiet:
        for row in report["rows"]:
            detail = ", ".join(row["layers"][:3]) + (" …" if len(row["layers"]) > 3 else "")
            print(f"  {row['status']:<7} {row['key']}" + (f"  [{detail}]" if detail else "") + (f"  ({row['reason']})" if row["reason"] else ""))
    c = report["counts"]
    print(f"{args.style}: {len(keys)} items — native {c['native']}, approx {c['approx']}, cannot {c['cannot']}, missing {c['missing']}")
    for key in report["unknown_keys"]:
        print(f"  unknown key (not in catalogue): {key}")
    for layer_id in report["invalid_fidelity"]:
        print(f"  invalid {FIDELITY_KEY} on layer {layer_id}")
    if args.json:
        args.json.write_text(json.dumps(report, indent=1) + "\n")
    bad = report["unknown_keys"] or report["invalid_fidelity"] or (args.require_complete and c["missing"])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
