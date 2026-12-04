"""FactGate External 테스트 (TypeScript 버전의 테스트를 옮김)."""
from __future__ import annotations

import ast
import io
import json
import re
import threading
import zipfile
from datetime import date
from pathlib import Path

import pytest
import requests

from factgate_external import collectors, config, service
from factgate_external.cli import main as cli_main
from factgate_external.collectors import CollectError, LinerCollector, MockCollector
from factgate_external.contracts import canonical_json, sha256_hex
from factgate_external.factpack import (auto_tags, build_factpack, citation_numbers, find_error, normalize_date,
                                        reference_chunks)
from factgate_external.runner import estimate, run_collect

PKG = Path(collectors.__file__).resolve().parent
REPO = PKG.parents[1]
EXAMPLES = REPO / "contracts" / "examples"
SHA = "a" * 64
TODAY = date(2026, 12, 4)
Q = ("기준금리는 3.25%다", "ko", "general")


# ---------------- 사본이 원본과 같은지 ----------------

@pytest.mark.parametrize("copy,orig", [
    ("schemas/outbound-bundle.v1.schema.json", "contracts/schemas/outbound-bundle.v1.schema.json"),
    ("schemas/factpack-bundle.v1.schema.json", "contracts/schemas/factpack-bundle.v1.schema.json"),
    ("data/mock_liner_responses.json", "internal/factgate_internal/data/mock_liner_responses.json"),
])
def test_packaged_copies_match_repo(copy, orig):
    if not (REPO / orig).exists():
        pytest.skip("저장소 밖에서 실행")
    assert (PKG / copy).read_bytes() == (REPO / orig).read_bytes(), f"{copy}를 {orig}에서 다시 복사하세요"


def test_canonical_vectors_match_internal():
    vec = EXAMPLES / "canonical_vectors.json"
    if not vec.exists():
        pytest.skip("저장소 밖에서 실행")
    for v in json.loads(vec.read_text(encoding="utf-8")):
        assert canonical_json(v["input"]) == v["canonical"], v["name"]
        assert sha256_hex(v["input"]) == v["sha256"], v["name"]


# ---------------- 팩트 팩 ----------------

def test_mock_t1_pack():
    raw = MockCollector().ask("2026년 11월 금통위는 기준금리를 동결했다.")
    p = build_factpack("c-00000001", "기준금리 동결", raw.data, SHA, today=TODAY)
    assert p["evidence"] and p["sources"]
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", p["sources"][0]["date"])
    assert (p["collected_at"], p["expires_at"]) == ("2026-12-04", "2027-03-04")
    assert p["tags"] == ["통화정책"]
    assert re.match(r"^p-[0-9a-f]{8}$", p["pack_id"])


def test_unknown_values_and_dates():
    p = build_factpack("c-00000001", "x", {
        "answer": 3,
        "references": [{"url": "https://a.kr", "date": "2026-11-18T09:00:00+09:00"}, {"title": "t", "date": "어제"}, "junk"],
        "chunks": [{"referenceChunks": [{"content": "근거", "num": "x"}, {"content": ""}]}],
    }, SHA, today=TODAY)
    assert p["sources"] == [{"title": "", "url": "https://a.kr", "date": "2026-11-18", "search_query": ""},
                            {"title": "t", "url": "", "date": "", "search_query": ""}]
    assert p["evidence"] == [{"num": 1, "content": "근거", "source_url": "", "source_title": ""}]
    assert p["answer"] == "3"


def test_truncates_to_contract_limits():
    many = [{"num": i + 1, "content": "가" * 30000, "sourceUrl": "u"} for i in range(80)]
    p = build_factpack("c-00000001", "나" * 900, {"answer": "다" * 25000, "referenceChunks": many}, SHA)
    assert len(p["evidence"]) == 50 and len(p["evidence"][0]["content"]) == 20000
    assert len(p["answer"]) == 20000 and len(p["claim_text"]) == 500


def test_chunks_fallback_and_dedupe():
    c = {"num": 1, "content": "a", "sourceUrl": "u"}
    assert len(reference_chunks({"chunks": [{"data": [c, c]}]})) == 1


