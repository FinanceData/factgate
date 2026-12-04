import type { ApiResult } from "@/lib/api.ts";

export function json(r: ApiResult): Response {
  return Response.json(r.body, { status: r.status, headers: { "Cache-Control": "no-store" } });
}

/** 본문 크기 상한을 넘거나 JSON이 아니면 오류 응답. 본문 내용은 어디에도 남기지 않는다. */
export async function readJson(req: Request, maxBytes: number): Promise<{ body: unknown } | { error: Response }> {
  const len = Number(req.headers.get("content-length") ?? 0);
  if (len > maxBytes) return { error: json({ status: 413, body: { error: { code: "too_large", message: "본문이 너무 큽니다", retryable: false } } }) };
  const text = await req.text();
  if (new TextEncoder().encode(text).length > maxBytes) {
    return { error: json({ status: 413, body: { error: { code: "too_large", message: "본문이 너무 큽니다", retryable: false } } }) };
  }
  try {
    return { body: JSON.parse(text) };
  } catch {
    return { error: json({ status: 400, body: { error: { code: "bad_json", message: "JSON이 아닙니다", retryable: false } } }) };
  }
}
