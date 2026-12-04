/**
 * API 처리 (Next 라우트와 분리해 테스트할 수 있게 둔다).
 * 무상태(I3): 요청 내용을 저장하거나 로그로 남기지 않는다. 오류 응답에도 주장 텍스트를 넣지 않는다.
 */
import type { Collector } from "./collectors/types.ts";
import { CollectError } from "./collectors/types.ts";
import { FACTPACK_FORMAT, type FactPack, type FactPackBundle, type Json, factpackBundleErrors, outboundBundleErrors, sha256Hex } from "./contracts/ts/index.ts";
import { buildFactPack } from "./factpack.ts";
import { newId, nowIso, sha256Text } from "./ids.ts";

export interface ApiResult {
  status: number;
  body: unknown;
}

const CLAIM_ID = /^c-[0-9a-f]{8}$/;
const BUNDLE_ID = /^ob-[0-9a-f]{8}$/;
const SHA = /^[0-9a-f]{64}$/;

const bad = (message: string, code = "bad_request"): ApiResult => ({
  status: 400,
  body: { error: { code, message, retryable: false } },
});

export interface CollectRequest {
  claim_id: string;
  text: string;
  lang: "ko" | "en";
  mode: "general" | "scholar";
  ttl_days?: number;
}

function parseCollect(b: unknown): CollectRequest | string {
  if (!b || typeof b !== "object") return "본문이 JSON 객체가 아닙니다";
  const r = b as Record<string, unknown>;
  const allowed = new Set(["claim_id", "text", "lang", "mode", "ttl_days"]);
  const extra = Object.keys(r).filter((k) => !allowed.has(k));
  if (extra.length) return `허용하지 않는 필드: ${extra.join(", ")}`;
  if (typeof r.claim_id !== "string" || !CLAIM_ID.test(r.claim_id)) return "claim_id 형식 오류";
  if (typeof r.text !== "string" || !r.text.trim() || r.text.length > 500) return "text는 1~500자";
  if (r.lang !== "ko" && r.lang !== "en") return "lang은 ko 또는 en";
  if (r.mode !== "general" && r.mode !== "scholar") return "mode는 general 또는 scholar";
  if (r.ttl_days !== undefined && !(Number.isSafeInteger(r.ttl_days) && (r.ttl_days as number) >= 1 && (r.ttl_days as number) <= 3650)) {
    return "ttl_days는 1~3650 정수";
  }
  return r as unknown as CollectRequest;
}

/** POST /api/collect: 주장 1건 = 외부 호출 1회. */
export async function handleCollect(body: unknown, collector: Collector, defaultTtl: number, signal?: AbortSignal): Promise<ApiResult> {
  const req = parseCollect(body);
  if (typeof req === "string") return bad(req);
  try {
    const raw = await collector.ask({ text: req.text, lang: req.lang, mode: req.mode }, signal);
    const rawSha = await sha256Text(raw.text);
    const pack = buildFactPack({
      claimId: req.claim_id,
      claimText: req.text,
      data: raw.data,
      rawSha256: rawSha,
      ttlDays: req.ttl_days ?? defaultTtl,
    });
    return { status: 200, body: { pack, raw_sha256: rawSha, raw: raw.data } };
  } catch (e) {
    if (e instanceof CollectError) {
      const status = e.code === "rate_limited" ? 429 : e.retryable ? 503 : 502;
      return { status, body: { error: { code: e.code, message: e.message, retryable: e.retryable, retry_after: e.retryAfterSec } } };
    }
    return { status: 500, body: { error: { code: "internal", message: "처리 중 오류", retryable: true } } };
  }
}

/** POST /api/validate: 반출 묶음 서버 쪽 검증 (EX-1). 브라우저도 같은 코드로 먼저 검증한다. */
export async function handleValidate(body: unknown, maxClaims: number): Promise<ApiResult> {
  const errors = await outboundBundleErrors(body);
  const n = Array.isArray((body as { claims?: unknown[] } | null)?.claims) ? (body as { claims: unknown[] }).claims.length : 0;
  if (!errors.length && n > maxClaims) errors.push(`주장 ${n}개: 이 배포의 묶음 상한(${maxClaims})을 넘습니다`);
  return { status: errors.length ? 422 : 200, body: { ok: errors.length === 0, errors, claim_count: n } };
}

/** POST /api/finalize: 팩을 모아 정규화 해시를 붙인 팩트 팩 묶음 v1을 만든다 (EX-5). */
export async function handleFinalize(body: unknown, collector: Pick<Collector, "name" | "api">): Promise<ApiResult> {
  if (!body || typeof body !== "object") return bad("본문이 JSON 객체가 아닙니다");
  const { source_bundle, packs } = body as { source_bundle?: { bundle_id?: unknown; sha256?: unknown }; packs?: unknown };
  if (!source_bundle || typeof source_bundle.bundle_id !== "string" || !BUNDLE_ID.test(source_bundle.bundle_id) ||
      typeof source_bundle.sha256 !== "string" || !SHA.test(source_bundle.sha256)) {
    return bad("source_bundle 형식 오류");
  }
  if (!Array.isArray(packs)) return bad("packs는 배열이어야 합니다");
  const bundle: FactPackBundle = {
    format: FACTPACK_FORMAT,
    bundle_id: newId("fp"),
    source_bundle: { bundle_id: source_bundle.bundle_id, sha256: source_bundle.sha256 },
    collector: { name: collector.name, api: collector.api },
    created_at: nowIso(),
    packs: packs as FactPack[],
    manifest: { pack_count: packs.length, sha256: "" },
  };
  try {
    bundle.manifest.sha256 = await sha256Hex(packs as unknown as Json);
  } catch {
    return { status: 422, body: { ok: false, errors: ["팩에 해시할 수 없는 값(실수 등)이 있습니다"] } };
  }
  const errors = await factpackBundleErrors(bundle);
  if (errors.length) return { status: 422, body: { ok: false, errors } };
  return { status: 200, body: bundle };
}
