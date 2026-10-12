#!/usr/bin/env python3
"""Serve docs/compare/ and collect annotated plates from bcd.html.

  ./scripts/compare_server.py [--port 8091]

GET  serves docs/compare/ (bcd.html, index.html, img/, data.json).
POST /note  stores the PNG body as .cache/compare/notes/<block>-<pair>-<n>.png with the
            X-Note header (JSON: block, pair, view, remarks) as a .json sidecar, and
            answers {"saved": "<relative path>"} so the page can show where it went.
The notes are renders plus hand annotations (ODbL data); .cache/ is gitignored.
"""
from __future__ import annotations

import argparse
import json
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPARE = ROOT / "docs" / "compare"
NOTES = ROOT / ".cache" / "compare" / "notes"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(COMPARE), **kwargs)

    def log_message(self, fmt, *args):  # only notes are interesting
        if self.command == "POST":
            super().log_message(fmt, *args)

    def do_POST(self):
        if self.path != "/note":
            self.send_error(404)
            return
        meta = json.loads(self.headers.get("X-Note", "{}"))
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        NOTES.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9.-]+", "-", f"{meta.get('block', 'note')}-{meta.get('pair', 'x')}")
        n = len(list(NOTES.glob(f"{stem}-*.png"))) + 1
        png = NOTES / f"{stem}-{n:02d}.png"
        png.write_bytes(body)
        png.with_suffix(".json").write_text(json.dumps(meta, indent=1) + "\n")
        answer = json.dumps({"saved": str(png.relative_to(ROOT))}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    print(f"http://localhost:{args.port}/bcd.html  (notes -> {NOTES.relative_to(ROOT)}/)")
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
