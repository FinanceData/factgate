/**
 * 브라우저 쪽 수집 실행기 (EX-3). 주장마다 /api/collect를 한 번씩, 동시성 N으로 부른다.
 * 재시도는 retryable 오류에 한해 최대 maxRetries회, 지수 백오프. 한 주장이 실패해도 나머지는 계속한다.
 */
import type { FactPack, OutboundClaim } from "./contracts/ts/types.ts";

export type ClaimStatus = "pending" | "running" | "done" | "failed" | "retrying";

export interface ClaimState {
  claim_id: string;
  status: ClaimStatus;
  attempts: number;
  pack?: FactPack;
  raw?: unknown;
  error?: { code: string; message: string; retryable: boolean };
}

export interface CollectOutcome {
  ok: boolean;
  pack?: FactPack;
  raw?: unknown;
  error?: { code: string; message: string; retryable: boolean; retry_after?: number };
}

export interface RunOptions {
  concurrency?: number;
  maxRetries?: number;
  baseDelayMs?: number;
  ttlDays?: number;
  signal?: AbortSignal;
  call: (claim: OutboundClaim, ttlDays?: number) => Promise<CollectOutcome>;
  onUpdate: (s: ClaimState) => void;
  sleep?: (ms: number) => Promise<void>;
}

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

export async function runCollect(claims: OutboundClaim[], o: RunOptions): Promise<ClaimState[]> {
  const { concurrency = 3, maxRetries = 2, baseDelayMs = 3000, sleep = defaultSleep } = o;
  const results: ClaimState[] = claims.map((c) => ({ claim_id: c.claim_id, status: "pending", attempts: 0 }));
  let next = 0;

  async function one(i: number) {
    const st = results[i];
    const claim = claims[i];
    for (;;) {
      if (o.signal?.aborted) return;
      st.attempts++;
      st.status = st.attempts > 1 ? "retrying" : "running";
      o.onUpdate({ ...st });
      let out: CollectOutcome;
      try {
        out = await o.call(claim, o.ttlDays);
      } catch {
        out = { ok: false, error: { code: "network", message: "서버에 연결하지 못함", retryable: true } };
      }
      if (out.ok && out.pack) {
        Object.assign(st, { status: "done", pack: out.pack, raw: out.raw, error: undefined });
        o.onUpdate({ ...st });
        return;
      }
      const err = out.error ?? { code: "unknown", message: "알 수 없는 오류", retryable: false };
      if (err.retryable && st.attempts <= maxRetries && !o.signal?.aborted) {
        st.error = err;
        const wait = err.retry_after ? err.retry_after * 1000 : baseDelayMs * 2 ** (st.attempts - 1);
        await sleep(wait);
        continue;
      }
      Object.assign(st, { status: "failed", error: err });
      o.onUpdate({ ...st });
      return;
    }
  }

  async function worker() {
    while (next < claims.length && !o.signal?.aborted) {
      const i = next++;
      await one(i);
    }
  }
  await Promise.all(Array.from({ length: Math.max(1, Math.min(concurrency, claims.length)) }, worker));
  return results;
}

/** 실행 전 미리보기 (EX-2): 주장당 중간값 30초 ÷ 동시성, 호출 1천 건당 약 $3. */
export function estimate(n: number, concurrency = 3) {
  return { seconds: Math.ceil(n / Math.max(1, concurrency)) * 30, usd: Math.round((n / 1000) * 3 * 100) / 100 };
}
