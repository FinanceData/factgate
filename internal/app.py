"""FactGate Internal 화면 (프로토타입에서 이식).  실행: streamlit run app.py

실제 운영에서는 1·2·4단계 화면을 망 안에, 3단계를 망 밖 PC에 둔다.
이 데모는 한 화면에서 네 단계를 순서대로 보여준다.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path

import pandas as pd
import streamlit as st

from factgate_internal.apply import apply_factpacks, report_markdown
from factgate_internal.collector import LinerCollector, MockCollector, collect
from factgate_internal.extract import extract_claims
from factgate_internal.contracts import ContractError
from factgate_internal.gates import export_outbound, export_record, inbound_bundle_check, inbound_check, outbound_check
from factgate_internal.llm import get_llm
from factgate_internal.models import FactPack
from factgate_internal.synthesize import build_outbound, load_decoys, load_terms

DATA = Path(__file__).parent / "data"
CONFIG = Path(__file__).parent / "config"
st.set_page_config(page_title="FactGate Internal", layout="wide")
ss = st.session_state

st.title("FactGate Internal")
st.caption("실제 문서는 내보내지 않고, 외부에서 검증된 근거만 망 안으로 들여온다")

llm = get_llm()
with st.sidebar:
    st.subheader("설정")
    st.write("로컬 LLM:", f"`{llm.model}`" if llm else "없음 (규칙 기반으로 동작)")
    decoy_ratio = st.slider("미끼 비율 (실제 주장 1개당)", 0.0, 3.0, 1.0, 0.5)
    perturb = st.checkbox("수치를 일부러 틀리게 바꾸기", value=False,
                          help="라이너가 바로잡으며 정답과 출처를 돌려준다. 원래 틀린 문서를 점검할 때는 끄는 편이 낫다.")
    use_mock = st.toggle("모의 수집(API 키 없이 데모)", value=not os.environ.get("LINER_API_KEY"))
    api_key = "" if use_mock else st.text_input("LINER_API_KEY", type="password",
                                                value=os.environ.get("LINER_API_KEY", ""))

step1, step2, step3, step4 = st.tabs(["1 내부 문서", "2 반출 게이트", "3 외부 수집 (망 밖)", "4 반입·적용"])

# ---------------- 1 ----------------
with step1:
    st.markdown("**망 안.** 문서를 올리거나 샘플(가상 금융 보고서 6건)을 쓴다. 주장을 뽑아 외부 검증 가능과 내부 고유로 나눈다.")
    uploads = st.file_uploader("문서 올리기 (.txt)", type=["txt"], accept_multiple_files=True)
    if st.button("주장 추출", type="primary"):
        docs = {Path(u.name).stem: u.read().decode("utf-8") for u in uploads} if uploads else \
            {p.stem: p.read_text(encoding="utf-8") for p in sorted((DATA / "sample_docs").glob("*.txt"))}
        ss.docs = docs
        ss.claims = [c for d, t in docs.items() for c in extract_claims(d, t, llm)]
        for k in ("outbound", "reviews", "bundle", "fp_bundle", "findings"):
            ss.pop(k, None)
    if "claims" in ss:
        df = pd.DataFrame([asdict(c) for c in ss.claims])[["doc_id", "kind", "text", "reason"]]
        n_ext = (df.kind == "external").sum()
        st.metric("외부 검증 가능 주장", f"{n_ext} / {len(df)}")
        st.dataframe(df.style.apply(lambda r: ["background-color:#e8f5e9" if r.kind == "external" else ""] * len(r), axis=1),
                     width="stretch", hide_index=True)

# ---------------- 2 ----------------
with step2:
    st.markdown("**망 안 → 밖.** 일반화하고 미끼를 섞은 뒤 자동 점검한다. 체크한 항목만 반출 묶음에 들어간다.")
    st.caption("pass·warn 항목은 기본 선택돼 있습니다. warn은 점검 내용을 읽고 체크를 유지할지 정하세요. block은 승인해도 나가지 않습니다.")
    if "claims" not in ss:
        st.info("1단계에서 주장을 먼저 추출하세요.")
    else:
        if st.button("반출 후보 만들기", type="primary"):
            terms = load_terms(CONFIG / "sensitive_terms.txt")
            ss.outbound, ss.mapping = build_outbound(ss.claims, terms, load_decoys(CONFIG / "decoys.txt"),
                                                     decoy_ratio, llm, perturb)
            mp = {m.out_claim_id: m for m in ss.mapping}
            ss.reviews = {r["claim_id"]: r for r in (outbound_check(o, mp, terms, llm) for o in ss.outbound)}
            ss.pop("bundle", None)
        if "outbound" in ss:
            rows = []
            for o in ss.outbound:
                r = ss.reviews[o.claim_id]
                rows.append({"승인": r["status"] != "block", "상태": r["status"], "미끼": o.is_decoy, "반출 주장": o.text,
                             "점검": "; ".join(r["blocks"] + r["warns"]) or "-", "레드팀": r["redteam"], "id": o.claim_id})
            edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
                                    disabled=["상태", "미끼", "반출 주장", "점검", "레드팀", "id"],
                                    column_config={"id": None})
            approved = {r.id for r in edited.itertuples() if r.승인 and r.상태 != "block"}
            blocked = [r.id for r in edited.itertuples() if r.승인 and r.상태 == "block"]
            if blocked:
                st.error(f"차단 항목 {len(blocked)}개는 승인해도 반출되지 않습니다.")
            c1, c2 = st.columns(2)
            c1.metric("승인된 반출 주장", len(approved))
            if c2.button("승인하고 반출 묶음 만들기"):
                try:
                    ss.bundle = export_outbound(ss.outbound, approved)
                    ss.exports = ss.get("exports", []) + [export_record(ss.bundle)]
                except (ValueError, ContractError) as e:
                    st.error(str(e))
            if "bundle" in ss:
                st.success(f"반출 묶음 {len(ss.bundle['claims'])}개. 원문·미끼 여부·대응표는 들어 있지 않습니다.")
                st.download_button("outbound_bundle.json 받기", json.dumps(ss.bundle, ensure_ascii=False, indent=2),
                                   "outbound_bundle.json", "application/json")
                with st.expander("망 안에만 남는 대응표"):
                    st.dataframe(pd.DataFrame([asdict(m) for m in ss.mapping]), hide_index=True, width="stretch")

# ---------------- 3 ----------------
with step3:
    st.markdown("**망 밖.** 반출 묶음의 주장마다 라이너 Search Agent API를 호출해 근거 지문·출처·발행일을 받아 팩트 팩을 만든다.")
    up = st.file_uploader("반출 묶음 올리기 (없으면 2단계 결과 사용)", type=["json"], key="bundle_up")
    bundle = json.load(up) if up else ss.get("bundle")
    if not bundle:
        st.info("2단계에서 반출 묶음을 만들거나 파일을 올리세요.")
    elif st.button("외부 검증 실행", type="primary"):
        try:
            col = MockCollector(str(DATA / "mock_liner_responses.json")) if use_mock else LinerCollector(api_key)
            with st.spinner(f"{col.name}로 {len(bundle['claims'])}개 주장 검증 중 (실제 API는 건당 약 30초)"):
                ss.fp_bundle = collect(bundle, col)
        except Exception as e:  # noqa: BLE001
            st.error(f"수집 실패: {e}")
    if "fp_bundle" in ss:
        for p in ss.fp_bundle["packs"]:
            with st.expander(f"{p['claim_text'][:60]}  ·  근거 {len(p['evidence'])}개"):
                st.write(p["answer"])
                for e in p["evidence"]:
                    st.markdown(f"- [{e['num']}] {e['content']}  \n  [{e['source_title'] or e['source_url']}]({e['source_url']})")
                st.caption(f"태그 {', '.join(p['tags'])} · 수집 {p['collected_at']} · 만료 {p['expires_at']}")
        st.download_button("factpacks.json 받기", json.dumps(ss.fp_bundle, ensure_ascii=False, indent=2),
                           "factpacks.json", "application/json")

# ---------------- 4 ----------------
with step4:
    st.markdown("**밖 → 망 안.** 반입 점검 후 승인한 팩트 팩만 들여와 대응표로 원문에 다시 연결하고 실제 문서와 대조한다.")
    up = st.file_uploader("팩트 팩 올리기 (없으면 3단계 결과 사용)", type=["json"], key="packs_up")
    fp_bundle = json.load(up) if up else ss.get("fp_bundle")
    if not fp_bundle or "mapping" not in ss:
        st.info("2·3단계를 먼저 진행하세요. (대응표는 2단계를 진행한 망 안 화면에만 있습니다)")
    elif (bundle_errors := inbound_bundle_check(fp_bundle, ss.get("exports", []))[0]):
        st.error("팩트 팩 묶음을 거부했습니다: " + "; ".join(bundle_errors))
    else:
        _, known = inbound_bundle_check(fp_bundle, ss.get("exports", []))
        packs = fp_bundle["packs"]
        rev = [inbound_check(p, known) for p in packs]
        rdf = pd.DataFrame([{"승인": r["status"] != "block", "상태": r["status"],
                             "점검": "; ".join(r["blocks"] + r["warns"]) or "-", "id": r["pack_id"]} for r in rev])
        edited = st.data_editor(rdf, hide_index=True, width="stretch", disabled=["상태", "점검", "id"])
        ok = {r.id for r in edited.itertuples() if r.승인 and r.상태 != "block"}
        if st.button("승인한 팩트 팩 반입하고 대조", type="primary"):
            fps = [FactPack.from_dict(p) for p in packs if p["pack_id"] in ok]
            ss.findings = apply_factpacks(fps, ss.mapping, llm)
        if "findings" in ss:
            f = ss.findings
            c = st.columns(3)
            for col, v in zip(c, ["불일치 의심", "확인 불가", "일치"]):
                col.metric(v, sum(x.verdict == v for x in f))
            icon = {"불일치 의심": "🔴", "확인 불가": "🟡", "일치": "🟢"}
            for x in f:
                with st.container(border=True):
                    st.markdown(f"{icon.get(x.verdict, '')} **{x.verdict}** · {x.doc_id}")
                    st.markdown(f"문서 문장: {x.original_text}")
                    st.caption(x.detail)
                    for cf in x.correct_facts:
                        st.markdown(f"- 근거: {cf}")
                    for a in x.actions:
                        st.checkbox(a, key=f"{x.pack_id}-{a}")
                    st.caption(" · ".join(f"[{s['title'] or s['url']}]({s['url']}) ({s['date']})" for s in x.sources))
            st.download_button("검토 보고서(report.md) 받기", report_markdown(f), "report.md", "text/markdown")
