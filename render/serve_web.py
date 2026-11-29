#!/usr/bin/env python3
"""Serve web/ (the MapLibre pages and styles) with caching disabled.

  ./render/serve_web.py [--port 8080]

python3 -m http.server sends only Last-Modified, so browsers keep showing an old index.html or
style after a regeneration. This server adds Cache-Control: no-cache so every load revalidates.
"""
import argparse
import re
import threading
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"

# Aerial imagery relay for the Parkraumkarte: /luftbild/{z}/{x}/{y}.jpg -> Bavarian DOP20 WMS.
# The WMS leaves roughly one request in eight hanging for 20-70 s; asked again, the same tile
# comes at once. A browser waits for the hung ones, which leaves holes in the picture and blocks
# its few connections to that host. The relay gives up early, asks again and keeps what it got.
LUFTBILD_WMS = ("https://geoservices.bayern.de/od/wms/dop/v1/dop20?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap"
                "&LAYERS=by_dop20c&STYLES=&SRS=EPSG:3857&BBOX={bbox}&WIDTH=512&HEIGHT=512&FORMAT=image/jpeg")
LUFTBILD_CACHE = Path(__file__).resolve().parents[1] / ".cache" / "luftbild"
LUFTBILD_PATH = re.compile(r"^/luftbild/(\d{1,2})/(\d+)/(\d+)\.jpg$")
LUFTBILD_TIMEOUT_S, LUFTBILD_TRIES = 5, 4
MERCATOR_HALF_M = 20037508.342789244


def tile_bbox(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Web Mercator extent of an XYZ tile: xmin, ymin, xmax, ymax in metres."""
    size = 2 * MERCATOR_HALF_M / 2 ** z
    return (-MERCATOR_HALF_M + x * size, MERCATOR_HALF_M - (y + 1) * size,
            -MERCATOR_HALF_M + (x + 1) * size, MERCATOR_HALF_M - y * size)


def luftbild_tile(z: int, x: int, y: int, cache: Path = LUFTBILD_CACHE, fetch=None) -> bytes | None:
    """The aerial tile from the cache, else from the WMS (short timeout, a few tries). None if it never came."""
    cached = cache / str(z) / str(x) / f"{y}.jpg"
    if cached.exists():
        return cached.read_bytes()
    url = LUFTBILD_WMS.format(bbox=",".join(repr(v) for v in tile_bbox(z, x, y)))
    for _ in range(LUFTBILD_TRIES):
        try:
            if fetch:
                data = fetch(url)
            else:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "strassenraumkarte-preview"}),
                                            timeout=LUFTBILD_TIMEOUT_S) as response:
                    data = response.read() if response.headers.get_content_type() == "image/jpeg" else None
        except OSError:
            continue
        if data:
            cached.parent.mkdir(parents=True, exist_ok=True)
            tmp = cached.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            tmp.replace(cached)
            return data
    return None


class NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache, must-revalidate")
        super().end_headers()

    def do_GET(self):
        match = LUFTBILD_PATH.match(self.path.split("?")[0])
        if not match:
            return super().do_GET()
        z, x, y = map(int, match.groups())
        data = luftbild_tile(z, x, y) if z <= 20 and x < 2 ** z and y < 2 ** z else None
        if data is None:
            self.send_error(504, "aerial image server did not answer")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):  # quieter than the default
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.bind, args.port), partial(NoCacheHandler, directory=str(WEB)))
    print(f"Serving {WEB} at http://{args.bind}:{args.port}/ (no-cache)")
    server.serve_forever()


if __name__ == "__main__":
    main()
