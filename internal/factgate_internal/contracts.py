"""데이터 계약: 반출 묶음 v1, 팩트 팩 묶음 v1.

두 도구(Internal, External)가 주고받는 파일은 /contracts/schemas의 JSON Schema가 정한다.
이 모듈은 그 스키마로 검증하고, 정규화 JSON의 SHA-256으로 내용 해시를 계산한다.
외부 도구(external/factgate_external/contracts.py)도 같은 규칙을 쓰며, 두 구현이 같은 해시를 내는지는
/contracts/examples/canonical_vectors.json으로 양쪽 테스트에서 확인한다.

정규화 규칙
  - 키 사전순 정렬, 구분자 ',' ':' (공백 없음), 비ASCII 문자는 이스케이프하지 않음, UTF-8
  - 해시 대상에 실수(float)를 두지 않는다. 언어마다 숫자 표기가 달라 해시가 어긋나기 때문이다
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

# 스키마 사본을 패키지에 넣어 설치한다(uv tool install). 원본은 저장소 contracts/schemas, 같은지는 테스트가 확인한다.
_PACKAGED = Path(__file__).resolve().parent
CONTRACTS_DIR = Path(os.environ.get("FACTGATE_CONTRACTS_DIR", _PACKAGED))
SCHEMA_FILES = {
    OUTBOUND_FORMAT: "outbound-bundle.v1.schema.json",
    FACTPACK_FORMAT: "factpack-bundle.v1.schema.json",
}


class ContractError(ValueError):
    """묶음이 계약을 어겼다. errors에 사유 목록이 있다."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# ---------------- 정규화 해시 ----------------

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


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------- 스키마 검증 ----------------

@lru_cache(maxsize=None)
def _validator(fmt: str) -> Draft202012Validator:
    with open(CONTRACTS_DIR / "schemas" / SCHEMA_FILES[fmt], encoding="utf-8") as f:
        return Draft202012Validator(json.load(f))


def _schema_errors(fmt: str, doc: Any) -> list[str]:
    errs = sorted(_validator(fmt).iter_errors(doc), key=lambda e: list(e.absolute_path))
    return [f"스키마: {'/'.join(map(str, e.absolute_path)) or '(최상위)'}: {e.message}" for e in errs]


def outbound_bundle_errors(bundle: Any) -> list[str]:
    """반출 묶음 검증. 빈 목록이면 통과."""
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
    """팩트 팩 묶음 검증(형식·무결성만). 반출 기록과의 대응은 반입 게이트가 본다."""
    errors = _schema_errors(FACTPACK_FORMAT, bundle)
    if errors:
        return errors
    packs = bundle["packs"]
    ids = [p["pack_id"] for p in packs]
    if len(set(ids)) != len(ids):
        errors.append("pack_id 중복")
    if bundle["manifest"]["pack_count"] != len(packs):
        errors.append("manifest.pack_count가 팩 수와 다름")
    if bundle["manifest"]["sha256"] != sha256_hex(packs):
        errors.append("manifest.sha256이 내용과 다름 (변조 또는 손상)")
    return errors


def ensure_valid(errors: list[str]) -> None:
    if errors:
        raise ContractError(errors)


# ---------------- 묶음 만들기 ----------------

def new_bundle_id(prefix: str) -> str:
    return f"{prefix}-{os.urandom(4).hex()}"


def build_outbound_bundle(claims: list[dict], pack_ttl_days: int | None = None) -> dict:
    """claims: [{"claim_id","text","lang","mode"}]. 다른 키가 섞여 있으면 스키마 검증에서 거부된다."""
    bundle: dict[str, Any] = {
        "format": OUTBOUND_FORMAT,
        "bundle_id": new_bundle_id("ob"),
        "created_at": now_iso(),
    }
    if pack_ttl_days:
        bundle["options"] = {"pack_ttl_days": pack_ttl_days}
    bundle["claims"] = claims
    bundle["manifest"] = {"claim_count": len(claims), "sha256": sha256_hex(claims)}
    ensure_valid(outbound_bundle_errors(bundle))
    return bundle


def build_factpack_bundle(packs: list[dict], source_bundle: dict, collector_name: str,
                          collector_api: str = "") -> dict:
    bundle = {
        "format": FACTPACK_FORMAT,
        "bundle_id": new_bundle_id("fp"),
        "source_bundle": {"bundle_id": source_bundle["bundle_id"], "sha256": source_bundle["manifest"]["sha256"]},
        "collector": {"name": collector_name, "api": collector_api},
        "created_at": now_iso(),
        "packs": packs,
        "manifest": {"pack_count": len(packs), "sha256": sha256_hex(packs)},
    }
    ensure_valid(factpack_bundle_errors(bundle))
    return bundle