def test_helpers():
    assert find_error({"chunks": [{"type": "data-error", "data": {"code": "x", "retryable": True}}]}) == {"code": "x", "retryable": True}
    assert find_error({"answer": "ok"}) is None
    assert citation_numbers("가[1] 나((2)) 다[10]") == [1, 2, 10]
    assert normalize_date("2026-01-02 10:00") == "2026-01-02"
    assert normalize_date("20260102") == normalize_date(None) == ""
    assert auto_tags("날씨") == ["미분류"]


# ---------------- 라이너 수집기 ----------------

class FakeResp:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.seen = resp, exc, []

    def post(self, url, **kw):
        self.seen.append((url, kw))
        if self.exc:
            raise self.exc
        return self.resp


def test_liner_request_shape():
    sess = FakeSession(FakeResp(200, {"answer": "ok"}))
    r = LinerCollector("k", session=sess).ask(*Q)
    assert r.data == {"answer": "ok"}
    url, kw = sess.seen[0]
    assert url == collectors.LINER_URL and kw["headers"]["x-api-key"] == "k"
    assert kw["json"]["stream"] is False
    assert re.search(r"사실인지 공개 자료로 확인.*기준금리는 3.25%다", kw["json"]["messages"][0]["content"])
    assert re.match(r"^req-[0-9a-f]{8}$", kw["json"]["request_id"])
    assert "secret-key" not in repr(LinerCollector("secret-key"))


def _err(status=200, body=None, headers=None, exc=None) -> CollectError:
    with pytest.raises(CollectError) as ei:
        LinerCollector("k", session=FakeSession(FakeResp(status, body if body is not None else {}, headers), exc)).ask(*Q)
    return ei.value


def test_liner_error_classification():
    e = _err(429, {}, {"Retry-After": "7"})
    assert (e.code, e.retryable, e.retry_after) == ("rate_limited", True, 7)
    assert _err(401).retryable is False
    assert _err(500).retryable is True
    assert _err(502, {"retryable": True}).retryable is True
    assert _err(502, {"retryable": False}).retryable is False
    assert _err(400).retryable is False
    de = _err(200, {"chunks": [{"type": "data-error", "data": {"code": "upstream", "message": "m", "retryable": True}}]})
    assert (de.code, de.retryable) == ("upstream", True)
    assert _err(200, "<html>").code == "bad_response"
    assert (_err(exc=requests.ConnectionError()).code, _err(exc=requests.Timeout()).code) == ("network", "timeout")


# ---------------- 실행기 ----------------

class ScriptedCollector:
    name, api = "test", "test"

    def __init__(self, script):
        self.script, self.calls, self.lock = script, {}, threading.Lock()
        self.active = self.peak = 0

    def ask(self, text, lang, mode):
        with self.lock:
            self.calls[text] = self.calls.get(text, 0) + 1
            n = self.calls[text]
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            threading.Event().wait(0.02)
            outcome = self.script.get(text, ["ok"])[min(n, len(self.script.get(text, ["ok"]))) - 1]
            if isinstance(outcome, CollectError):
                raise outcome
            return collectors.RawResponse({"answer": text}, json.dumps({"answer": text}))
        finally:
            with self.lock:
                self.active -= 1


def claims(n):
    return [{"claim_id": f"c-{i:08x}", "text": f"t{i}", "lang": "ko", "mode": "general"} for i in range(n)]


def test_runner_concurrency_and_completion():
    col = ScriptedCollector({})
    states = run_collect(claims(7), col, concurrency=3, sleep=lambda s: None)
    assert all(s.status == "done" for s in states) and col.peak <= 3


def test_runner_retries_only_retryable():
    slept = []
    col = ScriptedCollector({
        "t0": [CollectError("http_500", "m", True)] * 5,
        "t1": [CollectError("auth", "m", False)],
        "t2": [CollectError("rate_limited", "m", True, 9), "ok"],
    })
    st = {s.claim_id: s for s in run_collect(claims(4), col, sleep=slept.append)}
    assert (st["c-00000000"].status, st["c-00000000"].attempts) == ("failed", 3)
    assert (st["c-00000001"].status, st["c-00000001"].attempts) == ("failed", 1)
    assert (st["c-00000002"].status, st["c-00000002"].attempts) == ("done", 2)
    assert st["c-00000003"].status == "done"
    assert sorted(slept) == [3.0, 6.0, 9]


def test_runner_skip_done_and_cancel():
    col = ScriptedCollector({})
    first = {s.claim_id: s for s in run_collect(claims(3), col, sleep=lambda s: None)}
    run_collect(claims(3), col, skip=first)
    assert all(v == 1 for v in col.calls.values())
    ev = threading.Event()
    ev.set()
    assert {s.status for s in run_collect(claims(3), ScriptedCollector({}), cancel=ev)} == {"cancelled"}


