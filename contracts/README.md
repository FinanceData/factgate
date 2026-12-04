# contracts — 두 도구 사이의 유일한 인터페이스

FactGate Internal(망 안)과 FactGate External(망 밖)은 코드로 연결되지 않습니다. 망연계로 옮기는 **JSON 파일 두 종류**만 주고받고, 그 형식을 이 폴더가 정합니다.

| 파일 | 방향 | 스키마 |
| --- | --- | --- |
| `outbound_bundle.json` | 망 안 → 망 밖 | [`schemas/outbound-bundle.v1.schema.json`](schemas/outbound-bundle.v1.schema.json) |
| `factpacks.json` | 망 밖 → 망 안 | [`schemas/factpack-bundle.v1.schema.json`](schemas/factpack-bundle.v1.schema.json) |

## 규칙

- **모르는 필드는 거부합니다.** 두 스키마 모두 모든 단계에서 `additionalProperties: false`입니다. 그래서 반출 묶음에 `doc_id`, `original_text`, `is_decoy`, `mapping` 같은 필드는 실수로도 담을 수 없습니다(PRD 불변 조건 I1).
- **ID 접두어**: `ob-`(반출 묶음), `c-`(반출 주장), `fp-`(팩트 팩 묶음), `p-`(팩트 팩) 뒤에 16진수 8자리가 붙습니다. 망 안 원문 주장은 `s-`를 쓰고, 이 ID는 밖으로 나가지 않습니다.
- **내용 해시**: `manifest.sha256`은 `claims` 또는 `packs` 배열을 정규화한 JSON의 SHA-256입니다.
  - 정규화 규칙: 키 사전순 정렬, 공백 없는 구분자, 비ASCII 문자 그대로, UTF-8
  - 해시 대상에는 실수를 두지 않습니다. 정수와 문자열만 씁니다.
- **반출 묶음과 짝 맞추기**: 팩트 팩 묶음의 `source_bundle.sha256`은 원 반출 묶음의 `manifest.sha256`과 같아야 합니다. 망 안에서는 반출 기록과 대조해 다르면 묶음 전체를 거부합니다.
- **버전**: 필드를 하나라도 바꾸면 `format`의 버전(`/v1`)을 올립니다.

## 구현과 테스트

두 도구 모두 파이썬이고, 같은 규칙을 각자 패키지 안에 둡니다(각 도구를 `uv tool install` 하나로 따로 설치할 수 있게).

| 구현 | 쓰는 곳 |
| --- | --- |
| [`internal/factgate_internal/contracts.py`](../internal/factgate_internal/contracts.py) | FactGate Internal (반출 묶음 만들기, 팩트 팩 묶음 받기) |
| [`external/factgate_external/contracts.py`](../external/factgate_external/contracts.py) | FactGate External (반출 묶음 받기, 팩트 팩 묶음 만들기) |

스키마는 이 폴더의 `schemas/`가 원본이고, 두 패키지 안의 `schemas/`는 사본입니다. 테스트가 사본이 원본과 같은지 확인합니다. 스키마를 바꾸면 두 사본에도 복사하세요.

두 구현은 [`examples/`](examples/)의 같은 파일로 테스트합니다.

- `canonical_vectors.json`: 입력 → 정규화 문자열 → SHA-256. 두 구현이 같은 값을 내야 합니다.
- `valid/`: 통과해야 하는 반출 묶음·팩트 팩 묶음 (서로 짝이 맞음)
- `invalid/`: 거부돼야 하는 묶음과 그 이유 (`index.json`)

```bash
pip install -e "internal[dev]" -e "external[dev]"
pytest -q internal external
# 스키마를 바꾼 뒤 예시 다시 만들기 (내부 도구 구현이 기준값)
python contracts/tools/make_examples.py
cp contracts/schemas/*.json internal/factgate_internal/schemas/
cp contracts/schemas/*.json external/factgate_external/schemas/
```
