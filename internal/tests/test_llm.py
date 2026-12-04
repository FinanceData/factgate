"""로컬 LLM 연결: 망 안 주소 검사(I2), 폴백, 레드팀, 임베딩 유사도, 질의 분해."""
import pytest

from factgate_internal.extract import extract_from_blocks
from factgate_internal.gates import outbound_check
from factgate_internal.llm import LLMConfigError, LLMError, LocalLLM, get_llm, is_internal_host
from factgate_internal.models import Claim, MappingRow, OutboundClaim
from factgate_internal.synthesize import SynthOptions, synthesize

from conftest import FakeLLM


@pytest.mark.parametrize("host,ok", [
    ("localhost", True), ("127.0.0.1", True), ("10.1.2.3", True), ("192.168.0.5", True), ("172.20.0.2", True),
    ("ollama", True), ("gpu01.internal", True), ("::1", True),
    ("api.openai.com", False), ("8.8.8.8", False), ("llm.example.com", False), ("", False),
])
def test_internal_host(host, ok):
    assert is_internal_host(host) is ok


def test_public_endpoint_refused(monkeypatch):
    monkeypatch.setenv("FACTGATE_LLM_URL", "https://api.example.com/v1")
    monkeypatch.setenv("FACTGATE_LLM_MODEL", "m")
    with pytest.raises(LLMConfigError):
        get_llm()
    monkeypatch.setenv("FACTGATE_LLM_ALLOWED_HOSTS", "api.example.com")
    assert get_llm().base_url == "https://api.example.com/v1"


def test_no_env_means_rule_mode(monkeypatch):
    for k in ("FACTGATE_LLM_URL", "FACTGATE_LLM_MODEL", "FACTPACK_LLM_URL", "FACTPACK_LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert get_llm() is None


def test_chat_json_retries_once(monkeypatch):
    llm = LocalLLM("http://localhost:1/v1", "m")
    answers = iter(["설명만 있음", '{"text": "ok"}'])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: next(answers))
    assert llm.chat_json("s", "u") == {"text": "ok"}
    answers2 = iter(["x", "y"])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: next(answers2))
    with pytest.raises(LLMError):
        llm.chat_json("s", "u")


def test_extract_falls_back_per_block():
    seen = []
    llm = FakeLLM({"문서 검토 보조자": LLMError("timeout")})
    claims = extract_from_blocks("d-1", [("p1", "기준금리는 연 3.25%다.")], llm, on_fallback=lambda l, w: seen.append(l))
    assert seen == ["p1"] and claims[0].method == "rule" and claims[0].kind == "external"


def test_extract_with_llm():
    llm = FakeLLM({"문서 검토 보조자": {"claims": [{"text": "기준금리는 연 3.25%다.", "kind": "external", "reason": "통계"},
                                                {"text": "당행 시나리오", "kind": "weird"}]}})
    claims = extract_from_blocks("d-1", [("p1", "…")], llm)
    assert [(c.kind, c.method, c.location) for c in claims] == [("external", "llm", "p1.c1"), ("internal", "llm", "p1.c2")]


def _claim(text):
    return Claim("s-00000001", "d-1", "p1.s1", text, "external")


def test_l3_and_l4_with_llm():
    llm = FakeLLM({"반출 검토 보조자": {"text": "2026년 11월 기준금리는 연 3.00%였다."},
                   "검색 질의 설계자": {"queries": ["2026년 11월 기준금리 결정", "2026년 기준금리 추이"]}})
    r = synthesize([_claim("당행은 11월 기준금리 3.00% 동결을 전제로 했다.")], [], [], SynthOptions(decompose=True, seed=1), llm)
    assert [m.level for m in r.mapping] == [4, 4]
    assert {o.text for o in r.outbound} == {"2026년 11월 기준금리 결정.", "2026년 기준금리 추이."}


def test_l3_failure_keeps_rule_result():
    llm = FakeLLM({"반출 검토 보조자": LLMError("bad json")})
    r = synthesize([_claim("당행 기준금리 전제는 3.00%다.")], [], [], SynthOptions(seed=1), llm)
    assert r.mapping[0].level == 1 and "국내 은행" in r.outbound[0].text
    assert r.notes and "L3 실패" in r.notes[0]