def test_estimate():
    assert estimate(9) == {"seconds": 90, "usd": 0.03}


# ---------------- 묶음 ----------------

def _example(kind, name):
    p = EXAMPLES / kind / name
    if not p.exists():
        pytest.skip("저장소 밖에서 실행")
    return json.loads(p.read_text(encoding="utf-8"))


def test_validate_contract_examples():
    assert service.validate_outbound(_example("valid", "outbound_bundle.json"), 200) == []
    for name in ["outbound_forbidden_doc_id.json", "outbound_forbidden_is_decoy.json",
                 "outbound_forbidden_mapping.json", "outbound_tampered.json"]:
        assert service.validate_outbound(_example("invalid", name), 200), name
    assert "상한" in service.validate_outbound(_example("valid", "outbound_bundle.json"), 1)[0]
    with pytest.raises(service.BundleError):
        service.parse_json(b"\xff not json")


def test_finalize_and_raw_zip():
    ob = _example("valid", "outbound_bundle.json")
    col = MockCollector()
    states = run_collect(ob["claims"], col, service.pack_ttl(ob, 90))
    fp = service.finalize(ob, [s.pack for s in states], col.name, col.api)
    assert fp["source_bundle"] == {"bundle_id": ob["bundle_id"], "sha256": ob["manifest"]["sha256"]}
    assert fp["manifest"]["pack_count"] == len(ob["claims"])
    with pytest.raises(service.BundleError):
        service.finalize(ob, [{"x": 1.5}], col.name, col.api)
    z = zipfile.ZipFile(io.BytesIO(service.raw_zip({s.claim_id: s.raw for s in states})))
    assert sorted(z.namelist()) == sorted(f"{c['claim_id']}.json" for c in ob["claims"])


def test_cli_collect_mock(tmp_path, capsys):
    ob = _example("valid", "outbound_bundle.json")
    src = tmp_path / "ob.json"
    src.write_text(json.dumps(ob), encoding="utf-8")
    out = tmp_path / "fp.json"
    assert cli_main(["collect", str(src), "--out", str(out), "--mock", "--raw-zip", str(tmp_path / "raw.zip")]) == 0
    fp = json.loads(out.read_text(encoding="utf-8"))
    assert fp["format"] == "factgate-factpack/v1" and (tmp_path / "raw.zip").exists()
    err = capsys.readouterr().err
    assert all(c["text"] not in err for c in ob["claims"]), "진행 표시에 주장 텍스트가 찍히면 안 됨"
    assert cli_main(["validate", str(src)]) == 0


def test_settings_mode(monkeypatch):
    monkeypatch.delenv("LINER_API_KEY", raising=False)
    monkeypatch.delenv("FACTGATE_COLLECTOR", raising=False)
    assert config.settings().collector == "mock"
    assert config.settings("k").collector == "liner"
    monkeypatch.setenv("FACTGATE_COLLECTOR", "liner")
    assert config.settings().misconfigured
    monkeypatch.setenv("FACTGATE_MAX_CLAIMS", "9999")
    assert config.settings().max_claims == 500


# ---------------- 무기록 (I3) ----------------

def test_no_logging_or_disk_writes_outside_cli():
    """cli.py(사용자가 지정한 출력 파일, 주장 ID만 찍는 진행 표시) 밖에서는 print·logging·파일 쓰기가 없어야 한다."""
    hits = []
    for f in PKG.glob("*.py"):
        if f.name == "cli.py":
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                if any(n.split(".")[0] in ("logging", "tempfile", "shelve", "sqlite3", "pickle") for n in names):
                    hits.append(f"{f.name}: import {names}")
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
                if name in ("print", "write_text", "write_bytes", "mkdir", "makedirs"):
                    hits.append(f"{f.name}:{node.lineno} {name}")
                if name == "open" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and "r" not in str(node.args[1].value):
                    hits.append(f"{f.name}:{node.lineno} open(w)")
    assert not hits, hits


# ---------------- 출처 리다이렉트 링크 풀기 ----------------

GOTO = "https://www.google.com/goto?url=CAESZwHEIkXX&gsessionid=abc"


