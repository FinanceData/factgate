// 서버 없이 TS 처리부(handleCollect/handleFinalize)로 반출 묶음을 모의 수집한다. 연동 테스트(scripts/interop.sh)용.
// 사용: node external/scripts/collect-mock.ts OUTBOUND.json OUT.json
import { readFileSync, writeFileSync } from "node:fs";
import { handleCollect, handleFinalize, handleValidate } from "../lib/api.ts";
import { MockCollector } from "../lib/collectors/mock.ts";
import type { OutboundBundle } from "../lib/contracts/ts/types.ts";

const [src, out] = process.argv.slice(2);
const ob = JSON.parse(readFileSync(src, "utf8")) as OutboundBundle;
const v = await handleValidate(ob, 500);
if (v.status !== 200) throw new Error(JSON.stringify(v.body));
const mock = new MockCollector();
const packs = [];
for (const c of ob.claims) {
  const r = await handleCollect(c, mock, ob.options?.pack_ttl_days ?? 90);
  if (r.status !== 200) throw new Error(JSON.stringify(r.body));
  packs.push((r.body as { pack: unknown }).pack);
}
const fin = await handleFinalize({ source_bundle: { bundle_id: ob.bundle_id, sha256: ob.manifest.sha256 }, packs }, mock);
if (fin.status !== 200) throw new Error(JSON.stringify(fin.body));
writeFileSync(out, JSON.stringify(fin.body, null, 2));
process.stdout.write(`팩 ${packs.length}개 → ${out}\n`);
