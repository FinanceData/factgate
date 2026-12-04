import { handleCollect } from "@/lib/api.ts";
import { getCollector, settings } from "@/lib/config.ts";
import { json, readJson } from "../_util.ts";

// 주장 1건 = 함수 1회. 라이너 응답은 중간값 약 30초, 최대 300초.
// Hobby 요금제 상한이 300초라 300으로 둔다. Pro 이상이면 330 이상으로 올리고 lib/collectors/liner.ts의 시간 제한도 맞추세요.
export const maxDuration = 300;
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const r = await readJson(req, 16 * 1024);
  if ("error" in r) return r.error;
  return json(await handleCollect(r.body, getCollector(), settings().ttlDays, req.signal));
}
