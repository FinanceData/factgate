"""데모·테스트용 모의 수집: 반출 묶음 → 모의 응답 → 팩트 팩 묶음.

망 안 도구는 외부 API를 부르지 않는다. 이 모듈은 `factgate-internal demo`와 종단 테스트에서
망 밖 단계를 흉내 낼 때만 쓴다. 운영 수집은 망 밖 인터넷 PC의 FactGate External(factgate-external)이
같은 계약·규칙으로 한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date, timedelta
from typing import Any, Iterable, Protocol

from .contracts import build_factpack_bundle, ensure_valid, outbound_bundle_errors
from .models import Evidence, FactPack, Source, new_id

class Collector(Protocol):
    name: str
    api: str

    def ask(self, text: str, lang: str = "ko", mode: str = "general") -> dict[str, Any]: ...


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
