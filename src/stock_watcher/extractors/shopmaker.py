"""shopmaker.jp の在庫画像方式のサイト用。

商品一覧HTMLには在庫状況が書かれておらず、色ごとの固定URLの画像
(`zaiko_img/<user>/<品番>-<色番号>.gif`) の中身がサーバ側で差し替わる。
そのため画像本体の SHA-256 で状態を判定する。
"""

from __future__ import annotations

import hashlib
import posixpath
from urllib.parse import urljoin, urlparse

from ..config import ConfigError, Target
from ..models import Observation, Status
from . import ExtractContext, parse_html


def validate(target: Target) -> None:
    if not target.options.get("soldout_hashes"):
        raise ConfigError(f"{target.id}: options.soldout_hashes is required")


def classify_image(target: Target, content_hash: str) -> Status:
    if content_hash in target.options.get("soldout_hashes", []):
        return Status.SOLD_OUT
    if content_hash in target.options.get("available_hashes", []):
        return Status.AVAILABLE
    return Status.UNKNOWN


def find_variants(target: Target, page: bytes) -> list[tuple[str, str, str, str]]:
    """(key, name, product_url, image_url) の一覧を返す。"""
    soup = parse_html(target, page)
    variants = []
    for table in soup.select("table.tbl_ilist"):
        pcode_td = table.select_one("td.pcode")
        name_el = table.select_one(".fbold01")
        link = table.select_one("td.ilpic a[href]")
        pcode = pcode_td.get_text(strip=True) if pcode_td else ""
        name = name_el.get_text(strip=True) if name_el else pcode
        product_url = urljoin(target.url, link["href"]) if link else target.url
        for tr in table.find_all("tr"):
            img = tr.select_one("td.ilorder2 img[src*='zaiko_img']")
            if img is None:
                continue
            color_td = tr.select_one("td.ilcolor2")
            color = color_td.get_text(" ", strip=True) if color_td else ""
            image_url = urljoin(target.url, img["src"])
            key = posixpath.splitext(posixpath.basename(urlparse(image_url).path))[0]
            label = f"{name} / {color}" if color else name
            variants.append((key, label, product_url, image_url))
    return variants


def extract(target: Target, page: bytes, ctx: ExtractContext) -> list[Observation]:
    observations = []
    for i, (key, label, product_url, image_url) in enumerate(find_variants(target, page)):
        if i:
            ctx.sleep(target.request_interval_seconds)
        prev_hash, prev_etag = ctx.previous(key)
        # ハッシュが手元にない状態で 304 を受けると判定できないため、両方そろうときだけ条件付きGETにする
        etag = prev_etag if prev_hash else None
        try:
            res = ctx.fetch(image_url, etag)
        except Exception as e:  # noqa: BLE001 - 1画像の失敗で他の品目を止めない
            observations.append(Observation(key, label, product_url, Status.ERROR, note=str(e)))
            continue

        if res.status == 304 and prev_hash:
            content_hash, new_etag = prev_hash, prev_etag
        elif res.status == 200 and res.content_type.startswith("image/") and res.body:
            content_hash, new_etag = hashlib.sha256(res.body).hexdigest(), res.etag
        else:
            observations.append(
                Observation(
                    key, label, product_url, Status.ERROR,
                    note=f"HTTP {res.status} {res.content_type}",
                )
            )
            continue

        status = classify_image(target, content_hash)
        observations.append(
            Observation(
                key, label, product_url, status,
                content_hash=content_hash,
                etag=new_etag,
                note=None if status != Status.UNKNOWN else f"未登録の在庫画像 {image_url}",
            )
        )
    return observations
