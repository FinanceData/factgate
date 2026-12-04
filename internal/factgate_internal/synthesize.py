"""2단계(망 안): 외부 검증 가능 주장을 반출용 합성 주장으로 바꾸고 페이크를 섞는다.

일반화 사다리
  L1 고유명사 제거     민감어 사전과 자사·거래처·인물 지칭 패턴을 범주어로 바꾼다
  L2 수치 범위화·교란  (선택) 건수·인원 같은 내부 규모 수치는 범위로 바꾼다(rangeize).
                       (선택) 검증할 수치를 일부러 틀리게 바꾼다(perturb). 외부 API가 바로잡으며 정답과 출처를 돌려준다
  L3 일반 주장화       LLM이 업계 일반 명제로 다시 쓴다 (LLM 있을 때, 실패하면 L2 결과 유지)
  L4 질의 분해         (선택) LLM이 독립 질의 2~3개로 쪼갠다. 각각이 별도 반출 주장이 된다

모든 단계의 변경 내역은 대응표(MappingRow.changes)에 남고, 대응표는 망 밖으로 나가지 않는다.
"""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import read_list
from .llm import LLMError, LocalLLM
from .models import Claim, MappingRow, OutboundClaim, new_id

GENERIC = [
    (re.compile(r"당행|당 은행|우리 은행"), "국내 은행"),
    (re.compile(r"당사|우리 회사"), "국내 금융회사"),
    (re.compile(r"[가-힣]OO\s*(상무|전무|팀장|본부장|부장)?"), ""),
    (re.compile(r"\b[A-Z]사\b"), "한 기업"),
    (re.compile(r"\b[A-Z](은행|보험사|보험|증권)\b"), r"한 \1"),
]
NUM = re.compile(r"(\d+(?:\.\d+)?)")
COUNT = re.compile(r"(\d[\d,]*)\s*(건|명|개|좌|곳|계좌)")

GENERALIZE_SYSTEM = """너는 망분리 금융회사의 반출 검토 보조자다. 주어진 주장을 외부 검색으로 사실 확인할 수 있는 일반 명제로 다시 써라.
- 회사명, 인명, 거래처, 자사 수치, 내부 일정은 모두 빼거나 범주어로 바꿔라
- 법령, 통계, 시장 지표에 관한 사실 주장 부분(숫자·날짜 포함)은 그대로 유지하라
- 한 문장, 평서문
출력: {"text":"..."}"""

DECOMPOSE_SYSTEM = """너는 외부 검색 질의 설계자다. 주어진 주장을 사실 확인에 필요한 독립 질의 2~3개로 나눠라.
- 각 질의는 그 자체로 검색할 수 있는 한 문장
- 회사·인물·거래처를 짐작할 수 있는 표현은 넣지 마라
출력: {"queries":["...","..."]}"""


@dataclass
class SynthOptions:
    decoy_ratio: float = 0.5   # 진짜 주장 1개당 페이크 수 (0.5 = 진짜 2 : 페이크 1)
    perturb: bool = False
    rangeize: bool = False
    decompose: bool = False
    lang: str = "ko"
    mode: str = "general"
    seed: int | None = None


@dataclass
class SynthResult:
    outbound: list[OutboundClaim]
    mapping: list[MappingRow]
    notes: list[str] = field(default_factory=list)  # LLM 폴백 등 화면에 알릴 내용


def load_terms(path: str | Path | None) -> list[str]:
    return read_list(Path(path)) if path else []


def load_decoys(path: str | Path) -> list[str]:
    return load_terms(path)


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


def _rangeize(text: str) -> tuple[str, list[str]]:
    """건수·인원 같은 규모 수치를 자릿수 구간으로 바꾼다. 비율·금액·날짜는 검증 대상이라 두지 않는다."""
    changes: list[str] = []

    def repl(m):
        v = int(m.group(1).replace(",", ""))
        if v < 10:
            return m.group(0)
        mag = 10 ** int(math.log10(v))
        lo = v // mag * mag
        s = f"{lo:,}~{lo + mag:,}{m.group(2)}"
        changes.append(f"수치 범위화 {m.group(0)}→{s}")
        return s

    return COUNT.sub(repl, text), changes


def _tidy(text: str) -> str:
    text = re.sub(r"\s{2,}", " ", text).strip(" ;,")
    if text and not text.endswith(("다", "다.", "함", "음", ".", "?")):
        text += "."
    return text


