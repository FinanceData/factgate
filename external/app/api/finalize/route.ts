import { handleFinalize } from "@/lib/api.ts";
import { getCollector } from "@/lib/config.ts";
import { json, readJson } from "../_util.ts";

export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const r = await readJson(req, 4 * 1024 * 1024);
  if ("error" in r) return r.error;
  return json(await handleFinalize(r.body, getCollector()));
}
