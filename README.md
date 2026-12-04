# FactGate

**망분리 환경용 외부 지식 반입 파이프라인.** 실제 문서는 망 안에 두고, 로컬 LLM이 만든 *합성 주장*만 밖으로 보내 외부에서 검증받은 뒤, 그 검증에 쓰인 *근거(팩트 팩)*만 다시 들여와 실제 문서를 점검합니다.

> 현재 단계: **M2 완료**. 내부 도구(문서 수집, SQLite, 감사 로그, 역할별 승인, 로컬 LLM)와 외부 도구(묶음 검증, 근거 수집, 팩트 팩 생성, 모의 모드)를 둘 다 파이썬으로 만들어 각각 `uv tool install` 한 줄로 설치하고, 둘이 계약 파일로 이어지는 것을 CI 연동 테스트로 확인합니다. 요구사항 전체는 [`docs/PRD.md`](docs/PRD.md)에 있습니다.

```bash
uv tool install "git+https://github.com/FinanceData/factgate.git#subdirectory=internal"   # 망 안 도구 설치 (망 안 PC는 오프라인 꾸러미)
factgate-internal ui            # 화면 열기 (처음이면 보안 담당자 계정부터)
factgate-internal demo          # 샘플 6건을 반출 → 모의 수집 → 반입 → 대조까지 한 번에
uv tool install "git+https://github.com/FinanceData/factgate.git#subdirectory=external"   # 망 밖 도구 설치 (인터넷 PC)
factgate-external ui            # 반출 묶음 올리기 → 근거 수집 → 팩트 팩 받기 (키 없으면 모의 모드)
bash scripts/interop.sh         # 내부 반출 → 외부 수집 → 내부 반입·대조 연동 테스트
```

저장소를 클론했다면 폴더를 지정해 설치해도 됩니다. 저장소 맨 위에는 패키지가 없어 `uv tool install .`은 동작하지 않습니다.

```bash
git clone https://github.com/FinanceData/factgate.git
cd factgate
uv tool install ./internal      # 망 안 도구
uv tool install ./external      # 망 밖 도구 (인터넷 PC)
```

