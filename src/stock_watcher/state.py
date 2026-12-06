from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Protocol

from .models import NOTIFIABLE, Observation, Status

JST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class ItemState:
    # 初回観測時は在庫切れだったとみなす。デプロイ時点で在庫がある品目も確認後に1回通知させるため
    confirmed: str = Status.SOLD_OUT.value
    observed: str | None = None
    streak: int = 0
    # SOLD_OUT 確定で True、通知成功で False。送信失敗時は True のまま残り次回に再送される
    armed: bool = True
    notified_at: float | None = None
    content_hash: str | None = None
    etag: str | None = None
    name: str = ""
    url: str = ""


def advance(state: ItemState, obs: Observation, confirm_count: int) -> ItemState:
    if obs.status == Status.ERROR:
        return state
    observed = obs.status.value
    # 上限で止めるのは、定常状態で毎回 DynamoDB へ書き込まないようにするため
    streak = min(state.streak + 1, confirm_count) if observed == state.observed else 1
    new = replace(
        state,
        observed=observed,
        streak=streak,
        content_hash=obs.content_hash,
        etag=obs.etag,
        name=obs.name,
        url=obs.url,
    )
    if streak >= confirm_count and observed != state.confirmed:
        new = replace(new, confirmed=observed)
        if observed == Status.SOLD_OUT:
            new = replace(new, armed=True)
    return new


def should_notify(state: ItemState, now: float, cooldown_hours: float) -> bool:
    if Status(state.confirmed) not in NOTIFIABLE or not state.armed:
        return False
    return state.notified_at is None or now - state.notified_at >= cooldown_hours * 3600


def mark_notified(state: ItemState, now: float) -> ItemState:
    return replace(state, armed=False, notified_at=now)


def month_key(now: float) -> str:
    # LINE の月間メッセージ数は日本時間の暦月で数えられる前提
    return datetime.fromtimestamp(now, JST).strftime("%Y-%m")


class Store(Protocol):
    def load_items(self, target_id: str) -> dict[str, ItemState]: ...

    def save_item(self, target_id: str, key: str, state: ItemState) -> None: ...

    def try_reserve_quota(self, month: str, cap: int) -> int | None:
        """上限未満なら1加算して加算後の値を返す。上限到達なら None。"""

    def release_quota(self, month: str) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], ItemState] = {}
        self.quota: dict[str, int] = {}

    def load_items(self, target_id: str) -> dict[str, ItemState]:
        return {k: v for (t, k), v in self.items.items() if t == target_id}

    def save_item(self, target_id: str, key: str, state: ItemState) -> None:
        self.items[(target_id, key)] = state

    def try_reserve_quota(self, month: str, cap: int) -> int | None:
        count = self.quota.get(month, 0)
        if count >= cap:
            return None
        self.quota[month] = count + 1
        return count + 1

    def release_quota(self, month: str) -> None:
        self.quota[month] = max(0, self.quota.get(month, 0) - 1)


def _to_item(state: ItemState) -> dict[str, Any]:
    d = asdict(state)
    if d["notified_at"] is not None:
        d["notified_at"] = Decimal(str(d["notified_at"]))
    return {k: v for k, v in d.items() if v is not None}


def _from_item(item: dict[str, Any]) -> ItemState:
    fields = {k: item[k] for k in ItemState.__dataclass_fields__ if k in item}
    if "streak" in fields:
        fields["streak"] = int(fields["streak"])
    if "notified_at" in fields:
        fields["notified_at"] = float(fields["notified_at"])
    return ItemState(**fields)


class DynamoStore:
    """pk=TARGET#<id>, sk=ITEM#<key> に品目状態、pk=QUOTA, sk=<YYYY-MM> に月間送信数を置く。"""

    def __init__(self, table) -> None:
        self.table = table

    def load_items(self, target_id: str) -> dict[str, ItemState]:
        from boto3.dynamodb.conditions import Key

        items: dict[str, ItemState] = {}
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("pk").eq(f"TARGET#{target_id}")}
        while True:
            res = self.table.query(**kwargs)
            for it in res.get("Items", []):
                items[it["sk"].removeprefix("ITEM#")] = _from_item(it)
            if "LastEvaluatedKey" not in res:
                return items
            kwargs["ExclusiveStartKey"] = res["LastEvaluatedKey"]

    def save_item(self, target_id: str, key: str, state: ItemState) -> None:
        self.table.put_item(Item={"pk": f"TARGET#{target_id}", "sk": f"ITEM#{key}", **_to_item(state)})

    def try_reserve_quota(self, month: str, cap: int) -> int | None:
        from botocore.exceptions import ClientError

        try:
            res = self.table.update_item(
                Key={"pk": "QUOTA", "sk": month},
                UpdateExpression="ADD #c :one",
                ConditionExpression="attribute_not_exists(#c) OR #c < :cap",
                ExpressionAttributeNames={"#c": "count"},
                ExpressionAttributeValues={":one": 1, ":cap": cap},
                ReturnValues="UPDATED_NEW",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return int(res["Attributes"]["count"])

    def release_quota(self, month: str) -> None:
        self.table.update_item(
            Key={"pk": "QUOTA", "sk": month},
            UpdateExpression="ADD #c :minus",
            ExpressionAttributeNames={"#c": "count"},
            ExpressionAttributeValues={":minus": -1},
        )
