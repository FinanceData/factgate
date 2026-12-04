"""묶음 단위 처리: 반출 묶음 검증 (EX-1), 팩트 팩 묶음 만들기 (EX-5), 응답 원본 zip.

무상태(I3): 어떤 함수도 파일·DB·로그에 쓰지 않는다. 결과는 호출한 쪽(화면·CLI)이 사용자에게 바로 넘긴다.
"""
from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from .contracts import FACTPACK_FORMAT, factpack_bundle_errors, new_id, now_iso, outbound_bundle_errors, sha256_hex


class BundleError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def parse_json(data: bytes | str) -> Any:
    try:
        return json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise BundleError(["JSON 파일이 아닙니다"]) from None


def validate_outbound(bundle: Any, max_claims: int) -> list[str]:
    errors = outbound_bundle_errors(bundle)
    n = len(bundle.get("claims", [])) if isinstance(bundle, dict) and isinstance(bundle.get("claims"), list) else 0
    if not errors and n > max_claims:
        errors.append(f"주장 {n}개: 묶음 상한({max_claims})을 넘습니다 (FACTGATE_MAX_CLAIMS)")
    return errors


def pack_ttl(bundle: dict, default: int) -> int:
    """반출 묶음의 options.pack_ttl_days가 있으면 그 값이 우선."""
    return int((bundle.get("options") or {}).get("pack_ttl_days") or default)


def summarize(bundle: dict) -> dict:
    claims = bundle["claims"]
    count = lambda k: {v: sum(1 for c in claims if c.get(k) == v) for v in sorted({c.get(k) for c in claims})}
    return {"bundle_id": bundle["bundle_id"], "claims": len(claims), "lang": count("lang"), "mode": count("mode")}


def finalize(source: dict, packs: list[dict], collector_name: str, collector_api: str) -> dict:
    """완료된 팩을 모아 정규화 해시를 붙인 팩트 팩 묶음 v1을 만든다. 계약 검증을 통과한 것만 돌려준다."""
    bundle = {
        "format": FACTPACK_FORMAT,
        "bundle_id": new_id("fp"),
        "source_bundle": {"bundle_id": source["bundle_id"], "sha256": source["manifest"]["sha256"]},
        "collector": {"name": collector_name, "api": collector_api},
        "created_at": now_iso(),
        "packs": packs,
        "manifest": {"pack_count": len(packs), "sha256": ""},
    }
    try:
        bundle["manifest"]["sha256"] = sha256_hex(packs)
    except TypeError:
        raise BundleError(["팩에 해시할 수 없는 값(실수 등)이 있습니다"]) from None
    errors = factpack_bundle_errors(bundle)
    if errors:
        raise BundleError(errors)
    return bundle


def dumps(bundle: dict) -> bytes:
    return (json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def raw_zip(raws: dict[str, Any]) -> bytes:
    """감사용 응답 원본 묶음(claim_id.json). 망 안으로 들일 필요는 없다. 메모리에서만 만든다."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for cid, data in raws.items():
            z.writestr(f"{cid}.json", json.dumps(data, ensure_ascii=False, indent=2))
    return buf.getvalue()
