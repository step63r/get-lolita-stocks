"""実サイトに対して1〜数回ポーリングし、判定結果をログに出す（LINE・AWS には一切アクセスしない）。

    python -m stock_watcher.local_run --dry-run [--config config/targets.toml] [--runs 2]
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from .config import load_config
from .fetcher import HttpFetcher
from .handler import run
from .notifier import Notifier
from .state import MemoryStore


def main() -> None:
    default_config = Path(__file__).resolve().parents[2] / "config" / "targets.toml"
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(default_config))
    parser.add_argument("--runs", type=int, default=1, help="連続確認の挙動を見るための実行回数")
    parser.add_argument("--interval", type=float, default=5.0, help="複数回実行時の間隔(秒)")
    parser.add_argument(
        "--dry-run", action="store_true", required=True,
        help="ローカル実行は常に DRY_RUN（誤って LINE に送らないよう明示を必須にしている）",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    config = load_config(args.config)
    store = MemoryStore()
    notifier = Notifier(
        store, config.send_cap, send_text=None,
        alert=lambda s, m: logging.info("ALERT %s: %s", s, m), dry_run=True,
    )
    fetch = HttpFetcher().get
    for i in range(args.runs):
        if i:
            time.sleep(args.interval)
        result = run(config, store, notifier, fetch, time.time())
        logging.info("run %d: %s", i + 1, result)


if __name__ == "__main__":
    main()