class RedirectSession:
    """GET 한 번에 302 + Location 을 돌려주는 가짜. 실제 네트워크를 쓰지 않는다."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def get(self, url, allow_redirects, timeout, headers):
        assert allow_redirects is False      # 실제 사이트로는 따라가지 않는다
        self.calls.append(url)
        loc = self.table.get(url)
        if isinstance(loc, Exception):
            raise loc

        class R:
            status_code = 302 if loc else 200
            headers = {"Location": loc} if loc else {}
            def close(self): pass
        return R()


def test_redirect_link_detection():
    from factgate_external.redirects import is_redirect_link
    assert is_redirect_link(GOTO)
    # https://www.google.com/goto?url= 로 시작하는 주소만 고친다
    assert not is_redirect_link("https://www.google.co.kr/url?q=x")
    assert not is_redirect_link("https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC")
    assert not is_redirect_link("http://www.google.com/goto?url=x")
    assert not is_redirect_link("https://www.google.com/search?q=x")
    assert not is_redirect_link("https://www.law.go.kr/법령/금융소비자보호법")
    assert not is_redirect_link("https://notgoogle.com/goto?url=x")


def test_resolver_rewrites_pack_and_caches():
    from factgate_external.redirects import LinkResolver
    s = RedirectSession({GOTO: "https://www.law.go.kr/lsInfoP.do?lsiSeq=1",
                     "https://www.google.com/goto?url=BAD": requests.ConnectionError("x")})
    res = LinkResolver(session=s)
    pack = build_factpack("c-00000001", "주장", {
        "answer": "a",
        "references": [{"title": "법령", "url": GOTO, "date": "2026-10-02", "searchQuery": "q"},
                       {"title": "실패", "url": "https://www.google.com/goto?url=BAD", "date": "", "searchQuery": "q"},
                       {"title": "그대로", "url": "https://fsc.go.kr/a", "date": "", "searchQuery": "q"}],
        "chunks": [{"num": 1, "content": "근거", "sourceUrl": GOTO, "sourceTitle": "법령"}]}, "0" * 64)
    assert res.apply(pack) == 2
    assert [x["url"] for x in pack["sources"]] == ["https://www.law.go.kr/lsInfoP.do?lsiSeq=1",
                                                  "https://www.google.com/goto?url=BAD", "https://fsc.go.kr/a"]
    assert pack["evidence"][0]["source_url"] == "https://www.law.go.kr/lsInfoP.do?lsiSeq=1"
    assert s.calls.count(GOTO) == 1          # 같은 링크는 한 번만 묻는다
    assert "https://fsc.go.kr/a" not in s.calls


def test_runner_resolves_links_and_keeps_raw(monkeypatch):
    from factgate_external.redirects import LinkResolver

    class LinkCollector(ScriptedCollector):
        def ask(self, text, lang, mode):
            data = {"answer": text, "references": [{"title": "t", "url": GOTO, "date": "", "searchQuery": ""}]}
            return collectors.RawResponse(data, json.dumps(data))

    res = LinkResolver(session=RedirectSession({GOTO: "https://www.fss.or.kr/x"}))
    st = run_collect(claims(2), LinkCollector({}), resolver=res, sleep=lambda s: None)
    assert all(s.status == "done" and s.pack["sources"][0]["url"] == "https://www.fss.or.kr/x" for s in st)
    assert st[0].raw["references"][0]["url"] == GOTO   # 응답 원본은 바꾸지 않는다
    # 풀기 중 예상 못 한 오류가 나도 주장은 실패하지 않는다
    monkeypatch.setattr(LinkResolver, "apply", lambda self, pack: 1 / 0)
    assert {s.status for s in run_collect(claims(2), LinkCollector({}), resolver=res, sleep=lambda s: None)} == {"done"}


# ---------------- 근거 지문을 출처 본문으로 ----------------

ARTICLE = "금융소비자보호법 제19조는 설명의무를 정한다. 판매업자는 중요한 사항을 이해할 수 있도록 설명해야 한다. " * 12
EXCERPT = "판매업자는 중요한 사항을 이해할 수 있도록 설명해야 한다"


class PageSession:
    """url → (상태, Content-Type, 본문)을 돌려주는 가짜. 실제 네트워크를 쓰지 않는다."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def get(self, url, timeout, stream, headers):
        self.calls.append(url)
        item = self.table.get(url, (404, "text/html", ""))
        if isinstance(item, Exception):
            raise item
        code, ctype, body = item

        class R:
            status_code = code
            headers = {"Content-Type": ctype}
            encoding = "utf-8"
            apparent_encoding = "utf-8"
            def iter_content(self, n): yield body.encode("utf-8")
            def close(self): pass
        return R()


