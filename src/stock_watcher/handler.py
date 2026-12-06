from __future__ import annotations

import json
import logging
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import Config, load_config
from .extractors import EXTRACTORS, ExtractContext
from .fetcher import HttpFetcher, Response
from .models import Observation, Status
from .notifier import LineClient, Notifier, SendResult, format_message
from .state import ItemState, Store, advance, mark_notified, should_notify

logger = logging.getLogger()
logger.setLevel(logging.INFO)

METRIC_NAMESPACE = "StockWatcher"


@dataclass
class RunResult:
    observed: int = 0
    fetch_errors: int = 0
    notified: list[str] = field(default_factory=list)
    send_result: str | None = None


def emit_metrics(**values: float) -> None:
    """CloudWatch Embedded Metric Format。ログ出力だけでメトリクス化されるので PutMetricData 権限が不要。"""
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": METRIC_NAMESPACE,
                            "Dimensions": [["Service"]],
                            "Metrics": [{"Name": k, "Unit": "Count"} for k in values],
                        }
                    ],
                },
                "Service": "stock-watcher",
                **values,
            }
        )
    )


def run(
    config: Config,
    store: Store,
    notifier: Notifier,
    fetch: Callable[[str, str | None], Response],
    now: float,
    sleep: Callable[[float], None] = time.sleep,
) -> RunResult:
    result = RunResult()
    pending: list[tuple[str, str, ItemState, Observation]] = []

    for target in config.targets:
        try:
            prev = store.load_items(target.id)
            page = fetch(target.url, None)
            if page.status != 200:
                raise RuntimeError(f"HTTP {page.status}")
            ctx = ExtractContext(
                fetch=fetch,
                previous=lambda k, p=prev: (p[k].content_hash, p[k].etag) if k in p else (None, None),
                sleep=sleep,
            )
            observations = EXTRACTORS[target.extractor].extract(target, page.body, ctx)
        except Exception:
            logger.exception("target failed: %s", target.id)
            result.fetch_errors += 1
            continue
        if not observations:
            # ページ構造が変わって抽出できなくなった可能性が高い。黙って空振りし続けないようエラー扱いにする
            logger.error("no items extracted: %s", target.id)
            result.fetch_errors += 1
            continue

        for obs in observations:
            result.observed += 1
            logger.info(
                json.dumps(
                    {"target": target.id, "key": obs.key, "status": obs.status, "note": obs.note},
                    ensure_ascii=False,
                )
            )
            if obs.status == Status.ERROR:
                result.fetch_errors += 1
            old = prev.get(obs.key, ItemState())
            new = advance(old, obs, target.confirm_count)
            if new != old:
                store.save_item(target.id, obs.key, new)
            if should_notify(new, now, target.cooldown_hours):
                pending.append((target.id, obs.key, new, obs))

    if pending:
        text = format_message([(s.name, s.url, o.note) for _, _, s, o in pending])
        sent = notifier.send(text, now)
        result.send_result = sent.value
        # CAP_REACHED も SNS に転送済みなので通知済みとして扱い、上限中に毎回メールが飛ぶのを防ぐ
        if sent in (SendResult.SENT, SendResult.CAP_REACHED):
            for target_id, key, state, _ in pending:
                store.save_item(target_id, key, mark_notified(state, now))
        result.notified = [f"{t}:{k}" for t, k, _, _ in pending]

    return result


_deps: dict[str, Any] = {}


def _build_deps() -> dict[str, Any]:
    """コールドスタート時だけ初期化し、ウォームスタートでは SSM 呼び出し等を省く。"""
    if _deps:
        return _deps
    import boto3

    from .state import DynamoStore

    config_path = os.environ.get("CONFIG_PATH") or str(
        Path(os.environ.get("LAMBDA_TASK_ROOT", ".")) / "config" / "targets.toml"
    )
    config = load_config(config_path)
    dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"
    sns = boto3.client("sns")
    topic_arn = os.environ["ALERT_TOPIC_ARN"]

    def alert(subject: str, message: str) -> None:
        sns.publish(TopicArn=topic_arn, Subject=subject[:100], Message=message)

    send_text = None
    if not dry_run:
        ssm = boto3.client("ssm")

        token = ssm.get_parameter(Name=os.environ["LINE_TOKEN_PARAM"], WithDecryption=True)["Parameter"]["Value"]
        send_text = LineClient(token).broadcast_text

    store = DynamoStore(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))
    _deps.update(
        config=config,
        store=store,
        notifier=Notifier(store, config.send_cap, send_text, alert, dry_run),
    )
    return _deps


def lambda_handler(event: dict | None, context: Any) -> dict:
    event = event or {}
    deps = _build_deps()
    notifier: Notifier = deps["notifier"]

    if event.get("test_notification"):
        sent = notifier.send("【stock-watcher】テスト通知です。", time.time())
        return {"send_result": sent.value}

    if not event.get("skip_jitter"):
        # 毎回同じ時刻に叩かないよう、5分間隔の起動に 0〜JITTER_MAX_SECONDS 秒の揺らぎを足す
        time.sleep(random.uniform(0, float(os.environ.get("JITTER_MAX_SECONDS", "60"))))

    result = run(deps["config"], deps["store"], notifier, HttpFetcher().get, time.time())
    emit_metrics(FetchErrors=result.fetch_errors, ItemsNotified=len(result.notified))
    summary = {
        "observed": result.observed,
        "fetch_errors": result.fetch_errors,
        "notified": result.notified,
        "send_result": result.send_result,
    }
    logger.info(json.dumps(summary, ensure_ascii=False))
    return summary
