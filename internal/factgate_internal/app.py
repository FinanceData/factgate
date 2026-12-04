"""FactGate Internal 화면.  실행: factgate-internal ui

역할: author(작성자)는 문서 업로드·주장 분류·합성까지, security(보안 담당자)는 반출·반입 승인까지 할 수 있다.
처음 실행하면 화면에서 첫 보안 담당자 계정을 만들고, 그 뒤 사용자는 보안 담당자가 화면이나 CLI로 추가한다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from factgate_internal import sessions

from factgate_internal.config import PACKAGE_ROOT, Settings
from factgate_internal.contracts import ContractError
from factgate_internal.llm import (LLMConfigError, LLMError, is_internal_host, list_models, model_capabilities,
                                  normalize_base_url)
from factgate_internal.store import loads
from factgate_internal.synthesize import SynthOptions
from factgate_internal.users import AuthError, add_user, authenticate, has_users, list_users
from factgate_internal.workflow import FactGate, WorkflowError

st.set_page_config(page_title="FactGate Internal", layout="wide")
ss = st.session_state
ERRORS = (WorkflowError, ContractError, PermissionError, ValueError)


@st.cache_resource
def get_factgate() -> tuple[FactGate, str | None]:
    """저장된 LLM 설정이 잘못돼도 화면은 열어 두고(규칙 기반), 보안 담당자가 화면에서 고칠 수 있게 한다."""
    try:
        return FactGate(Settings()), None
    except LLMConfigError as e:
        return FactGate(Settings(), llm=None), str(e)


fg, llm_config_error = get_factgate()

# ---------------- 로그인 ----------------
# 새로고침하면 세션 상태가 비므로, 로그인할 때 넣어 둔 쿠키의 토큰으로 사용자를 다시 찾는다.
# 같은 PC에서 포트를 달리해 여러 개를 띄워도 섞이지 않게 쿠키 이름에 포트를 넣는다.
# 로컬 LLM 연결 화면의 기본 주소(사내 Ollama). FACTGATE_LLM_URL이 있으면 그것을 쓴다.
DEFAULT_LLM_URL = os.environ.get("FACTGATE_LLM_URL") or "http://100.101.227.8:11434/v1"
COOKIE = f"factgate_session_{st.get_option('server.port')}"


def set_cookie(token: str | None) -> None:
    """쿠키는 브라우저에서만 쓸 수 있어 높이 0인 컴포넌트의 스크립트로 부모 문서에 쓴다."""
    value, age = (token, int(sessions.session_hours() * 3600)) if token else ("", 0)
    components.html(f"<script>window.parent.document.cookie = "
                    f"'{COOKIE}={value}; Max-Age={age}; Path=/; SameSite=Strict';</script>", height=0)


if "user" not in ss:
    if restored := sessions.resolve(fg.s.sessions_path, fg.s.users_path, st.context.cookies.get(COOKIE)):
        ss.user, ss.token = restored, st.context.cookies.get(COOKIE)

with st.sidebar:
    if "cookie_to_set" in ss:
        set_cookie(ss.pop("cookie_to_set"))
    st.subheader("FactGate Internal")
    st.caption(f"작업 폴더: `{fg.s.home}`")
    if "user" not in ss:
        if not has_users(fg.s.users_path):
            # 처음 실행: 사용자가 하나도 없을 때만 첫 보안 담당자 계정을 화면에서 만든다
            st.info("처음 실행입니다. 보안 담당자 계정을 만드세요.")
            with st.form("first_user"):
                name = st.text_input("이름")
                pw = st.text_input("비밀번호", type="password")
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
                            ss.token = ss.cookie_to_set = sessions.create(fg.s.sessions_path, ss.user)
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
                    ss.token = ss.cookie_to_set = sessions.create(fg.s.sessions_path, ss.user)
                    st.rerun()
                except AuthError as e:
                    st.error(str(e))
        st.stop()
    user = ss.user
    st.write(f"**{user.name}** · {'보안 담당자' if user.role == 'security' else '작성자'}")
    if st.button("로그아웃"):
        sessions.revoke(fg.s.sessions_path, ss.pop("token", None))
        del ss.user
        ss.cookie_to_set = None  # 토큰은 이미 무효. 브라우저의 쿠키는 다음 실행에서 지운다
        st.rerun()
    if user.role == "security":
        with st.expander("사용자 추가"):
            with st.form("add_user", clear_on_submit=True):
                nu = st.text_input("이름")
                nr = st.selectbox("역할", ["author", "security"], format_func=lambda r: "작성자" if r == "author" else "보안 담당자")
                npw = st.text_input("비밀번호", type="password")
                if st.form_submit_button("추가"):
                    try:
                        added = add_user(fg.s.users_path, nu.strip(), nr, npw)
                        st.success(f"{added.name} 추가됨")
                    except ValueError as e:
                        st.error(str(e))
        with st.expander("비밀번호 초기화"):
            with st.form("reset_pw", clear_on_submit=True):
                names = [u.name for u in list_users(fg.s.users_path)]
                who = st.selectbox("사용자", names)
                rpw = st.text_input("새 비밀번호", type="password")
                rpw2 = st.text_input("새 비밀번호 확인", type="password")
                if st.form_submit_button("초기화"):
                    if rpw != rpw2:
                        st.error("비밀번호가 서로 다릅니다")
                    else:
                        try:
                            fg.reset_password(user, who, rpw)
                            st.success(f"{who}의 비밀번호를 바꿨습니다. 그 사용자의 로그인 유지는 끊겼습니다")
                        except (ValueError, PermissionError) as e:
                            st.error(str(e))
    st.divider()
    if llm_config_error and fg.llm is None:
        st.error(f"로컬 LLM 설정 오류: {llm_config_error}")
    if fg.llm:
        stt = fg.llm.status()
        st.write("로컬 LLM:", f"`{fg.llm.model}`", "✅" if stt["ok"] else "⚠️ 연결 안 됨")
        for problem in stt.get("problems", []):
            st.error(problem)
        st.caption(fg.llm.base_url)
        st.write("임베딩:", f"`{fg.llm.embed_model}`" if fg.llm.embed_model else "없음")
    else:
        st.write("로컬 LLM: 없음 (규칙 기반 데모 모드)")
    if user.role == "security":
        def keep_open():
            ss.llm_cfg_open = True

        # 입력할 때마다 화면이 다시 그려지며 접히지 않게, 설정 중에는 펼친 채로 둔다
        with st.expander("로컬 LLM 연결", expanded=ss.get("llm_cfg_open", False)):
            # Ollama·vLLM·LM Studio 등 OpenAI 호환 서버. 원문이 LLM으로 가므로 망 안 주소만 쓴다(I2).
            saved = {}
            if fg.s.llm_config_path.exists():
                saved = json.loads(fg.s.llm_config_path.read_text(encoding="utf-8"))
            url = st.text_input("서버 주소", value=fg.llm.base_url if fg.llm else saved.get("url") or DEFAULT_LLM_URL,
                                help=f"예: {DEFAULT_LLM_URL} (Ollama). …/v1/models 를 붙여 넣어도 됩니다",
                                on_change=keep_open)
            base = normalize_base_url(url)
            host = (urlparse(base).hostname or "").lower()
            allowed = set(saved.get("allowed_hosts", []))
            needs_ok = bool(host) and not is_internal_host(host, list(allowed))
            if needs_ok:
                st.warning(f"`{host}`는 사설·루프백 주소가 아닙니다. 원문 문서가 이 서버로 갑니다. "
                           "VPN 대역(예: Tailscale 100.x)처럼 망 안 주소가 맞을 때만 허용하세요.")
                if st.checkbox(f"`{host}`가 망 안 주소임을 확인하고 허용합니다", key="llm_host_ok", on_change=keep_open):
                    allowed.add(host)
            if st.button("모델 목록 불러오기", disabled=not base, on_click=keep_open):
                try:
                    ss.llm_models = (base, list_models(base, list(allowed)), model_capabilities(base))
                    if not ss.llm_models[1]:
                        st.warning("서버에 모델이 없습니다")
                except (LLMConfigError, LLMError) as e:
                    ss.pop("llm_models", None)
                    st.error(str(e))
            loaded = ss.get("llm_models") if ss.get("llm_models") and ss.llm_models[0] == base else None
            models = loaded[1] if loaded else []
            caps = loaded[2] if loaded and len(loaded) > 2 else {}
            # Ollama가 능력 정보를 주면 채팅 칸엔 채팅 모델만, 임베딩 칸엔 임베딩 모델만 보인다(모르면 모두)
            chat_models = [m for m in models if m not in caps or "completion" in caps[m]]
            embed_models = [m for m in models if m not in caps or "embedding" in caps[m]]
            if models and not chat_models:
                st.error("채팅을 지원하는 모델이 없습니다. 서버에 채팅 모델을 받아 두세요")
            if chat_models:
                cur = fg.llm.model if fg.llm and fg.llm.model in chat_models else chat_models[0]
                model = st.selectbox("채팅 모델", chat_models, index=chat_models.index(cur), on_change=keep_open)
                emb_opts = ["(없음)"] + embed_models
                cur_e = fg.llm.embed_model if fg.llm and fg.llm.embed_model in embed_models else "(없음)"
                embed = st.selectbox("임베딩 모델 (원문 유사도 점검용, 선택)", emb_opts, index=emb_opts.index(cur_e),
                                     on_change=keep_open)
                if st.button("저장하고 연결", type="primary"):
                    try:
                        fg.set_llm(user, base, model, "" if embed == "(없음)" else embed, sorted(allowed))
                        ss.pop("llm_models", None)
                        ss.llm_cfg_open = False
                        st.rerun()
                    except (LLMConfigError, PermissionError) as e:
                        st.error(str(e))
            else:
                st.caption("주소를 넣고 모델 목록을 불러오면 모델을 고를 수 있습니다.")
            if fg.llm and st.button("LLM 사용 안 함 (규칙 기반)"):
                fg.set_llm(user, "", "")
                ss.llm_cfg_open = False
                st.rerun()

is_security = user.role == "security"
st.title("FactGate Internal")
st.caption("실제 문서는 망 안에 두고, 합성 주장만 내보내고, 검사를 통과한 근거만 들여온다")
t1, t2, t3, t4 = st.tabs(["① 문서·주장", "② 합성·반출 승인", "③ 반입·적용", "감사 로그"])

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
        with st.expander("가져온 문서 모두 초기화"):
            st.warning("가져온 문서와 거기서 나온 주장·합성 회차·승인·반출/반입 묶음·대조 결과를 모두 지웁니다. "
                       "올린 원본 파일과 outbox·inbox의 묶음 파일도 지웁니다. 되돌릴 수 없습니다. "
                       "감사 로그·사용자·민감어 사전은 그대로 남습니다.")
            sure = st.checkbox(f"문서 {len(docs)}건과 관련 기록을 모두 지우는 데 동의합니다", key="reset_ack")
            if st.button("모두 초기화", type="primary", disabled=not (is_security and sure)):
                try:
                    n = fg.reset_documents(user)
                    for k in ("run_id", "ap_out", "out_bundles", "reset_ack"):
                        ss.pop(k, None)
                    ss.reset_msg = f"초기화했습니다: 문서 {n['documents']}건, 주장 {n['claims']}건, 파일 {n['files']}개"
                    st.rerun()
                except ERRORS as e:
                    st.error(str(e))
            if not is_security:
                st.info("초기화는 보안 담당자만 할 수 있습니다.")
    if msg := ss.pop("reset_msg", None):
        st.success(msg)
    if not docs.empty:
        st.dataframe(docs, hide_index=True, width="stretch")
        if st.button("주장 추출 (아직 추출하지 않은 문서)", type="primary"):
            how = f"로컬 LLM `{fg.llm.model}`" if fg.llm else "규칙 기반"
            bar = st.progress(0.0, text=f"주장 추출 준비 중… ({how})")

            def show_progress(p):
                if not p.total_blocks:
                    return
                where = f" · 문서 {p.doc_no}/{p.total_docs} `{p.filename}` {p.location}" if p.doc_no else ""
                bar.progress(p.ratio, text=f"주장 추출 {p.done_blocks}/{p.total_blocks} 블록 ({how}){where}")

            res = fg.extract(user.name, on_progress=show_progress)
            bar.empty()
            if res:
                n_claims = sum(v["claims"] for v in res.values())
                n_fb = sum(v["llm_fallback_blocks"] for v in res.values())
                st.success(f"{len(res)}개 문서에서 주장 {n_claims}개 추출"
                           + (f" (LLM 실패로 규칙 기반 처리한 블록 {n_fb}개)" if n_fb else ""))
            else:
                st.info("새로 추출할 문서가 없습니다")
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
    st.markdown("외부 검증 가능 주장을 일반화 사다리로 합성하고 페이크를 섞은 뒤 자동 점검합니다. "
                "**block**은 승인할 수 없고, **warn**은 사유를 확인해야 승인됩니다.")
    with st.form("synth"):
        a, b, c, d = st.columns(4)
        ratio = a.number_input("페이크 비율 (진짜 1개당)", 0.0, 3.0, float(fg.s.decoy_ratio), 0.25)
        perturb = b.checkbox("수치 일부러 틀리게 (L2)")
        rangeize = c.checkbox("건수·인원 범위화 (L2)")
        decomp = d.checkbox("질의 분해 (L4, LLM 필요)", disabled=fg.llm is None)
        if st.form_submit_button("합성 텍스트 생성", type="primary"):
            how = f"로컬 LLM `{fg.llm.model}`" if fg.llm else "규칙 기반"
            bar = st.progress(0.0, text=f"합성 준비 중… ({how})")
            # 합성(원 주장마다: L3 일반화, L4 분해) → 점검(페이크 포함 반출 후보마다: 레드팀, 임베딩 유사도)
            steps = {"합성": "① 합성", "점검": "② 자동 점검"}

            def show_progress(p):
                where = f" · {p.detail}" if p.detail else ""
                bar.progress(p.ratio, text=f"{steps.get(p.stage, p.stage)} {p.done}/{p.total} ({how}){where}")

            try:
                ss.run_id = fg.synthesize(user.name, SynthOptions(ratio, perturb, rangeize, decomp),
                                          on_progress=show_progress)
                bar.empty()
            except ERRORS as e:
                bar.empty()
                st.error(str(e))
    runs = [r["run_id"] for r in fg.store.all("SELECT run_id FROM synth_runs ORDER BY created_at DESC")]
    if runs:
        run_id = st.selectbox("합성 회차", runs, index=runs.index(ss.run_id) if ss.get("run_id") in runs else 0)
        batch = fg.store.one("SELECT * FROM gate_results WHERE target_id = ? AND gate = 'out_batch'", run_id)
        detail = loads(batch["detail"])
        st.write(f"진짜 {detail['real']}개 · 페이크 {detail['decoys']}개 · 문서 {detail['docs']}개")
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
            "페이크": bool(r["is_decoy"]), "단계": f"L{r['level']}" if not r["is_decoy"] else "-",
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
        st.caption("원문·문서 ID·페이크 여부·대응표는 들어 있지 않습니다. 반출 권장 시각에 맞춰 망연계로 보내고, "
                   "망 밖 인터넷 PC의 FactGate External(factgate-external)로 근거를 모은 뒤 받은 fp-….json을 ③ 반입·적용에 올리세요.")
        for bnd in bundles:
            p = Path(bnd["file_path"])
            col1, col2 = st.columns([3, 1])
            col1.write(f"`{bnd['bundle_id']}` · 주장 {len(loads(bnd['claim_ids']))}개 · 반출 권장 {bnd['send_after']} · "
                       f"승인 `{bnd['approval_id']}`")
            if p.exists():
                col2.download_button("받기", p.read_bytes(), p.name, "application/json", key=f"dl-{bnd['bundle_id']}")

# ---------------- ③ 반입·적용 ----------------
with t3:
    st.markdown("망 밖 FactGate External이 만든 팩트 팩 묶음(fp-….json)을 올리면 묶음 단위(스키마·해시·반출 기록 대조)와 팩 단위(지시문 주입·출처·만료) 점검을 합니다.")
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
with t4:
    if st.button("감사 로그 검증"):
        problems = fg.verify_audit()
        if problems:
            st.error("\n".join(problems))
        else:
            st.success("해시 체인 검증 통과")
    st.dataframe(pd.DataFrame(fg.audit_rows()), hide_index=True, width="stretch")
