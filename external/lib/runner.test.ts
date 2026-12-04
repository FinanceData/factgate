import assert from "node:assert/strict";
import { test } from "node:test";
import type { OutboundClaim } from "./contracts/ts/types.ts";
import { type CollectOutcome, estimate, runCollect } from "./runner.ts";

const claims: OutboundClaim[] = Array.from({ length: 7 }, (_, i) => ({ claim_id: `c-0000000${i}`, text: `t${i}`, lang: "ko", mode: "general" }));
const pack = (id: string) => ({ claim_id: id }) as never;
const noSleep = async () => {};

test("동시성 상한을 지키고 모두 완료", async () => {
  let active = 0, peak = 0;
  const res = await runCollect(claims, {
    concurrency: 3, sleep: noSleep, onUpdate: () => {},
    call: async (c) => {
      peak = Math.max(peak, ++active);
      await new Promise((r) => setTimeout(r, 5));
      active--;
      return { ok: true, pack: pack(c.claim_id) };
    },
  });
  assert.equal(peak, 3);
  assert.ok(res.every((s) => s.status === "done"));
});

test("retryable은 최대 2회 다시, 아니면 바로 실패, 나머지는 계속", async () => {
  const tries: Record<string, number> = {};
  const waits: number[] = [];
  const res = await runCollect(claims.slice(0, 3), {
    sleep: async (ms) => { waits.push(ms); }, baseDelayMs: 100, onUpdate: () => {},
    call: async (c): Promise<CollectOutcome> => {
      tries[c.claim_id] = (tries[c.claim_id] ?? 0) + 1;
      if (c.claim_id.endsWith("0")) return { ok: false, error: { code: "timeout", message: "", retryable: true } };
      if (c.claim_id.endsWith("1")) return { ok: false, error: { code: "auth", message: "", retryable: false } };
      return { ok: true, pack: pack(c.claim_id) };
    },
  });
  assert.deepEqual(res.map((s) => s.status), ["failed", "failed", "done"]);
  assert.deepEqual(tries, { "c-00000000": 3, "c-00000001": 1, "c-00000002": 1 });
  assert.deepEqual(waits, [100, 200]);
});

test("retry_after를 따르고, 재시도 뒤 성공", async () => {
  let n = 0;
  const waits: number[] = [];
  const res = await runCollect(claims.slice(0, 1), {
    sleep: async (ms) => { waits.push(ms); }, onUpdate: () => {},
    call: async (c) => (++n === 1 ? { ok: false, error: { code: "rate_limited", message: "", retryable: true, retry_after: 7 } } : { ok: true, pack: pack(c.claim_id) }),
  });
  assert.equal(res[0].status, "done");
  assert.deepEqual(waits, [7000]);
});

test("예상 시간·비용", () => {
  assert.deepEqual(estimate(9, 3), { seconds: 90, usd: 0.03 });
  assert.deepEqual(estimate(200, 3), { seconds: 2010, usd: 0.6 });
});
