/** 계약 스키마의 ID 패턴(prefix-8자리 16진수)과 날짜 형식. Web Crypto만 써서 서버·브라우저 모두에서 동작한다. */

export function newId(prefix: string): string {
  const b = new Uint8Array(4);
  globalThis.crypto.getRandomValues(b);
  return `${prefix}-${Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("")}`;
}

/** UTC 기준 초 단위 ISO 시각 (파이썬 now_iso와 같은 모양: 2026-12-04T01:02:03Z). */
export function nowIso(now: Date = new Date()): string {
  return now.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function isoDate(d: Date): string {
  return d.toISOString().slice(0, 10);
}

export function addDays(d: Date, days: number): Date {
  return new Date(d.getTime() + days * 86_400_000);
}

export async function sha256Text(text: string): Promise<string> {
  const digest = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
