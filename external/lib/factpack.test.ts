import assert from "node:assert/strict";
import { test } from "node:test";
import { MockCollector } from "./collectors/mock.ts";
import { autoTags, buildFactPack, citationNumbers, findError, normalizeDate, referenceChunks } from "./factpack.ts";

const SHA = "a".repeat(64);
const TODAY = new Date("2026-12-04T15:00:00Z");

test("모의 응답(T1)에서 근거·출처·날짜가 채워진 팩", async () => {
  const raw = await new MockCollector().ask({ text: "2026년 11월 금통위는 기준금리를 동결했다.", lang: "ko", mode: "general" });
  const p = buildFactPack({ claimId: "c-00000001", claimText: "기준금리 동결", data: raw.data, rawSha256: SHA, today: TODAY });
  assert.ok(p.evidence.length >= 1 && p.sources.length >= 1);
  assert.match(p.sources[0].date, /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(p.collected_at, "2026-12-04");
  assert.equal(p.expires_at, "2027-03-04");
  assert.deepEqual(p.tags, ["통화정책"]);
  assert.match(p.pack_id, /^p-[0-9a-f]{8}$/);
});

test("모르는 값은 빈 문자열, 날짜는 YYYY-MM-DD만", () => {
  const p = buildFactPack({
    claimId: "c-00000001", claimText: "x", rawSha256: SHA, today: TODAY,
    data: { answer: 3, references: [{ url: "https://a.kr", date: "2026-11-18T09:00:00+09:00" }, { title: "t", date: "어제" }, "junk"],
            chunks: [{ referenceChunks: [{ content: "근거", num: "x" }, { content: "" }] }] },
  });
  assert.deepEqual(p.sources, [
    { title: "", url: "https://a.kr", date: "2026-11-18", search_query: "" },
    { title: "t", url: "", date: "", search_query: "" },
  ]);
  assert.deepEqual(p.evidence, [{ num: 1, content: "근거", source_url: "", source_title: "" }]);
  assert.equal(p.answer, "3");
});

test("계약 상한에 맞춰 자른다", () => {
  const many = Array.from({ length: 80 }, (_, i) => ({ num: i + 1, content: "가".repeat(30000), sourceUrl: "u" }));
  const p = buildFactPack({ claimId: "c-00000001", claimText: "나".repeat(900), rawSha256: SHA, data: { answer: "다".repeat(25000), referenceChunks: many } });
  assert.equal(p.evidence.length, 50);
  assert.equal(p.evidence[0].content.length, 20000);
  assert.equal(p.answer.length, 20000);
  assert.equal(p.claim_text.length, 500);
});

test("referenceChunks가 없으면 chunks 안의 근거 노드를 쓰고 중복을 없앤다", () => {
  const c = { num: 1, content: "a", sourceUrl: "u" };
  assert.equal(referenceChunks({ chunks: [{ data: [c, c] }] }).length, 1);
});

test("본문 안 data-error", () => {
  assert.deepEqual(findError({ chunks: [{ type: "data-error", data: { code: "x", retryable: true } }] }), { code: "x", retryable: true });
  assert.equal(findError({ answer: "ok" }), null);
});

test("인용 표기 두 형태", () => {
  assert.deepEqual(citationNumbers("가[1] 나((2)) 다[10]"), [1, 2, 10]);
});

test("normalizeDate / autoTags", () => {
  assert.equal(normalizeDate("2026-01-02"), "2026-01-02");
  assert.equal(normalizeDate("2026-01-02 10:00"), "2026-01-02");
  assert.equal(normalizeDate("20260102"), "");
  assert.equal(normalizeDate(null), "");
  assert.deepEqual(autoTags("날씨"), ["미분류"]);
});
