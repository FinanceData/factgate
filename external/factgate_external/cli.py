"""factgate-external 명령. 진행 표시에는 주장 ID와 상태만 찍고, 주장 텍스트·응답 내용은 찍지 않는다(무기록)."""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from . import __version__
from .config import get_collector, settings
from .fulltext import FullTextFetcher
from .runner import estimate, run_collect
from .service import BundleError, dumps, finalize, pack_ttl, parse_json, raw_zip, summarize, validate_outbound

PACKAGE_ROOT = Path(__file__).resolve().parent


def streamlit_argv(port: int, host: str, open_browser: bool) -> list[str]:
    """사용 통계 전송을 끄고, 기본은 이 PC(127.0.0.1)에서만 열리게 한다."""
    return ["streamlit", "run", str(PACKAGE_ROOT / "app.py"),
            "--server.port", str(port), "--server.address", host,
            "--server.headless", "false" if open_browser else "true",
            "--server.fileWatcherType", "none",
            "--server.maxUploadSize", "20",
            "--browser.gatherUsageStats", "false",
            "--runner.magicEnabled", "false",
            "--client.toolbarMode", "minimal",
            "--logger.level", "error",
            "--theme.base", "light"]


def run_ui(port: int, host: str, open_browser: bool) -> int:
    from streamlit.web import cli as stcli

    print(f"FactGate External 화면: http://{'localhost' if host == '127.0.0.1' else host}:{port}")
    print("끄려면 Ctrl+C")
    sys.argv = streamlit_argv(port, host, open_browser)
    return stcli.main()


def _load(path: str, max_claims: int) -> dict:
    bundle = parse_json(Path(path).read_bytes())
    errors = validate_outbound(bundle, max_claims)
    if errors:
        raise BundleError(errors)
    return bundle


def cmd_validate(a) -> int:
    s = settings()
    try:
        b = _load(a.bundle, s.max_claims)
    except BundleError as e:
        print("거부:", *e.errors, sep="\n  ", file=sys.stderr)
        return 1
    info, est = summarize(b), estimate(len(b["claims"]), s.concurrency)
    print(f"통과: {info['bundle_id']} 주장 {info['claims']}개, 언어 {info['lang']}, 모드 {info['mode']}")
    print(f"예상: 약 {est['seconds']}초, 약 ${est['usd']} (수집기 {s.collector})")
    return 0


def cmd_collect(a) -> int:
    s = settings()
    try:
        b = _load(a.bundle, s.max_claims)
    except BundleError as e:
        print("거부:", *e.errors, sep="\n  ", file=sys.stderr)
        return 1
    if s.misconfigured and not a.mock:
        print("FACTGATE_COLLECTOR=liner인데 LINER_API_KEY가 없습니다", file=sys.stderr)
        return 1
    collector = get_collector(force_mock=a.mock, mock_delay_ms=0 if a.mock else None)
    n = len(b["claims"])
    print(f"{b['bundle_id']}: 주장 {n}개, 수집기 {collector.name}, 동시 {a.concurrency or s.concurrency}건", file=sys.stderr)
    done = [0]

    def show(st) -> None:
        if st.status in ("done", "failed"):
            done[0] += 1
            extra = f" {st.error['code']}" if st.error else ""
            print(f"  [{done[0]}/{n}] {st.claim_id} {st.status}{extra}", file=sys.stderr)
        elif st.status == "retrying":
            print(f"  {st.claim_id} 다시 시도 ({st.attempts - 1})", file=sys.stderr)

    cancel = threading.Event()
    try:
        states = run_collect(b["claims"], collector, pack_ttl(b, s.ttl_days),
                             concurrency=a.concurrency or s.concurrency, on_update=show, cancel=cancel,
                             fulltext=None if a.mock or a.no_fulltext or collector.name != "liner" else FullTextFetcher())
    except KeyboardInterrupt:
        cancel.set()
        print("중지했습니다. 파일은 만들지 않았습니다.", file=sys.stderr)
        return 130
    ok = [st for st in states if st.status == "done"]
    failed = [st for st in states if st.status != "done"]
    if not ok:
        print("완료된 주장이 없어 파일을 만들지 않았습니다.", file=sys.stderr)
        return 1
    fp = finalize(b, [st.pack for st in ok], collector.name, collector.api)
    out = Path(a.out)
    out.write_bytes(dumps(fp))
    if a.raw_zip:
        Path(a.raw_zip).write_bytes(raw_zip({st.claim_id: st.raw for st in ok}))
    print(f"{out}  ({fp['bundle_id']}, 팩 {len(ok)}개)")
    if failed:
        print(f"실패 {len(failed)}건: " + ", ".join(f"{st.claim_id}({st.error['code'] if st.error else st.status})" for st in failed),
              file=sys.stderr)
        return 2
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factgate-external", description="FactGate External (망 밖, 인터넷 PC)")
    ap.add_argument("--version", action="version", version=f"factgate-external {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ui", help="화면 열기")
    p.add_argument("--port", type=int, default=8502)
    p.add_argument("--host", default="127.0.0.1", help="다른 PC에서 열려면 0.0.0.0 (권장하지 않음)")
    p.add_argument("--no-browser", action="store_true")

    p = sub.add_parser("validate", help="반출 묶음 검증만")
    p.add_argument("bundle")

    p = sub.add_parser("collect", help="반출 묶음 → 팩트 팩 묶음")
    p.add_argument("bundle")
    p.add_argument("--out", required=True, help="팩트 팩 묶음 파일 (fp-….json)")
    p.add_argument("--mock", action="store_true", help="키가 있어도 모의 수집기 사용")
    p.add_argument("--raw-zip", help="감사용 응답 원본 zip (선택)")
    p.add_argument("--concurrency", type=int, default=0)
    p.add_argument("--no-fulltext", action="store_true", help="근거 지문을 출처 본문으로 바꾸지 않고 라이너 발췌 그대로 둠")

    sub.add_parser("status", help="수집기 모드와 설정")
    a = ap.parse_args(argv)
    if a.cmd == "ui":
        return run_ui(a.port, a.host, not a.no_browser)
    if a.cmd == "validate":
        return cmd_validate(a)
    if a.cmd == "collect":
        return cmd_collect(a)
    s = settings()
    print(f"factgate-external {__version__}  수집기 {s.collector}{' (설정 오류: 키 없음)' if s.misconfigured else ''}"
          f"  묶음 상한 {s.max_claims}  팩 유효기간 {s.ttl_days}일  동시 {s.concurrency}건")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
