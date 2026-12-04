import { VERSION, settings } from "@/lib/config.ts";

export const dynamic = "force-dynamic";

/** 키 값은 돌려주지 않고, 어떤 수집기로 동작하는지만 알린다. */
export function GET() {
  const s = settings();
  return Response.json(
    { collector: s.collector, version: VERSION, max_claims: s.maxClaims, ttl_days: s.ttlDays, misconfigured: s.misconfigured },
    { headers: { "Cache-Control": "no-store" } },
  );
}
