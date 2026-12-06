from __future__ import annotations

from pathlib import Path

import pytest

from stock_watcher.config import load_config, parse_config
from stock_watcher.fetcher import Response

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
PAGE_URL = "https://www.marymagdalene.jp/contents/accessary/"
SOLDOUT_GIF = (FIXTURES / "shopmaker_soldout.gif").read_bytes()
OTHER_GIF = b"GIF89a-in-stock-dummy"


class FakeFetcher:
    """URL ごとに返す Response を差し替えられる偽 HTTP クライアント。"""

    def __init__(self, page: bytes) -> None:
        self.page = page
        self.images: dict[str, Response] = {}
        self.default_image = Response(200, SOLDOUT_GIF, "image/gif", '"soldout"')
        self.calls: list[tuple[str, str | None]] = []

    def set_image(self, key: str, body: bytes | None, status: int = 200) -> None:
        url = f"http://www.shopmaker.jp/zaiko_img/jb035235/{key}.gif"
        ctype = "image/gif" if body is not None else "text/html"
        self.images[url] = Response(status, body or b"", ctype, f'"{hash(body)}"')

    def get(self, url: str, etag: str | None = None) -> Response:
        self.calls.append((url, etag))
        if url == PAGE_URL:
            return Response(200, self.page, "text/html", None)
        res = self.images.get(url, self.default_image)
        if etag is not None and etag == res.etag:
            return Response(304, b"", "", res.etag)
        return res


IMG_0602 = '<img src="http://www.shopmaker.jp/zaiko_img/jb035235/062-0602-1.gif" width="78" height="15" alt="" />'


def replace_in_page(page: bytes, old: str, new: str) -> bytes:
    """実ページ(cp932)の一部を書き換えて、在庫ありの表示を模したページを作る。"""
    html = page.decode("cp932")
    assert html.count(old) == 1, old
    return html.replace(old, new).encode("cp932")


def order_cell(page: bytes, key: str) -> str:
    """指定した色番号の td.ilorder2 セル全体の文字列を返す。"""
    import re

    html = page.decode("cp932")
    m = re.search(r'<td class="ilorder2">(?:(?!</td>).)*?number=' + re.escape(key) + r".*?</td>", html, re.S)
    assert m, key
    return m.group(0)


@pytest.fixture
def page() -> bytes:
    return (FIXTURES / "marymagdalene_accessary.html").read_bytes()


@pytest.fixture
def config():
    return load_config(ROOT / "config" / "targets.toml")


@pytest.fixture
def target(config):
    return config.targets[0]


@pytest.fixture
def fetcher(page) -> FakeFetcher:
    return FakeFetcher(page)


def make_config(**defaults):
    return parse_config(
        {
            "defaults": {"request_interval_seconds": 0, **defaults},
            "targets": [
                {
                    "id": "mm",
                    "url": PAGE_URL,
                    "extractor": "shopmaker_zaiko_image",
                    "encoding": "cp932",
                    "options": {
                        "soldout_hashes": [
                            "520e276f3a7f07e2537556c7cafd2d490c28de8d505e29d8ec0e096e913e41e5"
                        ]
                    },
                }
            ],
        }
    )
