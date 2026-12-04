"""업무 단계 테스트: 수집 → 추출 → 합성 → 승인 → 반출 → 반입 → 승인 → 적용, 그리고 승인·계약 불변 조건."""
import json
from pathlib import Path

import pytest

from factgate_internal.cli import MOCK_RESPONSES, main, run_demo
from factgate_internal.collector import MockCollector, collect
from factgate_internal.contracts import ContractError, outbound_bundle_errors
from factgate_internal.synthesize import SynthOptions
from factgate_internal.users import User
from factgate_internal.workflow import WorkflowError

DATA = Path(__file__).resolve().parent.parent / "factgate_internal" / "data"
SAMPLES = sorted((DATA / "sample_docs").glob("*.txt"))


def test_demo_end_to_end(tmp_path):
    out = run_demo(tmp_path / "demo", log=lambda *_: None)
    findings = out["findings"]
    assert len(findings) == 6
    assert all(f.verdict == "불일치 의심" for f in findings)
    fg = out["factgate"]
    assert fg.verify_audit() == []
    # 반출 묶음 파일에는 내부 표현·페이크 여부·원문 문서 정보가 없다
    for b in out["bundles"]:
        bundle = json.loads(Path(b["path"]).read_text(encoding="utf-8"))
        assert outbound_bundle_errors(bundle) == []
        text = json.dumps(bundle, ensure_ascii=False)
        for bad in ["당행", "당사", "고객", "김OO", "is_decoy", "R01_", "doc_id", "d-", "s-"]:
            assert bad not in text, bad


def _prepare(fg, users, **opts):
    author, sec = users
    fg.ingest([(p.name, p.read_bytes()) for p in SAMPLES], author.name)
    fg.extract(author.name)
    return fg.synthesize(author.name, SynthOptions(seed=3, **opts))


def test_export_requires_security_approval(fg, users):
    author, sec = users
    _prepare(fg, users)
    with pytest.raises(PermissionError):
        fg.approve("out", "all", author, ack_warn=True)
    with pytest.raises(WorkflowError):
        fg.export("ap-00000000", sec.name)  # 승인 기록 없이는 반출 묶음 없음 (I5)
    assert not list(fg.s.outbox_dir.iterdir())


def test_warn_needs_ack_and_block_is_never_approvable(fg, users):
    author, sec = users
    run_id = _prepare(fg, users)
    rows = {r["target_id"]: r["status"] for r in fg.store.all("SELECT target_id, status FROM gate_results WHERE gate='out'")}
    warn_ids = [i for i, st in rows.items() if st == "warn"]
    assert warn_ids, "샘플은 규칙 모드에서 원문 유사도 warn이 나온다"
    with pytest.raises(WorkflowError, match="ack_warn"):
        fg.approve("out", warn_ids[:1], sec)
    # block 항목을 만들어 승인 시도
    fg.store.conn.execute("UPDATE gate_results SET status='block' WHERE target_id=? AND gate='out'", (warn_ids[0],))
    with pytest.raises(WorkflowError, match="block"):
        fg.approve("out", warn_ids[:1], sec, ack_warn=True)
    # 'all'은 pass만 고른다
    ap = fg.approve("out", "all", sec)
    chosen = json.loads(fg.store.one("SELECT target_ids FROM approvals WHERE approval_id=?", ap)["target_ids"])
    assert chosen and all(rows[i] == "pass" for i in chosen)
    with pytest.raises(WorkflowError, match="이미 승인"):
        fg.approve("out", chosen[:1], sec)


def test_export_splits_bundles_and_schedules(fg, users, monkeypatch):
    author, sec = users
    fg.s.max_claims_per_bundle = 4
    fg.s.send_interval_hours = 24
    _prepare(fg, users, decoy_ratio=0.5)
    ap = fg.approve("out", "all", sec, ack_warn=True)
    bundles = fg.export(ap, sec.name)
    assert len(bundles) >= 2 and all(b["claims"] <= 4 for b in bundles)
    assert bundles[0]["send_after"] < bundles[1]["send_after"]
    with pytest.raises(WorkflowError, match="이미 모두"):
        fg.export(ap, sec.name)


