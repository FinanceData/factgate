/** 라이너 Search Agent API. 함수 1회 = 호출 1회. 재시도는 브라우저가 한다(서버 함수 실행 시간 절약). */
import { newId } from "../ids.ts";
import { findError } from "../factpack.ts";
import { type AskInput, CollectError, type Collector, type RawResponse } from "./types.ts";

export const LINER_URL = "https://platform.liner.com/api/v1/agents/search";

export function linerPrompt(text: string): string {
  return `다음 주장이 사실인지 공개 자료로 확인하고, 틀렸다면 올바른 사실과 근거를 제시하라: ${text}`;
}

export class LinerCollector implements Collector {
  name = "liner";
  api = "agents/search";

  private apiKey: string;
  private timeoutMs: number;
  private fetchImpl: typeof fetch;

  constructor(apiKey: string, timeoutMs = 290_000, fetchImpl: typeof fetch = fetch) {
    this.apiKey = apiKey;
    this.timeoutMs = timeoutMs;
    this.fetchImpl = fetchImpl;
  }

  async ask({ text, lang, mode }: AskInput, signal?: AbortSignal): Promise<RawResponse> {
    const body = {
      messages: [{ role: "user", content: linerPrompt(text) }],
      lang,
      mode,
      stream: false,
      request_id: newId("req"),
    };
    const timeout = AbortSignal.timeout(this.timeoutMs);
    let res: Response;
    try {
      res = await this.fetchImpl(LINER_URL, {
        method: "POST",
        headers: { "x-api-key": this.apiKey, "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
        cache: "no-store",
      });
    } catch (e) {
      const name = (e as Error).name;
      if (name === "TimeoutError") throw new CollectError("timeout", "외부 API 응답 시간 초과", true);
      if (name === "AbortError") throw new CollectError("aborted", "요청이 취소됨", false);
      throw new CollectError("network", "외부 API에 연결하지 못함", true);
    }
    const raw = await res.text();
    let data: unknown = null;
    try {
      data = raw ? JSON.parse(raw) : null;
    } catch {
      data = null;
    }
    const retryAfter = Number(res.headers.get("retry-after")) || undefined;
    if (res.status === 429) throw new CollectError("rate_limited", "호출 한도 초과(429)", true, retryAfter);
    if (res.status === 401 || res.status === 403) throw new CollectError("auth", `API 키 오류(${res.status})`, false);
    if (res.status >= 500) {
      const retryable = res.status === 500 || res.status === 503 || res.status === 504 ||
        (res.status === 502 && !!(data as { retryable?: boolean } | null)?.retryable);
      throw new CollectError(`http_${res.status}`, `외부 API 서버 오류(${res.status})`, retryable, retryAfter);
    }
    if (!res.ok) throw new CollectError(`http_${res.status}`, `외부 API 요청 오류(${res.status})`, false);
    if (data === null) throw new CollectError("bad_response", "외부 API 응답이 JSON이 아님", true);
    const err = findError(data);
    if (err) {
      throw new CollectError(String(err.code ?? "data_error"), String(err.message ?? "외부 API 오류"), !!err.retryable);
    }
    return { data, text: raw };
  }
}
