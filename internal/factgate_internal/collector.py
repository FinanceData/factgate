"""3단계(망 밖): 반출 주장을 외부 리서치 API로 검증하고 팩트 팩을 만든다.

이 모듈은 망 안 화면의 데모(③ 외부 수집)와 종단 테스트에서 망 밖 단계를 흉내 내는 참조 구현이다.
운영에서는 망 밖 인터넷 PC의 FactGate External(external/, factgate-external)이 같은 규칙으로 수집한다.

- LinerCollector: 라이너 Search Agent API (POST /api/v1/agents/search, stream:false)
- MockCollector: API 키 없이 데모용 모의 응답을 돌려준다 (data/mock_liner_responses.json)
어댑터 구조라 다른 리서치 API로 바꿔 끼울 수 있다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import date, timedelta
from typing import Any, Iterable, Protocol

import requests

from .contracts import build_factpack_bundle, ensure_valid, outbound_bundle_errors
from .models import Evidence, FactPack, Source, new_id

LINER_URL = "https://platform.liner.com/api/v1/agents/search"


class Collector(Protocol):
    name: str
    api: str

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> dict[str, Any]: ...


class LinerCollector:
    name = "liner"
    api = "agents/search"

    def __init__(self, api_key: str | None = None, timeout: int = 330, max_retries: int = 2):
        self.api_key = api_key or os.environ.get("LINER_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("LINER_API_KEY가 없습니다")
        self.timeout = timeout  # 문서상 업스트림 1회 시도 상한 300초보다 길게
        self.max_retries = max_retries

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> dict[str, Any]:
        prompt = (f"다음 주장이 사실인지 공개 자료로 확인하고, 틀렸다면 올바른 사실과 근거를 제시하라: {text}")
        body = {"messages": [{"role": "user", "content": prompt}], "lang": lang, "mode": mode,
                "stream": False, "request_id": new_id("req")}
        for attempt in range(self.max_retries + 1):
            r = requests.post(LINER_URL, json=body, timeout=self.timeout,
                              headers={"x-api-key": self.api_key, "Content-Type": "application/json"})
            if r.status_code in (429, 500) or (r.status_code == 502 and r.json().get("retryable")):
                time.sleep(int(r.headers.get("Retry-After", 2 ** attempt * 3)))
                continue
            r.raise_for_status()
            data = r.json()
            err = _find_error(data)
            if err and err.get("retryable") and attempt < self.max_retries:
                time.sleep(2 ** attempt * 3)
                continue
            if err:
                raise RuntimeError(f"라이너 오류 {err.get('code')}: {err.get('message')}")
            return data
        raise RuntimeError("재시도 한도 초과")


class MockCollector:
    """키워드가 가장 많이 겹치는 모의 응답을 돌려준다. 겹치는 게 없으면 빈 근거."""
    name = "mock-liner"
    api = "mock"

    def __init__(self, path: str):
        with open(path, encoding="utf-8") as f:
            self.items = json.load(f)["responses"]

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> dict[str, Any]:
        best, score = None, 0
        for it in self.items:
            s = sum(1 for k in it["keywords"] if k in text)
            if s > score:
                best, score = it, s
        if not best or score < 2:
            return {"answer": "관련 근거를 찾지 못했습니다.", "references": [], "chunks": []}
        return best["response"]


# ---------------- 응답 → 팩트 팩 ----------------

def _walk(o: Any) -> Iterable[Any]:
    yield o
    if isinstance(o, dict):
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _find_error(data: Any) -> dict | None:
    for node in _walk(data):
        if isinstance(node, dict) and node.get("type") == "data-error":
            return node.get("data", node)
    return None


def _reference_chunks(data: dict) -> list[dict]:
    """문서상 근거 지문은 referenceChunks(num, content, sourceTitle, sourceUrl)로 온다.
    stream:false 응답의 chunks는 형태가 열려 있으므로 어디에 있든 찾아낸다."""
    out = []
    for node in _walk(data):
        if isinstance(node, dict) and isinstance(node.get("referenceChunks"), list):
            out.extend(node["referenceChunks"])
    if not out:
        for node in _walk(data.get("chunks", [])):
            if isinstance(node, dict) and "content" in node and ("sourceUrl" in node or "num" in node):
                out.append(node)
    seen, uniq = set(), []
    for c in out:
        key = (c.get("num"), c.get("content"))
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


TAG_RULES = {
    "통화정책": ["기준금리", "금통위", "통화정책"],
    "예금자보호": ["예금보호", "예금자보호", "보호한도"],
    "가계부채·DSR": ["DSR", "스트레스", "주택담보"],
    "건전성": ["연체율", "건전성", "부실"],
    "내부통제": ["책무구조도", "지배구조", "내부통제"],
    "소비자보호": ["청약철회", "금소법", "금융소비자보호"],
}


def auto_tags(text: str) -> list[str]:
    return [t for t, kws in TAG_RULES.items() if any(k in text for k in kws)] or ["미분류"]


# 계약 스키마 상한. 외부 응답 크기는 우리가 정할 수 없으므로 잘라서 맞춘다 (external/factgate_external/factpack.py와 같은 규칙)
LIMITS = {"claim_text": 500, "answer": 20000, "items": 50, "content": 20000, "url": 2048, "title": 500, "query": 500}
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:$|[T ])")


def _s(v: Any, n: int) -> str:
    return ("" if v is None else str(v))[:n]


def normalize_date(v: Any) -> str:
    """YYYY-MM-DD만 남긴다. 일시면 날짜 부분만, 그 밖의 값은 빈 문자열(화면에는 "미상")."""
    m = _DATE.match(v.strip()) if isinstance(v, str) else None
    return m.group(1) if m else ""


def build_factpack(claim_id: str, claim_text: str, data: dict,
                   ttl_days: int = 90, today: date | None = None) -> FactPack:
    today = today or date.today()
    data = data if isinstance(data, dict) else {}
    evidence = []
    for i, c in enumerate(_reference_chunks(data)):
        content = _s(c.get("content"), LIMITS["content"])
        if not content:
            continue
        try:
            num = int(c.get("num"))
        except (TypeError, ValueError):
            num = 0
        evidence.append(Evidence(num if num >= 1 else i + 1, content,
                                 _s(c.get("sourceUrl"), LIMITS["url"]), _s(c.get("sourceTitle"), LIMITS["title"])))
    refs = [r for r in (data.get("references") or []) if isinstance(r, dict)][:LIMITS["items"]]
    sources = [Source(_s(r.get("title"), LIMITS["title"]), _s(r.get("url"), LIMITS["url"]),
                      normalize_date(r.get("date")), _s(r.get("searchQuery"), LIMITS["query"])) for r in refs]
    answer = _s(data.get("answer"), LIMITS["answer"])
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    return FactPack(
        pack_id=new_id("p"), claim_id=claim_id, claim_text=claim_text[:LIMITS["claim_text"]], answer=answer,
        evidence=evidence[:LIMITS["items"]], sources=sources,
        tags=auto_tags(claim_text + " " + answer),
        collected_at=today.isoformat(), expires_at=(today + timedelta(days=ttl_days)).isoformat(),
        raw_response_sha256=hashlib.sha256(raw).hexdigest(),
    )


def collect(bundle: dict, collector: Collector, raw_dir: str | None = None) -> dict:
    """반출 묶음을 검증하고 주장마다 수집해 팩트 팩 묶음(factgate-factpack/v1)을 돌려준다."""
    ensure_valid(outbound_bundle_errors(bundle))
    ttl = (bundle.get("options") or {}).get("pack_ttl_days", 90)
    packs = []
    for item in bundle["claims"]:
        data = collector.ask(item["text"], item.get("lang", "ko"), item.get("mode", "general"))
        if raw_dir:
            os.makedirs(raw_dir, exist_ok=True)
            with open(os.path.join(raw_dir, f"{item['claim_id']}.json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        packs.append(build_factpack(item["claim_id"], item["text"], data, ttl_days=ttl).to_dict())
    return build_factpack_bundle(packs, bundle, collector.name, getattr(collector, "api", ""))


def citation_numbers(answer: str) -> list[int]:
    """인용 표기가 [1] 또는 ((1)) 두 형태로 문서화돼 있어 둘 다 읽는다."""
    nums = []
    for a, b in re.findall(r"\(\((\d+)\)\)|\[(\d+)\]", answer):
        nums.append(int(a or b))
    return nums
