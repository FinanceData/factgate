/**
 * 접근 제어 (EX-7). FACTGATE_ACCESS_TOKEN이 있으면 모든 경로에 Basic 인증을 요구한다.
 * 사용자 이름은 아무 값이나 되고 비밀번호가 토큰과 같아야 한다. Vercel Deployment Protection과 함께 쓸 수 있다.
 * (Next.js 16에서 middleware.ts가 proxy.ts로 이름이 바뀌었다)
 */
import { type NextRequest, NextResponse } from "next/server";
import { isAuthorized } from "./lib/auth.ts";

export function proxy(request: NextRequest) {
  if (isAuthorized(request.headers.get("authorization"), process.env.FACTGATE_ACCESS_TOKEN)) return NextResponse.next();
  return new NextResponse("인증이 필요합니다", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="FactGate External", charset="UTF-8"', "Cache-Control": "no-store" },
  });
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