def test_rangeize_counts_only():
    r = synthesize([_claim("연체 건수는 1,234건, 금리는 3.25%다.")], [], [], SynthOptions(rangeize=True, seed=1))
    assert r.outbound[0].text == "연체 건수는 1,000~2,000건, 금리는 3.25%다."


def test_redteam_blocks_and_failure_warns():
    oc = OutboundClaim("c-00000001", "기준금리는 연 3.25%다.")
    hit = outbound_check(oc, {}, [], FakeLLM({"재식별 공격자": {"identifiable": True, "guess": "가나은행"}}))
    assert hit["status"] == "block"
    fail = outbound_check(oc, {}, [], FakeLLM({"재식별 공격자": LLMError("down")}))
    assert fail["status"] == "warn" and fail["redteam"] == "실행 실패"


def test_embedding_similarity_warns():
    oc = OutboundClaim("c-00000001", "기준금리는 연 3.25%다.")
    row = MappingRow("c-00000001", "d-1", "s-1", "완전히 다른 원문 문장입니다 정말로", oc.text, 3)
    llm = FakeLLM({"재식별 공격자": {"identifiable": False}}, embeddings=lambda t: [[1.0, 0.0], [0.99, 0.05]])
    r = outbound_check(oc, {oc.claim_id: row}, [], llm)
    assert r["status"] == "warn" and r["cosine"] > 0.92


@pytest.mark.parametrize("raw,base", [
    ("http://100.101.227.8:11434/v1/models", "http://100.101.227.8:11434/v1"),
    ("http://localhost:11434", "http://localhost:11434/v1"),
    ("http://localhost:11434/v1/", "http://localhost:11434/v1"),
    ("", ""),
])
def test_normalize_base_url(raw, base):
    from factgate_internal.llm import normalize_base_url
    assert normalize_base_url(raw) == base


def test_set_llm_saved_config(fg, users, monkeypatch):
    for k in ("FACTGATE_LLM_URL", "FACTGATE_LLM_MODEL", "FACTGATE_LLM_ALLOWED_HOSTS"):
        monkeypatch.delenv(k, raising=False)
    author, sec = users
    with pytest.raises(PermissionError):
        fg.set_llm(author, "http://localhost:11434/v1", "m")
    # 사설 IP가 아닌 VPN 대역은 보안 담당자가 허용해야만 저장된다(I2)
    with pytest.raises(LLMConfigError):
        fg.set_llm(sec, "http://100.101.227.8:11434/v1/models", "qwen")
    assert not fg.s.llm_config_path.exists()
    llm = fg.set_llm(sec, "http://100.101.227.8:11434/v1/models", "qwen", allowed_hosts=["100.101.227.8"])
    assert llm.base_url == "http://100.101.227.8:11434/v1" and fg.llm is llm
    # 다시 시작해도 저장한 설정을 쓴다(환경 변수보다 먼저)
    monkeypatch.setenv("FACTGATE_LLM_URL", "http://localhost:1/v1")
    monkeypatch.setenv("FACTGATE_LLM_MODEL", "env-model")
    again = get_llm(fg.s.llm_config_path)
    assert again.model == "qwen" and again.base_url.startswith("http://100.101.227.8")
    # 끄면 환경 변수가 있어도 규칙 기반
    assert fg.set_llm(sec, "", "") is None and get_llm(fg.s.llm_config_path) is None
    assert [r["action"] for r in fg.audit_rows(2)] == ["llm_config", "llm_config"]


def test_list_models(monkeypatch):
    from factgate_internal import llm as m

    class R:
        def raise_for_status(self): pass
        def json(self): return {"data": [{"id": "b"}, {"id": "a"}]}
    monkeypatch.setattr(m.requests, "get", lambda url, timeout: R())
    assert m.list_models("http://localhost:11434") == ["a", "b"]
    with pytest.raises(LLMConfigError):
        m.list_models("http://100.101.227.8:11434/v1")
    assert m.list_models("http://100.101.227.8:11434/v1", ["100.101.227.8"]) == ["a", "b"]


