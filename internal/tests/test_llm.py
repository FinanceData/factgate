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
