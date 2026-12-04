"""2단계(망 안): 외부 검증 가능 주장을 반출용으로 일반화하고 미끼를 섞는다.

일반화 사다리
  L1 고유명사 제거   민감어 사전과 실명·거래처 패턴을 범주어로 바꾼다
  L2 수치 교란       (선택) 수치를 일부러 틀리게 바꾼다. 라이너가 바로잡으며 정답과 출처를 돌려준다
  L3 일반 주장화     LLM이 업계 일반론 형태로 다시 쓴다 (LLM 있을 때)
"""
from __future__ import annotations

import random
import re
from pathlib import Path

from .llm import LocalLLM
from .models import Claim, MappingRow, OutboundClaim, new_id

GENERIC = [
    (re.compile(r"당행|당 은행|우리 은행"), "국내 은행"),
    (re.compile(r"당사|우리 회사"), "국내 금융회사"),
    (re.compile(r"[가-힣]OO\s*(상무|전무|팀장|본부장|부장)?"), ""),
    (re.compile(r"\b[A-Z]사\b"), "한 기업"),
    (re.compile(r"\b[A-Z](은행|보험사|보험|증권)\b"), r"한 \1"),
]
NUM = re.compile(r"(\d+(?:\.\d+)?)")

GENERALIZE_SYSTEM = """너는 망분리 금융회사의 반출 검토 보조자다. 주어진 주장을 외부 검색으로 사실 확인할 수 있는 일반 명제로 다시 써라.
- 회사명, 인명, 거래처, 자사 수치, 내부 일정은 모두 빼거나 범주어로 바꿔라
- 법령, 통계, 시장 지표에 관한 사실 주장 부분(숫자·날짜 포함)은 그대로 유지하라
- 한 문장, 평서문
출력: {"text":"..."}"""


def load_terms(path: str | Path | None) -> list[str]:
    if not path or not Path(path).exists():
        return []
    return [t.strip() for t in Path(path).read_text(encoding="utf-8").splitlines() if t.strip() and not t.startswith("#")]


def _perturb(text: str, rng: random.Random) -> tuple[str, list[str]]:
    changes: list[str] = []

    def repl(m):
        v = float(m.group(1))
        if v == 0 or (1900 <= v <= 2100 and "." not in m.group(1)):  # 연도는 두기
            return m.group(1)
        nv = v * rng.choice([0.6, 0.75, 1.3, 1.5])
        s = f"{nv:.2f}" if "." in m.group(1) else str(max(1, round(nv)))
        changes.append(f"수치 교란 {m.group(1)}→{s}")
        return s

    return NUM.sub(repl, text), changes


def generalize(claim: Claim, sensitive_terms: list[str], llm: LocalLLM | None = None,
               perturb: bool = False, rng: random.Random | None = None) -> tuple[str, int, list[str]]:
    rng = rng or random.Random(0)
    text, changes, level = claim.text, [], 0
    for pat, rep in GENERIC:
        new = pat.sub(rep, text)
        if new != text:
            changes.append(f"패턴 치환: {pat.pattern}")
            text, level = new, 1
    for term in sensitive_terms:
        if term in text:
            text = text.replace(term, "해당 기관")
            changes.append(f"민감어 제거: {term}")
            level = 1
    if perturb:
        text, ch = _perturb(text, rng)
        if ch:
            changes += ch
            level = 2
    if llm is not None:
        text = llm.chat_json(GENERALIZE_SYSTEM, text)["text"]
        changes.append("LLM 일반 주장화")
        level = 3
    text = re.sub(r"\s{2,}", " ", text).strip(" ;,")
    if not text.endswith(("다", "다.", "함", "음", ".")):
        text += "."
    return text, level, changes


def load_decoys(path: str | Path) -> list[str]:
    return load_terms(path)


def build_outbound(claims: list[Claim], sensitive_terms: list[str], decoy_pool: list[str],
                   decoy_ratio: float = 1.0, llm: LocalLLM | None = None, perturb: bool = False,
                   seed: int | None = None) -> tuple[list[OutboundClaim], list[MappingRow]]:
    """외부 검증 가능 주장만 반출 목록으로 만들고, 미끼를 섞어 순서를 뒤섞는다."""
    rng = random.Random(seed)
    batch = new_id("batch")
    outbound: list[OutboundClaim] = []
    mapping: list[MappingRow] = []
    for c in claims:
        if c.kind != "external":
            continue
        text, level, changes = generalize(c, sensitive_terms, llm, perturb, rng)
        oc = OutboundClaim(new_id("c"), text, batch_id=batch)
        outbound.append(oc)
        mapping.append(MappingRow(oc.claim_id, c.doc_id, c.claim_id, c.text, text, level, changes))
    n_decoy = min(len(decoy_pool), round(len(outbound) * decoy_ratio))
    for d in rng.sample(decoy_pool, n_decoy):
        outbound.append(OutboundClaim(new_id("c"), d, is_decoy=True, batch_id=batch))
    rng.shuffle(outbound)
    return outbound, mapping