망 안 PC에는 인터넷이 없으므로 uv·파이썬·의존성을 담은 **오프라인 설치 꾸러미**(zip)를 들여보내 `install.cmd` 한 번으로 설치합니다. 자세한 방법은 [internal/README.md](internal/README.md#설치와-실행)에 있습니다.

<p align="center">
  <img src="docs/assets/architecture.svg" alt="FactGate 아키텍처: 망 안(FactGate Internal) ① 수집·추출 → ② 합성 → ③ 반출 게이트 → 망연계 → 망 밖(FactGate External) ④ 묶음 검증·근거 수집·팩트 팩 생성 → 망연계 → ⑤ 반입 게이트 → ⑥ 내부 적용 → ⑦ 검토 뷰어" width="100%">
</p>

📊 **인터랙티브 인포그래픽**: [`docs/architecture.html`](docs/architecture.html)
GitHub는 HTML 파일을 화면에 그려주지 않습니다. 저장소를 내려받아 브라우저로 여세요.

---

## 왜 이런 구조인가

망분리 조직은 외부 AI와 웹 지식을 업무 문서에 쓰기 어렵습니다.

- 내부 문서를 외부 AI에 넣으면 **유출 위험**이 있습니다.
- 망 안에 로컬 LLM만 두면 **최신 외부 지식이 없습니다**. 예를 들어 바뀐 기준금리나 예금보호 한도를 모릅니다.

FactGate는 이 둘 사이에 **게이트 두 개**를 둡니다. 밖으로는 누구 문서인지 알 수 없게 바꾼 문장만 내보내고, 안으로는 검사를 통과한 근거만 들여옵니다. 망 안의 검색·답변(RAG)은 일반적인 방식 그대로이고, FactGate가 하는 일은 그 **지식베이스를 안전하게 채우는 앞단**입니다.

---

## 도구는 둘로 나뉩니다

원문을 다루는 쪽과 인터넷에 닿는 쪽을 **서로 다른 프로그램, 다른 서버, 다른 네트워크**에 둡니다. 한쪽이 뚫려도 다른 쪽 데이터에 닿는 경로가 없습니다.

| | 🔵 **FactGate Internal** (내부 도구) | 🟢 **FactGate External** (외부 도구) |
| --- | --- | --- |
| 위치 | 망 안, 온프레미스 서버·PC | 망 밖, **인터넷이 되는 PC** |
| 하는 일 | 문서에서 주장 추출 → **로컬 LLM으로 합성 데이터 생성** → 반출 게이트 → (돌아온 근거) 반입 게이트 → 원문과 대조 | 합성 주장 묶음을 받아 외부 리서치 API(라이너)로 근거 수집 → 팩트 팩 생성 |
| 아는 것 | 원문, 대응표, 어떤 주장이 페이크인지 | 합성 주장과 팩트 팩**뿐** |
| LLM | 로컬 LLM (Ollama / vLLM 등 OpenAI 호환) | 없음 |
| 네트워크 | 외부 연결 없음 | 라이너 API만 |
| 저장 | SQLite · 벡터 DB · 해시 체인 감사 로그 | **무상태** (아무것도 저장하지 않음) |
| 기술 | Python · Streamlit · CLI · `uv tool` (오프라인 꾸러미) | Python · Streamlit · CLI · `uv tool` |

두 도구는 코드로 연결되지 않습니다. **JSON 파일 두 개**만 조직의 기존 망연계 시스템으로 옮깁니다.

```mermaid
flowchart LR
    subgraph IN["🔵 망 안 · FactGate Internal"]
        direction TB
        A["원문 문서"] --> B["주장 추출<br/>(로컬 LLM)"]
        B --> C["합성<br/>일반화 · 페이크"]
        C --> D{"반출 게이트<br/>👤 승인"}
        G{"반입 게이트<br/>👤 승인"} --> H["내부 적용<br/>대조 판정 · 벡터 DB"]
        H --> V["검토 뷰어"]
        M[("원문 · 대응표<br/>감사 로그")]
    end
    subgraph EX["🟢 망 밖 · FactGate External (인터넷 PC)"]
        direction TB
        E["묶음 검증"] --> F["근거 수집<br/>라이너 API"]
        F --> P["팩트 팩 생성"]
    end
    D -- "outbound_bundle.json<br/>합성 주장만" --> E
    P -- "factpacks.json<br/>근거 · 출처만" --> G
```

---

## 한 문서가 지나가는 길

```mermaid
sequenceDiagram
    autonumber
    actor W as 작성자
    participant I as Internal (망 안)
    actor S as 보안 담당자
    participant X as External (망 밖 PC)
    participant L as 라이너 API

    W->>I: 보고서 업로드
    I->>I: 주장 추출 · 분류 (외부 검증 가능 / 내부 고유)
    I->>I: 합성 (고유명사 제거 → 수치 교란 → 일반 주장화) + 페이크 혼합
    I->>I: 자동 점검 (개인정보 · 민감어 · 유사도 · 재식별 레드팀)
    S->>I: 반출 승인
    I-->>X: outbound_bundle.json (망연계, 수동)
    loop 주장마다
        X->>L: 이 주장이 사실인가?
        L-->>X: 답변 + 근거 지문 + 출처 + 발행일
    end
    X-->>I: factpacks.json (망연계, 수동)
    I->>I: 자동 점검 (스키마 · 해시 · 지시문 주입 · 출처 · 만료)
    S->>I: 반입 승인
    I->>I: 대응표로 원문에 재연결, 로컬 LLM이 대조 판정
    I->>W: 주장 옆에 "불일치 의심" + 근거 · 출처 · 날짜
```

예시 (테스트 세트 T1)

| 단계 | 내용 |
| --- | --- |
| 원문 (망 안) | "11월 금통위는 기준금리를 연 3.00%로 동결하였으며, **당행** 금리 민감도 시나리오는 …" |
| 합성 주장 (반출) | "2026년 11월 한국은행 금융통화위원회는 기준금리를 연 3.00%로 동결했다." → 어느 은행 문서인지 알 수 없습니다 |
| 팩트 팩 (반입) | "사실과 다릅니다. 2026-11-26 0.25%p 인상, 연 3.25%" + 기사 근거 지문 + 출처 URL + 발행일 |
| 내부 적용 | 원문 주장에 "불일치 의심" 표시, 금리 시나리오 base를 3.25%로 다시 계산하라고 제안 |

---

## 핵심 개념

**합성 주장과 일반화 사다리.** 문서 전체가 아니라 주장 하나하나를 합성합니다. 공개 자료로 확인할 수 있는 주장만 고르고, 네 단계로 조직의 흔적을 지웁니다.

```
L1 고유명사 제거  →  L2 수치 범위화·교란  →  L3 일반 주장화 (로컬 LLM)  →  L4 질의 분해
"당행", 거래처명      내부 수치는 범위로,      업계 일반 명제로              독립 질의로 쪼개
                      공개 수치는 일부러 틀리게  다시 쓰기                    관심사 흐리기
```

수치를 일부러 틀리게 보내면 외부 API가 그것을 바로잡으면서 **정답과 출처**를 함께 돌려줍니다.

**페이크.** 진짜 주장 2개에 인접 주제의 가짜 주장 1개(기본값)를 같은 형식으로 섞습니다. 외부 도구조차 무엇이 진짜인지 모르므로, 질의 패턴만으로는 조직의 관심사를 추정하기 어렵습니다.

**대응표.** "합성 주장 ID ↔ 원문 위치"를 잇는 표입니다. 망 안 DB에만 있고, 내보내는 코드 경로가 없습니다. 돌아온 근거는 이 표로 원문에 다시 연결됩니다.

**두 개의 게이트.** 경계를 넘는 모든 파일은 자동 점검을 거친 뒤 사람의 승인을 받아야 합니다.

| 반출 게이트 (나가는 것) | 반입 게이트 (들어오는 것) |
| --- | --- |
| 개인정보 패턴, 민감어, 내부 표현 → **차단** | 스키마, 내용 해시, 원 반출 묶음과의 대응 → **묶음 거부** |
| 재식별 레드팀(로컬 LLM이 대상 추정) → **차단** | 지시문 주입, 만료, 모르는 `claim_id` → **차단** |
| 원문과의 유사도, 묶음 구성 → **경고** | 허용 목록 밖 출처, 발행일 미상 → **경고** |

**데이터 계약.** 두 도구 사이의 유일한 인터페이스는 `/contracts`의 JSON Schema 두 개입니다. 반출 묶음 스키마는 `additionalProperties: false`라서 `doc_id`, `original_text`, `is_decoy` 같은 필드는 실수로도 담을 수 없습니다. 양쪽은 같은 규칙으로 SHA-256을 계산해 파일이 바뀌지 않았는지 확인합니다.

---

## 저장소 구조

```
factgate/
├── README.md
├── docs/
│   ├── PRD.md                  # 구현 요구사항
│   ├── architecture.html       # 인포그래픽
│   └── assets/architecture.svg # 이 README의 구성도
├── contracts/                  # 두 도구가 공유하는 JSON Schema + 예시 + 정규화 해시 기준값
├── internal/                   # FactGate Internal — 망 안, Python (프로토타입 이식 완료)
└── external/                   # FactGate External — 망 밖 인터넷 PC, Python
```

각 폴더의 README: [contracts](contracts/README.md) · [internal](internal/README.md) · [external](external/README.md)

## 배포 개요

| | Internal | External |
| --- | --- | --- |
| 방식 | `uv tool install` 한 줄. 망 안 PC는 오프라인 꾸러미(uv·파이썬·휠)를 풀고 `install.cmd` 한 번 | 인터넷 PC에서 `uv tool install` 한 줄. 서버 배포 없음 |
| 필수 설정 | `FACTGATE_LLM_URL`, `FACTGATE_LLM_MODEL`, `FACTGATE_EMBED_MODEL` | `LINER_API_KEY` (없으면 모의 모드, 화면에서 넣어도 됨) |
| 데모 | 로컬 LLM 없이 규칙 기반 + 모의 응답으로 끝까지 실행 | 키 없이 모의 모드로 끝까지 실행 |

## MVP 로드맵 (6주)

| 주차 | 마일스톤 |
| --- | --- |
| 1 | **M0** 모노레포, 데이터 계약(JSON Schema), 해시 기준값 테스트 |
| 2–3 | **M1** Internal 반출 측: 수집·추출·합성·페이크·반출 게이트, 로컬 LLM, 감사 로그 |
| 4 | **M2** External: 라이너·모의 수집기, 3단계 화면, `uv tool` 설치 |
| 5 | **M3** Internal 반입 측: 반입 게이트, 대조 판정, 벡터 DB, 문서 뷰어 |
| 6 | **M4** 수동 망연계로 한 사이클 완주, 재식별률·커버리지 측정 |

## 문서

- [PRD (구현편)](docs/PRD.md): 기능 요구사항, 데이터 계약, 게이트 상세, 배포, 테스트, 마일스톤
- [아키텍처 인포그래픽](docs/architecture.html)

## 라이선스

[LICENSE](LICENSE) 참조.
