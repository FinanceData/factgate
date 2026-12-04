"""해시 체인 감사 로그 (불변 조건 I6).

각 행의 hash = SHA-256(prev_hash + 정규화({seq, ts, actor, action, payload_sha256})).
행 하나라도 바뀌거나 빠지면 verify()가 그 위치를 알려준다.
DB 트리거가 UPDATE·DELETE를 막지만, 파일을 직접 고치는 경우까지 잡으려고 체인을 둔다.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .contracts import now_iso

GENESIS = "0" * 64


def canonical_json(obj: Any) -> str:
    """감사 로그는 망 안에서 파이썬만 읽으므로 계약 해시와 달리 실수(설정값 등)도 허용한다."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _row_hash(prev_hash: str, seq: int, ts: str, actor: str, action: str, payload_sha256: str) -> str:
    body = canonical_json({"seq": seq, "ts": ts, "actor": actor, "action": action, "payload_sha256": payload_sha256})
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


def append(conn: sqlite3.Connection, actor: str, action: str, payload: dict[str, Any]) -> int:
    """트랜잭션 안에서 부른다. payload에는 ID·건수·해시만 넣고 원문은 넣지 않는다."""
    last = conn.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (last["seq"] + 1, last["hash"]) if last else (1, GENESIS)
    ts = now_iso()
    body = canonical_json(payload)
    payload_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    h = _row_hash(prev, seq, ts, actor, action, payload_sha)
    conn.execute("INSERT INTO audit_log (seq, ts, actor, action, payload, payload_sha256, prev_hash, hash) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (seq, ts, actor, action, body, payload_sha, prev, h))
    return seq


def verify(conn: sqlite3.Connection) -> list[str]:
    """빈 목록이면 체인이 온전하다."""
    problems = []
    prev, expected_seq = GENESIS, 1
    for r in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        if r["seq"] != expected_seq:
            problems.append(f"seq {expected_seq} 누락 (다음 행 seq {r['seq']})")
            expected_seq = r["seq"]
        if hashlib.sha256(r["payload"].encode("utf-8")).hexdigest() != r["payload_sha256"]:
            problems.append(f"seq {r['seq']}: 내용(payload)이 바뀜")
        if r["prev_hash"] != prev:
            problems.append(f"seq {r['seq']}: 이전 행과 연결이 끊김")
        if _row_hash(r["prev_hash"], r["seq"], r["ts"], r["actor"], r["action"], r["payload_sha256"]) != r["hash"]:
            problems.append(f"seq {r['seq']}: 행 해시 불일치")
        prev, expected_seq = r["hash"], expected_seq + 1
    return problems
