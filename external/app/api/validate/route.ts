import { handleValidate } from "@/lib/api.ts";
import { settings } from "@/lib/config.ts";
import { json, readJson } from "../_util.ts";

export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const r = await readJson(req, 4 * 1024 * 1024);
  if ("error" in r) return r.error;
  return json(await handleValidate(r.body, settings().maxClaims));
}
