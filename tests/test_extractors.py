from __future__ import annotations

from conftest import IMG_0602, OTHER_GIF, PAGE_URL, FakeFetcher, order_cell, replace_in_page

from stock_watcher.config import parse_config
from stock_watcher.extractors import ExtractContext, css_selector, shopmaker
from stock_watcher.models import Status


def ctx_for(fetcher: FakeFetcher, previous=None) -> ExtractContext:
    previous = previous or {}
    return ExtractContext(
        fetch=fetcher.get,
        previous=lambda k: previous.get(k, (None, None)),
        sleep=lambda s: None,
    )


def test_shopmaker_extracts_all_color_variants(target, page):
    variants = shopmaker.find_variants(target, page)
    keys = [v[0] for v in variants]
    assert keys == ["062-0601-1", "062-0601-2", "062-0602-1", "062-0603-1", "042-0601-1"]
    key, label, product_url, image_url, _order_text = variants[1]
    assert "レースカフス・ショート" in label and label.endswith("ローズ")
    assert product_url == "https://www.marymagdalene.jp/contents/accessary/062/0601/index.html"
    assert image_url == "http://www.shopmaker.jp/zaiko_img/jb035235/062-0601-2.gif"


def test_shopmaker_classifies_by_image_hash(target, page, fetcher):
    fetcher.set_image("062-0602-1", OTHER_GIF)
    fetcher.set_image("062-0603-1", None, status=404)
    obs = {o.key: o for o in shopmaker.extract(target, page, ctx_for(fetcher))}
    assert obs["062-0601-1"].status == Status.SOLD_OUT
    assert obs["062-0602-1"].status == Status.UNKNOWN
    assert obs["062-0603-1"].status == Status.ERROR


def test_shopmaker_available_hash(page, fetcher, target):
    import hashlib
    from dataclasses import replace

    t = replace(target, options={**target.options, "available_hashes": [hashlib.sha256(OTHER_GIF).hexdigest()]})
    fetcher.set_image("062-0602-1", OTHER_GIF)
    obs = {o.key: o for o in shopmaker.extract(t, page, ctx_for(fetcher))}
    assert obs["062-0602-1"].status == Status.AVAILABLE


def test_shopmaker_uses_previous_hash_on_304(target, page, fetcher):
    first = {o.key: o for o in shopmaker.extract(target, page, ctx_for(fetcher))}
    prev = {k: (o.content_hash, o.etag) for k, o in first.items()}
    fetcher.calls.clear()
    second = shopmaker.extract(target, page, ctx_for(fetcher, prev))
    assert all(etag == '"soldout"' for url, etag in fetcher.calls)
    assert all(o.status == Status.SOLD_OUT for o in second)


def test_shopmaker_image_replaced_by_button_is_unknown(target, page, fetcher):
    page = replace_in_page(page, IMG_0602, '<input type="button" value="カートに入れる" />')
    obs = {o.key: o for o in shopmaker.extract(target, page, ctx_for(fetcher))}
    assert len(obs) == 5
    # 注文リンクの番号からキーを取るので、画像が消えても従来と同じキーで追跡できる
    assert obs["062-0602-1"].status == Status.UNKNOWN
    assert "表示が変化" in obs["062-0602-1"].note
    assert not any("062-0602-1.gif" in url for url, _ in fetcher.calls)
    assert obs["062-0601-1"].status == Status.SOLD_OUT


def test_shopmaker_order_cell_replaced_by_label_is_unknown(target, page, fetcher):
    cell = order_cell(page, "062-0602-1")
    page = replace_in_page(page, cell, '<td class="ilorder2"><span>在庫あり 3,960円</span></td>')
    obs = {o.key: o for o in shopmaker.extract(target, page, ctx_for(fetcher))}
    assert obs["062-0602#1"].status == Status.UNKNOWN
    assert "在庫あり 3,960円" in obs["062-0602#1"].note
    assert "062-0602-1" not in obs


def test_shopmaker_ignores_blank_rows(target, page):
    # 042-0601 の表には &nbsp; だけの行が3行あるが、品目として数えない
    keys = [v[0] for v in shopmaker.find_variants(target, page)]
    assert keys.count("042-0601-1") == 1 and len(keys) == 5


def test_css_selector_extractor():
    html = """
    <ul>
      <li class="p" data-sku="A1"><span class="n">Dress A</span><a href="/a1">x</a><em class="so">SOLD OUT</em></li>
      <li class="p" data-sku="B2"><span class="n">Dress B</span><a href="/b2">x</a><button class="cart">add</button></li>
      <li class="p" data-sku="C3"><span class="n">Dress C</span><a href="/c3">x</a></li>
    </ul>""".encode()
    config = parse_config(
        {
            "targets": [
                {
                    "id": "x",
                    "url": "https://example.com/list/",
                    "extractor": "css_selector",
                    "options": {
                        "item_selector": "li.p",
                        "key_attr": "data-sku",
                        "name_selector": ".n",
                        "link_selector": "a",
                        "soldout_selector": ".so",
                        "available_selector": "button.cart",
                    },
                }
            ]
        }
    )
    obs = {o.key: o for o in css_selector.extract(config.targets[0], html, ctx_for(FakeFetcher(b"")))}
    assert obs["A1"].status == Status.SOLD_OUT
    assert obs["B2"].status == Status.AVAILABLE
    assert obs["B2"].url == "https://example.com/b2"
    assert obs["C3"].status == Status.UNKNOWN


def test_page_url_constant_matches_config(target):
    assert target.url == PAGE_URL
