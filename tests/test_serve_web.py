"""The aerial-image relay of render/serve_web.py."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("serve_web", Path(__file__).resolve().parents[1] / "render" / "serve_web.py")
serve_web = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(serve_web)


def test_tile_bbox_is_the_web_mercator_extent_of_the_tile():
    half = serve_web.MERCATOR_HALF_M
    assert serve_web.tile_bbox(0, 0, 0) == (-half, -half, half, half)
    assert serve_web.tile_bbox(1, 1, 0) == (0, 0, half, half)          # north-east quarter


def test_luftbild_tile_asks_again_after_a_hung_request_and_caches(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) < 3:
            raise TimeoutError("hung")
        return b"jpeg-bytes"

    assert serve_web.luftbild_tile(18, 139560, 91000, cache=tmp_path, fetch=fetch) == b"jpeg-bytes"
    assert len(calls) == 3 and "WIDTH=512" in calls[0] and "BBOX=" in calls[0]
    assert (tmp_path / "18" / "139560" / "91000.jpg").read_bytes() == b"jpeg-bytes"
    # the second request is answered from the disk
    assert serve_web.luftbild_tile(18, 139560, 91000, cache=tmp_path, fetch=fetch) == b"jpeg-bytes"
    assert len(calls) == 3


def test_luftbild_tile_gives_up_after_a_few_tries(tmp_path):
    def fetch(url):
        raise TimeoutError("hung")

    assert serve_web.luftbild_tile(18, 1, 1, cache=tmp_path, fetch=fetch) is None
    assert not any(tmp_path.rglob("*.jpg"))
