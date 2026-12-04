"""데이터 계약 테스트. 외부 도구 테스트(external/tests)와 같은 예시 파일을 쓴다."""
import json
from pathlib import Path

import pytest

from factgate_internal.collector import MockCollector, collect
from factgate_internal.contracts import (
    ContractError, build_outbound_bundle, canonical_json, factpack_bundle_errors, outbound_bundle_errors, sha256_hex,
)
from factgate_internal.gates import export_outbound, export_record, inbound_bundle_check
from factgate_internal.models import OutboundClaim

ROOT = Path(__file__).resolve().parents[2]
EX = ROOT / "contracts" / "examples"
DATA = Path(__file__).resolve().parent.parent / "factgate_internal" / "data"


def load(rel):
    return json.loads((EX / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("v", load("canonical_vectors.json"), ids=lambda v: v["name"])
def test_canonical_vectors(v):
    assert canonical_json(v["input"]) == v["canonical"]
    assert sha256_hex(v["input"]) == v["sha256"]


def test_floats_are_not_hashable():
    with pytest.raises(TypeError):
        canonical_json({"rate": 3.25})


def test_valid_examples_pass():
    assert outbound_bundle_errors(load("valid/outbound_bundle.json")) == []
    assert factpack_bundle_errors(load("valid/factpack_bundle.json")) == []


@pytest.mark.parametrize("item", load("invalid/index.json"), ids=lambda i: i["file"])
def test_invalid_examples_rejected(item):
    doc = load(f"invalid/{item['file']}")
    check = outbound_bundle_errors if item["kind"] == "outbound" else factpack_bundle_errors
    assert check(doc), item["reason"]


def test_builder_rejects_forbidden_field():
    """불변 조건 I1: 허용 필드 밖의 값은 묶음을 만들 때부터 막힌다."""
    with pytest.raises(ContractError):
        build_outbound_bundle([{"claim_id": "c-00000001", "text": "x", "lang": "ko", "mode": "general",
                                "doc_id": "R01"}])


def test_export_drops_internal_fields_and_validates():
    claims = [OutboundClaim("c-00000001", "기준금리는 연 3.25%다.", is_decoy=True, batch_id="batch-1")]
    bundle = export_outbound(claims, {"c-00000001"})
    assert outbound_bundle_errors(bundle) == []
    assert set(bundle["claims"][0]) == {"claim_id", "text", "lang", "mode"}


def test_inbound_bundle_must_answer_a_recorded_export():
    claims = [OutboundClaim("c-00000001", "예금자보호법상 예금보호한도는 1인당 1억원이다.")]
    ob = export_outbound(claims, {"c-00000001"})
    fp = collect(ob, MockCollector(str(DATA / "mock_liner_responses.json")))
    assert factpack_bundle_errors(fp) == []

    errors, known = inbound_bundle_check(fp, [export_record(ob)])
    assert errors == [] and known == {"c-00000001"}

    # source_bundle이 반출 기록에 없어도, 해시가 달라도 묶음을 거부하지 않는다
    errors, known = inbound_bundle_check(fp, [])
    assert errors == [] and known == set()
    other = {"bundle_id": "ob-99999999", "sha256": "1" * 64, "claim_ids": ["c-00000001", "c-00000002"]}
    errors, known = inbound_bundle_check(fp, [other])
    assert errors == [] and known == {"c-00000001", "c-00000002"}
    rec = export_record(ob) | {"sha256": "0" * 64}
    errors, known = inbound_bundle_check(fp, [rec])
    assert errors == [] and known == {"c-00000001"}

    # 팩 내용 변조
    fp["packs"][0]["answer"] = "예금보호 한도는 5천만원이 맞습니다."
    errors, _ = inbound_bundle_check(fp, [export_record(ob)])
    assert any("manifest.sha256" in e for e in errors)


def test_collect_rejects_invalid_outbound_bundle():
    """외부 도구 쪽도 금지 필드가 든 반출 묶음은 처리하지 않는다."""
    with pytest.raises(ContractError):
        collect(load("invalid/outbound_forbidden_doc_id.json"), MockCollector(str(DATA / "mock_liner_responses.json")))


def test_packaged_schemas_match_repo():
    """패키지에 넣는 스키마 사본이 저장소 원본(contracts/schemas)과 같아야 한다."""
    pkg = Path(__file__).resolve().parent.parent / "factgate_internal" / "schemas"
    repo = Path(__file__).resolve().parents[2] / "contracts" / "schemas"
    if not repo.exists():
        pytest.skip("저장소 밖에서 실행")
    for f in repo.glob("*.json"):
        assert (pkg / f.name).read_bytes() == f.read_bytes(), f"{f.name}: cp contracts/schemas/*.json internal/factgate_internal/schemas/"
