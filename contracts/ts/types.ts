/** 계약 스키마(contracts/schemas)와 같은 모양의 타입. 스키마가 원본이고 이 파일은 그 사본이다. */

export const OUTBOUND_FORMAT = "factgate-outbound/v1";
export const FACTPACK_FORMAT = "factgate-factpack/v1";

export interface OutboundClaim {
  claim_id: string; // ^c-[0-9a-f]{8}$
  text: string;
  lang: "ko" | "en";
  mode: "general" | "scholar";
}

export interface OutboundBundle {
  format: typeof OUTBOUND_FORMAT;
  bundle_id: string; // ^ob-[0-9a-f]{8}$
  created_at: string;
  options?: { pack_ttl_days?: number };
  claims: OutboundClaim[];
  manifest: { claim_count: number; sha256: string };
}

export interface Evidence {
  num: number;
  content: string;
  source_url: string;
  source_title: string;
}

export interface Source {
  title: string;
  url: string;
  date: string; // YYYY-MM-DD 또는 "" (미상)
  search_query: string;
}

export interface FactPack {
  pack_id: string; // ^p-[0-9a-f]{8}$
  claim_id: string;
  claim_text: string;
  answer: string;
  evidence: Evidence[];
  sources: Source[];
  tags: string[];
  collected_at: string;
  expires_at: string;
  raw_response_sha256: string;
}

export interface FactPackBundle {
  format: typeof FACTPACK_FORMAT;
  bundle_id: string; // ^fp-[0-9a-f]{8}$
  source_bundle: { bundle_id: string; sha256: string };
  collector: { name: string; api: string };
  created_at: string;
  packs: FactPack[];
  manifest: { pack_count: number; sha256: string };
}