def generalize(claim: Claim, sensitive_terms: list[str], llm: LocalLLM | None = None,
               perturb: bool = False, rng: random.Random | None = None, rangeize: bool = False,
               notes: list[str] | None = None) -> tuple[str, int, list[str]]:
    """L1~L3. (합성 텍스트, 도달 단계, 변경 내역)."""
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
    if rangeize:
        text, ch = _rangeize(text)
        if ch:
            changes += ch
            level = 2
    if perturb:
        text, ch = _perturb(text, rng)
        if ch:
            changes += ch
            level = 2
    if llm is not None:
        try:
            res = llm.chat_json(GENERALIZE_SYSTEM, text)
            new = str(res.get("text", "")).strip() if isinstance(res, dict) else ""
            if new:
                text = new
                changes.append("LLM 일반 주장화")
                level = 3
        except LLMError as e:
            changes.append("LLM 일반 주장화 실패: 규칙 결과 유지")
            if notes is not None:
                notes.append(f"{claim.claim_id}: L3 실패({e}), L2까지의 결과로 반출 후보를 만듦")
    return _tidy(text), level, changes


def decompose(text: str, llm: LocalLLM | None, notes: list[str] | None = None) -> list[str]:
    """L4. LLM이 없거나 실패하면 원래 문장 하나만 돌려준다."""
    if llm is None:
        return [text]
    try:
        res = llm.chat_json(DECOMPOSE_SYSTEM, text)
        qs = [_tidy(str(q)) for q in (res.get("queries", []) if isinstance(res, dict) else []) if str(q).strip()]
        return qs[:3] or [text]
    except LLMError as e:
        if notes is not None:
            notes.append(f"L4 질의 분해 실패({e}), 분해하지 않음")
        return [text]


def synthesize(claims: list[Claim], sensitive_terms: list[str], decoy_pool: list[str],
               opts: SynthOptions | None = None, llm: LocalLLM | None = None, on_claim=None) -> SynthResult:
    """외부 검증 가능 주장만 합성하고, 페이크를 섞어 순서를 뒤섞는다.

    on_claim(claim)은 주장 하나를 합성할 때마다 불린다(진행 표시용).
    """
    opts = opts or SynthOptions()
    rng = random.Random(opts.seed)
    batch = new_id("batch")
    outbound: list[OutboundClaim] = []
    mapping: list[MappingRow] = []
    notes: list[str] = []
    for c in claims:
        if c.kind != "external":
            continue
        text, level, changes = generalize(c, sensitive_terms, llm, opts.perturb, rng, opts.rangeize, notes)
        parts = decompose(text, llm, notes) if opts.decompose else [text]
        for part in parts:
            oc = OutboundClaim(new_id("c"), part, opts.lang, opts.mode, batch_id=batch)
            lv = 4 if len(parts) > 1 else level
            ch = changes + (["L4 질의 분해"] if len(parts) > 1 else [])
            outbound.append(oc)
            mapping.append(MappingRow(oc.claim_id, c.doc_id, c.claim_id, c.text, part, lv, ch))
        if on_claim:
            on_claim(c)
    n_decoy = min(len(decoy_pool), round(len(outbound) * opts.decoy_ratio))
    if outbound and n_decoy < round(len(outbound) * opts.decoy_ratio):
        notes.append(f"페이크 목록이 부족해 {n_decoy}개만 섞음 (설정 비율 {opts.decoy_ratio})")
    for d in rng.sample(decoy_pool, n_decoy):
        outbound.append(OutboundClaim(new_id("c"), d, opts.lang, opts.mode, is_decoy=True, batch_id=batch))
    rng.shuffle(outbound)
    return SynthResult(outbound, mapping, notes)


def build_outbound(claims: list[Claim], sensitive_terms: list[str], decoy_pool: list[str],
                   decoy_ratio: float = 0.5, llm: LocalLLM | None = None, perturb: bool = False,
                   seed: int | None = None) -> tuple[list[OutboundClaim], list[MappingRow]]:
    """프로토타입 호환 함수."""
    r = synthesize(claims, sensitive_terms, decoy_pool, SynthOptions(decoy_ratio, perturb, seed=seed), llm)
    return r.outbound, r.mapping
