"""HTML内の要素・テキストだけで在庫を判定できるサイト向けの汎用 extractor。

options:
  item_selector      (必須) 1品目を表す要素
  key_selector       品目キーのテキストを持つ子要素。省略時は key_attr
  key_attr           item 要素の属性を品目キーにする（例: "data-sku"）
  name_selector      品目名の子要素（省略時は key）
  link_selector      商品ページへのリンク（a 要素）
  soldout_selector   品目内にこの要素があれば SOLD_OUT
  soldout_text       品目内テキストにこの文字列があれば SOLD_OUT
  soldout_img_src    品目内の img src にこの部分文字列があれば SOLD_OUT
  available_selector 指定時、この要素があれば AVAILABLE、なければ UNKNOWN
"""

from __future__ import annotations

from urllib.parse import urljoin

from ..config import ConfigError, Target
from ..models import Observation, Status
from . import ExtractContext, parse_html

_SOLDOUT_KEYS = ("soldout_selector", "soldout_text", "soldout_img_src")


def validate(target: Target) -> None:
    o = target.options
    if not o.get("item_selector"):
        raise ConfigError(f"{target.id}: options.item_selector is required")
    if not (o.get("key_selector") or o.get("key_attr")):
        raise ConfigError(f"{target.id}: options.key_selector or options.key_attr is required")
    if not any(o.get(k) for k in _SOLDOUT_KEYS):
        raise ConfigError(f"{target.id}: one of {', '.join(_SOLDOUT_KEYS)} is required")


def _is_soldout(item, o) -> bool:
    if o.get("soldout_selector") and item.select_one(o["soldout_selector"]):
        return True
    if o.get("soldout_text") and o["soldout_text"] in item.get_text(" ", strip=True):
        return True
    if o.get("soldout_img_src"):
        return any(o["soldout_img_src"] in (img.get("src") or "") for img in item.find_all("img"))
    return False


def extract(target: Target, page: bytes, ctx: ExtractContext) -> list[Observation]:
    o = target.options
    observations = []
    for item in parse_html(target, page).select(o["item_selector"]):
        if o.get("key_selector"):
            el = item.select_one(o["key_selector"])
            key = el.get_text(strip=True) if el else ""
        else:
            key = str(item.get(o["key_attr"]) or "")
        if not key:
            continue
        name_el = item.select_one(o["name_selector"]) if o.get("name_selector") else None
        name = name_el.get_text(" ", strip=True) if name_el else key
        link = item.select_one(o["link_selector"]) if o.get("link_selector") else None
        url = urljoin(target.url, link["href"]) if link and link.get("href") else target.url

        if _is_soldout(item, o):
            status = Status.SOLD_OUT
        elif o.get("available_selector"):
            status = Status.AVAILABLE if item.select_one(o["available_selector"]) else Status.UNKNOWN
        else:
            status = Status.AVAILABLE
        observations.append(Observation(key, name, url, status))
    return observations
