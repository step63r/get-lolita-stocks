from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Status(StrEnum):
    SOLD_OUT = "SOLD_OUT"
    AVAILABLE = "AVAILABLE"
    # 在庫切れとして既知ではないが、在庫ありとしても未登録の状態。「在庫切れ以外」として通知対象に含める
    UNKNOWN = "UNKNOWN"
    # 取得失敗など判定不能。状態遷移にも通知にも使わない
    ERROR = "ERROR"


NOTIFIABLE = frozenset({Status.AVAILABLE, Status.UNKNOWN})


@dataclass(frozen=True)
class Observation:
    key: str
    name: str
    url: str
    status: Status
    content_hash: str | None = None
    etag: str | None = None
    note: str | None = None
