from __future__ import annotations

import os
import sys
from pathlib import Path

import aws_cdk as cdk

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stack import StockWatcherStack  # noqa: E402

app = cdk.App()
StockWatcherStack(
    app,
    "StockWatcher",
    alert_email=app.node.try_get_context("alertEmail"),
    # 初回デプロイ時に誤って LINE に送らないよう、-c dryRun=true で送信を止められる
    dry_run=str(app.node.try_get_context("dryRun")).lower() == "true",
    env=cdk.Environment(
        account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
        # プロファイルの既定リージョンに引きずられて別リージョンへ二重デプロイしないよう固定する
        region=app.node.try_get_context("region") or "ap-northeast-1",
    ),
)
cdk.Tags.of(app).add("project", "stock-watcher")
app.synth()
