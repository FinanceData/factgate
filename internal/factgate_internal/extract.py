"""1단계(망 안): 문서에서 주장을 뽑아 '외부 검증 가능'과 '내부 고유'로 나눈다.

LLM이 있으면 LLM으로, 없으면 규칙으로 처리한다.
규칙은 보수적이다: 판단이 서지 않으면 내부 고유로 보고 반출하지 않는다.
"""
from __future__ import annotations

import re

from .llm import LocalLLM
from .models import Claim, new_id

# 이 표현이 있으면 회사 내부 정보로 본다
INTERNAL_MARKERS = [
    "당행", "당사", "당 은행", "우리 은행", "우리 회사", "고객", "담당", "지점", "부서",
    "상무", "전무", "팀장", "본부장", "제안했", "착수", "내부", "VIP", "권유",
]
INTERNAL_PATTERNS = [
    re.compile(r"[가-힣]OO"),            # 김OO 같은 실명 가림
    re.compile(r"\d{2,6}-\d{2,6}-\d{2,8}"),  # 계좌·전화번호 꼴
    re.compile(r"[A-Z]사|[A-Z]은행|[A-Z]보험"),  # A사, B은행 같은 거래처 표기
]
# 이 표현이 있으면 외부 공개 정보로 확인할 수 있는 주장으로 본다
EXTERNAL_MARKERS = [
    "금통위", "기준금리", "한국은행", "예금보호", "예금자보호", "DSR", "스트레스 금리",
    "연체율", "업계 평균", "국내은행", "국내 은행", "책무구조도", "지배구조법", "금소법",
    "금융소비자보호법", "청약철회", "금융위", "금감원", "감독", "시행", "법", "규정",
    "보호한도", "가산금리", "통계",
]

SENT_SPLIT = re.compile(r"(?<=[.!?。])\s+|\n+")
CLAUSE_SPLIT = re.compile(r"(?:,\s*|하였으며\s*|했으며\s*|으며\s*|이며\s*|므로\s*|하여\s*)")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in SENT_SPLIT.split(text) if s and s.strip()]


def _is_internal(text: str) -> bool:
    return any(m in text for m in INTERNAL_MARKERS) or any(p.search(text) for p in INTERNAL_PATTERNS)


def _is_external(text: str) -> bool:
    return any(m in text for m in EXTERNAL_MARKERS)


def _rule_classify(sentence: str) -> tuple[str, str, str]:
    """(kind, 반출 후보 텍스트, 이유)."""
    ext, inn = _is_external(sentence), _is_internal(sentence)
    if ext and not inn:
        return "external", sentence, "외부 공개 정보 표현만 포함"
    if ext and inn:
        # 섞인 문장: 내부 표현이 없는 절만 남긴다
        clauses = [c.strip(" .") for c in CLAUSE_SPLIT.split(sentence) if c and c.strip(" .")]
        keep = [c for c in clauses if _is_external(c) and not _is_internal(c)]
        if keep:
            return "external", "; ".join(keep), "내부 표현이 섞인 문장에서 외부 절만 분리"
        return "internal", sentence, "외부 주제지만 내부 정보와 분리되지 않음"
    if inn:
        return "internal", sentence, "내부 고유 표현 포함"
    return "internal", sentence, "외부 근거로 검증할 대상이 아님(보수적 제외)"


EXTRACT_SYSTEM = """너는 금융회사 내부 문서 검토 보조자다. 문서를 주장 단위로 나누고 각 주장을 분류하라.
- external: 법령, 감독 규정, 공식 통계, 시장 지표처럼 외부 공개 자료로 사실 여부를 확인할 수 있는 주장
- internal: 고객, 거래처, 임직원, 자사 수치, 미공개 계획처럼 회사 안에만 있는 정보
한 문장에 둘이 섞이면 external 부분만 떼어 별도 주장으로 만들고, 내부 정보는 절대 external 텍스트에 넣지 마라.
출력: {"claims":[{"text":"...","kind":"external|internal","reason":"..."}]}"""


def extract_claims(doc_id: str, text: str, llm: LocalLLM | None = None) -> list[Claim]:
    claims: list[Claim] = []
    if llm is not None:
        data = llm.chat_json(EXTRACT_SYSTEM, text)
        for i, c in enumerate(data.get("claims", [])):
            claims.append(Claim(new_id("c"), doc_id, i, c["text"], c.get("kind", "internal"), c.get("reason", "")))
        return claims
    for i, s in enumerate(split_sentences(text)):
        kind, t, reason = _rule_classify(s)
        claims.append(Claim(new_id("c"), doc_id, i, t if kind == "external" else s, kind, reason))
    return claims
