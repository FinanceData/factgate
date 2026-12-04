"""외부 응답 → 팩트 팩 (EX-4). 내부 도구의 참조 구현(factgate_internal.collector)과 같은 규칙.

- 근거 지문: 응답 어디에 있든 referenceChunks를 찾고, 없으면 chunks 안의 {content, sourceUrl|num} 노드를 쓴다
- 출처: references[].{title,url,date,searchQuery}
- 모르는 값은 빈 문자열. 날짜는 YYYY-MM-DD만 남기고 나머지는 빈 문자열(화면에는 "미상")
- 계약 스키마 상한에 맞춰 자른다(외부 응답 크기는 우리가 정할 수 없으므로)
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from .contracts import new_id

LIMITS = {"claim_text": 500, "answer": 20000, "items": 50, "content": 20000, "url": 2048, "title": 500, "query": 500}
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:$|[T ])")

TAG_RULES = {
    "통화정책": ["기준금리", "금통위", "통화정책"],
    "예금자보호": ["예금보호", "예금자보호", "보호한도"],
    "가계부채·DSR": ["DSR", "스트레스", "주택담보"],
    "건전성": ["연체율", "건전성", "부실"],
    "내부통제": ["책무구조도", "지배구조", "내부통제"],
    "소비자보호": ["청약철회", "금소법", "금융소비자보호"],
}


def _walk(o: Any) -> Iterable[Any]:
    yield o
    if isinstance(o, dict):
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _s(v: Any, n: int) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        v = "true" if v else "false"
    return str(v)[:n]


def find_error(data: Any) -> dict | None:
    """응답 본문 안의 data-error 노드. 라이너는 HTTP 200 안에 오류를 넣어 보낼 수 있다."""
    for node in _walk(data):
        if isinstance(node, dict) and node.get("type") == "data-error":
            inner = node.get("data")
            return inner if isinstance(inner, dict) else node
    return None


def reference_chunks(data: Any) -> list[dict]:
    out: list[dict] = []
    for node in _walk(data):
        if isinstance(node, dict) and isinstance(node.get("referenceChunks"), list):
            out.extend(c for c in node["referenceChunks"] if isinstance(c, dict))
    if not out and isinstance(data, dict):
        for node in _walk(data.get("chunks") or []):
            if isinstance(node, dict) and "content" in node and ("sourceUrl" in node or "num" in node):
                out.append(node)
    seen, uniq = set(), []
    for c in out:
        key = json.dumps([c.get("num"), c.get("content")], ensure_ascii=False, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


def normalize_date(v: Any) -> str:
    m = _DATE.match(v.strip()) if isinstance(v, str) else None
    return m.group(1) if m else ""


def auto_tags(text: str) -> list[str]:
    return [t for t, kws in TAG_RULES.items() if any(k in text for k in kws)] or ["미분류"]


def citation_numbers(answer: str) -> list[int]:
    """인용 표기가 [1] 또는 ((1)) 두 형태로 문서화돼 있어 둘 다 읽는다."""
    return [int(a or b) for a, b in re.findall(r"\(\((\d+)\)\)|\[(\d+)\]", answer)]


def _num(v: Any) -> int:
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return 0


def build_factpack(claim_id: str, claim_text: str, data: Any, raw_sha256: str,
                   ttl_days: int = 90, today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    d = data if isinstance(data, dict) else {}
    evidence = []
    for i, c in enumerate(reference_chunks(d)):
        content = _s(c.get("content"), LIMITS["content"])
        if not content:
            continue
        n = _num(c.get("num"))
        evidence.append({"num": n if n >= 1 else i + 1, "content": content,
                         "source_url": _s(c.get("sourceUrl"), LIMITS["url"]),
                         "source_title": _s(c.get("sourceTitle"), LIMITS["title"])})
    refs = [r for r in (d.get("references") if isinstance(d.get("references"), list) else []) if isinstance(r, dict)]
    sources = [{"title": _s(r.get("title"), LIMITS["title"]), "url": _s(r.get("url"), LIMITS["url"]),
                "date": normalize_date(r.get("date")), "search_query": _s(r.get("searchQuery"), LIMITS["query"])}
               for r in refs[:LIMITS["items"]]]
    answer = _s(d.get("answer"), LIMITS["answer"])
    return {
        "pack_id": new_id("p"),
        "claim_id": claim_id,
        "claim_text": claim_text[:LIMITS["claim_text"]],
        "answer": answer,
        "evidence": evidence[:LIMITS["items"]],
        "sources": sources,
        "tags": auto_tags(f"{claim_text} {answer}"),
        "collected_at": today.isoformat(),
        "expires_at": (today + timedelta(days=ttl_days)).isoformat(),
        "raw_response_sha256": raw_sha256,
    }
