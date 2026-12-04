/** 수집기 어댑터. 라이너 외의 리서치 API도 같은 모양으로 붙인다. */

export interface AskInput {
  text: string;
  lang: "ko" | "en";
  mode: "general" | "scholar";
}

export interface RawResponse {
  /** 응답 본문(JSON). 팩트 팩을 만드는 데 쓴다 */
  data: unknown;
  /** 받은 그대로의 본문 텍스트. SHA-256을 이 값으로 계산한다 */
  text: string;
}

export interface Collector {
  name: string; // 계약: ^[a-z0-9-]{1,40}$
  api: string;
  ask(input: AskInput, signal?: AbortSignal): Promise<RawResponse>;
}

/** 브라우저에 돌려줄 오류. retryable이면 브라우저가 지수 백오프로 다시 시도한다. */
export class CollectError extends Error {
  code: string;
  retryable: boolean;
  retryAfterSec?: number;

  constructor(code: string, message: string, retryable: boolean, retryAfterSec?: number) {
    super(message);
    this.code = code;
    this.retryable = retryable;
    this.retryAfterSec = retryAfterSec;
  }
}
