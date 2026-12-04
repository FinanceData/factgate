// I3 무상태·무기록: 서버 코드에서 요청 내용이 로그로 남지 않게 console 호출을 막는다.
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

const root = new URL("..", import.meta.url).pathname;

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) return f === "node_modules" ? [] : files(p);
    return /\.(ts|tsx)$/.test(f) && !f.endsWith(".test.ts") ? [p] : [];
  });
}

test("app/, lib/, proxy.ts에 console 호출이 없다", () => {
  const targets = [...files(join(root, "app")), ...files(join(root, "lib")), join(root, "proxy.ts")];
  const hits = targets.filter((p) => /\bconsole\.(log|info|warn|error|debug)\s*\(/.test(readFileSync(p, "utf8")));
  assert.deepEqual(hits, []);
});
