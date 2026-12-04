"""수집기 어댑터. 라이너 외의 리서치 API도 같은 모양(name, api, ask)으로 붙인다.

ask()는 외부 API를 한 번만 부른다. 재시도는 runner가 맡는다(retryable 오류만).
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import requests

from .contracts import new_id
from .factpack import find_error

LINER_URL = "https://platform.liner.com/api/v1/agents/search"
MOCK_PATH = Path(__file__).resolve().parent / "data" / "mock_liner_responses.json"


@dataclass
class RawResponse:
    data: Any   # 응답 본문(JSON). 팩트 팩을 만드는 데 쓴다
    text: str   # 받은 그대로의 본문. SHA-256을 이 값으로 계산한다


class CollectError(Exception):
    """수집 실패. retryable이면 runner가 지수 백오프로 다시 시도한다. 메시지에 주장 텍스트를 넣지 않는다."""

    def __init__(self, code: str, message: str, retryable: bool, retry_after: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after

    def to_dict(self) -> dict:
        d = {"code": self.code, "message": self.message, "retryable": self.retryable}
        if self.retry_after:
            d["retry_after"] = self.retry_after
        return d


class Collector(Protocol):
    name: str  # 계약: ^[a-z0-9-]{1,40}$
    api: str

    def ask(self, text: str, lang: str, mode: str) -> RawResponse: ...


def liner_prompt(text: str) -> str:
    return f"다음 주장이 사실인지 공개 자료로 확인하고, 틀렸다면 올바른 사실과 근거를 제시하라: {text}"


def _retry_after(headers: Any) -> int | None:
    try:
        v = int(str(headers.get("retry-after", "")).strip())
        return v if v > 0 else None
    except ValueError:
        return None


class LinerCollector:
    """라이너 Search Agent API (POST /api/v1/agents/search, stream:false). 응답은 중간값 약 30초, 길면 300초."""
    name = "liner"
    api = "agents/search"

    def __init__(self, api_key: str, timeout: float = 330, session: Any = None):
        if not api_key:
            raise ValueError("LINER_API_KEY가 없습니다")
        self._key = api_key
        self.timeout = timeout
        self._http = session or requests

    def __repr__(self) -> str:  # 키가 화면·오류에 찍히지 않게
        return "LinerCollector(api_key=***)"

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> RawResponse:
        body = {"messages": [{"role": "user", "content": liner_prompt(text)}], "lang": lang, "mode": mode,
                "stream": False, "request_id": new_id("req")}
        try:
            res = self._http.post(LINER_URL, json=body, timeout=self.timeout,
                                  headers={"x-api-key": self._key, "Content-Type": "application/json"})
        except requests.Timeout:
            raise CollectError("timeout", "외부 API 응답 시간 초과", True) from None
        except requests.RequestException:
            raise CollectError("network", "외부 API에 연결하지 못함", True) from None
        raw = res.text or ""
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        st, ra = res.status_code, _retry_after(res.headers)
        if st == 429:
            raise CollectError("rate_limited", "호출 한도 초과(429)", True, ra)
        if st in (401, 403):
            raise CollectError("auth", f"API 키 오류({st})", False)
        if st >= 500:
            retryable = st in (500, 503, 504) or (st == 502 and isinstance(data, dict) and bool(data.get("retryable")))
            raise CollectError(f"http_{st}", f"외부 API 서버 오류({st})", retryable, ra)
        if st >= 400:
            raise CollectError(f"http_{st}", f"외부 API 요청 오류({st})", False)
        if data is None:
            raise CollectError("bad_response", "외부 API 응답이 JSON이 아님", True)
        err = find_error(data)
        if err:
            raise CollectError(str(err.get("code") or "data_error"), str(err.get("message") or "외부 API 오류"),
                               bool(err.get("retryable")))
        return RawResponse(data, raw)


class MockCollector:
    """모의 수집기 (EX-6). 키 없이 데모를 끝까지 돌린다. 키워드가 2개 이상 겹치는 응답 중 가장 많이 겹치는 것."""
    name = "mock-liner"
    api = "mock"
    EMPTY = {"answer": "관련 근거를 찾지 못했습니다.", "references": [], "chunks": []}

    def __init__(self, delay_ms: int = 0, path: Path = MOCK_PATH):
        with open(path, encoding="utf-8") as f:
            self.items = json.load(f)["responses"]
        self.delay = delay_ms / 1000

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> RawResponse:
        best, score = None, 0
        for it in self.items:
            s = sum(1 for k in it["keywords"] if k in text)
            if s > score:
                best, score = it, s
        if self.delay:
            time.sleep(self.delay)
        data = best["response"] if best and score >= 2 else self.EMPTY
        return RawResponse(data, json.dumps(data, ensure_ascii=False))
