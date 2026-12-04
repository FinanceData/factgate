import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { handleCollect, handleFinalize, handleValidate } from "./api.ts";
import { MockCollector } from "./collectors/mock.ts";
import { CollectError, type Collector } from "./collectors/types.ts";
import { factpackBundleErrors } from "./contracts/ts/index.ts";

const EX = new URL("../../contracts/examples/", import.meta.url);
const load = (p: string) => JSON.parse(readFileSync(new URL(p, EX), "utf8"));
const mock = new MockCollector();
const REQ = { claim_id: "c-0000000a", text: "2026년 11월 금통위는 기준금리를 동결했다.", lang: "ko", mode: "general" };

test("collect: 주장 1건 → 팩", async () => {
  const r = await handleCollect(REQ, mock, 90);
  assert.equal(r.status, 200);
  const b = r.body as { pack: { claim_id: string; raw_response_sha256: string }; raw_sha256: string };
  assert.equal(b.pack.claim_id, REQ.claim_id);
  assert.equal(b.pack.raw_response_sha256, b.raw_sha256);
});

test("collect: 입력 검증 (허용 외 필드 거부 포함)", async () => {
  for (const bad of [null, { ...REQ, claim_id: "s-00000001" }, { ...REQ, text: "" }, { ...REQ, lang: "jp" },
                     { ...REQ, doc_id: "d-1" }, { ...REQ, is_decoy: true }, { ...REQ, ttl_days: 0 }]) {
    assert.equal((await handleCollect(bad, mock, 90)).status, 400, JSON.stringify(bad));
  }
});

test("collect: 수집기 오류를 retryable과 함께 돌려주고 텍스트는 넣지 않는다", async () => {
  const failing = (e: Error): Collector => ({ name: "x", api: "x", ask: async () => { throw e; } });
  const r1 = await handleCollect(REQ, failing(new CollectError("rate_limited", "429", true, 5)), 90);
  assert.equal(r1.status, 429);
  assert.deepEqual((r1.body as { error: unknown }).error, { code: "rate_limited", message: "429", retryable: true, retry_after: 5 });
  const r2 = await handleCollect(REQ, failing(new CollectError("auth", "키", false)), 90);
  assert.equal(r2.status, 502);
  const r3 = await handleCollect(REQ, failing(new Error("boom " + REQ.text)), 90);
  assert.equal(r3.status, 500);
  assert.ok(!JSON.stringify(r3.body).includes("금통위"));
});

test("validate: 계약 예시 그대로 (금지 필드·변조 거부)", async () => {
  assert.equal((await handleValidate(load("valid/outbound_bundle.json"), 200)).status, 200);
  const idx = load("invalid/index.json") as Record<string, unknown> | { file: string }[];
  const files = Array.isArray(idx) ? idx.map((x) => x.file) : Object.keys(idx);
  for (const f of files.filter((f) => f.startsWith("outbound"))) {
    const r = await handleValidate(load(`invalid/${f}`), 200);
    assert.equal(r.status, 422, f);
  }
  const doc = load("invalid/outbound_forbidden_doc_id.json");
  assert.ok(((await handleValidate(doc, 200)).body as { errors: string[] }).errors.some((e) => e.includes("doc_id")));
});

test("validate: 묶음 상한", async () => {
  const r = await handleValidate(load("valid/outbound_bundle.json"), 1);
  assert.equal(r.status, 422);
});

test("finalize: 계약에 맞는 팩트 팩 묶음", async () => {
  const ob = load("valid/outbound_bundle.json");
  const packs = [];
  for (const c of ob.claims) packs.push(((await handleCollect(c, mock, 90)).body as { pack: unknown }).pack);
  const r = await handleFinalize({ source_bundle: { bundle_id: ob.bundle_id, sha256: ob.manifest.sha256 }, packs }, mock);
  assert.equal(r.status, 200);
  assert.deepEqual(await factpackBundleErrors(r.body), []);
  const b = r.body as { collector: { name: string }; source_bundle: { bundle_id: string } };
  assert.equal(b.collector.name, "mock-liner");
  assert.equal(b.source_bundle.bundle_id, ob.bundle_id);
});

test("finalize: 잘못된 입력", async () => {
  assert.equal((await handleFinalize({ source_bundle: { bundle_id: "x", sha256: "y" }, packs: [] }, mock)).status, 400);
  const sb = { bundle_id: "ob-00000000", sha256: "0".repeat(64) };
  assert.equal((await handleFinalize({ source_bundle: sb, packs: [{ pack_id: "bad" }] }, mock)).status, 422);
  assert.equal((await handleFinalize({ source_bundle: sb, packs: [{ x: 0.5 }] }, mock)).status, 422);
});
