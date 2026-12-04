# FactGate Internal — 망 안 도구

로컬 LLM으로 **합성 주장**을 만들고, 반출·반입 게이트와 승인, 내부 적용을 맡는 도구입니다. 외부 네트워크 없이 동작합니다. 요구사항은 [PRD §4](../docs/PRD.md#4-내부-도구--factgate-internal)에 있습니다.

> 현재 상태: **M1 완료**. 문서 수집(TXT·MD·DOCX·PDF·XLSX·HWPX·HWP), SQLite 저장소, 해시 체인 감사 로그, 역할별 승인, 로컬 LLM 연결(폴백 포함), 묶음 분할 반출까지 만들었습니다. 반입 게이트·대조 판정은 프로토타입 수준으로 함께 붙어 있고, 벡터 DB(Chroma) 적재는 M3에서 합니다.

## 빠른 시작

```bash
pip install -e "internal[dev]"
factgate-internal demo                   # 샘플 6건 → 합성 → 승인 → 반출 → 모의 수집 → 반입 → 승인 → 대조 (factgate-demo/report.md)
pytest -q internal                       # 테스트
```

API 키와 로컬 LLM이 없어도 규칙 기반 모드로 끝까지 돌아갑니다. 데모의 기대 결과는 가상 보고서 6건에 넣어 둔 오류 6개가 모두 "불일치 의심"으로 나오는 것입니다.

### 화면 (Streamlit)

```bash
export FACTGATE_HOME=./factgate-home     # DB, 업로드 사본, 반출·반입 파일, users.toml이 여기에 생깁니다
echo "작성자-비밀번호" | factgate-internal user add --name kim --role author --password-stdin
echo "보안-비밀번호"   | factgate-internal user add --name lee --role security --password-stdin
streamlit run internal/app.py
```

| 탭 | 하는 일 | 누가 |
| --- | --- | --- |
| ① 문서·주장 | 문서 업로드, 주장 추출, 외부 검증 가능/내부 고유 분류 수정, 민감어 사전 편집 | 작성자 |
| ② 합성·반출 승인 | 합성 옵션(미끼 비율, 수치 범위화·교란, 질의 분해), 원문↔합성 비교, 점검 결과, 승인 → 반출 묶음 | 승인은 보안 담당자만 |
| ③ 외부 수집 | 망 밖 단계의 모의 실행 (실제로는 FactGate External) | — |
| ④ 반입·적용 | 팩트 팩 묶음 점검, 승인 → 대조 판정, 보고서 받기 | 승인은 보안 담당자만 |
| 감사 로그 | 해시 체인 검증, 기록 조회 | 모두 |

## CLI

```bash
factgate-internal --home ./factgate-home --actor kim <명령>

user add --name lee --role security --password-stdin
ingest FILE...                                   # 같은 내용(SHA-256)은 한 번만 들어갑니다
extract                                          # 아직 추출하지 않은 문서만
claims                                           # 주장 목록과 분류
synthesize [--decoy-ratio 0.5] [--rangeize] [--perturb] [--decompose] [--seed N]
review [--run RUN_ID]                            # 원문 ↔ 합성 ↔ 점검 결과
approve --gate out|in --ids all|c-…,c-… --approver lee --password-stdin [--ack-warn] [--note …]
export --approval ap-…                           # outbox/에 묶음 파일, 반출 권장 시각(send_after)과 함께
collect --bundle ob-….json --out DIR [--mock]    # [망 밖 참조 구현] 운영은 external/(Next.js). 저장소를 쓰지 않음
receive fp-….json                                # 반입 게이트
apply --approval ap-… [--report report.md]
audit verify | audit show [--limit N]
status
demo [--seed N]
```

## 승인 규칙 (불변 조건 I5)

- 승인은 `security` 역할만 할 수 있고, 승인할 때 비밀번호를 다시 확인합니다(CLI).
- 점검 결과가 `block`인 항목은 승인할 수 없습니다. `warn` 항목은 `--ack-warn`(화면에서는 확인 체크)이 있어야 승인됩니다.
- 반출 묶음은 반출 승인 기록이 있어야만 만들어지고, 팩트 팩 대조는 반입 승인 기록이 있어야만 실행됩니다.
- 반입 묶음의 `source_bundle`이 반출 기록(묶음 ID + SHA-256)과 맞지 않거나 이미 받은 묶음이면 통째로 거부합니다.
- 반출 묶음은 `MAX_CLAIMS_PER_BUNDLE`(기본 50)개씩 나뉘고, `SEND_INTERVAL_HOURS`(기본 24) 간격으로 반출 권장 시각이 붙습니다.

## 감사 로그 (I6)

모든 단계가 `audit_log` 테이블에 남습니다. 각 행의 해시는 이전 행 해시와 이어지고, DB 트리거가 수정·삭제를 막습니다. 파일을 직접 고쳐도 `audit verify`가 어느 행이 바뀌었는지 알려줍니다. 원문은 감사 로그에 넣지 않고 ID·건수·해시만 남깁니다.

## 로컬 LLM 연결 (I2)

OpenAI 호환 엔드포인트면 됩니다(Ollama, vLLM, LM Studio, MLX 서버).

```bash
export FACTGATE_LLM_URL=http://localhost:11434/v1
export FACTGATE_LLM_MODEL=qwen2.5:14b
export FACTGATE_EMBED_MODEL=bge-m3              # 선택: 원문↔합성 임베딩 유사도 점검
export FACTGATE_LLM_ALLOWED_HOSTS=gpu01.corp    # 사설 IP·localhost·점 없는 호스트·.internal/.local/.lan 외 주소를 쓸 때만
```

공인 주소로 보이는 엔드포인트는 설정 단계에서 거부합니다. 연결하면 주장 추출, 일반 주장화(L3), 질의 분해(L4), 재식별 레드팀, 근거 대조 판정을 LLM이 맡습니다. LLM 호출이 실패하면 해당 블록·주장만 규칙 기반으로 처리하고 화면에 알립니다(레드팀 실패는 warn). 프로토타입의 `FACTPACK_LLM_*` 이름도 읽습니다.

## 설정 (환경 변수)

| 이름 | 기본값 | 뜻 |
| --- | --- | --- |
| `FACTGATE_HOME` | `./factgate-home` | DB·파일·사용자 저장 위치 |
| `FACTGATE_CONFIG_DIR` | `internal/config` | 민감어 사전, 미끼, 허용 도메인 |
| `DECOY_RATIO` | `0.5` | 진짜 주장 1개당 미끼 수 |
| `MAX_CLAIMS_PER_BUNDLE` | `50` | 반출 묶음 하나의 최대 주장 수 |
| `SEND_INTERVAL_HOURS` | `24` | 묶음 사이 반출 권장 간격 |
| `SIM_JACCARD`, `SIM_COSINE` | `0.85`, `0.92` | 원문 유사도 warn 기준 |
| `PACK_TTL_DAYS` | `90` | 팩트 팩 유효 기간 |

## 문서 형식

| 형식 | 방법 | 비고 |
| --- | --- | --- |
| TXT, MD | UTF-8, 실패하면 CP949 | |
| DOCX | python-docx, 본문 순서 유지 | 표는 표 블록 |
| PDF | pypdf, 쪽 단위 | 텍스트 층이 없는 스캔본은 거부 |
| XLSX | openpyxl, 시트마다 표 블록 | 주장 추출 대상 아님 |
| HWPX | ZIP 안 `Contents/section*.xml` | |
| HWP | olefile + 레코드 파서 (`BodyText/Section*`) | 암호화·배포용 문서는 거부. 실제 HWP 파일 검증은 아직 못 함 → 문제 있으면 HWPX·PDF로 저장해 올리세요 |

표 블록은 MVP에서 주장 추출 대상이 아니고 저장만 합니다.

## 구성

```
factgate_internal/
  config.py      Settings (환경 변수, 경로)
  store.py       SQLite 스키마, 트랜잭션
  audit.py       해시 체인 감사 로그
  users.py       역할·비밀번호(PBKDF2) — FACTGATE_HOME/users.toml
  ingest.py      문서 형식별 수집 → 본문/표 블록
  contracts.py   계약 스키마 검증, 정규화 해시, 묶음 생성
  models.py      Claim(s-), OutboundClaim(c-), MappingRow, FactPack(p-)
  llm.py         로컬 LLM 어댑터, 망 안 주소 검사
  extract.py     블록별 주장 추출·분류 (LLM 실패 시 규칙)
  synthesize.py  일반화 사다리 L1~L4, 범위화·교란, 미끼 혼합
  gates.py       반출 게이트(+묶음 점검) · 반출 기록 · 반입 게이트(묶음 + 팩)
  collector.py   [망 밖 참조 구현] LinerCollector / MockCollector
  apply.py       대응표로 원문 재연결, 대조 판정, 보고서
  workflow.py    위 모듈을 묶은 업무 단계 (화면·CLI가 같이 씀)
  cli.py         factgate-internal
app.py           Streamlit 화면
config/          sensitive_terms.txt, decoys.txt, allowed_domains.txt
data/            가상 금융 보고서 6건, 모의 라이너 응답, 테스트 세트(T1~T6)
```

## 운영 전 확인할 것

- `config/sensitive_terms.txt`에 회사·거래처·프로젝트명을 채우세요(화면 ①에서도 편집 가능, 감사 로그에는 건수와 해시만 남음).
- `config/allowed_domains.txt`를 기관 정책에 맞추세요.
- 모의 응답(`data/mock_liner_responses.json`)은 2026-12-04 기준 공개 자료를 요약한 것이며, 실제 라이너 응답과 다를 수 있습니다.
