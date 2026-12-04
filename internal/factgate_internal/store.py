"""SQLite 저장소. 망 안 전용이며, 이 DB의 내용을 반출하는 코드 경로는 없다.

반출 묶음 파일은 gates.export_outbound가 계약 스키마로 허용 필드만 골라 만든다.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY,
  filename TEXT NOT NULL,
  fmt TEXT NOT NULL,
  sha256 TEXT NOT NULL UNIQUE,
  uploaded_by TEXT NOT NULL,
  uploaded_at TEXT NOT NULL,
  n_text_blocks INTEGER NOT NULL,
  n_table_blocks INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS blocks (
  doc_id TEXT NOT NULL REFERENCES documents(doc_id),
  idx INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('text', 'table')),
  location TEXT NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (doc_id, idx)
);
CREATE TABLE IF NOT EXISTS claims (
  claim_id TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL REFERENCES documents(doc_id),
  location TEXT NOT NULL,
  text TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('external', 'internal')),
  reason TEXT NOT NULL,
  method TEXT NOT NULL,
  edited_by TEXT
);
CREATE TABLE IF NOT EXISTS synth_runs (
  run_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  actor TEXT NOT NULL,
  options TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS synth_claims (
  out_claim_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES synth_runs(run_id),
  text TEXT NOT NULL,
  lang TEXT NOT NULL,
  mode TEXT NOT NULL,
  is_decoy INTEGER NOT NULL,
  level INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS mapping (
  out_claim_id TEXT PRIMARY KEY REFERENCES synth_claims(out_claim_id),
  source_claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  doc_id TEXT NOT NULL,
  original_text TEXT NOT NULL,
  generalized_text TEXT NOT NULL,
  level INTEGER NOT NULL,
  changes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gate_results (
  target_id TEXT NOT NULL,
  gate TEXT NOT NULL CHECK (gate IN ('out', 'out_batch', 'in', 'in_bundle')),
  status TEXT NOT NULL CHECK (status IN ('pass', 'warn', 'block')),
  blocks TEXT NOT NULL,
  warns TEXT NOT NULL,
  detail TEXT NOT NULL,
  checked_at TEXT NOT NULL,
  PRIMARY KEY (target_id, gate)
);
CREATE TABLE IF NOT EXISTS approvals (
  approval_id TEXT PRIMARY KEY,
  gate TEXT NOT NULL CHECK (gate IN ('out', 'in')),
  target_ids TEXT NOT NULL,
  approver TEXT NOT NULL,
  decided_at TEXT NOT NULL,
  note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bundles (
  bundle_id TEXT PRIMARY KEY,
  direction TEXT NOT NULL CHECK (direction IN ('out', 'in')),
  sha256 TEXT NOT NULL,
  file_path TEXT NOT NULL,
  approval_id TEXT REFERENCES approvals(approval_id),
  source_bundle_id TEXT,
  claim_ids TEXT NOT NULL,
  created_at TEXT NOT NULL,
  send_after TEXT
);
CREATE TABLE IF NOT EXISTS factpacks (
  pack_id TEXT PRIMARY KEY,
  bundle_id TEXT NOT NULL REFERENCES bundles(bundle_id),
  claim_id TEXT NOT NULL,
  json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS findings (
  pack_id TEXT PRIMARY KEY REFERENCES factpacks(pack_id),
  source_claim_id TEXT NOT NULL,
  verdict TEXT NOT NULL,
  json TEXT NOT NULL,
  applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
  seq INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  payload TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False)


def loads(s: str | None) -> Any:
    return json.loads(s) if s else None


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """한 업무 단위를 원자적으로 기록한다(감사 로그 포함)."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    def all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def close(self) -> None:
        self.conn.close()
