from __future__ import annotations

import pytest
from conftest import IMG_0602, OTHER_GIF, FakeFetcher, make_config, replace_in_page

from stock_watcher.config import ConfigError, parse_config
from stock_watcher.handler import run
from stock_watcher.notifier import LINE_TEXT_LIMIT, Notifier, format_message
from stock_watcher.state import MemoryStore

T0 = 1_780_000_000.0
STEP = 300.0


class Harness:
    def __init__(self, fetcher, monthly_cap=150, fail_push=False, **defaults):
        self.config = make_config(monthly_cap=monthly_cap, **defaults)
        assert self.config.send_cap == monthly_cap // defaults.get("subscribers", 1)
        self.store = MemoryStore()
        self.fetcher = fetcher
        self.pushed: list[str] = []
        self.alerts: list[str] = []
        self.fail_push = fail_push
        self.notifier = Notifier(self.store, self.config.send_cap, self._push, lambda s, m: self.alerts.append(s))
        self.now = T0

    def _push(self, text):
        if self.fail_push:
            raise RuntimeError("LINE down")
        self.pushed.append(text)

    def tick(self):
        result = run(self.config, self.store, self.notifier, self.fetcher.get, self.now, sleep=lambda s: None)
        self.now += STEP
        return result


def test_all_soldout_never_notifies(fetcher):
    h = Harness(fetcher)
    for _ in range(5):
        r = h.tick()
    assert r.observed == 5 and r.fetch_errors == 0
    assert h.pushed == []


def test_requires_consecutive_confirmation_then_notifies_once(fetcher):
    h = Harness(fetcher)
    h.tick()
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick()
    assert h.pushed == []  # 1回目の観測では確定しない
    h.tick()
    assert len(h.pushed) == 1 and "レースカフス・ミディ" in h.pushed[0]
    for _ in range(10):
        h.tick()
    assert len(h.pushed) == 1  # 在庫ありが続いても再通知しない


def test_image_replaced_by_other_element_notifies_once(page):
    fetcher = FakeFetcher(page)
    h = Harness(fetcher)
    h.tick()
    fetcher.page = replace_in_page(page, IMG_0602, '<a href="../accessary/062/0602/">詳細</a>')
    h.tick()
    assert h.pushed == []
    h.tick()
    assert len(h.pushed) == 1 and "レースカフス・ミディ" in h.pushed[0] and "表示が変化" in h.pushed[0]
    for _ in range(5):
        h.tick()
    assert len(h.pushed) == 1


def test_single_flap_is_ignored(fetcher):
    h = Harness(fetcher)
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick()
    fetcher.images.clear()
    h.tick()
    h.tick()
    assert h.pushed == []


def test_error_does_not_change_state_or_notify(fetcher):
    h = Harness(fetcher)
    fetcher.set_image("062-0602-1", None, status=404)
    for _ in range(3):
        r = h.tick()
    assert r.fetch_errors == 1
    assert h.pushed == []


def test_restock_after_soldout_respects_cooldown(fetcher):
    h = Harness(fetcher, cooldown_hours=1)
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick(), h.tick()
    assert len(h.pushed) == 1
    fetcher.images.clear()
    h.tick(), h.tick()  # SOLD_OUT 確定で再アーム
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick(), h.tick()  # 通知から20分後なのでクールダウン中
    assert len(h.pushed) == 1
    for _ in range(8):
        h.tick()
    assert len(h.pushed) == 2


def test_multiple_items_are_batched_into_one_message(fetcher):
    h = Harness(fetcher)
    fetcher.set_image("062-0601-1", OTHER_GIF)
    fetcher.set_image("042-0601-1", OTHER_GIF)
    h.tick(), h.tick()
    assert len(h.pushed) == 1 and "【在庫検知】2件" in h.pushed[0]


def test_monthly_cap_redirects_to_alert_and_stops(fetcher):
    h = Harness(fetcher, monthly_cap=1)
    h.store.quota["2026-05"] = 1  # T0 は 2026-05-28 JST
    fetcher.set_image("062-0602-1", OTHER_GIF)
    for _ in range(4):
        h.tick()
    assert h.pushed == []
    assert h.alerts == ["[stock-watcher] LINE月間上限に到達"]


def test_send_cap_is_divided_by_subscribers(fetcher):
    h = Harness(fetcher, monthly_cap=5, subscribers=2)  # 送信できるのは月2回まで
    h.store.quota["2026-05"] = 2
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick(), h.tick()
    assert h.pushed == []
    assert h.alerts == ["[stock-watcher] LINE月間上限に到達"]


def test_push_failure_releases_quota_and_retries(fetcher):
    h = Harness(fetcher, fail_push=True)
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick()
    with pytest.raises(RuntimeError):
        h.tick()
    assert h.store.quota.get("2026-05", 0) == 0
    h.fail_push = False
    h.tick()
    assert len(h.pushed) == 1


def test_quota_warning_at_80_percent(fetcher):
    h = Harness(fetcher, monthly_cap=5)
    h.store.quota["2026-05"] = 3
    fetcher.set_image("062-0602-1", OTHER_GIF)
    h.tick(), h.tick()
    assert h.alerts == ["[stock-watcher] LINE送信数が上限の8割に到達"]


def test_page_without_items_counts_as_error():
    from conftest import FakeFetcher

    h = Harness(FakeFetcher(b"<html><body>maintenance</body></html>"))
    r = h.tick()
    assert r.observed == 0 and r.fetch_errors == 1


def test_format_message_truncates():
    lines = [("x" * 200, "https://example.com/" + "y" * 100, None)] * 50
    text = format_message(lines)
    assert len(text) <= LINE_TEXT_LIMIT
    assert "ほか" in text


def test_config_rejects_cap_above_free_tier():
    with pytest.raises(ConfigError):
        make_config(monthly_cap=500)
    with pytest.raises(ConfigError):
        make_config(monthly_cap=10, subscribers=0)
    with pytest.raises(ConfigError):
        parse_config({"targets": [{"id": "a", "url": "u", "extractor": "nope"}]})
