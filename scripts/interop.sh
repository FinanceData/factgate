#!/usr/bin/env bash
# 연동 테스트: 내부 도구(파이썬)가 만든 반출 묶음 → 외부 도구(TS) 모의 수집 → 내부 도구 반입·대조.
# 기대값: 가상 보고서 6건의 오류 6개가 모두 "불일치 의심", 감사 로그 검증 통과.
# factgate-internal 명령이 PATH에 있어야 한다 (pip install -e internal 또는 uv tool install ./internal).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fg() { factgate-internal --home "$WORK/home" --actor ci "$@"; }

echo "ci-security-pw" | fg user add --name sec --role security --password-stdin >/dev/null
fg ingest "$ROOT"/internal/factgate_internal/data/sample_docs/*.txt >/dev/null
fg extract >/dev/null
fg synthesize --seed 7 >/dev/null
AP=$(echo "ci-security-pw" | fg approve --gate out --ids all --approver sec --ack-warn --password-stdin | awk '{print $NF}')
fg export --approval "$AP" >/dev/null
OB=$(ls "$WORK"/home/outbox/ob-*.json)
node "$ROOT/external/scripts/collect-mock.ts" "$OB" "$WORK/fp.json"
fg receive "$WORK/fp.json"
AP_IN=$(echo "ci-security-pw" | fg approve --gate in --ids all --approver sec --ack-warn --password-stdin | awk '{print $NF}')
OUT=$(fg apply --approval "$AP_IN" --report "$WORK/report.md")
echo "$OUT"
fg audit verify
# 저장소 코드를 import하지 않고, 설치된 명령의 출력만으로 확인한다 (uv tool install로 설치한 경우에도 동작)
echo "$OUT" | grep -q "'불일치 의심': 6, '확인 불가': 0, '일치': 0" || { echo "기대값과 다름" >&2; exit 1; }
echo "연동 테스트 통과: 6/6 불일치 의심"
