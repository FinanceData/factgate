/** 스키마 검증 + 무결성 점검. 오류 문구는 파이썬 구현과 같은 기준으로 만든다. */
// 이름 있는 내보내기를 쓴다: 기본 내보내기는 Node ESM과 번들러(Next.js)에서 모양이 달라진다
import { Ajv2020, type ErrorObject } from "ajv/dist/2020.js";
import outboundSchema from "../schemas/outbound-bundle.v1.schema.json" with { type: "json" };
import factpackSchema from "../schemas/factpack-bundle.v1.schema.json" with { type: "json" };
import { type Json, sha256Hex } from "./canonical.ts";
import type { FactPackBundle, OutboundBundle } from "./types.ts";

const ajv = new Ajv2020({ allErrors: true, strict: true });
const checkOutbound = ajv.compile<OutboundBundle>(outboundSchema);
const checkFactpack = ajv.compile<FactPackBundle>(factpackSchema);

function schemaErrors(errors: ErrorObject[] | null | undefined): string[] {
  return (errors ?? []).map((e) => {
    const extra = e.keyword === "additionalProperties" ? ` (${(e.params as { additionalProperty: string }).additionalProperty})` : "";
    return `스키마: ${e.instancePath || "(최상위)"}: ${e.message ?? e.keyword}${extra}`;
  });
}

function duplicates(ids: string[]): boolean {
  return new Set(ids).size !== ids.length;
}

export async function outboundBundleErrors(doc: unknown): Promise<string[]> {
  if (!checkOutbound(doc)) return schemaErrors(checkOutbound.errors);
  const errors: string[] = [];
  if (duplicates(doc.claims.map((c) => c.claim_id))) errors.push("claim_id 중복");
  if (doc.manifest.claim_count !== doc.claims.length) errors.push("manifest.claim_count가 주장 수와 다름");
  if (doc.manifest.sha256 !== (await sha256Hex(doc.claims as unknown as Json))) {
    errors.push("manifest.sha256이 내용과 다름 (변조 또는 손상)");
  }
  return errors;
}

export async function factpackBundleErrors(doc: unknown): Promise<string[]> {
  if (!checkFactpack(doc)) return schemaErrors(checkFactpack.errors);
  const errors: string[] = [];
  if (duplicates(doc.packs.map((p) => p.pack_id))) errors.push("pack_id 중복");
  if (doc.manifest.pack_count !== doc.packs.length) errors.push("manifest.pack_count가 팩 수와 다름");
  if (doc.manifest.sha256 !== (await sha256Hex(doc.packs as unknown as Json))) {
    errors.push("manifest.sha256이 내용과 다름 (변조 또는 손상)");
  }
  return errors;
}
