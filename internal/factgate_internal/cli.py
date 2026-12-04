"""factgate-internal 명령줄 도구.

    factgate-internal ui                                       화면 열기 (브라우저, 처음이면 계정 만들기부터)
    factgate-internal user add --name kim --role security     사용자 추가 (비밀번호 입력)
    factgate-internal ingest 문서.hwpx 보고서.pdf              ① 문서 수집
    factgate-internal extract                                  ① 주장 추출·분류
    factgate-internal claims                                   ① 주장 목록
    factgate-internal synthesize [--perturb --rangeize --decompose]   ② 합성 + 반출 게이트 점검
    factgate-internal review                                   ② 점검 결과 보기
    factgate-internal approve --gate out --ids all --approver kim [--ack-warn]   ③ 반출 승인
    factgate-internal export --approval ap-xxxx                ③ 반출 묶음 만들기 (outbox/)
    factgate-internal collect --bundle outbox/ob-x.json --out . [--mock]   ④ [망 밖 참조 구현]
    factgate-internal receive inbox/fp-x.json                  ⑤ 반입 게이트 점검
    factgate-internal approve --gate in --ids all --approver kim [--ack-warn]    ⑤ 반입 승인
    factgate-internal apply --approval ap-yyyy [--report report.md]   ⑥ 내부 적용
    factgate-internal audit verify | audit show                감사 로그
    factgate-internal status                                   로컬 LLM·저장소 상태
    factgate-internal demo                                     샘플 6건으로 전 과정 (모의 수집)

공통 옵션 --home(기본 FACTGATE_HOME 또는 ~/factgate-home), --actor(기본 사용자 계정 이름).
승인 명령은 승인자 비밀번호를 묻는다. 자동화에는 --password-stdin을 쓴다.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from .collector import LinerCollector, MockCollector, collect
from .config import PACKAGE_ROOT, Settings
from .contracts import ContractError
from .llm import LLMConfigError
from .store import loads
from .synthesize import SynthOptions
from .users import AuthError, add_user, authenticate
from .workflow import FactGate, WorkflowError

DATA = PACKAGE_ROOT / "data"
MOCK_RESPONSES = DATA / "mock_liner_responses.json"


def _settings(home: str | None) -> Settings:
    s = Settings()
    if home:
        s.home = Path(home)
    return s


def _password(args, prompt: str = "비밀번호: ") -> str:
    if getattr(args, "password_stdin", False):
        return sys.stdin.readline().rstrip("\n")
    return getpass.getpass(prompt)


def _print_json(o) -> None:
    print(json.dumps(o, ensure_ascii=False, indent=2))


def run_demo(home: Path, log=print, seed: int = 7) -> dict:
    """샘플 6건으로 수집 → 합성 → 승인 → 반출 → 모의 수집 → 반입 → 승인 → 적용까지 실행한다."""
    s = Settings()
    s.home = Path(home)
    s.ensure_dirs()
    author = add_user(s.users_path, "demo-author", "author", "demo-password")
    sec = add_user(s.users_path, "demo-security", "security", "demo-password")
    fg = FactGate(s)
    files = [(p.name, p.read_bytes()) for p in sorted((DATA / "sample_docs").glob("*.txt"))]
    rep = fg.ingest(files, author.name)
    log(f"① 문서 {sum(r.status == 'ok' for r in rep)}건 수집")
    ex = fg.extract(author.name)
    log(f"① 주장 {sum(v['claims'] for v in ex.values())}개, 외부 검증 가능 {sum(v['external'] for v in ex.values())}개")
    run_id = fg.synthesize(author.name, SynthOptions(decoy_ratio=s.decoy_ratio, seed=seed))
    batch = fg.store.one("SELECT detail FROM gate_results WHERE target_id = ? AND gate = 'out_batch'", run_id)
    b = loads(batch["detail"])
    log(f"② 합성 {b['real']}개 + 미끼 {b['decoys']}개 ({run_id})")
    ap_out = fg.approve("out", "all", sec, ack_warn=True, note="데모: warn 사유 확인")
    bundles = fg.export(ap_out, sec.name)
    log(f"③ 반출 승인 {ap_out} → 반출 묶음 {len(bundles)}개")
    mock = MockCollector(str(MOCK_RESPONSES))
    for info in bundles:
        fp_bundle = collect(json.loads(Path(info["path"]).read_text(encoding="utf-8")), mock)
        log(f"④ [망 밖·모의] {info['bundle_id']} → {fp_bundle['bundle_id']} 팩 {len(fp_bundle['packs'])}개")
        r = fg.receive(fp_bundle, sec.name)
        log(f"⑤ 반입 점검 {r['checks']}")
    ap_in = fg.approve("in", "all", sec, ack_warn=True, note="데모: warn 사유 확인")
    findings = fg.apply(ap_in, author.name)
    counts = {v: sum(f.verdict == v for f in findings) for v in ("불일치 의심", "확인 불가", "일치")}
    log(f"⑥ 반입 승인 {ap_in} → 판정 {counts}")
    report = s.home / "report.md"
    report.write_text(fg.report(), encoding="utf-8")
    problems = fg.verify_audit()
    log(f"감사 로그 {len(fg.audit_rows(10_000))}줄, 검증 {'통과' if not problems else problems}")
    log(f"보고서: {report}")
    return {"findings": findings, "bundles": bundles, "report": report, "factgate": fg}


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("factgate-internal")
    except Exception:
        return "dev"


def streamlit_argv(home: Path, port: int, host: str, open_browser: bool) -> list[str]:
    """망 안에서 쓰므로 사용 통계 전송을 끄고, 기본은 이 PC(127.0.0.1)에서만 열리게 한다."""
    return ["streamlit", "run", str(PACKAGE_ROOT / "app.py"),
            "--server.port", str(port), "--server.address", host,
            "--server.headless", "false" if open_browser else "true",
            "--server.fileWatcherType", "none",
            "--browser.gatherUsageStats", "false",
            "--runner.magicEnabled", "false",
            "--client.toolbarMode", "minimal",
            "--theme.base", "light"]


def run_ui(home: Path, port: int, host: str, open_browser: bool) -> int:
    from streamlit.web import cli as stcli

    home = Path(home).expanduser().resolve()
    os.environ["FACTGATE_HOME"] = str(home)
    print(f"FactGate Internal 화면: http://{'localhost' if host == '127.0.0.1' else host}:{port}  (작업 폴더 {home})")
    print("끄려면 Ctrl+C")
    sys.argv = streamlit_argv(home, port, host, open_browser)
    return stcli.main()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factgate-internal", description="FactGate Internal (망 안)")
    ap.add_argument("--home", help="작업 폴더 (기본 FACTGATE_HOME 또는 ~/factgate-home)")
    ap.add_argument("--actor", default=os.environ.get("USER") or os.environ.get("USERNAME") or "unknown",
                    help="감사 로그에 남길 작업자 이름")
    ap.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ui = sub.add_parser("ui", help="화면 열기 (Streamlit)")
    ui.add_argument("--port", type=int, default=8501)
    ui.add_argument("--host", default="127.0.0.1", help="다른 PC에서 접속하게 하려면 0.0.0.0 (망 안에서만)")
    ui.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")

    u = sub.add_parser("user", help="사용자 관리")
    usub = u.add_subparsers(dest="ucmd", required=True)
    ua = usub.add_parser("add")
    ua.add_argument("--name", required=True)
    ua.add_argument("--role", required=True, choices=["author", "security"])
    ua.add_argument("--password-stdin", action="store_true")

    i = sub.add_parser("ingest", help="① 문서 수집")
    i.add_argument("files", nargs="+")
    e = sub.add_parser("extract", help="① 주장 추출")
    e.add_argument("--doc", action="append")
    sub.add_parser("claims", help="① 주장 목록")

    sy = sub.add_parser("synthesize", help="② 합성 + 반출 게이트 점검")
    sy.add_argument("--decoy-ratio", type=float)
    sy.add_argument("--perturb", action="store_true", help="검증할 수치를 일부러 틀리게")
    sy.add_argument("--rangeize", action="store_true", help="건수·인원 수치를 범위로")
    sy.add_argument("--decompose", action="store_true", help="L4 질의 분해 (LLM 필요)")
    sy.add_argument("--mode", choices=["general", "scholar"], default="general")
    sy.add_argument("--seed", type=int)
    rv = sub.add_parser("review", help="② 점검 결과")
    rv.add_argument("--run")

    a = sub.add_parser("approve", help="승인 (보안 담당자)")
    a.add_argument("--gate", required=True, choices=["out", "in"])
    a.add_argument("--ids", required=True, help="'all' 또는 쉼표로 구분한 ID")
    a.add_argument("--approver", required=True)
    a.add_argument("--ack-warn", action="store_true", help="warn 항목의 사유를 확인했음")
    a.add_argument("--note", default="")
    a.add_argument("--password-stdin", action="store_true")

    x = sub.add_parser("export", help="③ 반출 묶음 만들기")
    x.add_argument("--approval", required=True)

    c = sub.add_parser("collect", help="④ [망 밖 참조 구현] 근거 수집")
    c.add_argument("--bundle", required=True)
    c.add_argument("--out", default=".")
    c.add_argument("--mock", action="store_true")

    r = sub.add_parser("receive", help="⑤ 팩트 팩 묶음 반입 점검")
    r.add_argument("file")
    ay = sub.add_parser("apply", help="⑥ 내부 적용")
    ay.add_argument("--approval", required=True)
    ay.add_argument("--report")

    au = sub.add_parser("audit", help="감사 로그")
    au.add_argument("action", choices=["verify", "show"])
    au.add_argument("--limit", type=int, default=50)
    sub.add_parser("status", help="상태")
    d = sub.add_parser("demo", help="샘플 6건으로 전 과정 실행")
    d.add_argument("--seed", type=int, default=7)

    args = ap.parse_args(argv)
    s = _settings(args.home)
    try:
        if args.cmd == "ui":
            return run_ui(s.home, args.port, args.host, not args.no_browser)
        if args.cmd == "demo":
            run_demo(s.home if args.home else Path.home() / "factgate-demo", seed=args.seed)
            return 0
        if args.cmd == "collect":  # 망 밖 단계: 저장소를 열지 않는다
            bundle = json.loads(Path(args.bundle).read_text(encoding="utf-8"))
            col = MockCollector(str(MOCK_RESPONSES)) if args.mock else LinerCollector()
            fp = collect(bundle, col)
            out = Path(args.out) / f"{fp['bundle_id']}.json"
            out.write_text(json.dumps(fp, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"팩트 팩 {len(fp['packs'])}개 → {out}")
            return 0
        if args.cmd == "user":
            pw = _password(args, "새 비밀번호(8자 이상): ")
            if not args.password_stdin and pw != getpass.getpass("한 번 더: "):
                print("비밀번호가 서로 다릅니다", file=sys.stderr)
                return 2
            s.ensure_dirs()
            user = add_user(s.users_path, args.name, args.role, pw)
            print(f"사용자 추가: {user.name} ({user.role})")
            return 0

        fg = FactGate(s)
        if args.cmd == "ingest":
            files = [(Path(f).name, Path(f).read_bytes()) for f in args.files]
            for rep in fg.ingest(files, args.actor):
                print(f"[{rep.status}] {rep.filename} {rep.doc_id or ''} {rep.message} "
                      f"(본문 {rep.text_blocks}, 표 {rep.table_blocks})")
        elif args.cmd == "extract":
            _print_json(fg.extract(args.actor, args.doc))
        elif args.cmd == "claims":
            for row in fg.store.all("SELECT c.claim_id, d.filename, c.location, c.kind, c.method, c.text "
                                    "FROM claims c JOIN documents d USING (doc_id) ORDER BY c.rowid"):
                print(f"{row['claim_id']}  {row['kind']:8} {row['method']:4} {row['filename']}:{row['location']}  {row['text']}")
        elif args.cmd == "synthesize":
            opts = SynthOptions(decoy_ratio=args.decoy_ratio if args.decoy_ratio is not None else s.decoy_ratio,
                                perturb=args.perturb, rangeize=args.rangeize, decompose=args.decompose,
                                mode=args.mode, seed=args.seed)
            run_id = fg.synthesize(args.actor, opts)
            print(f"합성 완료: {run_id}  (factgate-internal review --run {run_id})")
        elif args.cmd == "review":
            q = ("SELECT s.out_claim_id, s.is_decoy, s.text, g.status, g.blocks, g.warns FROM synth_claims s "
                 "JOIN gate_results g ON g.target_id = s.out_claim_id AND g.gate = 'out'")
            rows = fg.store.all(q + " WHERE s.run_id = ?", args.run) if args.run else fg.store.all(q)
            for row in rows:
                why = "; ".join(loads(row["blocks"]) + loads(row["warns"])) or "-"
                print(f"{row['out_claim_id']}  {row['status']:5} {'미끼' if row['is_decoy'] else '    '}  {row['text']}  [{why}]")
        elif args.cmd == "approve":
            user = authenticate(s.users_path, args.approver, _password(args))
            ids = "all" if args.ids == "all" else [t.strip() for t in args.ids.split(",") if t.strip()]
            print(f"승인: {fg.approve(args.gate, ids, user, args.ack_warn, args.note)}")
        elif args.cmd == "export":
            for b in fg.export(args.approval, args.actor):
                print(f"{b['path']}  주장 {b['claims']}개  반출 권장 시각 {b['send_after']}")
        elif args.cmd == "receive":
            _print_json(fg.receive(json.loads(Path(args.file).read_text(encoding="utf-8")), args.actor))
        elif args.cmd == "apply":
            findings = fg.apply(args.approval, args.actor)
            print({v: sum(f.verdict == v for f in findings) for v in ("불일치 의심", "확인 불가", "일치")})
            if args.report:
                Path(args.report).write_text(fg.report(), encoding="utf-8")
                print(f"보고서: {args.report}")
        elif args.cmd == "audit":
            if args.action == "verify":
                problems = fg.verify_audit()
                print("감사 로그 검증 통과" if not problems else "\n".join(problems))
                return 0 if not problems else 1
            for row in fg.audit_rows(args.limit):
                print(f"{row['seq']:>5} {row['ts']} {row['actor']:14} {row['action']:16} {row['payload']}")
        elif args.cmd == "status":
            counts = {t: fg.store.one(f"SELECT COUNT(*) n FROM {t}")["n"]
                      for t in ("documents", "claims", "synth_claims", "approvals", "bundles", "factpacks", "findings")}
            _print_json({"home": str(s.home), "llm": fg.llm.status() if fg.llm else "없음 (규칙 기반)", "counts": counts})
        return 0
    except (WorkflowError, ContractError, AuthError, PermissionError, LLMConfigError, ValueError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
