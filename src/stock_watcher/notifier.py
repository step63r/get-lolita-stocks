from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable

from .state import Store, month_key

logger = logging.getLogger(__name__)

# 宛先のユーザーIDを取得するには Webhook が必要になるため、bot の友だち全員に送る broadcast を使う
LINE_BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"
LINE_TEXT_LIMIT = 5000
QUOTA_WARN_RATIO = 0.8


class SendResult(StrEnum):
    SENT = "sent"
    DRY_RUN = "dry_run"
    CAP_REACHED = "cap_reached"


class LineClient:
    def __init__(self, token: str) -> None:
        self._token = token

    def broadcast_text(self, text: str) -> None:
        body = json.dumps({"messages": [{"type": "text", "text": text}]}).encode()
        req = urllib.request.Request(
            LINE_BROADCAST_URL,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token}",
                # 同じキーでの再送は LINE 側で重複配信されない
                "X-Line-Retry-Key": str(uuid.uuid4()),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=10):
                pass
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"LINE broadcast failed: HTTP {e.code} {detail}") from e


@dataclass
class Notifier:
    store: Store
    # 送信回数の上限。broadcast は友だち人数分を消費するため、呼び出し側で人数割りした値を渡す
    send_cap: int
    send_text: Callable[[str], None] | None
    alert: Callable[[str, str], None]
    dry_run: bool = False

    def send(self, text: str, now: float) -> SendResult:
        if self.dry_run or self.send_text is None:
            logger.info("DRY_RUN: LINE broadcast skipped:\n%s", text)
            return SendResult.DRY_RUN

        month = month_key(now)
        count = self.store.try_reserve_quota(month, self.send_cap)
        if count is None:
            self.alert(
                "[stock-watcher] LINE月間上限に到達",
                f"今月の送信回数の自主上限 {self.send_cap} 回に達したため LINE に送らず、ここに転送します。\n\n{text}",
            )
            return SendResult.CAP_REACHED
        try:
            self.send_text(text)
        except Exception:
            # 送れなかった分は枠を返し、品目側は armed のまま次回に再送させる
            self.store.release_quota(month)
            raise
        if count == math.ceil(self.send_cap * QUOTA_WARN_RATIO):
            self.alert(
                "[stock-watcher] LINE送信数が上限の8割に到達",
                f"{month}: {count}/{self.send_cap} 回",
            )
        return SendResult.SENT


def format_message(lines: list[tuple[str, str, str | None]]) -> str:
    """(name, url, note) の一覧を1通にまとめる。"""
    header = f"【在庫検知】{len(lines)}件"
    parts = [header]
    for i, (name, url, note) in enumerate(lines):
        block = f"・{name}\n{url}" + (f"\n({note})" if note else "")
        rest = len(lines) - i
        footer = f"\n…ほか{rest}件"
        if len("\n\n".join(parts + [block])) + len(footer) > LINE_TEXT_LIMIT:
            parts.append(footer.strip())
            break
        parts.append(block)
    return "\n\n".join(parts)
