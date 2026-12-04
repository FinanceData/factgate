import assert from "node:assert/strict";
import { test } from "node:test";
import { LINER_URL, LinerCollector } from "./liner.ts";
import { CollectError } from "./types.ts";

function fakeFetch(status: number, body: unknown, headers: Record<string, string> = {}, seen: unknown[] = []): typeof fetch {
  return (async (url: string, init: RequestInit) => {
    seen.push({ url, init });
    return new Response(typeof body === "string" ? body : JSON.stringify(body), { status, headers });
  }) as unknown as typeof fetch;
}

const Q = { text: "기준금리는 3.25%다", lang: "ko", mode: "general" } as const;

test("요청 모양: x-api-key, stream:false, 확인 프롬프트", async () => {
  const seen: { url: string; init: RequestInit }[] = [];
  const r = await new LinerCollector("k", 1000, fakeFetch(200, { answer: "ok" }, {}, seen)).ask(Q);
  assert.deepEqual(r.data, { answer: "ok" });
  assert.equal(seen[0].url, LINER_URL);
  assert.equal((seen[0].init.headers as Record<string, string>)["x-api-key"], "k");
  const body = JSON.parse(seen[0].init.body as string);
  assert.equal(body.stream, false);
  assert.match(body.messages[0].content, /사실인지 공개 자료로 확인.*기준금리는 3.25%다/);
  assert.match(body.request_id, /^req-[0-9a-f]{8}$/);
});

async function err(status: number, body: unknown, headers: Record<string, string> = {}): Promise<CollectError> {
  try {
    await new LinerCollector("k", 1000, fakeFetch(status, body, headers)).ask(Q);
  } catch (e) {
    return e as CollectError;
  }
  throw new Error("오류가 나야 함");
}

test("오류 분류: retryable 여부", async () => {
  const e429 = await err(429, {}, { "retry-after": "7" });
  assert.deepEqual([e429.code, e429.retryable, e429.retryAfterSec], ["rate_limited", true, 7]);
  assert.equal((await err(401, {})).retryable, false);
  assert.equal((await err(500, {})).retryable, true);
  assert.equal((await err(502, { retryable: true })).retryable, true);
  assert.equal((await err(502, { retryable: false })).retryable, false);
  assert.equal((await err(400, {})).retryable, false);
  const de = await err(200, { chunks: [{ type: "data-error", data: { code: "upstream", message: "m", retryable: true } }] });
  assert.deepEqual([de.code, de.retryable], ["upstream", true]);
  assert.equal((await err(200, "<html>")).code, "bad_response");
});

test("네트워크 실패·시간 초과는 retryable", async () => {
  const boom = (async () => { throw new TypeError("fetch failed"); }) as unknown as typeof fetch;
  await assert.rejects(new LinerCollector("k", 1000, boom).ask(Q), (e: CollectError) => e.code === "network" && e.retryable);
  const slow = ((_: string, init: RequestInit) => new Promise((_r, rej) => {
    init.signal!.addEventListener("abort", () => rej(init.signal!.reason));
  })) as unknown as typeof fetch;
  const keep = setInterval(() => {}, 10); // AbortSignal.timeout 타이머는 이벤트 루프를 붙잡지 않는다
  try {
    await assert.rejects(new LinerCollector("k", 20, slow).ask(Q), (e: CollectError) => e.code === "timeout" && e.retryable);
  } finally {
    clearInterval(keep);
  }
});
