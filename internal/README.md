# FactGate Internal — 망 안 도구

로컬 LLM으로 **합성 주장**을 만들고, 반출·반입 게이트와 내부 적용을 맡는 도구입니다. 외부 네트워크 없이 동작하도록 만듭니다. 요구사항은 [PRD §4](../docs/PRD.md#4-내부-도구--factgate-internal)에 있습니다.

> 현재 상태: `factpack-mvp` 프로토타입을 이식하고 [데이터 계약](../contracts/)을 붙인 단계(M0)입니다. HWP·DOCX·PDF 수집, SQLite 저장소, 감사 로그, 승인 기록은 M1에서 만듭니다.

## 빠른 시작

```bash
pip install -e "internal[dev]"
factgate-internal demo                   # 샘플 6건 → 반출 → 모의 수집 → 반입 → 대조 (work/internal/report.md)
streamlit run internal/app.py            # 4단계 승인 화면
pytest -q internal                       # 테스트
```

API 키와 로컬 LLM이 없어도 데모 모드로 끝까지 돌아갑니다. 데모 모드는 규칙 기반 처리와 모의 라이너 응답을 씁니다. 데모 결과는 가상 보고서 6건에 넣어 둔 오류 6개가 모두 "불일치 의심"으로 나오는 것입니다.

## 단계별 명령

```bash
# 망 안: 주장 추출 → 합성(일반화·미끼) → 반출 게이트 → outbound_bundle.json
factgate-internal outbound --docs internal/data/sample_docs --work work [--decoy-ratio 1 --perturb --approve-warn]
# 망 밖: 근거 수집 → factpacks.json  (FactGate External이 나오기 전까지 쓰는 파이썬 참조 구현)
LINER_API_KEY=... factgate-internal collect --bundle work/outbound/outbound_bundle.json --out work/external [--mock]
# 망 안: 반입 게이트 → 대응표로 재연결 → 대조 판정 → report.md
factgate-internal inbound --packs work/external/factpacks.json --work work
```

| 산출물 | 위치 | 밖으로 나가는가 |
| --- | --- | --- |
| `work/outbound/outbound_bundle.json` | 반출 묶음 (계약 v1) | 예 (승인 후) |
| `work/internal/exports.json` | 반출 기록 (묶음 ID, 해시, claim_id). 반입 때 대조 | 아니오 |
| `work/internal/mapping.json`, `decoys.json`, `claims.json` | 대응표, 미끼 목록, 원문 주장 | 아니오 |
| `work/internal/findings.json`, `report.md` | 판정 결과 | 아니오 |

## 로컬 LLM 연결

OpenAI 호환 엔드포인트면 됩니다(Ollama, vLLM, LM Studio, MLX 서버).

```bash
export FACTGATE_LLM_URL=http://localhost:11434/v1
export FACTGATE_LLM_MODEL=qwen2.5:14b
```

연결하면 주장 추출, 일반 주장화(L3), 재식별 레드팀, 근거 대조 판정을 LLM이 맡습니다. 프로토타입의 `FACTPACK_LLM_*` 이름도 읽습니다.

## 구성

```
factgate_internal/
  contracts.py   계약 스키마 검증, 정규화 해시, 묶음 생성
  models.py      Claim(s-), OutboundClaim(c-), MappingRow, FactPack(p-)
  llm.py         로컬 LLM 어댑터 (없으면 None → 규칙 기반)
  extract.py     주장 추출·분류 (외부 검증 가능 / 내부 고유)
  synthesize.py  일반화 사다리, 수치 교란, 미끼 혼합
  gates.py       반출 게이트 · 반출 기록 · 반입 게이트(묶음 단위 + 팩 단위)
  collector.py   [망 밖 참조 구현] LinerCollector / MockCollector → 팩트 팩 묶음
  apply.py       대응표로 원문 재연결, 대조 판정, 보고서
  pipeline.py    CLI (factgate-internal)
app.py           Streamlit 4단계 화면
config/          sensitive_terms.txt(민감어 사전), decoys.txt(미끼)
data/            가상 금융 보고서 6건, 모의 라이너 응답, 테스트 세트(T1~T6)
```

## 운영 전 확인할 것

- `config/sensitive_terms.txt`에 회사·거래처·프로젝트명을 채우세요.
- `gates.py`의 출처 도메인 허용 목록을 기관 정책에 맞추세요.
- 모의 응답(`data/mock_liner_responses.json`)은 2026-12-04 기준 공개 자료를 요약한 것이며, 실제 라이너 응답과 다를 수 있습니다.
