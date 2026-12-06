"""shopmaker.jp の在庫画像方式のサイト用。

商品一覧HTMLには在庫状況が書かれておらず、色ごとの固定URLの画像
(`zaiko_img/<user>/<品番>-<色番号>.gif`) の中身がサーバ側で差し替わる。
そのため画像本体の SHA-256 で状態を判定する。

在庫ありのときの表示は未確認で、画像の中身ではなく画像そのものが別の要素
（価格ラベルやボタンなど）に置き換わる可能性もある。それを見逃さないよう、
品目は画像の有無ではなく色の行（td.ilcolor2 / td.ilorder2）で見つけ、
在庫画像のない行は「表示が変化した」UNKNOWN として扱う。
"""

from __future__ import annotations

import hashlib
import posixpath
import re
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


_ORDER_NUMBER = re.compile(r"[?&]number=([\w-]+)")
_ROW_CELLS = "td.ilcolor2, td.ilorder2"


def _has_content(td) -> bool:
    # 在庫のない行は &nbsp; だけのセルで埋められているので、空白だけのセルは無視する
    return bool(td.get_text(strip=True)) or td.find(["a", "img", "input", "button"]) is not None


def _order_number(tr) -> str | None:
    for el in tr.find_all(attrs={"onclick": True}) + tr.find_all("a", href=True):
        m = _ORDER_NUMBER.search(el.get("onclick") or el.get("href") or "")
        if m:
            return m.group(1)
    return None


def find_variants(target: Target, page: bytes) -> list[tuple[str, str, str, str | None, str]]:
    """(key, name, product_url, image_url, order_cell_text) の一覧を返す。

    image_url が None の行は、在庫画像が別の表示に置き換わっている。
    """
    soup = parse_html(target, page)
    variants = []
    for table in soup.select("table.tbl_ilist"):
        pcode_td = table.select_one("td.pcode")
        name_el = table.select_one(".fbold01")
        link = table.select_one("td.ilpic a[href]")
        pcode = pcode_td.get_text(strip=True) if pcode_td else ""
        name = name_el.get_text(strip=True) if name_el else pcode
        product_url = urljoin(target.url, link["href"]) if link else target.url
        row_no = 0
        for tr in table.find_all("tr"):
            if not any(_has_content(td) for td in tr.select(_ROW_CELLS)):
                continue
            row_no += 1
            img = tr.select_one("img[src*='zaiko_img']")
            image_url = urljoin(target.url, img["src"]) if img else None
            # 表示が変わってもキーが変わらないよう、注文リンクの番号を優先する（現行HTMLでは画像名と同じ値）
            key = _order_number(tr) or (
                posixpath.splitext(posixpath.basename(urlparse(image_url).path))[0]
                if image_url
                else f"{pcode}#{row_no}"
            )
            color_td = tr.select_one("td.ilcolor2")
            color = color_td.get_text(" ", strip=True) if color_td else ""
            order_td = tr.select_one("td.ilorder2")
            order_text = order_td.get_text(" ", strip=True) if order_td else ""
            label = f"{name} / {color}" if color else name
            variants.append((key, label, product_url, image_url, order_text))
    return variants


def extract(target: Target, page: bytes, ctx: ExtractContext) -> list[Observation]:
    observations = []
    fetched = 0
    for key, label, product_url, image_url, order_text in find_variants(target, page):
        if image_url is None:
            detail = f"「{order_text[:40]}」" if order_text else ""
            observations.append(
                Observation(
                    key, label, product_url, Status.UNKNOWN,
                    note=f"在庫画像がなく表示が変化{detail}",
                )
            )
            continue
        if fetched:
            ctx.sleep(target.request_interval_seconds)
        fetched += 1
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