def _page(body):
    return f"<html><head><script>var x=1</script></head><body><nav>홈 메뉴 로그인</nav><article><p>{body}</p></article><footer>저작권</footer></body></html>"


def test_fulltext_replaces_only_when_page_really_has_excerpt():
    from factgate_external.fulltext import FullTextFetcher
    menu = "<html><body>" + "<p>공지사항 자료실 정책마당 알림마당 기관소개</p>" * 40 + "</body></html>"
    s = PageSession({
        "https://ok.kr/a": (200, "text/html; charset=utf-8", _page(ARTICLE)),
        "https://menu.kr/a": (200, "text/html", menu),                   # 본문 없이 메뉴만
        "https://block.kr/a": (403, "text/html", _page(ARTICLE)),        # 봇 차단
        "https://pdf.kr/a": (200, "application/pdf", ARTICLE),           # HTML 아님
        "https://short.kr/a": (200, "text/html", _page(EXCERPT)),        # 본문이 너무 짧음
        "https://err.kr/a": requests.ConnectionError("x"),
    })
    f = FullTextFetcher(session=s)
    ev = [{"num": i, "content": EXCERPT, "source_url": u} for i, u in enumerate(
        ["https://ok.kr/a", "https://menu.kr/a", "https://block.kr/a", "https://pdf.kr/a",
         "https://short.kr/a", "https://err.kr/a", "https://none.kr/a", "ftp://x/a"], 1)]
    pack = {"evidence": ev}
    assert f.apply(pack) == 1
    full = ev[0]["content"]
    assert EXCERPT in full and len(full) > len(EXCERPT) * 5
    assert "var x" not in full and "로그인" not in full and "저작권" not in full
    assert all(e["content"] == EXCERPT for e in ev[1:])       # 못 얻으면 라이너 발췌 그대로
    f.apply(pack)
    assert s.calls.count("https://ok.kr/a") == 1               # 같은 주소는 한 번만 연다
    assert "ftp://x/a" not in s.calls


def test_fulltext_windows_long_page_around_excerpt():
    from factgate_external.fulltext import CONTENT_LIMIT, FullTextFetcher
    body = "가나다라마바사 " * 3000 + EXCERPT + " 아자차카타파하" * 3000
    f = FullTextFetcher(session=PageSession({"https://long.kr/a": (200, "text/plain", body)}))
    out = f.full_text("https://long.kr/a", EXCERPT)
    assert out and len(out) == CONTENT_LIMIT and EXCERPT in out


def test_runner_fulltext_off_by_default_and_failures_keep_excerpt(monkeypatch):
    from factgate_external.fulltext import FullTextFetcher

    class PageCollector(ScriptedCollector):
        def ask(self, text, lang, mode):
            data = {"answer": text, "references": [{"title": "t", "url": "https://ok.kr/a", "date": "", "searchQuery": ""}],
                    "chunks": [{"num": 1, "content": EXCERPT, "sourceUrl": "https://ok.kr/a", "sourceTitle": "t"}]}
            return collectors.RawResponse(data, json.dumps(data))

    sess = PageSession({"https://ok.kr/a": (200, "text/html", _page(ARTICLE))})
    plain = run_collect(claims(1), PageCollector({}), resolver=None, sleep=lambda s: None)
    assert plain[0].pack["evidence"][0]["content"] == EXCERPT and not sess.calls
    st = run_collect(claims(1), PageCollector({}), resolver=None, fulltext=FullTextFetcher(session=sess), sleep=lambda s: None)
    assert st[0].status == "done" and len(st[0].pack["evidence"][0]["content"]) > len(EXCERPT)
    assert st[0].raw["chunks"][0]["content"] == EXCERPT       # 응답 원본은 바꾸지 않는다
    monkeypatch.setattr(FullTextFetcher, "apply", lambda self, pack: 1 / 0)
    st = run_collect(claims(1), PageCollector({}), resolver=None, fulltext=FullTextFetcher(session=sess), sleep=lambda s: None)
    assert st[0].status == "done" and st[0].pack["evidence"][0]["content"] == EXCERPT
