from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import jsii
from aws_cdk import (
    AssetHashType,
    BundlingOptions,
    CfnOutput,
    Duration,
    ILocalBundling,
    RemovalPolicy,
    Stack,
)
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from aws_cdk import aws_scheduler_targets as targets
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from constructs import Construct

ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = ROOT / "src" / "stock_watcher"
CONFIG_DIR = ROOT / "config"
LINE_TOKEN_PARAM = "/stock-watcher/line/channel-access-token"
METRIC_NAMESPACE = "StockWatcher"


def _source_hash() -> str:
    # アセットの基準ディレクトリ(src)の外にある config も変更検知の対象にするため、自前でハッシュを計算する
    h = hashlib.sha256()
    for base in (PKG_DIR, CONFIG_DIR):
        for p in sorted(base.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                h.update(p.relative_to(ROOT).as_posix().encode())
                h.update(p.read_bytes())
    return h.hexdigest()


@jsii.implements(ILocalBundling)
class LocalPipBundling:
    """Docker なしでバンドルする。依存は純Pythonのみなので Linux 向け wheel をローカルの pip で取得できる。"""

    def try_bundle(self, output_dir: str, *, image=None, **_kwargs) -> bool:
        out = Path(output_dir)
        try:
            subprocess.run(
                [
                    sys.executable, "-m", "pip", "install", "--quiet", "--no-compile",
                    "-r", str(PKG_DIR / "requirements.txt"),
                    "-t", str(out),
                    "--platform", "manylinux2014_x86_64",
                    "--implementation", "cp",
                    "--python-version", "3.13",
                    "--only-binary=:all:",
                ],
                check=True,
            )
        except (subprocess.CalledProcessError, OSError):
            return False
        shutil.copytree(PKG_DIR, out / "stock_watcher", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(CONFIG_DIR, out / "config")
        return True


class StockWatcherStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, alert_email: str | None, dry_run: bool, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        table = ddb.TableV2(
            self, "State",
            partition_key=ddb.Attribute(name="pk", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="sk", type=ddb.AttributeType.STRING),
            billing=ddb.Billing.on_demand(),
            # 通知済み状態や月間送信数を失うと誤通知・上限超過につながるため、スタック削除でも残す
            removal_policy=RemovalPolicy.RETAIN,
        )

        topic = sns.Topic(self, "Alerts", display_name="stock-watcher alerts")
        if alert_email:
            topic.add_subscription(subs.EmailSubscription(alert_email))

        log_group = logs.LogGroup(
            self, "PollerLogs",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.DESTROY,
        )

        code = lambda_.Code.from_asset(
            str(ROOT / "src"),
            asset_hash_type=AssetHashType.CUSTOM,
            asset_hash=_source_hash(),
            bundling=BundlingOptions(
                image=lambda_.Runtime.PYTHON_3_13.bundling_image,
                local=LocalPipBundling(),
                # ローカルの pip が使えない環境向けのフォールバック（Docker が必要）
                command=[
                    "bash", "-c",
                    "pip install -r stock_watcher/requirements.txt -t /asset-output"
                    " && cp -r stock_watcher /asset-output/",
                ],
            ),
        )

        fn = lambda_.Function(
            self, "Poller",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.X86_64,
            handler="stock_watcher.handler.lambda_handler",
            code=code,
            memory_size=256,
            # ジッタ最大60秒＋取得時間。5分間隔より十分短くして多重起動を避ける
            timeout=Duration.minutes(3),
            log_group=log_group,
            environment={
                "TABLE_NAME": table.table_name,
                "ALERT_TOPIC_ARN": topic.topic_arn,
                "LINE_TOKEN_PARAM": LINE_TOKEN_PARAM,
                "DRY_RUN": "true" if dry_run else "false",
                "JITTER_MAX_SECONDS": "60",
            },
        )
        table.grant_read_write_data(fn)
        topic.grant_publish(fn)
        # SecureString の値はリポジトリに置かないため CDK では作成せず、参照権限だけ付与する。
        # 復号は AWS 管理キー aws/ssm を使う前提なので KMS 権限の追加は不要
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter"],
                resources=[
                    self.format_arn(service="ssm", resource="parameter", resource_name=LINE_TOKEN_PARAM.lstrip("/"))
                ],
            )
        )

        scheduler.Schedule(
            self, "Every5Min",
            schedule=scheduler.ScheduleExpression.rate(Duration.minutes(5)),
            # 取りこぼしても次の5分後に再実行されるので、遅延した再試行で間隔が詰まるのを避ける
            target=targets.LambdaInvoke(fn, retry_attempts=0, max_event_age=Duration.minutes(2)),
            description="stock-watcher polling (jitter is added inside the Lambda)",
        )

        action = cw_actions.SnsAction(topic)
        alarms = [
            cw.Alarm(
                self, "PollerErrors",
                alarm_description="Lambda が3回連続でエラー終了した",
                metric=fn.metric_errors(period=Duration.minutes(5), statistic="Sum"),
                threshold=1,
                evaluation_periods=3,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            ),
            cw.Alarm(
                self, "FetchErrors",
                alarm_description="対象サイト・在庫画像の取得や抽出が30分間失敗し続けている",
                metric=cw.Metric(
                    namespace=METRIC_NAMESPACE,
                    metric_name="FetchErrors",
                    dimensions_map={"Service": "stock-watcher"},
                    period=Duration.minutes(30),
                    statistic="Minimum",
                ),
                threshold=1,
                evaluation_periods=1,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            ),
            cw.Alarm(
                self, "PollerStalled",
                alarm_description="30分間 Lambda が起動していない（スケジュール停止など）",
                metric=fn.metric_invocations(period=Duration.minutes(30), statistic="Sum"),
                threshold=1,
                evaluation_periods=1,
                comparison_operator=cw.ComparisonOperator.LESS_THAN_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.BREACHING,
            ),
        ]
        for alarm in alarms:
            alarm.add_alarm_action(action)
            alarm.add_ok_action(action)

        CfnOutput(self, "FunctionName", value=fn.function_name)
        CfnOutput(self, "TableName", value=table.table_name)
        CfnOutput(self, "AlertTopicArn", value=topic.topic_arn)
