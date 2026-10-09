#!/usr/bin/env python3
"""Write a copy of the QGIS project with every text label switched off.

The effect comparison judges paint effects, and labels only add noise (they also
differ between QGIS and MapLibre placement). Icons and markers stay. The copy is
written next to the original (style/strassenraumkarte.unlabelled.qgz, gitignored)
because the project finds its symbols and textures via @project_folder.

Usage: scripts/make_unlabelled_project.py [--project style/strassenraumkarte.qgz]
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=Path, default=ROOT / "style" / "strassenraumkarte.qgz")
    args = parser.parse_args()
    out = args.project.with_name(args.project.stem + ".unlabelled.qgz")
    with zipfile.ZipFile(args.project) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.endswith(".qgs"):
                text, n = re.subn(r'labelsEnabled="1"', 'labelsEnabled="0"', data.decode("utf-8"))
                data = text.encode("utf-8")
                print(f"{info.filename}: switched labels off on {n} layers")
            dst.writestr(info, data)
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
