"""FactGate Internal 명령줄 도구 (프로토타입에서 이식).

망 안   factgate-internal outbound --docs data/sample_docs --work work
망 밖   factgate-internal collect  --bundle work/outbound/outbound_bundle.json --out work/external [--mock]
        (FactGate External이 나오기 전까지 쓰는 파이썬 참조 구현)
망 안   factgate-internal inbound  --packs work/external/factpacks.json --work work
한 번에 factgate-internal demo     (모의 수집으로 1~4단계 전부)

승인: 자동 점검 'pass'만 자동 승인. 'warn'은 --approve-warn을 줘야 승인, 'block'은 항상 제외.
실제 운영에서는 Streamlit 화면(app.py)에서 사람이 항목별로 승인한다.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .apply import apply_factpacks, report_markdown
from .collector import LinerCollector, MockCollector, collect
from .contracts import ContractError
from .extract import extract_claims
from .gates import export_outbound, export_record, inbound_bundle_check, inbound_check, outbound_check
from .llm import get_llm
from .models import FactPack, MappingRow, dump_json, load_json
from .synthesize import build_outbound, load_decoys, load_terms

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = ROOT / "config"


def read_docs(folder: str | Path) -> dict[str, str]:
    docs = {}
    for p in sorted(Path(folder).glob("*.txt")):
        docs[p.stem] = p.read_text(encoding="utf-8")
    return docs


def run_outbound(docs_dir, work, decoy_ratio=1.0, perturb=False, approve_warn=False, seed=None, log=print):
    work = Path(work)
    (work / "internal").mkdir(parents=True, exist_ok=True)
    (work / "outbound").mkdir(parents=True, exist_ok=True)
    llm = get_llm()
    terms = load_terms(CONFIG / "sensitive_terms.txt")
    claims = []
    for doc_id, text in read_docs(docs_dir).items():
        claims += extract_claims(doc_id, text, llm)
    n_ext = sum(c.kind == "external" for c in claims)
    log(f"[1] 주장 {len(claims)}개 추출, 외부 검증 가능 {n_ext}개 / 내부 고유 {len(claims) - n_ext}개")
    outbound, mapping = build_outbound(claims, terms, load_decoys(CONFIG / "decoys.txt"), decoy_ratio, llm, perturb, seed)
    mp = {m.out_claim_id: m for m in mapping}
    reviews = [outbound_check(oc, mp, terms, llm) for oc in outbound]
    ok = {r["claim_id"] for r in reviews if r["status"] == "pass" or (approve_warn and r["status"] == "warn")}
    bundle = export_outbound(outbound, ok)
    exports_path = work / "internal" / "exports.json"
    exports = load_json(exports_path) if exports_path.exists() else []
    dump_json(exports_path, exports + [export_record(bundle)])
    dump_json(work / "internal" / "claims.json", claims)
    dump_json(work / "internal" / "mapping.json", mapping)
    dump_json(work / "internal" / "decoys.json", [o.claim_id for o in outbound if o.is_decoy])
    dump_json(work / "internal" / "outbound_review.json", reviews)
    dump_json(work / "outbound" / "outbound_bundle.json", bundle)
    counts = {s: sum(r["status"] == s for r in reviews) for s in ("pass", "warn", "block")}
    log(f"[2] 반출 후보 {len(outbound)}개(미끼 {len(outbound) - len(mapping)}개 포함) 점검: {counts} → 반출 {len(bundle['claims'])}개")
    return claims, outbound, mapping, reviews, bundle


def run_collect(bundle_path, out_dir, mock=False, log=print):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bundle = load_json(bundle_path)
    collector = MockCollector(str(DATA / "mock_liner_responses.json")) if mock else LinerCollector()
    fp_bundle = collect(bundle, collector, raw_dir=str(out / "raw"))
    dump_json(out / "factpacks.json", fp_bundle)
    packs = fp_bundle["packs"]
    log(f"[3] {collector.name}로 {len(packs)}개 주장 검증, 근거 지문 총 {sum(len(p['evidence']) for p in packs)}개")
    return fp_bundle


def run_inbound(packs_path, work, allowed_domains=None, approve_warn=True, log=print):
    work = Path(work)
    mapping = [MappingRow(**m) for m in load_json(work / "internal" / "mapping.json")]
    bundle = load_json(packs_path)
    errors, known = inbound_bundle_check(bundle, load_json(work / "internal" / "exports.json"))
    if errors:
        raise ContractError(errors)
    raw_packs = bundle["packs"]
    reviews = [inbound_check(p, known, allowed_domains) for p in raw_packs]
    ok = {r["pack_id"] for r in reviews if r["status"] == "pass" or (approve_warn and r["status"] == "warn")}
    packs = [FactPack.from_dict(p) for p in raw_packs if p["pack_id"] in ok]
    findings = apply_factpacks(packs, mapping, get_llm())
    dump_json(work / "internal" / "inbound_review.json", reviews)
    dump_json(work / "internal" / "findings.json", findings)
    (work / "internal" / "report.md").write_text(report_markdown(findings), encoding="utf-8")
    log(f"[4] 반입 점검 {len(reviews)}개 → 반입 {len(packs)}개(미끼 응답은 폐기) → 판정 {len(findings)}건: "
        + json.dumps({v: sum(f.verdict == v for f in findings) for v in ('불일치 의심', '확인 불가', '일치')}, ensure_ascii=False))
    return reviews, findings


def main(argv=None):
    ap = argparse.ArgumentParser(prog="factgate-internal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("outbound"); o.add_argument("--docs", default=str(DATA / "sample_docs")); o.add_argument("--work", default="work")
    o.add_argument("--decoy-ratio", type=float, default=1.0); o.add_argument("--perturb", action="store_true"); o.add_argument("--approve-warn", action="store_true")
    c = sub.add_parser("collect"); c.add_argument("--bundle", default="work/outbound/outbound_bundle.json"); c.add_argument("--out", default="work/external"); c.add_argument("--mock", action="store_true")
    i = sub.add_parser("inbound"); i.add_argument("--packs", default="work/external/factpacks.json"); i.add_argument("--work", default="work")
    d = sub.add_parser("demo"); d.add_argument("--work", default="work")
    a = ap.parse_args(argv)
    if a.cmd == "outbound":
        run_outbound(a.docs, a.work, a.decoy_ratio, a.perturb, a.approve_warn)
    elif a.cmd == "collect":
        run_collect(a.bundle, a.out, a.mock)
    elif a.cmd == "inbound":
        run_inbound(a.packs, a.work)
    else:
        run_outbound(DATA / "sample_docs", a.work, approve_warn=True, seed=7)
        run_collect(Path(a.work) / "outbound" / "outbound_bundle.json", Path(a.work) / "external", mock=True)
        run_inbound(Path(a.work) / "external" / "factpacks.json", a.work)
        print(f"\n보고서: {os.path.join(a.work, 'internal', 'report.md')}")


if __name__ == "__main__":
    main()
