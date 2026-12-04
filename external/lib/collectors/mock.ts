/** 모의 수집기 (EX-6). 키 없이 데모를 끝까지 돌린다. 파이썬 MockCollector와 같은 키워드 규칙. */
import responses from "./mock-responses.json" with { type: "json" };
import type { AskInput, Collector, RawResponse } from "./types.ts";

interface MockItem {
  keywords: string[];
  response: unknown;
}

const ITEMS = (responses as { responses: MockItem[] }).responses;
const EMPTY = { answer: "관련 근거를 찾지 못했습니다.", references: [], chunks: [] };

export class MockCollector implements Collector {
  name = "mock-liner";
  api = "mock";

  private delayMs: number;

  constructor(delayMs = 0) {
    this.delayMs = delayMs;
  }

  async ask({ text }: AskInput): Promise<RawResponse> {
    let best: MockItem | null = null;
    let score = 0;
    for (const it of ITEMS) {
      const s = it.keywords.filter((k) => text.includes(k)).length;
      if (s > score) {
        best = it;
        score = s;
      }
    }
    if (this.delayMs) await new Promise((r) => setTimeout(r, this.delayMs));
    const data = best && score >= 2 ? best.response : EMPTY;
    return { data, text: JSON.stringify(data) };
  }
}
