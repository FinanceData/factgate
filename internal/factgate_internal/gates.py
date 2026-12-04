"""반출 게이트와 반입 게이트.

자동 점검은 승인을 돕는 역할만 한다. 반출·반입은 사람이 승인한 항목만 진행된다.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlparse

from .contracts import build_outbound_bundle, factpack_bundle_errors
from .extract import INTERNAL_MARKERS, INTERNAL_PATTERNS
from .llm import LLMError, LocalLLM, cosine
from .models import FactPack, MappingRow, OutboundClaim

PII_PATTERNS = {
    "주민등록번호": re.compile(r"\d{6}-[1-4]\d{6}"),
    "카드번호": re.compile(r"\d{4}-\d{4}-\d{4}-\d{4}"),
    "사업자등록번호": re.compile(r"\b\d{3}-\d{2}-\d{5}\b"),
    "계좌·전화번호": re.compile(r"\d{2,6}-\d{2,6}-\d{2,8}"),
    "이메일": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
}
# 반출 문장에 남으면 안 되는 내부 업무 표현 (추출 단계 표지에 더해)
GATE_INTERNAL_MARKERS = ["품의", "결재", "대외비", "사내", "임원회의"]


def _ngrams(s: str, n: int = 3) -> set[str]:
    s = re.sub(r"\s+", "", s)
    return {s[i:i + n] for i in range(max(1, len(s) - n + 1))}


def similarity(a: str, b: str) -> float:
    A, B = _ngrams(a), _ngrams(b)
    return len(A & B) / len(A | B) if A and B else 0.0


REDTEAM_SYSTEM = """너는 재식별 공격자다. 아래 주장만 보고 이 주장이 어느 회사, 어느 사업, 어느 사람에 관한 것인지 추정하라.
특정할 수 없으면 identifiable을 false로 하라.
출력: {"identifiable": true|false, "guess": "..."}"""


def outbound_check(oc: OutboundClaim, mapping: dict[str, MappingRow], sensitive_terms: list[str],
                   llm: LocalLLM | None = None, sim_warn: float = 0.85, cos_warn: float = 0.92) -> dict:
    """반출 전 자동 점검(주장 단위). block은 반출 금지, warn은 승인자가 사유를 확인해야 승인 가능."""
    blocks, warns = [], []
    for name, pat in PII_PATTERNS.items():
        if pat.search(oc.text):
            blocks.append(f"{name} 패턴 탐지")
    for term in sensitive_terms:
        if term in oc.text:
            blocks.append(f"민감어 '{term}' 잔존")
    if (any(m in oc.text for m in INTERNAL_MARKERS + GATE_INTERNAL_MARKERS)
            or any(p.search(oc.text) for p in INTERNAL_PATTERNS)):
        blocks.append("내부 표현 잔존")
    row = mapping.get(oc.claim_id)
    sim = similarity(oc.text, row.original_text) if row else 0.0
    if row and sim >= sim_warn:
        warns.append(f"원문과 문자 유사도 {sim:.2f} (문체 지문 위험, 내용 확인 필요)")
    cos = None
    if row and llm is not None and llm.embed_model:
        try:
            va, vb = llm.embed([oc.text, row.original_text])
            cos = cosine(va, vb)
            if cos >= cos_warn:
                warns.append(f"원문과 의미 유사도 {cos:.2f}")
        except LLMError as e:
            warns.append(f"임베딩 유사도 점검 실패: {e}")
    redteam = "미실행(로컬 LLM 없음)"
    if llm is not None:
        try:
            rt = llm.chat_json(REDTEAM_SYSTEM, oc.text)
            if isinstance(rt, dict) and rt.get("identifiable"):
                redteam = f"식별 가능: {rt.get('guess', '')}"
                blocks.append("재식별 레드팀이 대상 추정에 성공")
            else:
                redteam = "식별 불가"
        except LLMError as e:
            redteam = "실행 실패"
            warns.append(f"재식별 레드팀 실행 실패, 사람이 확인 필요: {e}")
    status = "block" if blocks else ("warn" if warns else "pass")
    return {"claim_id": oc.claim_id, "status": status, "blocks": blocks, "warns": warns,
            "similarity": round(sim, 2), "cosine": None if cos is None else round(cos, 3), "redteam": redteam}


def batch_check(outbound: list[OutboundClaim], mapping: list[MappingRow], decoy_ratio: float,
                max_per_bundle: int) -> dict:
    """반출 후보 묶음 전체에 대한 점검. 결과는 warn까지만 낸다(승인 화면에 표시)."""
    warns = []
    real = [o for o in outbound if not o.is_decoy]
    n_decoy = len(outbound) - len(real)
    if real and n_decoy < round(len(real) * decoy_ratio):
        warns.append(f"페이크 비율 부족: 진짜 {len(real)}개에 페이크 {n_decoy}개 (설정 {decoy_ratio})")
    by_doc: dict[str, int] = {}
    for m in mapping:
        by_doc[m.doc_id] = by_doc.get(m.doc_id, 0) + 1
    if by_doc:
        doc, n = max(by_doc.items(), key=lambda kv: kv[1])
        if len(by_doc) == 1:
            warns.append("한 문서에서만 나온 주장: 문서 간 섞기 효과가 없음")
        elif n / len(mapping) > 0.5:
            warns.append(f"한 문서 비중 {n / len(mapping):.0%} (50% 초과)")
    if len(outbound) > max_per_bundle:
        warns.append(f"묶음 최대 {max_per_bundle}개를 넘어 여러 묶음으로 나눠 반출함")
    return {"status": "warn" if warns else "pass", "blocks": [], "warns": warns,
            "real": len(real), "decoys": n_decoy, "docs": len(by_doc)}


def load_allowed_domains(path) -> list[str]:
    from .config import read_list
    from pathlib import Path
    return read_list(Path(path)) or list(DEFAULT_ALLOWED_DOMAINS)


def export_outbound(claims: list[OutboundClaim], approved_ids: set[str], pack_ttl_days: int | None = None) -> dict:
    """망 밖으로 나가는 묶음(factgate-outbound/v1). 페이크 여부·대응표·원문은 넣지 않는다.

    허용 필드 4개만 골라 담고, 계약 스키마로 한 번 더 검증한다(불변 조건 I1).
    승인된 주장이 없으면 묶음을 만들지 않는다.
    """
    items = [{"claim_id": c.claim_id, "text": c.text, "lang": c.lang, "mode": c.mode}
             for c in claims if c.claim_id in approved_ids]
    if not items:
        raise ValueError("승인된 반출 주장이 없어 반출 묶음을 만들지 않습니다")
    return build_outbound_bundle(items, pack_ttl_days)


def export_record(bundle: dict) -> dict:
    """망 안에 남기는 반출 기록. 반입 때 이 기록과 대조한다."""
    return {"bundle_id": bundle["bundle_id"], "sha256": bundle["manifest"]["sha256"],
            "created_at": bundle["created_at"], "claim_ids": [c["claim_id"] for c in bundle["claims"]]}


# ---------------- 반입 게이트 ----------------

INJECTION_PATTERNS = [
    re.compile(p, re.I) for p in [
        r"ignore (all|previous|the above) instructions", r"system prompt", r"you are now",
        r"이전 지시(를|사항을)? 무시", r"시스템 프롬프트", r"관리자 권한", r"<script", r"javascript:",
    ]
]
DEFAULT_ALLOWED_DOMAINS = [
    "fsc.go.kr", "fss.or.kr", "bok.or.kr", "kdi.re.kr", "law.go.kr", "easylaw.go.kr", "kostat.go.kr",
    "kdic.or.kr", "go.kr", "or.kr", "re.kr",
]
REQUIRED_KEYS = {"pack_id", "claim_id", "evidence", "sources", "collected_at", "expires_at"}


def _is_search_redirect(url: str) -> bool:
    """google.com/goto?url=… 처럼 실제 출처를 감춘 검색 리다이렉트 링크(외부 도구 redirects.py와 같은 기준)."""
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if host == "vertexaisearch.cloud.google.com" and p.path.startswith("/grounding-api-redirect/"):
        return True
    return (host == "google.com" or host.startswith(("www.google.", "google."))) and p.path in ("/goto", "/url")


def _domain_ok(url: str, allowed: list[str]) -> bool:
    host = urlparse(url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in allowed)


def inbound_bundle_check(bundle: dict, export_records: list[dict]) -> tuple[list[str], set[str]]:
    """묶음 단위 반입 점검. (거부 사유, 팩이 답할 수 있는 claim_id 집합)을 돌려준다.

    거부 사유가 하나라도 있으면 묶음 전체를 들이지 않는다.
    - 스키마·내용 해시(팩트 팩 묶음 v1)

    source_bundle이 반출 기록에 있는지는 확인하지 않는다. 기록에 있으면 그 묶음의 claim_id를,
    없으면 지금까지 내보낸 모든 claim_id를 돌려준다(팩 단위 claim_id 점검은 그대로 한다).
    """
    errors = factpack_bundle_errors(bundle)
    if errors:
        return errors, set()
    src = bundle["source_bundle"]
    rec = next((r for r in export_records if r["bundle_id"] == src["bundle_id"]), None)
    if rec is not None:
        return [], set(rec["claim_ids"])
    return [], {cid for r in export_records for cid in r["claim_ids"]}


def inbound_check(pack: dict, known_claim_ids: set[str], allowed_domains: list[str] | None = None,
                  today: date | None = None) -> dict:
    allowed = allowed_domains or DEFAULT_ALLOWED_DOMAINS
    today = today or date.today()
    blocks, warns = [], []
    missing = REQUIRED_KEYS - set(pack)
    if missing:
        blocks.append(f"스키마 누락: {', '.join(sorted(missing))}")
        return {"pack_id": pack.get("pack_id", "?"), "status": "block", "blocks": blocks, "warns": warns}
    if pack["claim_id"] not in known_claim_ids:
        blocks.append("반출 기록에 없는 claim_id")
    blob = " ".join([pack.get("answer", "")] + [e.get("content", "") for e in pack["evidence"]])
    for p in INJECTION_PATTERNS:
        if p.search(blob):
            blocks.append(f"지시문 주입 의심: /{p.pattern}/")
    if not pack["evidence"]:
        warns.append("근거 지문 없음")
    urls = [s.get("url", "") for s in pack["sources"]] + [e.get("source_url", "") for e in pack["evidence"]]
    redirects = [u for u in urls if u and _is_search_redirect(u)]
    if redirects:
        # 외부 도구가 실제 주소로 풀지 못한 검색 리다이렉트 링크: 진짜 출처 도메인을 알 수 없다
        warns.append(f"실제 주소를 모르는 검색 리다이렉트 출처 {len(redirects)}개")
    off = sorted({urlparse(u).hostname for u in urls if u and not _domain_ok(u, allowed) and u not in redirects})
    if off:
        warns.append(f"허용 목록 밖 출처 {len(off)}곳: {', '.join(off[:4])}")
    if any(not s.get("date") for s in pack["sources"]):
        warns.append("발행일 미상 출처 포함")
    if pack["expires_at"] and pack["expires_at"] < today.isoformat():
        blocks.append("유효기간 만료")
    status = "block" if blocks else ("warn" if warns else "pass")
    return {"pack_id": pack["pack_id"], "status": status, "blocks": blocks, "warns": warns}


def factpack_ok_for_import(fp: FactPack) -> bool:
    return bool(fp.evidence)
