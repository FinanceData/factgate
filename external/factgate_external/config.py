"""설정 (환경 변수). 키 값 자체는 화면·출력 어디에도 돌려주지 않는다."""
from __future__ import annotations

import os
from dataclasses import dataclass

from .collectors import Collector, LinerCollector, MockCollector


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return min(hi, max(lo, int(os.environ.get(name, ""))))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    collector: str        # "liner" | "mock"
    misconfigured: bool   # liner를 강제했는데 키가 없음
    max_claims: int
    ttl_days: int
    mock_delay_ms: int
    concurrency: int


def settings(api_key: str | None = None) -> Settings:
    forced = os.environ.get("FACTGATE_COLLECTOR", "")
    has_key = bool(api_key or os.environ.get("LINER_API_KEY"))
    return Settings(
        collector="mock" if forced == "mock" or not has_key else "liner",
        misconfigured=forced == "liner" and not has_key,
        max_claims=_int_env("FACTGATE_MAX_CLAIMS", 200, 1, 500),
        ttl_days=_int_env("FACTGATE_PACK_TTL_DAYS", 90, 1, 3650),
        mock_delay_ms=_int_env("FACTGATE_MOCK_DELAY_MS", 400, 0, 10_000),
        concurrency=_int_env("FACTGATE_CONCURRENCY", 3, 1, 8),
    )


def get_collector(api_key: str | None = None, force_mock: bool = False, mock_delay_ms: int | None = None) -> Collector:
    s = settings(api_key)
    if force_mock or s.collector == "mock":
        return MockCollector(s.mock_delay_ms if mock_delay_ms is None else mock_delay_ms)
    return LinerCollector(api_key or os.environ["LINER_API_KEY"])
