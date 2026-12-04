/**
 * 외부 응답 → 팩트 팩 (EX-4). 파이썬 참조 구현 internal/factgate_internal/collector.py의 build_factpack과 같은 규칙.
 *
 * - 근거 지문: 응답 어디에 있든 referenceChunks를 찾고, 없으면 chunks 안의 {content, sourceUrl|num} 노드를 쓴다
 * - 출처: references[].{title,url,date,searchQuery}
 * - 모르는 값은 빈 문자열. 날짜는 YYYY-MM-DD만 남기고 나머지는 빈 문자열(화면에는 "미상")
 * - 계약 스키마 상한에 맞춰 자른다(외부 응답 크기는 우리가 정할 수 없으므로)
 */
import type { Evidence, FactPack, Source } from "./contracts/ts/types.ts";
import { addDays, isoDate, newId } from "./ids.ts";

type Obj = Record<string, unknown>;

const LIMITS = { claimText: 500, answer: 20000, items: 50, content: 20000, url: 2048, title: 500, query: 500 };

function* walk(o: unknown): Generator<unknown> {
  yield o;
  if (Array.isArray(o)) for (const v of o) yield* walk(v);
  else if (o && typeof o === "object") for (const v of Object.values(o)) yield* walk(v);
}

const isObj = (v: unknown): v is Obj => !!v && typeof v === "object" && !Array.isArray(v);
const str = (v: unknown, max: number): string => (typeof v === "string" ? v : v == null ? "" : String(v)).slice(0, max);

/** 응답 본문 안의 data-error 노드. 라이너는 HTTP 200 안에 오류를 넣어 보낼 수 있다. */
export function findError(data: unknown): Obj | null {
  for (const node of walk(data)) {
    if (isObj(node) && node.type === "data-error") return isObj(node.data) ? node.data : node;
  }
  return null;
}

export function referenceChunks(data: unknown): Obj[] {
  const out: Obj[] = [];
  for (const node of walk(data)) {
    if (isObj(node) && Array.isArray(node.referenceChunks)) out.push(...node.referenceChunks.filter(isObj));
  }
  if (!out.length && isObj(data)) {
    for (const node of walk(data.chunks ?? [])) {
      if (isObj(node) && "content" in node && ("sourceUrl" in node || "num" in node)) out.push(node);
    }
  }
  const seen = new Set<string>();
  return out.filter((c) => {
    const key = JSON.stringify([c.num ?? null, c.content ?? null]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function normalizeDate(v: unknown): string {
  const m = typeof v === "string" ? /^(\d{4}-\d{2}-\d{2})(?:$|[T ])/.exec(v.trim()) : null;
  return m ? m[1] : "";
}

export const TAG_RULES: Record<string, string[]> = {
  "통화정책": ["기준금리", "금통위", "통화정책"],
  "예금자보호": ["예금보호", "예금자보호", "보호한도"],
  "가계부채·DSR": ["DSR", "스트레스", "주택담보"],
  "건전성": ["연체율", "건전성", "부실"],
  "내부통제": ["책무구조도", "지배구조", "내부통제"],
  "소비자보호": ["청약철회", "금소법", "금융소비자보호"],
};

export function autoTags(text: string): string[] {
  const tags = Object.entries(TAG_RULES).filter(([, kws]) => kws.some((k) => text.includes(k))).map(([t]) => t);
  return tags.length ? tags : ["미분류"];
}

/** 인용 표기가 [1] 또는 ((1)) 두 형태로 문서화돼 있어 둘 다 읽는다. */
export function citationNumbers(answer: string): number[] {
  return Array.from(answer.matchAll(/\(\((\d+)\)\)|\[(\d+)\]/g), (m) => Number(m[1] ?? m[2]));
}

export interface BuildInput {
  claimId: string;
  claimText: string;
  data: unknown;
  rawSha256: string;
  ttlDays?: number;
  today?: Date;
}

export function buildFactPack({ claimId, claimText, data, rawSha256, ttlDays = 90, today = new Date() }: BuildInput): FactPack {
  const d = isObj(data) ? data : {};
  const evidence: Evidence[] = [];
  referenceChunks(d).forEach((c, i) => {
    const content = str(c.content, LIMITS.content);
    if (!content) return;
    const n = Number(c.num);
    evidence.push({
      num: Number.isSafeInteger(n) && n >= 1 ? n : i + 1,
      content,
      source_url: str(c.sourceUrl, LIMITS.url),
      source_title: str(c.sourceTitle, LIMITS.title),
    });
  });
  const refs = Array.isArray(d.references) ? d.references.filter(isObj) : [];
  const sources: Source[] = refs.slice(0, LIMITS.items).map((r) => ({
    title: str(r.title, LIMITS.title),
    url: str(r.url, LIMITS.url),
    date: normalizeDate(r.date),
    search_query: str(r.searchQuery, LIMITS.query),
  }));
  const answer = str(d.answer, LIMITS.answer);
  const day = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate()));
  return {
    pack_id: newId("p"),
    claim_id: claimId,
    claim_text: claimText.slice(0, LIMITS.claimText),
    answer,
    evidence: evidence.slice(0, LIMITS.items),
    sources,
    tags: autoTags(`${claimText} ${answer}`),
    collected_at: isoDate(day),
    expires_at: isoDate(addDays(day, ttlDays)),
    raw_response_sha256: rawSha256,
  };
}
