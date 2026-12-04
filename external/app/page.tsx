import { VERSION, settings } from "@/lib/config.ts";
import Wizard from "./wizard.tsx";

export const dynamic = "force-dynamic";

export default function Page() {
  const s = settings();
  return (
    <main className="wrap">
      <header className="top">
        <h1>FactGate External</h1>
        <span className={`badge ${s.collector === "mock" ? "mock" : "live"}`}>
          {s.collector === "mock" ? "모의 모드" : "라이너 연결"}
        </span>
        <span className="spacer" />
        <a href="/architecture" target="_blank" rel="noreferrer">아키텍처 보기</a>
      </header>
      <p className="lead">
        망 안에서 승인된 반출 묶음을 올리면, 주장마다 외부 근거를 모아 팩트 팩 묶음을 만듭니다. 올린 내용과 결과는 서버에 저장하지 않습니다.
      </p>
      {s.collector === "mock" && (
        <div className="banner warn">
          모의 모드입니다. 외부 API를 부르지 않고 내장된 데모 응답(T1~T6)으로 팩을 만듭니다.
          {s.misconfigured ? " FACTGATE_COLLECTOR=liner인데 LINER_API_KEY가 없습니다." : ""}
        </div>
      )}
      <Wizard maxClaims={s.maxClaims} ttlDays={s.ttlDays} collector={s.collector} />
      <footer>
        v{VERSION} · 서버 함수 1회 = 주장 1건(최대 300초). 브라우저 탭을 닫으면 수집이 멈추고, 같은 탭에서 같은 묶음을 다시 올리면 이어서 할 수 있습니다.
      </footer>
    </main>
  );
}
