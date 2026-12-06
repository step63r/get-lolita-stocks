from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from bs4 import BeautifulSoup

from ..config import Target
from ..fetcher import Response
from ..models import Observation


@dataclass
class ExtractContext:
    fetch: Callable[[str, str | None], Response]
    # 前回観測した (content_hash, etag)。条件付きGETで 304 が返ったときに使う
    previous: Callable[[str], tuple[str | None, str | None]]
    sleep: Callable[[float], None]


class Extractor(Protocol):
    def validate(self, target: Target) -> None: ...

    def extract(self, target: Target, page: bytes, ctx: ExtractContext) -> list[Observation]: ...


def parse_html(target: Target, page: bytes) -> BeautifulSoup:
    return BeautifulSoup(page, "html.parser", from_encoding=target.encoding)


from . import css_selector, shopmaker  # noqa: E402

EXTRACTORS: dict[str, Extractor] = {
    "shopmaker_zaiko_image": shopmaker,
    "css_selector": css_selector,
}
