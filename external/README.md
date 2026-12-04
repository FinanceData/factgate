# FactGate External — 망 밖 도구 (예정)

반출 묶음(`outbound_bundle.json`)을 받아 외부 리서치 API(라이너)로 근거를 모으고, 팩트 팩 묶음(`factpacks.json`)을 만들어 돌려주는 **Next.js 앱**입니다. Vercel에 배포합니다. 요구사항은 [PRD §5](../docs/PRD.md#5-외부-도구--factgate-external)에 있습니다.

> 현재 상태: M2(4주차)에 만듭니다. 그 전까지는 `factgate-internal collect`(파이썬 참조 구현)가 같은 역할을 합니다.

이 도구가 지킬 원칙:

- **무상태**: 업로드한 주장과 응답을 서버에 저장하지 않습니다.
- **키는 서버에만**: `LINER_API_KEY`는 Vercel 환경변수에만 둡니다.
- **계약 공유**: 파일 형식 검증과 해시 계산은 [`contracts/ts`](../contracts/ts/)를 그대로 씁니다.
- **모의 모드**: 키가 없으면 모의 응답으로 끝까지 동작합니다.