def test_inbound_rejects_unknown_and_duplicate_bundles(fg, users):
    author, sec = users
    _prepare(fg, users)
    ap = fg.approve("out", "all", sec, ack_warn=True)
    (info,) = fg.export(ap, sec.name)
    fp = collect(json.loads(Path(info["path"]).read_text(encoding="utf-8")), MockCollector(str(MOCK_RESPONSES)))
    fg.receive(fp, sec.name)
    with pytest.raises(ContractError, match="이미 받은"):
        fg.receive(fp, sec.name)
    forged = dict(fp, source_bundle={"bundle_id": "ob-00000000", "sha256": "0" * 64})
    with pytest.raises(ContractError, match="반출 기록에 없는"):
        fg.receive(forged, sec.name)
    actions = [r["action"] for r in fg.audit_rows()]
    assert actions.count("inbound_rejected") == 2


def test_apply_needs_inbound_approval_and_drops_decoys(fg, users):
    author, sec = users
    _prepare(fg, users, decoy_ratio=1.0)
    ap = fg.approve("out", "all", sec, ack_warn=True)
    (info,) = fg.export(ap, sec.name)
    fp = collect(json.loads(Path(info["path"]).read_text(encoding="utf-8")), MockCollector(str(MOCK_RESPONSES)))
    fg.receive(fp, sec.name)
    with pytest.raises(WorkflowError):
        fg.apply(ap, author.name)  # 반출 승인으로는 반입 적용 불가
    ap_in = fg.approve("in", "all", sec, ack_warn=True)
    findings = fg.apply(ap_in, author.name)
    n_real = fg.store.one("SELECT COUNT(*) n FROM mapping")["n"]
    assert len(findings) == n_real < len(fp["packs"])  # 페이크 팩은 판정하지 않는다


def test_reclassify_and_lock_after_synthesis(fg, users):
    author, sec = users
    fg.ingest([(SAMPLES[0].name, SAMPLES[0].read_bytes())], author.name)
    fg.extract(author.name)
    internal = fg.store.one("SELECT claim_id FROM claims WHERE kind='internal'")["claim_id"]
    fg.reclassify(internal, "external", author.name)
    assert fg.store.one("SELECT kind, edited_by FROM claims WHERE claim_id=?", internal)["edited_by"] == author.name
    fg.synthesize(author.name, SynthOptions(seed=1))
    with pytest.raises(WorkflowError, match="이미 합성"):
        fg.reclassify(internal, "internal", author.name)


def test_duplicate_and_unsupported_uploads(fg, users):
    author, _ = users
    data = SAMPLES[0].read_bytes()
    r = fg.ingest([("a.txt", data), ("b.txt", data), ("c.exe", b"MZ")], author.name)
    assert [x.status for x in r] == ["ok", "duplicate", "error"]


def test_synthesize_without_claims_fails(fg, users):
    with pytest.raises(WorkflowError):
        fg.synthesize("author1")


def test_cli_manual_flow(tmp_path, monkeypatch, capsys):
    home = str(tmp_path / "cli")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("sec-password\n"))
    assert main(["--home", home, "user", "add", "--name", "sec", "--role", "security", "--password-stdin"]) == 0
    assert main(["--home", home, "ingest", *map(str, SAMPLES)]) == 0
    assert main(["--home", home, "extract"]) == 0
    assert main(["--home", home, "synthesize", "--seed", "1"]) == 0
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("wrong-password\n"))
    assert main(["--home", home, "approve", "--gate", "out", "--ids", "all", "--approver", "sec",
                 "--ack-warn", "--password-stdin"]) == 1
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("sec-password\n"))
    assert main(["--home", home, "approve", "--gate", "out", "--ids", "all", "--approver", "sec",
                 "--ack-warn", "--password-stdin"]) == 0
    ap = capsys.readouterr().out.strip().rsplit(" ", 1)[-1]
    assert main(["--home", home, "export", "--approval", ap]) == 0
    assert main(["--home", home, "audit", "verify"]) == 0


