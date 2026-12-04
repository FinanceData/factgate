import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";
import { canonicalJson, type Json, sha256Hex } from "./canonical.ts";
import { factpackBundleErrors, outboundBundleErrors } from "./validate.ts";

const EX = new URL("../examples/", import.meta.url);
const load = (rel: string): unknown => JSON.parse(readFileSync(new URL(rel, EX), "utf-8"));

type Vector = { name: string; input: Json; canonical: string; sha256: string };

for (const v of load("canonical_vectors.json") as Vector[]) {
  test(`정규화 벡터: ${v.name}`, async () => {
    assert.equal(canonicalJson(v.input), v.canonical);
    assert.equal(await sha256Hex(v.input), v.sha256);
  });
}

test("실수는 해시 대상이 될 수 없다", () => {
  assert.throws(() => canonicalJson({ rate: 3.25 }), TypeError);
});

test("올바른 반출 묶음은 통과한다", async () => {
  assert.deepEqual(await outboundBundleErrors(load("valid/outbound_bundle.json")), []);
});

test("올바른 팩트 팩 묶음은 통과하고, 원 반출 묶음 해시를 가리킨다", async () => {
  const ob = load("valid/outbound_bundle.json") as { manifest: { sha256: string } };
  const fp = load("valid/factpack_bundle.json") as { source_bundle: { sha256: string } };
  assert.deepEqual(await factpackBundleErrors(fp), []);
  assert.equal(fp.source_bundle.sha256, ob.manifest.sha256);
});

const invalidDir = new URL("invalid/", EX);
for (const item of load("invalid/index.json") as { file: string; kind: string; reason: string }[]) {
  test(`거부: ${item.file} (${item.reason})`, async () => {
    const doc = load(`invalid/${item.file}`);
    const errors = item.kind === "outbound" ? await outboundBundleErrors(doc) : await factpackBundleErrors(doc);
    assert.ok(errors.length > 0, "오류가 하나 이상 나와야 함");
  });
}

test("invalid/의 모든 파일이 index.json에 등록돼 있다", () => {
  const files = readdirSync(invalidDir).filter((f) => f.endsWith(".json") && f !== "index.json").sort();
  const listed = (load("invalid/index.json") as { file: string }[]).map((i) => i.file).sort();
  assert.deepEqual(files, listed);
});
