from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    id: str
    url: str
    extractor: str
    confirm_count: int
    cooldown_hours: float
    request_interval_seconds: float
    encoding: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    monthly_cap: int
    subscribers: int
    targets: list[Target]

    @property
    def send_cap(self) -> int:
        # broadcast は1回の送信で友だち人数分の通数を消費するため、送信回数の上限は人数で割って求める
        return self.monthly_cap // self.subscribers


_DEFAULTS = {
    "confirm_count": 2,
    "cooldown_hours": 6,
    "monthly_cap": 150,
    "subscribers": 1,
    "request_interval_seconds": 0.5,
}


def load_config(path: str | Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return parse_config(raw)


def parse_config(raw: dict[str, Any]) -> Config:
    # 循環importを避けるため遅延import（extractors は config.Target に依存する）
    from .extractors import EXTRACTORS

    defaults = {**_DEFAULTS, **raw.get("defaults", {})}
    targets: list[Target] = []
    seen: set[str] = set()
    for i, t in enumerate(raw.get("targets", [])):
        for key in ("id", "url", "extractor"):
            if not t.get(key):
                raise ConfigError(f"targets[{i}]: '{key}' is required")
        if t["id"] in seen:
            raise ConfigError(f"duplicate target id: {t['id']}")
        if t["extractor"] not in EXTRACTORS:
            raise ConfigError(f"targets[{i}]: unknown extractor '{t['extractor']}'")
        seen.add(t["id"])
        target = Target(
            id=t["id"],
            url=t["url"],
            extractor=t["extractor"],
            confirm_count=int(t.get("confirm_count", defaults["confirm_count"])),
            cooldown_hours=float(t.get("cooldown_hours", defaults["cooldown_hours"])),
            request_interval_seconds=float(
                t.get("request_interval_seconds", defaults["request_interval_seconds"])
            ),
            encoding=t.get("encoding"),
            options=dict(t.get("options", {})),
        )
        if target.confirm_count < 1:
            raise ConfigError(f"{target.id}: confirm_count must be >= 1")
        EXTRACTORS[target.extractor].validate(target)
        targets.append(target)
    if not targets:
        raise ConfigError("no targets defined")
    cap = int(defaults["monthly_cap"])
    if not 1 <= cap <= 200:
        raise ConfigError("monthly_cap must be between 1 and 200 (LINE free plan limit)")
    subscribers = int(defaults["subscribers"])
    if not 1 <= subscribers <= cap:
        raise ConfigError("subscribers must be between 1 and monthly_cap")
    return Config(monthly_cap=cap, subscribers=subscribers, targets=targets)
