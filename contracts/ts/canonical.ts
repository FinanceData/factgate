/**
 * 정규화 JSON과 SHA-256. 파이썬 구현(internal/factgate_internal/contracts.py)과 같은 결과를 내야 한다.
 *
 * 규칙: 키 사전순 정렬, 공백 없는 구분자, 비ASCII 문자는 이스케이프하지 않음, UTF-8.
 * 해시 대상에 실수(float)는 둘 수 없다. 언어마다 숫자 표기가 달라 해시가 어긋나기 때문이다.
 * 키는 BMP 범위 문자만 쓴다고 가정한다(UTF-16 정렬과 코드 포인트 정렬이 같아지는 범위).
 */

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

export function canonicalJson(value: Json): string {
  if (value === null || typeof value === "boolean" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isSafeInteger(value)) {
      throw new TypeError(`해시 대상에는 안전한 정수만 둘 수 있습니다: ${value}`);
    }
    return String(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map(canonicalJson).join(",")}]`;
  }
  if (typeof value === "object") {
    const keys = Object.keys(value).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k] as Json)}`).join(",")}}`;
  }
  throw new TypeError(`JSON 값이 아닙니다: ${typeof value}`);
}

/** Web Crypto를 쓰므로 Node 20+, 브라우저, Vercel Functions에서 모두 동작한다. */
export async function sha256Hex(value: Json): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalJson(value));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