def test_post_retries_dropped_connection(monkeypatch):
    from factgate_internal import llm as m
    llm = LocalLLM("http://localhost:1/v1", "m")
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    calls = []

    class R:
        def raise_for_status(self): pass
        def json(self): return {"ok": 1}

    def post(*a, **k):
        calls.append(1)
        if len(calls) < 3:
            raise m.requests.ConnectionError("Remote end closed connection without response")
        return R()
    monkeypatch.setattr(m.requests, "post", post)
    assert llm._post("/x", {}) == {"ok": 1} and len(calls) == 3
    calls.clear()
    monkeypatch.setattr(m.requests, "post", lambda *a, **k: (calls.append(1), (_ for _ in ()).throw(m.requests.ConnectionError("x")))[1])
    with pytest.raises(LLMError):
        llm._post("/x", {})
    assert len(calls) == 3   # 처음 + 재시도 2번


def test_model_roles_and_server_error(fg, users, monkeypatch):
    """임베딩 전용 모델을 채팅 모델로 저장하지 못하고, 서버 오류 설명이 메시지에 들어간다."""
    from factgate_internal import llm as m
    from factgate_internal.llm import check_model_roles
    caps = {"qwen3.8:27b": {"completion", "tools"}, "qwen3-embedding:8b": {"embedding", "tools"}}
    assert check_model_roles(caps, "qwen3.8:27b", "qwen3-embedding:8b") == []
    assert check_model_roles(caps, "qwen3-embedding:8b", None)            # 채팅 불가
    assert check_model_roles(caps, "qwen3.8:27b", "qwen3.8:27b")          # 임베딩 불가
    assert check_model_roles({}, "anything", "x") == []                   # 능력 정보 없으면 통과

    monkeypatch.setattr(m, "model_capabilities", lambda base, timeout=10: caps)
    import factgate_internal.workflow as wf
    monkeypatch.setattr(wf, "model_capabilities", lambda base, timeout=10: caps)
    _, sec = users
    with pytest.raises(LLMConfigError):
        fg.set_llm(sec, "http://localhost:11434/v1", "qwen3-embedding:8b", "qwen3-embedding:8b")
    assert not fg.s.llm_config_path.exists()
    assert fg.set_llm(sec, "http://localhost:11434/v1", "qwen3.8:27b", "qwen3-embedding:8b").model == "qwen3.8:27b"

    class Bad:
        status_code, reason, text = 400, "Bad Request", ""
        def json(self): return {"error": {"message": '"qwen3-embedding:8b" does not support chat'}}
        def raise_for_status(self): raise m.requests.HTTPError("400", response=self)
    monkeypatch.setattr(m.requests, "post", lambda *a, **k: Bad())
    with pytest.raises(LLMError, match="does not support chat"):
        LocalLLM("http://localhost:11434/v1", "qwen3-embedding:8b").chat("s", "u")


def test_chat_reads_stream(monkeypatch):
    """채팅은 스트리밍(SSE)으로 받아 이어 붙인다. 서버가 JSON 한 덩어리로 답해도 읽는다."""
    from factgate_internal import llm as m

    class SSE:
        headers = {"Content-Type": "text/event-stream"}
        def raise_for_status(self): pass
        def iter_lines(self, decode_unicode=False):
            yield b'data: {"choices":[{"delta":{"role":"assistant"}}]}'
            yield b""
            yield 'data: {"choices":[{"delta":{"content":"{\\"a\\": "}}]}'.encode()
            yield b'data: {"choices":[{"delta":{"content":"1}"}}]}'
            yield b"data: [DONE]"

    class Plain:
        headers = {"Content-Type": "application/json"}
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": "{\"a\": 2}"}}]}

    sent = []
    llm = LocalLLM("http://localhost:11434/v1", "m")
    monkeypatch.setattr(m.requests, "post", lambda url, json, timeout, stream: (sent.append((json, stream)), SSE())[1])
    assert llm.chat_json("s", "u") == {"a": 1}
    assert sent[0][0]["stream"] is True and sent[0][1] is True
    monkeypatch.setattr(m.requests, "post", lambda *a, **k: Plain())
    assert llm.chat_json("s", "u") == {"a": 2}
