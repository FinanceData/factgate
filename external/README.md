# FactGate External — 망 밖 도구

망 안에서 승인된 반출 묶음(`ob-….json`)을 받아 근거를 모으는 도구입니다. 주장마다 외부 리서치 API(라이너 Search Agent)로 근거를 모아 팩트 팩 묶음(`fp-….json`)을 만들어 줍니다.

- 내부 도구와 같은 **파이썬 패키지**이고, 인터넷이 되는 PC에 `uv tool` 명령 하나로 설치합니다.
- 서버를 따로 배포하지 않습니다.

요구사항은 [PRD §5](../docs/PRD.md#5-외부-도구--factgate-external)에 있습니다.

> 현재 상태: **M2 완료** (EX-1~EX-8)
> - Next.js 버전을 파이썬으로 옮겼습니다. 동작 규칙(검증·수집·재시도·팩트 팩·무기록)은 같습니다.
> - 모의 모드로 화면과 CLI를 끝까지 확인했습니다. 실제 라이너 키로는 아직 수집해 보지 않았습니다.

## 설치와 실행

[uv](https://docs.astral.sh/uv/)만 있으면 됩니다. 파이썬은 uv가 알아서 준비합니다.

```bash
uv tool install "git+https://github.com/FinanceData/factgate.git#subdirectory=external"
factgate-external ui
```

**저장소를 클론해서 설치해도 됩니다.** 저장소 맨 위에는 패키지가 없으므로 폴더(`./external`)를 지정합니다. 설치가 끝나면 클론 폴더를 지워도 프로그램은 그대로 동작합니다.

```bash
git clone https://github.com/FinanceData/factgate.git
cd factgate
uv tool install ./external
factgate-external ui

# 업데이트
git pull && uv tool install --reinstall ./external
```

브라우저가 열리면 3단계로 진행합니다.

1. **반출 묶음 올리기:** 계약 스키마와 내용 해시를 검증합니다.
   - `doc_id`·`is_decoy` 같은 허용 외 필드가 있거나 해시가 다르면 거부합니다.
   - 주장 수, 언어·모드 분포, 예상 시간(주장당 30초 ÷ 동시 3건), 예상 비용(1천 건당 약 $3)을 보여줍니다.
   - 묶음 상한을 넘으면 실행하지 않습니다.
2. **근거 수집:** 주장마다 외부 API를 한 번씩, 동시에 3건까지 부릅니다.
   - `retryable` 오류만 최대 2회 다시 시도합니다. 간격은 지수 백오프로 3초, 6초이고, `Retry-After`가 있으면 그 값을 씁니다.
   - 한 건이 실패해도 나머지는 계속합니다.
   - 같은 화면에서 같은 묶음을 다시 올리면 완료된 주장은 건너뛰고 이어서 합니다. 실패한 주장만 다시 수집할 수도 있습니다.
   - 라이너는 출처 주소를 Google 리다이렉트 링크(`https://www.google.com/goto?url=…`)로 줍니다. 이 접두어로 시작하는 주소만 고칩니다. 링크마다 요청을 한 번 보내 302 응답의 실제 주소로 바꿔 팩트 팩에 넣습니다. 리다이렉트는 따라가지 않으므로 실제 사이트에는 접속하지 않습니다. 망 안 반입 게이트가 출처 도메인을 허용 목록과 맞춰 볼 수 있게 하려는 것입니다. 풀지 못한 링크는 그대로 두고, 반입 게이트가 "검색 리다이렉트 출처"로 경고합니다. 응답 원본 zip에는 원래 링크가 남습니다.
   - 라이너의 근거 지문은 출처를 줄인 발췌입니다. 실제 라이너 수집(모의 모드 아님)에서는 출처 페이지를 열어 본문으로 바꿉니다. **본문을 제대로 얻은 경우에만** 바꾸고, 아니면 라이너 발췌를 그대로 둡니다. 바꾸는 조건은 모두 만족해야 합니다.
     - 응답이 200이고 HTML이나 텍스트입니다. 봇 차단(403), 오류 페이지, PDF는 제외합니다.
     - 스크립트·메뉴·머리말·꼬리말을 뺀 본문이 400자 이상이고 발췌보다 깁니다.
     - 발췌 내용의 60% 이상이 그 본문에 있습니다. 메뉴만 나오는 페이지(본문을 iframe·스크립트로 그리는 법령·기관 사이트)나 다른 글로 바뀐 페이지를 거릅니다.
     - 본문이 20,000자(계약 상한)를 넘으면 발췌가 나오는 곳을 중심으로 잘라 넣습니다. 응답 원본 zip에는 원래 발췌가 남습니다. CLI `--no-fulltext`로 끌 수 있습니다.
3. **내려받기:** 정규화 해시를 붙인 팩트 팩 묶음을 받습니다.
   - 계약 검증을 통과한 것만 내려받을 수 있습니다.
   - 응답 원본은 감사용 `…_raw_responses.zip`으로 따로 받을 수 있습니다. 망 안으로 들일 필요는 없습니다.

**API 키:**
- 환경 변수 `LINER_API_KEY`로 주거나 화면 왼쪽에 넣습니다. 화면에 넣은 키는 그 화면을 닫으면 잊고, 어디에도 저장하지 않습니다.
- 키가 없으면 **모의 모드**로 끝까지 동작합니다.

화면은 기본으로 이 PC(127.0.0.1)에서만 열리고, Streamlit 사용 통계는 보내지 않습니다.

### CLI

```bash
factgate-external validate ob-….json                         # 검증만 (주장 수, 예상 시간·비용)
factgate-external collect ob-….json --out fp.json [--mock] [--raw-zip raw.zip] [--concurrency N] [--no-fulltext]
factgate-external status                                     # 수집기 모드와 설정
factgate-external ui [--port 8502] [--host 127.0.0.1] [--no-browser]
```

**`collect` 명령의 동작:**
- 진행 상황은 주장 ID와 상태만 표준 오류로 찍습니다. 주장 텍스트나 응답 내용은 찍지 않습니다.
- 실패한 주장이 있으면 완료된 것만 담아 파일을 만들고 종료 코드 2를 돌려줍니다.

업데이트는 `uv tool upgrade factgate-external`(또는 같은 install 명령에 `--force`), 지우려면 `uv tool uninstall factgate-external`.

## 지키는 원칙

| 원칙 | 구현 |
| --- | --- |
| 무상태 (I3) | 파일·DB·캐시에 쓰지 않습니다. 묶음과 진행분은 프로그램 메모리(화면 세션)에만 있고, 창을 닫거나 프로그램을 끄면 사라집니다. 파일은 사용자가 내려받기를 누르거나 CLI에 `--out`으로 준 곳에만 씁니다 |
| 무기록 | `cli.py` 밖의 모듈에 `print`·`logging`·파일 쓰기가 없음을 테스트로 막습니다. 오류 메시지에도 주장 텍스트를 넣지 않습니다 |
| 키는 드러내지 않음 | 키 값은 화면·출력·오류에 나오지 않습니다(`LinerCollector`의 repr도 가림) |
| 판단하지 않음 | 근거를 모아 형식만 맞춥니다. 원문이 없으므로 대조는 망 안에서 합니다 |
| 페이크를 모름 | 반출 묶음에 페이크 표시가 없어 모든 주장을 같은 방식으로 처리합니다 |
| 계약 공유 | 스키마는 [`contracts/schemas`](../contracts/schemas/)의 사본이고, 정규화 해시는 내부 도구와 같은 규칙입니다. 테스트가 둘이 같은지 확인합니다 |

## 환경 변수

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `LINER_API_KEY` | — | 없으면 모의 모드 (화면에서 넣어도 됨) |
| `FACTGATE_COLLECTOR` | — | `mock`이면 키가 있어도 모의 모드. `liner`인데 키가 없으면 경고 |
| `FACTGATE_MAX_CLAIMS` | 200 | 묶음당 상한 (최대 500) |
| `FACTGATE_PACK_TTL_DAYS` | 90 | 팩 유효기간. 반출 묶음의 `options.pack_ttl_days`가 있으면 그 값이 우선 |
| `FACTGATE_CONCURRENCY` | 3 | 동시 호출 수 (최대 8) |
| `FACTGATE_MOCK_DELAY_MS` | 400 | 화면 모의 응답 지연 (진행 표시 확인용). CLI `--mock`은 지연 없음 |

라이너 응답은 중간값 약 30초, 길면 300초입니다. 요청 시간 제한은 330초입니다. 서버 함수가 아니므로 실행 시간 상한을 신경 쓸 필요가 없습니다.

## 개발

```bash
pip install -e "external[dev]"   # 또는 uv tool install --editable ./external
pytest -q external
bash scripts/interop.sh          # 내부 반출 → 외부 모의 수집 → 내부 반입·대조 (6/6 불일치 의심)
```

## 구성

```
factgate_external/
  contracts.py   계약 스키마 검증, 정규화 해시, ID
  factpack.py    응답 → 팩트 팩 (근거 지문, 출처, 날짜 정규화, 상한 자르기, 자동 태그)
  collectors.py  LinerCollector / MockCollector — 어댑터라 다른 리서치 API로 바꿔 끼울 수 있음
  runner.py      수집 실행기 (동시성, 재시도, 취소, 이어 하기), 예상 시간·비용
  redirects.py   출처의 검색 리다이렉트 링크를 실제 주소로 풀기
  fulltext.py    근거 지문(발췌)을 출처 본문으로 바꾸기 (제대로 얻은 것만)
  service.py     반출 묶음 검증, 팩트 팩 묶음 만들기, 응답 원본 zip
  config.py      환경 변수
  cli.py         factgate-external
  app.py         Streamlit 화면 (factgate-external ui)
  schemas/       계약 스키마 사본 (원본 contracts/schemas)
  data/          모의 라이너 응답 (원본 internal/factgate_internal/data)
```

## 아직 하지 않은 것

- 실제 라이너 키로 T1 수집(M2 완료 조건 중 하나). 인용 표기 `[1]`/`((1))`와 `referenceChunks` 위치를 실제 응답으로 확인해야 합니다.
- P1 기능:
  - 묶음 서명(EX-9)
  - 월 비용 한도(EX-10)
  - 정형 참조값 수집(EX-11)