def test_ui_argv_keeps_data_inside():
    """화면은 기본으로 이 PC에서만 열리고, 사용 통계를 밖으로 보내지 않는다."""
    from factgate_internal.cli import streamlit_argv
    from factgate_internal.config import PACKAGE_ROOT
    argv = streamlit_argv(Path("/tmp/h"), 8501, "127.0.0.1", True)
    opts = dict(zip(argv[3::2], argv[4::2]))
    assert argv[2] == str(PACKAGE_ROOT / "app.py") and (PACKAGE_ROOT / "app.py").exists()
    assert opts["--browser.gatherUsageStats"] == "false" and opts["--server.address"] == "127.0.0.1"


def test_default_home_is_user_folder(monkeypatch):
    from factgate_internal.config import Settings
    monkeypatch.delenv("FACTGATE_HOME", raising=False)
    assert Settings().home == Path.home() / "factgate-home"


def test_config_lives_in_home_and_survives_reinstall(settings):
    """민감어 사전 등은 작업 폴더로 복사해 쓰므로, 패키지를 다시 설치해도 편집 내용이 남는다."""
    from factgate_internal.config import PACKAGE_ROOT
    settings.ensure_dirs()
    p = settings.sensitive_terms_path
    assert p.parent == settings.home / "config"
    assert p.read_bytes() == (PACKAGE_ROOT / "config" / "sensitive_terms.txt").read_bytes()
    p.write_text("가나은행\n", encoding="utf-8")
    settings.ensure_dirs()
    assert p.read_text(encoding="utf-8") == "가나은행\n"


def test_reset_documents(tmp_path):
    fg = run_demo(tmp_path / "demo", log=lambda *_: None)["factgate"]
    assert fg.findings() and any(fg.s.outbox_dir.iterdir()) and any(fg.s.uploads_dir.iterdir())
    with pytest.raises(PermissionError):
        fg.reset_documents(User("author1", "author"))
    assert fg.store.one("SELECT COUNT(*) AS n FROM documents")["n"] == 6

    n = fg.reset_documents(User("sec1", "security"))
    assert n["documents"] == 6 and n["findings"] == 6 and n["files"] > 0
    for t in fg.RESET_TABLES:
        assert fg.store.one(f"SELECT COUNT(*) AS n FROM {t}")["n"] == 0, t
    for d in (fg.s.uploads_dir, fg.s.outbox_dir, fg.s.inbox_dir):
        assert not any(d.iterdir())
    # 감사 로그는 남고 초기화 기록이 붙으며, 체인도 그대로 맞는다
    assert fg.audit_rows(1)[0]["action"] == "reset_documents"
    assert fg.verify_audit() == []
    # 같은 문서를 다시 올릴 수 있다(중복으로 막히지 않는다)
    assert all(r.status == "ok" for r in fg.ingest([(p.name, p.read_bytes()) for p in SAMPLES], "author1"))


def test_extract_progress(fg, users):
    author, _ = users
    fg.ingest([(p.name, p.read_bytes()) for p in SAMPLES], author.name)
    seen = []
    res = fg.extract(author.name, on_progress=lambda p: seen.append((p.done_blocks, p.total_blocks, p.doc_no)))
    total = seen[0][1]
    assert total > 0 and seen[0] == (0, total, 0)               # 시작 알림
    assert [s[0] for s in seen[1:]] == list(range(1, total + 1))  # 블록마다 하나씩
    assert seen[-1][2] == len(res) == 6


def test_synthesize_progress(fg, users):
    author, _ = users
    fg.ingest([(p.name, p.read_bytes()) for p in SAMPLES], author.name)
    fg.extract(author.name)
    seen = []
    run_id = fg.synthesize(author.name, SynthOptions(seed=3), on_progress=lambda p: seen.append((p.stage, p.done, p.total)))
    synth = [s for s in seen if s[0] == "합성"]
    check = [s for s in seen if s[0] == "점검"]
    assert synth[0][1] == 0 and [s[1] for s in synth] == list(range(synth[0][2] + 1))
    n_out = fg.store.one("SELECT COUNT(*) AS n FROM synth_claims WHERE run_id = ?", run_id)["n"]
    assert check[0] == ("점검", 0, n_out) and check[-1] == ("점검", n_out, n_out)
    assert seen.index(check[0]) > seen.index(synth[-1])   # 합성이 끝난 뒤 점검
