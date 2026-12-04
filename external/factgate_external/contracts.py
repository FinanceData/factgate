"""데이터 계약: 반출 묶음 v1(받는 쪽), 팩트 팩 묶음 v1(만드는 쪽).

스키마는 저장소 contracts/schemas의 사본을 패키지에 넣어 설치한다(테스트가 원본과 같은지 확인).
정규화 해시 규칙은 내부 도구(factgate_internal.contracts)와 같다.
  - 키 사전순 정렬, 구분자 ',' ':' (공백 없음), 비ASCII 문자는 이스케이프하지 않음, UTF-8
  - 해시 대상에 실수(float)를 두지 않는다
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

OUTBOUND_FORMAT = "factgate-outbound/v1"
FACTPACK_FORMAT = "factgate-factpack/v1"
SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
SCHEMA_FILES = {
    OUTBOUND_FORMAT: "outbound-bundle.v1.schema.json",
    FACTPACK_FORMAT: "factpack-bundle.v1.schema.json",
}


def _reject_floats(o: Any) -> None:
    if isinstance(o, float):
        raise TypeError(f"해시 대상에 실수는 둘 수 없습니다: {o!r}")
    if isinstance(o, dict):
        for v in o.values():
            _reject_floats(v)
    elif isinstance(o, list):
        for v in o:
            _reject_floats(v)


def canonical_json(obj: Any) -> str:
    _reject_floats(obj)
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """계약의 ID 패턴: prefix-8자리 16진수."""
    return f"{prefix}-{os.urandom(4).hex()}"


@lru_cache(maxsize=None)
def _validator(fmt: str) -> Draft202012Validator:
    with open(SCHEMA_DIR / SCHEMA_FILES[fmt], encoding="utf-8") as f:
        return Draft202012Validator(json.load(f))


def _schema_errors(fmt: str, doc: Any) -> list[str]:
    errs = sorted(_validator(fmt).iter_errors(doc), key=lambda e: list(map(str, e.absolute_path)))
    return [f"스키마: {'/'.join(map(str, e.absolute_path)) or '(최상위)'}: {e.message}" for e in errs]


def outbound_bundle_errors(bundle: Any) -> list[str]:
    """반출 묶음 검증. 허용 외 필드(doc_id, is_decoy 등)나 내용 해시가 다르면 거부한다. 빈 목록이면 통과."""
    errors = _schema_errors(OUTBOUND_FORMAT, bundle)
    if errors:
        return errors
    claims = bundle["claims"]
    ids = [c["claim_id"] for c in claims]
    if len(set(ids)) != len(ids):
        errors.append("claim_id 중복")
    if bundle["manifest"]["claim_count"] != len(claims):
        errors.append("manifest.claim_count가 주장 수와 다름")
    if bundle["manifest"]["sha256"] != sha256_hex(claims):
        errors.append("manifest.sha256이 내용과 다름 (변조 또는 손상)")
    return errors


def factpack_bundle_errors(bundle: Any) -> list[str]:
    errors = _schema_errors(FACTPACK_FORMAT, bundle)
    if errors:
        return errors
    packs = bundle["packs"]
    ids = [p["pack_id"] for p in packs]
    if len(set(ids)) != len(ids):
        errors.append("pack_id 중복")
    if bundle["manifest"]["pack_count"] != len(packs):
        errors.append("manifest.pack_count가 팩 수와 다름")
    try:
        if bundle["manifest"]["sha256"] != sha256_hex(packs):
            errors.append("manifest.sha256이 내용과 다름 (변조 또는 손상)")
    except TypeError:
        errors.append("팩에 해시할 수 없는 값(실수 등)이 있습니다")
    return errors
