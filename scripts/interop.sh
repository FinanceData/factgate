#!/usr/bin/env bash
# 연동 테스트: 내부 도구(파이썬)가 만든 반출 묶음 → 외부 도구(TS) 모의 수집 → 내부 도구 반입·대조.
# 기대값: 가상 보고서 6건의 오류 6개가 모두 "불일치 의심", 감사 로그 검증 통과.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
fg() { factgate-internal --home "$WORK/home" --actor ci "$@"; }

echo "ci-security-pw" | fg user add --name sec --role security --password-stdin >/dev/null
fg ingest "$ROOT"/internal/data/sample_docs/*.txt >/dev/null
fg extract >/dev/null
fg synthesize --seed 7 >/dev/null
AP=$(echo "ci-security-pw" | fg approve --gate out --ids all --approver sec --ack-warn --password-stdin | awk '{print $NF}')
fg export --approval "$AP" >/dev/null
OB=$(ls "$WORK"/home/outbox/ob-*.json)
node "$ROOT/external/scripts/collect-mock.ts" "$OB" "$WORK/fp.json"
fg receive "$WORK/fp.json"
AP_IN=$(echo "ci-security-pw" | fg approve --gate in --ids all --approver sec --ack-warn --password-stdin | awk '{print $NF}')
fg apply --approval "$AP_IN" --report "$WORK/report.md"
fg audit verify
N=$(grep -c "불일치 의심" "$WORK/report.md" || true)
echo "불일치 의심 줄 수: $N"
python3 - "$WORK/home" <<'PY'
import sys
from pathlib import Path
from factgate_internal.config import Settings
from factgate_internal.workflow import FactGate
s = Settings(); s.home = Path(sys.argv[1])
v = [f.verdict for f in FactGate(s, llm=None).findings()]
assert v.count("불일치 의심") == 6 and len(v) == 6, v
print("연동 테스트 통과: 6/6 불일치 의심")
PY
