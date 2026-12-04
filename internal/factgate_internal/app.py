"""FactGate Internal 화면.  실행: factgate-internal ui

역할: author(작성자)는 문서 업로드·주장 분류·합성까지, security(보안 담당자)는 반출·반입 승인까지 할 수 있다.
처음 실행하면 화면에서 첫 보안 담당자 계정을 만들고, 그 뒤 사용자는 보안 담당자가 화면이나 CLI로 추가한다.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from factgate_internal.collector import MockCollector, collect
from factgate_internal.config import PACKAGE_ROOT, Settings
from factgate_internal.contracts import ContractError
from factgate_internal.llm import LLMConfigError
from factgate_internal.store import loads
from factgate_internal.synthesize import SynthOptions
from factgate_internal.users import AuthError, add_user, authenticate, has_users
from factgate_internal.workflow import FactGate, WorkflowError

st.set_page_config(page_title="FactGate Internal", layout="wide")
ss = st.session_state
ERRORS = (WorkflowError, ContractError, PermissionError, ValueError)


@st.cache_resource
def get_factgate() -> FactGate:
    return FactGate(Settings())


try:
    fg = get_factgate()
except LLMConfigError as e:
    st.error(f"로컬 LLM 설정 오류: {e}")
    st.stop()

# ---------------- 로그인 ----------------
with st.sidebar:
    st.subheader("FactGate Internal")
    st.caption(f"작업 폴더: `{fg.s.home}`")
    if "user" not in ss:
        if not has_users(fg.s.users_path):
            # 처음 실행: 사용자가 하나도 없을 때만 첫 보안 담당자 계정을 화면에서 만든다
            st.info("처음 실행입니다. 보안 담당자 계정을 만드세요.")
            with st.form("first_user"):
                name = st.text_input("이름")
                pw = st.text_input("비밀번호 (8자 이상)", type="password")
                pw2 = st.text_input("비밀번호 확인", type="password")
                if st.form_submit_button("계정 만들기"):
                    if pw != pw2:
                        st.error("비밀번호가 서로 다릅니다")
                    elif has_users(fg.s.users_path):
                        st.error("이미 계정이 있습니다. 로그인하세요")
                    else:
                        try:
                            fg.s.ensure_dirs()
                            ss.user = add_user(fg.s.users_path, name.strip(), "security", pw)
                            st.rerun()
                        except ValueError as e:
                            st.error(str(e))
            st.stop()
        with st.form("login"):
            name = st.text_input("이름")
            pw = st.text_input("비밀번호", type="password")
            if st.form_submit_button("로그인"):
                try:
                    ss.user = authenticate(fg.s.users_path, name, pw)
                    st.rerun()
                except AuthError as e:
                    st.error(str(e))
        st.stop()
    user = ss.user
    st.write(f"**{user.name}** · {'보안 담당자' if user.role == 'security' else '작성자'}")
    if st.button("로그아웃"):
        del ss.user
        st.rerun()
    if user.role == "security":
        with st.expander("사용자 추가"):
            with st.form("add_user", clear_on_submit=True):
                nu = st.text_input("이름")
                nr = st.selectbox("역할", ["author", "security"], format_func=lambda r: "작성자" if r == "author" else "보안 담당자")
                npw = st.text_input("비밀번호 (8자 이상)", type="password")
                if st.form_submit_button("추가"):
                    try:
                        added = add_user(fg.s.users_path, nu.strip(), nr, npw)
                        st.success(f"{added.name} 추가됨")
                    except ValueError as e:
                        st.error(str(e))
    st.divider()
    if fg.llm:
        stt = fg.llm.status()
        st.write("로컬 LLM:", f"`{fg.llm.model}`", "✅" if stt["ok"] else "⚠️ 연결 안 됨")
        st.write("임베딩:", f"`{fg.llm.embed_model}`" if fg.llm.embed_model else "없음")
    else:
        st.write("로컬 LLM: 없음 (규칙 기반 데모 모드)")

is_security = user.role == "security"
st.title("FactGate Internal")
st.caption("실제 문서는 망 안에 두고, 합성 주장만 내보내고, 검사를 통과한 근거만 들여온다")
t1, t2, t3, t4, t5 = st.tabs(["① 문서·주장", "② 합성·반출 승인", "③ 외부 수집 (망 밖·참조)", "④ 반입·적용", "감사 로그"])

# ---------------- ① 문서·주장 ----------------
with t1:
    st.markdown("문서를 올리면 본문과 표를 나누고, 본문에서 주장을 뽑아 **외부 검증 가능 / 내부 고유**로 분류합니다. "
                "표(정형 데이터)는 MVP에서 주장 추출 대상이 아닙니다.")
    ups = st.file_uploader("문서 올리기", type=["txt", "md", "docx", "pdf", "xlsx", "hwpx", "hwp"], accept_multiple_files=True)
    c1, c2 = st.columns(2)
    if c1.button("올린 문서 수집", disabled=not ups):
        for r in fg.ingest([(u.name, u.getvalue()) for u in ups], user.name):
            show = {"ok": st.success, "duplicate": st.warning}.get(r.status, st.error)
            show(f"{r.filename}: {r.status} {r.message} (본문 {r.text_blocks}, 표 {r.table_blocks})")
    if c2.button("샘플 문서 6건 수집"):
        files = [(p.name, p.read_bytes()) for p in sorted((PACKAGE_ROOT / "data" / "sample_docs").glob("*.txt"))]
        fg.ingest(files, user.name)
    docs = pd.DataFrame([dict(r) for r in fg.store.all("SELECT doc_id, filename, fmt, n_text_blocks, n_table_blocks, "
                                                         "uploaded_by, uploaded_at FROM documents")])
    if not docs.empty:
        st.dataframe(docs, hide_index=True, width="stretch")
        if st.button("주장 추출 (아직 추출하지 않은 문서)", type="primary"):
            res = fg.extract(user.name)
            st.success(f"{len(res)}개 문서에서 추출" if res else "새로 추출할 문서가 없습니다")
    rows = fg.store.all("SELECT c.claim_id, d.filename, c.location, c.kind, c.method, c.text, c.reason, "
                        "(SELECT 1 FROM mapping m WHERE m.source_claim_id = c.claim_id) AS used "
                        "FROM claims c JOIN documents d USING (doc_id) ORDER BY c.rowid")
    if rows:
        df = pd.DataFrame([dict(r) for r in rows])
        df["used"] = df["used"].fillna(0).astype(bool)
        st.metric("외부 검증 가능 주장", f"{(df.kind == 'external').sum()} / {len(df)}")
        edited = st.data_editor(
            df, hide_index=True, width="stretch",
            column_config={"kind": st.column_config.SelectboxColumn("분류", options=["external", "internal"]),
                           "used": st.column_config.CheckboxColumn("합성됨"), "claim_id": None},
            disabled=["filename", "location", "method", "text", "reason", "used"])
        changed = edited[edited.kind != df.kind]
        if not changed.empty and st.button(f"분류 변경 {len(changed)}건 저장"):
            for r in changed.itertuples():
                try:
                    fg.reclassify(r.claim_id, r.kind, user.name)
                except ERRORS as e:
                    st.error(f"{r.text[:30]}…: {e}")
            st.rerun()
    with st.expander("민감어 사전 (회사·거래처·프로젝트명)"):
        text = st.text_area("한 줄에 하나", fg.s.sensitive_terms_path.read_text(encoding="utf-8")
                            if fg.s.sensitive_terms_path.exists() else "", height=160)
        if st.button("사전 저장"):
            st.success(f"{fg.update_sensitive_terms(text, user.name)}개 저장")

# ---------------- ② 합성·반출 승인 ----------------
with t2:
    st.markdown("외부 검증 가능 주장을 일반화 사다리로 합성하고 미끼를 섞은 뒤 자동 점검합니다. "
                "**block**은 승인할 수 없고, **warn**은 사유를 확인해야 승인됩니다.")
    with st.form("synth"):
        a, b, c, d = st.columns(4)
        ratio = a.number_input("미끼 비율 (진짜 1개당)", 0.0, 3.0, float(fg.s.decoy_ratio), 0.25)
        perturb = b.checkbox("수치 일부러 틀리게 (L2)")
        rangeize = c.checkbox("건수·인원 범위화 (L2)")
        decomp = d.checkbox("질의 분해 (L4, LLM 필요)", disabled=fg.llm is None)
        if st.form_submit_button("합성하고 점검", type="primary"):
            try:
                ss.run_id = fg.synthesize(user.name, SynthOptions(ratio, perturb, rangeize, decomp))
            except ERRORS as e:
                st.error(str(e))
    runs = [r["run_id"] for r in fg.store.all("SELECT run_id FROM synth_runs ORDER BY created_at DESC")]
    if runs:
        run_id = st.selectbox("합성 회차", runs, index=runs.index(ss.run_id) if ss.get("run_id") in runs else 0)
        batch = fg.store.one("SELECT * FROM gate_results WHERE target_id = ? AND gate = 'out_batch'", run_id)
        detail = loads(batch["detail"])
        st.write(f"진짜 {detail['real']}개 · 미끼 {detail['decoys']}개 · 문서 {detail['docs']}개")
        for w in loads(batch["warns"]) + detail.get("notes", []):
            st.warning(w)
        approved = fg._approved_ids("out")
        rows = fg.store.all(
            "SELECT s.out_claim_id, s.is_decoy, s.level, s.text, m.original_text, g.status, g.blocks, g.warns, g.detail "
            "FROM synth_claims s JOIN gate_results g ON g.target_id = s.out_claim_id AND g.gate = 'out' "
            "LEFT JOIN mapping m ON m.out_claim_id = s.out_claim_id WHERE s.run_id = ?", run_id)
        sel_warn = st.toggle("warn 항목도 미리 선택", key="sel_warn_out")
        table = pd.DataFrame([{
            "승인": r["status"] in (("pass", "warn") if sel_warn else ("pass",)) and r["out_claim_id"] not in approved,
            "상태": "승인됨" if r["out_claim_id"] in approved else r["status"],
            "미끼": bool(r["is_decoy"]), "단계": f"L{r['level']}" if not r["is_decoy"] else "-",
            "원문 (망 안 전용)": r["original_text"] or "", "합성 주장 (반출)": r["text"],
            "점검": "; ".join(loads(r["blocks"]) + loads(r["warns"])) or "-",
            "레드팀": loads(r["detail"]).get("redteam", ""), "id": r["out_claim_id"]} for r in rows])
        ed = st.data_editor(table, hide_index=True, key=f"ed_out_{sel_warn}", width="stretch", column_config={"id": None},
                            disabled=[c for c in table.columns if c != "승인"])
        chosen = [r.id for r in ed.itertuples() if r.승인 and r.상태 in ("pass", "warn")]
        has_warn = any(r.상태 == "warn" for r in ed.itertuples() if r.승인)
        ack = st.checkbox("선택한 warn 항목의 사유를 확인했습니다", disabled=not has_warn)
        note = st.text_input("승인 메모")
        if st.button(f"선택 {len(chosen)}건 반출 승인", disabled=not (is_security and chosen)):
            try:
                ss.ap_out = fg.approve("out", chosen, user, ack_warn=ack, note=note)
                ss.out_bundles = fg.export(ss.ap_out, user.name)
                st.rerun()
            except ERRORS as e:
                st.error(str(e))
        if not is_security:
            st.info("반출 승인은 보안 담당자만 할 수 있습니다.")
    bundles = fg.store.all("SELECT * FROM bundles WHERE direction = 'out' ORDER BY created_at DESC")
    if bundles:
        st.subheader("반출 묶음")
        st.caption("원문·문서 ID·미끼 여부·대응표는 들어 있지 않습니다. 반출 권장 시각에 맞춰 망연계로 보내세요.")
        for bnd in bundles:
            p = Path(bnd["file_path"])
            col1, col2 = st.columns([3, 1])
            col1.write(f"`{bnd['bundle_id']}` · 주장 {len(loads(bnd['claim_ids']))}개 · 반출 권장 {bnd['send_after']} · "
                       f"승인 `{bnd['approval_id']}`")
            if p.exists():
                col2.download_button("받기", p.read_bytes(), p.name, "application/json", key=f"dl-{bnd['bundle_id']}")

# ---------------- ③ 외부 수집 (참조 구현) ----------------
with t3:
    st.info("이 단계는 실제로는 망 밖 인터넷 PC에서 FactGate External(factgate-external)로 합니다. 여기서는 데모용 파이썬 참조 구현을 씁니다.")
    up = st.file_uploader("반출 묶음 (outbound bundle)", type=["json"], key="ob_up")
    if up and st.button("모의 수집 실행"):
        try:
            ss.fp_bundle = collect(json.load(up), MockCollector(str(PACKAGE_ROOT / "data" / "mock_liner_responses.json")))
        except ERRORS as e:
            st.error(str(e))
    if ss.get("fp_bundle"):
        st.success(f"팩트 팩 {len(ss.fp_bundle['packs'])}개")
        st.download_button("팩트 팩 묶음 받기", json.dumps(ss.fp_bundle, ensure_ascii=False, indent=2),
                           f"{ss.fp_bundle['bundle_id']}.json", "application/json")

# ---------------- ④ 반입·적용 ----------------
with t4:
    st.markdown("팩트 팩 묶음을 올리면 묶음 단위(스키마·해시·반출 기록 대조)와 팩 단위(지시문 주입·출처·만료) 점검을 합니다.")
    up = st.file_uploader("팩트 팩 묶음", type=["json"], key="fp_up")
    if up and st.button("반입 점검"):
        try:
            r = fg.receive(json.load(up), user.name)
            st.success(f"{r['bundle_id']}: 팩 {r['packs']}개, {r['checks']}")
        except ContractError as e:
            st.error("묶음 전체를 거부했습니다: " + "; ".join(e.errors))
        except ERRORS as e:
            st.error(str(e))
    approved_in = fg._approved_ids("in")
    rows = fg.store.all("SELECT f.pack_id, f.json, g.status, g.blocks, g.warns FROM factpacks f "
                        "JOIN gate_results g ON g.target_id = f.pack_id AND g.gate = 'in'")
    pending = [r for r in rows if r["pack_id"] not in approved_in]
    if pending:
        sel_warn_in = st.toggle("warn 항목도 미리 선택", key="sel_warn_in")
        tbl = pd.DataFrame([{"승인": r["status"] in (("pass", "warn") if sel_warn_in else ("pass",)), "상태": r["status"],
                             "주장": loads(r["json"])["claim_text"][:60], "근거 수": len(loads(r["json"])["evidence"]),
                             "점검": "; ".join(loads(r["blocks"]) + loads(r["warns"])) or "-", "id": r["pack_id"]}
                            for r in pending])
        ed = st.data_editor(tbl, hide_index=True, key=f"ed_in_{sel_warn_in}", width="stretch", column_config={"id": None},
                            disabled=[c for c in tbl.columns if c != "승인"])
        chosen = [r.id for r in ed.itertuples() if r.승인 and r.상태 != "block"]
        ack = st.checkbox("선택한 warn 항목의 사유를 확인했습니다", key="ack_in")
        if st.button(f"선택 {len(chosen)}건 반입 승인하고 대조", disabled=not (is_security and chosen)):
            try:
                ap_in = fg.approve("in", chosen, user, ack_warn=ack)
                fg.apply(ap_in, user.name)
                st.rerun()
            except ERRORS as e:
                st.error(str(e))
    findings = fg.findings()
    if findings:
        cols = st.columns(3)
        for col, v in zip(cols, ["불일치 의심", "확인 불가", "일치"]):
            col.metric(v, sum(f.verdict == v for f in findings))
        icon = {"불일치 의심": "🔴", "확인 불가": "🟡", "일치": "🟢"}
        names = {r["doc_id"]: r["filename"] for r in fg.store.all("SELECT doc_id, filename FROM documents")}
        for f in findings:
            with st.container(border=True):
                st.markdown(f"{icon.get(f.verdict, '')} **{f.verdict}** · {names.get(f.doc_id, f.doc_id)}")
                st.markdown(f"문서 문장: {f.original_text}")
                st.caption(f.detail)
                for cf in f.correct_facts:
                    st.markdown(f"- 근거: {cf}")
                st.caption(" · ".join(f"[{s['title'] or s['url']}]({s['url']}) ({s['date']})" for s in f.sources))
        st.download_button("검토 보고서(report.md) 받기", fg.report(), "report.md", "text/markdown")

# ---------------- 감사 로그 ----------------
with t5:
    if st.button("감사 로그 검증"):
        problems = fg.verify_audit()
        if problems:
            st.error("\n".join(problems))
        else:
            st.success("해시 체인 검증 통과")
    st.dataframe(pd.DataFrame(fg.audit_rows()), hide_index=True, width="stretch")
