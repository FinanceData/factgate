# FactGate External — 망 밖 도구

망 안에서 승인된 반출 묶음(`ob-….json`)을 올리면, 주장마다 외부 리서치 API(라이너 Search Agent)로 근거를 모아 팩트 팩 묶음(`fp-….json`)을 만들어 돌려주는 **Next.js 앱**입니다. Vercel에 배포합니다. 요구사항은 [PRD §5](../docs/PRD.md#5-외부-도구--factgate-external)에 있습니다.

> 현재 상태: **M2 구현 완료** (EX-1~EX-8). 로컬과 CI에서 검증했고, Vercel 배포는 아직 하지 않았습니다.

## 빠른 시작

```bash
cd external
npm install
npm run dev          # http://localhost:3000  — LINER_API_KEY가 없으면 모의 모드
npm test             # 처리부 단위 테스트 (node --test)
npm run build
```

망 안 도구와 이어서 확인하려면 저장소 루트에서 `bash scripts/interop.sh`를 실행합니다(파이썬 반출 → TS 모의 수집 → 파이썬 반입·대조, 6/6 불일치 의심).

## 화면: 3단계

1. **반출 묶음 올리기**: 브라우저와 서버(`/api/validate`)가 같은 계약 스키마로 검증합니다. `doc_id`·`is_decoy` 같은 허용 외 필드가 있거나 내용 해시가 다르면 거부합니다. 주장 수, 언어·모드 분포, 예상 시간(주장당 30초 ÷ 동시 3건), 예상 비용(1천 건당 약 $3)을 보여주고, 묶음 상한을 넘으면 실행하지 않습니다.
2. **근거 수집**: 브라우저가 주장마다 `/api/collect`를 한 번씩, 동시에 3건까지 부릅니다. `retryable` 오류만 최대 2회 지수 백오프(3초, 6초, `Retry-After`가 있으면 그 값)로 다시 시도하고, 한 건이 실패해도 나머지는 계속합니다. 완료된 팩은 `sessionStorage`에 두어, 같은 탭에서 같은 묶음을 다시 올리면 이어서 할 수 있습니다.
3. **내려받기**: `/api/finalize`가 정규화 해시를 붙인 팩트 팩 묶음을 만듭니다. 응답 원본은 감사용 `…_raw_responses.zip`으로 따로 받을 수 있습니다(망 안으로 들일 필요 없음).

## API

| 경로 | 요청 | 응답 |
| --- | --- | --- |
| `GET /api/health` | — | `{collector: "liner"\|"mock", version, max_claims, ttl_days, misconfigured}` (키 값은 돌려주지 않음) |
| `POST /api/validate` | 반출 묶음 | `{ok, errors[], claim_count}` (422: 거부) |
| `POST /api/collect` | `{claim_id, text, lang, mode, ttl_days?}` (그 밖의 필드는 400) | `{pack, raw_sha256, raw}` 또는 `{error:{code,message,retryable,retry_after?}}` |
| `POST /api/finalize` | `{source_bundle:{bundle_id,sha256}, packs[]}` | 팩트 팩 묶음 v1 (계약 검증을 통과한 것만, 아니면 422) |

`/architecture`는 저장소의 [`docs/architecture.html`](../docs/architecture.html)을 그대로 보여줍니다.

## 지키는 원칙

| 원칙 | 구현 |
| --- | --- |
| 무상태 (I3) | DB·파일·캐시 없음. 응답에 `Cache-Control: no-store`. 진행분은 사용자 브라우저 탭의 `sessionStorage`에만 둡니다 |
| 무기록 | 서버 코드에 `console.*` 호출이 없음을 테스트(`lib/nolog.test.ts`)로 막습니다. 오류 응답에도 주장 텍스트를 넣지 않습니다 |
| 키는 서버에만 | `LINER_API_KEY`는 서버 함수에서만 읽고, `/api/health`는 모드만 알립니다 |
| 판단하지 않음 | 근거를 모아 형식만 맞춥니다. 원문이 없으므로 대조는 망 안에서 합니다 |
| 미끼를 모름 | 반출 묶음에 미끼 표시가 없어 모든 주장을 같은 방식으로 처리합니다 |
| 계약 공유 | 검증·해시는 [`contracts/ts`](../contracts/ts/)와 같은 코드입니다(아래 "사본 동기화") |

## 환경 변수

| 변수 | 필수 | 설명 |
| --- | --- | --- |
| `LINER_API_KEY` | 실제 모드 | 없으면 모의 모드 |
| `FACTGATE_COLLECTOR` | 아니오 | `mock`이면 키가 있어도 모의 모드. `liner`인데 키가 없으면 화면에 경고 |
| `FACTGATE_ACCESS_TOKEN` | 운영 시 | 설정하면 모든 경로에 Basic 인증(사용자 이름은 아무 값, 비밀번호 = 토큰) |
| `FACTGATE_MAX_CLAIMS` | 아니오 | 묶음당 상한, 기본 200 (최대 500) |
| `FACTGATE_PACK_TTL_DAYS` | 아니오 | 팩 유효기간, 기본 90. 반출 묶음의 `options.pack_ttl_days`가 있으면 그 값이 우선 |
| `FACTGATE_MOCK_DELAY_MS` | 아니오 | 모의 응답 지연(진행 표시 확인용), 기본 400 |

## Vercel 배포

1. Vercel에서 이 저장소를 가져오고 **Root Directory = `external`**로 지정합니다. Framework는 Next.js로 자동 인식됩니다. Node.js 22.x 이상을 고릅니다.
2. 환경 변수에 `FACTGATE_ACCESS_TOKEN`을 넣습니다(필요하면 Deployment Protection도 켭니다). 키 없이 먼저 배포하면 모의 모드로 끝까지 확인할 수 있습니다.
3. 실제 수집을 하려면 `LINER_API_KEY`를 넣고 다시 배포합니다.

**함수 실행 시간.** 라이너 응답은 중간값 약 30초, 길면 300초입니다. `/api/collect`는 `maxDuration = 300`(Hobby 상한)으로 두었고, 서버 안에서는 290초에 끊고 재시도는 브라우저가 합니다. Pro 이상이면 `app/api/collect/route.ts`의 `maxDuration`을 330 이상으로, `lib/collectors/liner.ts`의 시간 제한도 함께 올리세요. 요금제별 상한은 배포 전에 Vercel 문서로 확인하세요.

**저장소 밖 파일을 읽지 않습니다.** 빌드에 필요한 원본(계약 TS·스키마, 모의 응답, 아키텍처 HTML)은 `external/` 안에 사본으로 커밋돼 있어 Root Directory 밖 파일 포함 설정이 필요 없습니다.

## 사본 동기화

| 원본 | 사본 |
| --- | --- |
| `contracts/ts/{canonical,types,validate,index}.ts` | `lib/contracts/ts/` |
| `contracts/schemas/*.json` | `lib/contracts/schemas/` |
| `internal/data/mock_liner_responses.json` | `lib/collectors/mock-responses.json` |
| `docs/architecture.html` | `public/architecture.html` |

사본은 고치지 말고 원본을 고친 뒤 `npm run sync`를 실행하세요. CI는 `npm run sync:check`로 둘이 같은지 확인합니다.

## 구성

```
app/
  page.tsx, wizard.tsx     3단계 화면 (모의 모드 표시)
  api/{health,validate,collect,finalize}/route.ts
proxy.ts                   Basic 인증 (Next.js 16의 middleware)
lib/
  api.ts                   요청 검증·처리 (라우트와 분리해 테스트)
  factpack.ts              응답 → 팩트 팩 (근거 지문, 출처, 날짜 정규화, 상한 자르기, 자동 태그)
  runner.ts                브라우저 수집 실행기 (동시성, 재시도, 예상치)
  collectors/              liner.ts, mock.ts, types.ts — 어댑터라 다른 리서치 API로 바꿔 끼울 수 있음
  auth.ts, config.ts, ids.ts
  contracts/               계약 사본 (sync)
scripts/sync.mjs           사본 동기화
scripts/collect-mock.ts    서버 없이 모의 수집 (연동 테스트용)
```

## 아직 하지 않은 것

- 실제 라이너 키로 T1 수집 (M2 완료 조건 중 하나). 인용 표기 `[1]`/`((1))`와 `referenceChunks` 위치를 실제 응답으로 확인해야 합니다.
- 묶음 서명(EX-9), 월 비용 한도(EX-10), 정형 참조값 수집(EX-11) — P1.
