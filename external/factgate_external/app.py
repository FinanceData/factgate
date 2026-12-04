"""FactGate External 화면 (factgate-external ui). 3단계: 반출 묶음 올리기 → 근거 수집 → 내려받기.

무상태(I3): 디스크·DB·로그에 쓰지 않는다. 진행분은 이 브라우저 탭의 세션(서버 메모리)에만 있고,
창을 닫거나 프로그램을 끄면 사라진다. API 키를 화면에서 넣으면 이 세션에서만 쓰고 저장하지 않는다.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time

import streamlit as st

from factgate_external import __version__
from factgate_external.config import get_collector, settings
from factgate_external.fulltext import FullTextFetcher
from factgate_external.runner import ClaimState, estimate, run_collect
from factgate_external.service import (BundleError, dumps, finalize, pack_ttl, parse_json, raw_zip, summarize,
                                       validate_outbound)

st.set_page_config(page_title="FactGate External", page_icon="🔎", layout="wide")
ss = st.session_state

STATUS_KO = {"pending": "대기", "running": "수집 중", "retrying": "다시 시도", "done": "완료", "failed": "실패",
             "cancelled": "중지"}

# ---------------- 사이드바: 수집기 ----------------
with st.sidebar:
    st.markdown(f"### FactGate External\n망 밖 · 인터넷 PC · v{__version__}")
    env_key = bool(os.environ.get("LINER_API_KEY"))
    typed = "" if env_key else st.text_input("라이너 API 키", type="password", key="typed_key",
                                             help="이 화면을 닫으면 잊습니다. 저장하지 않습니다. 환경 변수 LINER_API_KEY로도 줄 수 있습니다.")
    s = settings(typed or None)
    use_mock = st.toggle("모의 수집기 (키 없이 데모)", value=s.collector == "mock", disabled=s.collector == "mock")
    if s.collector == "mock":
        st.info("API 키가 없어 모의 모드로 동작합니다." if not os.environ.get("FACTGATE_COLLECTOR") == "mock"
                else "FACTGATE_COLLECTOR=mock")
    if s.misconfigured:
        st.error("FACTGATE_COLLECTOR=liner인데 API 키가 없습니다.")
    st.caption(f"묶음 상한 {s.max_claims}건 · 동시 {s.concurrency}건 · 팩 유효기간 기본 {s.ttl_days}일")
    st.caption("판단하지 않습니다: 근거를 모아 형식만 맞춥니다. 대조 판정은 망 안에서 합니다.")


def collector_now():
    return get_collector(typed or None, force_mock=use_mock or s.collector == "mock")


# ---------------- 1. 반출 묶음 올리기 ----------------
st.title("FactGate External")
st.subheader("① 반출 묶음 올리기")
up = st.file_uploader("망 안에서 승인된 반출 묶음 (ob-….json)", type=["json"])
if not up:
    st.caption("파일은 이 PC의 프로그램 메모리에서만 읽고, 어디에도 저장하지 않습니다.")
    st.stop()

data = up.getvalue()
digest = hashlib.sha256(data).hexdigest()
if ss.get("digest") != digest:  # 다른 묶음: 진행분을 비운다 (같은 묶음을 다시 올리면 이어서 한다)
    if ss.get("cancel"):
        ss.cancel.set()
    for k in ("bundle", "states", "thread", "cancel", "result", "collector_name"):
        ss.pop(k, None)
    ss.digest = digest
    try:
        b = parse_json(data)
        errors = validate_outbound(b, s.max_claims)
    except BundleError as e:
        b, errors = None, e.errors
    ss.bundle, ss.errors = b, errors

if ss.errors:
    st.error("이 묶음은 처리할 수 없습니다.")
    for e in ss.errors:
        st.markdown(f"- {e}")
    st.stop()

b = ss.bundle
info, est = summarize(b), estimate(len(b["claims"]), s.concurrency)
c1, c2, c3, c4 = st.columns(4)
c1.metric("묶음", info["bundle_id"])
c2.metric("주장", f"{info['claims']}개")
c3.metric("예상 시간", f"약 {max(1, round(est['seconds'] / 60))}분" if not (use_mock or s.collector == "mock") else "수 초")
c4.metric("예상 비용", f"약 ${est['usd']}" if not (use_mock or s.collector == "mock") else "$0 (모의)")
fmt = lambda d: ", ".join(f"{k} {v}" for k, v in d.items())
st.caption(f"언어 {fmt(info['lang'])} · 모드 {fmt(info['mode'])} · 계약 스키마와 내용 해시 검증 통과")

# ---------------- 2. 근거 수집 ----------------
st.subheader("② 근거 수집")
ss.setdefault("states", {})
thread: threading.Thread | None = ss.get("thread")
running = bool(thread and thread.is_alive())


def start(only_unfinished: bool) -> None:
    col = collector_now()
    ss.collector_name, ss.collector_api = col.name, col.api
    cancel = ss.cancel = threading.Event()  # 작업 스레드는 session_state를 만지지 않게 지역 변수로 넘긴다
    ss.result = None
    states: dict[str, ClaimState] = ss.states if only_unfinished else {}
    ss.states = states
    skip = {k: v for k, v in states.items() if v.status == "done"}

    def on_update(stt: ClaimState) -> None:
        states[stt.claim_id] = stt

    claims, ttl, conc = b["claims"], pack_ttl(b, s.ttl_days), s.concurrency

    def work() -> None:
        run_collect(claims, col, ttl, concurrency=conc,
                    on_update=on_update, cancel=cancel, skip=skip,
                    fulltext=FullTextFetcher() if col.name == "liner" else None)

    ss.thread = threading.Thread(target=work, daemon=True)
    ss.thread.start()


states: dict[str, ClaimState] = ss.states
n = len(b["claims"])
done = [states[c["claim_id"]] for c in b["claims"] if c["claim_id"] in states and states[c["claim_id"]].status == "done"]
finished = sum(1 for v in states.values() if v.status in ("done", "failed", "cancelled"))
if running:
    st.progress(min(1.0, finished / n), text=f"{finished}/{n} 처리 · 완료 {len(done)}")
    if st.button("중지", type="secondary"):
        ss.cancel.set()
elif not states:
    if s.misconfigured and not use_mock:
        st.stop()
    if st.button("근거 수집 시작", type="primary"):
        start(False)
        st.rerun()
else:
    left = n - len(done)
    st.progress(len(done) / n, text=f"완료 {len(done)}/{n}")
    if left and st.button(f"남은 {left}건 다시 수집", type="primary"):
        start(True)
        st.rerun()

if states:
    rows = []
    for c in b["claims"]:
        stt = states.get(c["claim_id"])
        pk = stt.pack if stt and stt.pack else None
        rows.append({"주장 ID": c["claim_id"], "상태": STATUS_KO[stt.status] if stt else "대기",
                     "시도": stt.attempts if stt else 0, "근거": len(pk["evidence"]) if pk else None,
                     "출처": len(pk["sources"]) if pk else None,
                     "오류": (stt.error or {}).get("message", "") if stt and stt.status != "done" else "",
                     "주장": c["text"]})
    st.dataframe(rows, hide_index=True, use_container_width=True)

if running:
    time.sleep(1)
    st.rerun()

# ---------------- 3. 내려받기 ----------------
st.subheader("③ 내려받기")
if not done:
    st.caption("완료된 주장이 생기면 팩트 팩 묶음을 내려받을 수 있습니다.")
    st.stop()
if len(done) < n:
    st.warning(f"{n - len(done)}건이 아직 완료되지 않았습니다. 완료된 {len(done)}건만 담깁니다.")
key = tuple(x.pack["pack_id"] for x in done)
if not ss.get("result") or ss.result[0] != key:
    try:
        ss.result = (key, finalize(b, [x.pack for x in done], ss.collector_name, ss.collector_api))
    except BundleError as e:
        st.error("팩트 팩 묶음이 계약을 통과하지 못했습니다: " + "; ".join(e.errors))
        st.stop()
fp = ss.result[1]
d1, d2 = st.columns(2)
d1.download_button(f"팩트 팩 묶음 받기 ({fp['bundle_id']}.json)", dumps(fp), file_name=f"{fp['bundle_id']}.json",
                   mime="application/json", type="primary", use_container_width=True)
d2.download_button("응답 원본 zip (감사용, 망 안으로 들일 필요 없음)", raw_zip({x.claim_id: x.raw for x in done}),
                   file_name=f"{fp['bundle_id']}_raw_responses.zip", mime="application/zip", use_container_width=True)
st.caption("받은 fp-….json을 망연계로 들여보내면 망 안의 반입 게이트가 검사합니다.")
