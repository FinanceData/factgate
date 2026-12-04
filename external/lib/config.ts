/** 서버 환경변수 (PRD §5.5). 키 값 자체는 어디에도 돌려주지 않는다. */
import { LinerCollector } from "./collectors/liner.ts";
import { MockCollector } from "./collectors/mock.ts";
import type { Collector } from "./collectors/types.ts";

export const VERSION = "0.1.0";

function intEnv(name: string, def: number, min: number, max: number): number {
  const v = Number.parseInt(process.env[name] ?? "", 10);
  return Number.isFinite(v) ? Math.min(max, Math.max(min, v)) : def;
}

export function settings() {
  const forced = process.env.FACTGATE_COLLECTOR;
  const hasKey = !!process.env.LINER_API_KEY;
  const collector: "liner" | "mock" = forced === "mock" || !hasKey ? "mock" : "liner";
  return {
    collector,
    /** 강제로 liner를 골랐는데 키가 없으면 화면에 알린다 */
    misconfigured: forced === "liner" && !hasKey,
    maxClaims: intEnv("FACTGATE_MAX_CLAIMS", 200, 1, 500),
    ttlDays: intEnv("FACTGATE_PACK_TTL_DAYS", 90, 1, 3650),
    mockDelayMs: intEnv("FACTGATE_MOCK_DELAY_MS", 400, 0, 10_000),
  };
}

export function getCollector(): Collector {
  const s = settings();
  return s.collector === "liner" ? new LinerCollector(process.env.LINER_API_KEY!) : new MockCollector(s.mockDelayMs);
}
