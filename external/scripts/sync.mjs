// 저장소의 원본 파일을 external/ 안으로 복사한다. Vercel이 Root Directory(external) 밖을 읽지 않아도 빌드되게 하려는 것.
// 사본은 커밋하고, CI가 `--check`로 원본과 같은지 확인한다. 사본을 직접 고치지 말고 원본을 고친 뒤 `npm run sync`.
import { copyFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const ext = join(here, "..");
const repo = join(ext, "..");
const FILES = [
  ["contracts/ts/canonical.ts", "lib/contracts/ts/canonical.ts"],
  ["contracts/ts/types.ts", "lib/contracts/ts/types.ts"],
  ["contracts/ts/validate.ts", "lib/contracts/ts/validate.ts"],
  ["contracts/ts/index.ts", "lib/contracts/ts/index.ts"],
  ["contracts/schemas/outbound-bundle.v1.schema.json", "lib/contracts/schemas/outbound-bundle.v1.schema.json"],
  ["contracts/schemas/factpack-bundle.v1.schema.json", "lib/contracts/schemas/factpack-bundle.v1.schema.json"],
  ["internal/factgate_internal/data/mock_liner_responses.json", "lib/collectors/mock-responses.json"],
  ["docs/architecture.html", "public/architecture.html"],
];

const check = process.argv.includes("--check");
if (!existsSync(join(repo, "contracts"))) {
  // Vercel에서 저장소 루트가 없으면 커밋된 사본을 그대로 쓴다.
  console.log("sync: 저장소 원본이 없어 커밋된 사본을 씁니다");
  process.exit(0);
}
let stale = 0;
for (const [src, dst] of FILES) {
  const a = readFileSync(join(repo, src));
  const target = join(ext, dst);
  const same = existsSync(target) && readFileSync(target).equals(a);
  if (same) continue;
  if (check) {
    console.error(`sync: ${dst}가 ${src}와 다릅니다. external에서 npm run sync를 실행하세요`);
    stale++;
  } else {
    mkdirSync(dirname(target), { recursive: true });
    copyFileSync(join(repo, src), target);
    console.log(`sync: ${src} → ${dst}`);
  }
}
process.exit(stale ? 1 : 0);
