"""팩트 팩 파이프라인의 데이터 구조.

세 객체가 망 경계를 기준으로 나뉜다.
- Claim: 망 안에서만 존재하는 원문 주장
- OutboundClaim: 망 밖으로 나가는 일반화된 주장 (원문을 가리키는 정보 없음)
- FactPack: 망 밖에서 만들어져 망 안으로 들어오는 근거 묶음
대응표(MappingRow)는 망 안에만 저장한다.

ID 접두어: s-(원문 주장, 망 안) · c-(반출 주장) · p-(팩트 팩). 파일 형식은 contracts.py 참조.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


def new_id(prefix: str) -> str:
    """prefix-8자리 16진수. 계약 스키마의 ID 패턴과 같다."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@dataclass
class Claim:
    """망 안: 원문 문서에서 뽑은 주장."""
    claim_id: str
    doc_id: str
    location: str  # 블록 위치 + 문장 번호, 예: "p3.s2", "sec0:p4.s1"
    text: str
    kind: str  # "external" (외부 검증 가능) | "internal" (내부 고유)
    reason: str = ""
    method: str = "rule"  # "rule" | "llm"


@dataclass
class OutboundClaim:
    """망 밖으로 나가는 주장. claim_id는 무작위라 원문을 추적할 수 없다."""
    claim_id: str
    text: str
    lang: str = "ko"
    mode: str = "general"  # general | scholar
    is_decoy: bool = False
    batch_id: str = ""


@dataclass
class MappingRow:
    """망 안 전용 대응표. 절대 반출하지 않는다."""
    out_claim_id: str
    doc_id: str
    source_claim_id: str
    original_text: str
    generalized_text: str
    level: int
    changes: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    num: int
    content: str
    source_url: str = ""
    source_title: str = ""


@dataclass
class Source:
    title: str = ""
    url: str = ""
    date: str = ""  # 원 출처 발행일. 빈 값 = 미상
    search_query: str = ""


@dataclass
class FactPack:
    pack_id: str
    claim_id: str
    claim_text: str
    answer: str
    evidence: list[Evidence]
    sources: list[Source]
    tags: list[str]
    collected_at: str
    expires_at: str
    raw_response_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "FactPack":
        return FactPack(
            pack_id=d["pack_id"],
            claim_id=d["claim_id"],
            claim_text=d.get("claim_text", ""),
            answer=d.get("answer", ""),
            evidence=[Evidence(**e) for e in d.get("evidence", [])],
            sources=[Source(**s) for s in d.get("sources", [])],
            tags=list(d.get("tags", [])),
            collected_at=d.get("collected_at", ""),
            expires_at=d.get("expires_at", ""),
            raw_response_sha256=d.get("raw_response_sha256", ""),
        )


def dump_json(path, obj) -> None:
    def default(o):
        if hasattr(o, "__dataclass_fields__"):
            return asdict(o)
        raise TypeError(type(o))

    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=default)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
