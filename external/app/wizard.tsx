"use client";

import { strToU8, zipSync } from "fflate";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FactPack, FactPackBundle, OutboundBundle, OutboundClaim } from "@/lib/contracts/ts/types.ts";
import { outboundBundleErrors } from "@/lib/contracts/ts/validate.ts";
import { type ClaimState, type CollectOutcome, estimate, runCollect } from "@/lib/runner.ts";

const CONCURRENCY = 3;
const STATUS_LABEL: Record<ClaimState["status"], string> = {
  pending: "대기", running: "진행", retrying: "재시도", done: "완료", failed: "실패",
};

interface Props {
  maxClaims: number;
  ttlDays: number;
  collector: "liner" | "mock";
}

type Saved = Record<string, { pack: FactPack; raw?: unknown }>;

const storageKey = (b: OutboundBundle) => `factgate:${b.bundle_id}:${b.manifest.sha256}`;

function loadSaved(b: OutboundBundle): Saved {
  try {
    return JSON.parse(sessionStorage.getItem(storageKey(b)) ?? "{}") as Saved;
  } catch {
    return {};
  }
}

function save(b: OutboundBundle, states: Record<string, ClaimState>) {
  const done = Object.values(states).filter((s) => s.status === "done" && s.pack);
  const withRaw: Saved = Object.fromEntries(done.map((s) => [s.claim_id, { pack: s.pack!, raw: s.raw }]));
  try {
    sessionStorage.setItem(storageKey(b), JSON.stringify(withRaw));
  } catch {
    // 용량이 모자라면 응답 원본은 빼고 팩만 보관한다
    try {
      sessionStorage.setItem(storageKey(b), JSON.stringify(Object.fromEntries(done.map((s) => [s.claim_id, { pack: s.pack! }]))));
    } catch {
      /* 보관 실패는 수집에 영향 없음 */
    }
  }
}

function download(name: string, data: BlobPart, type: string) {
  const url = URL.createObjectURL(new Blob([data], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "미상";
  }
}

function fmtDuration(sec: number): string {
  if (sec < 60) return `${sec}초`;
  const m = Math.round(sec / 60);
  return m < 60 ? `약 ${m}분` : `약 ${Math.floor(m / 60)}시간 ${m % 60}분`;
}

async function callCollect(claim: OutboundClaim, ttlDays?: number): Promise<CollectOutcome> {
  const res = await fetch("/api/collect", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...claim, ...(ttlDays ? { ttl_days: ttlDays } : {}) }),
  });
  let body: { pack?: FactPack; raw?: unknown; error?: CollectOutcome["error"] } | null = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  if (res.ok && body?.pack) return { ok: true, pack: body.pack, raw: body.raw };
  // 함수 시간 초과(504) 같은 플랫폼 오류는 JSON이 아닐 수 있다
  const retryable = res.status === 429 || res.status >= 500;
  return { ok: false, error: body?.error ?? { code: `http_${res.status}`, message: `서버 응답 ${res.status}`, retryable } };
}

export default function Wizard({ maxClaims, ttlDays, collector }: Props) {
  const [fileName, setFileName] = useState("");
  const [bundle, setBundle] = useState<OutboundBundle | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [checking, setChecking] = useState(false);
  const [restored, setRestored] = useState(0);
  const [states, setStates] = useState<Record<string, ClaimState>>({});
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<FactPackBundle | null>(null);
  const [finalErrors, setFinalErrors] = useState<string[]>([]);
  const [over, setOver] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const claims = bundle?.claims ?? [];
  const list = claims.map((c) => states[c.claim_id] ?? { claim_id: c.claim_id, status: "pending" as const, attempts: 0 });
  const nDone = list.filter((s) => s.status === "done").length;
  const nFailed = list.filter((s) => s.status === "failed").length;
  const remaining = claims.filter((c) => states[c.claim_id]?.status !== "done");
  const est = estimate(remaining.length, CONCURRENCY);
  const tooMany = claims.length > maxClaims;
  const step = result ? 3 : bundle ? 2 : 1;

  const dist = useMemo(() => {
    const d: Record<string, number> = {};
    for (const c of claims) d[`${c.lang}·${c.mode}`] = (d[`${c.lang}·${c.mode}`] ?? 0) + 1;
    return Object.entries(d).map(([k, v]) => `${k} ${v}`).join(", ");
  }, [claims]);

  useEffect(() => {
    if (bundle && Object.keys(states).length) save(bundle, states);
  }, [bundle, states]);

  const reset = () => {
    abortRef.current?.abort();
    setBundle(null); setErrors([]); setStates({}); setResult(null); setFinalErrors([]); setRestored(0);
  };

  const onFile = useCallback(async (file: File) => {
    reset();
    setFileName(file.name);
    setChecking(true);
    try {
      let doc: unknown;
      try {
        doc = JSON.parse(await file.text());
      } catch {
        setErrors(["JSON 파일이 아닙니다"]);
        return;
      }
      // 브라우저에서 먼저, 서버에서 한 번 더 같은 계약으로 검증한다 (EX-1)
      const local = await outboundBundleErrors(doc);
      if (local.length) {
        setErrors(local);
        return;
      }
      const res = await fetch("/api/validate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(doc) });
      const v = (await res.json().catch(() => null)) as { ok?: boolean; errors?: string[]; error?: { message: string } } | null;
      if (!res.ok || !v?.ok) {
        setErrors(v?.errors ?? [v?.error?.message ?? `서버 검증 실패 (${res.status})`]);
        return;
      }
      const b = doc as OutboundBundle;
      const saved = loadSaved(b);
      const init: Record<string, ClaimState> = {};
      for (const c of b.claims) {
        const s = saved[c.claim_id];
        if (s?.pack) init[c.claim_id] = { claim_id: c.claim_id, status: "done", attempts: 0, pack: s.pack, raw: s.raw };
      }
      setRestored(Object.keys(init).length);
      setStates(init);
      setBundle(b);
    } finally {
      setChecking(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const start = async () => {
    if (!bundle || running) return;
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setRunning(true);
    setResult(null);
    try {
      await runCollect(remaining, {
        concurrency: CONCURRENCY,
        maxRetries: 2,
        ttlDays: bundle.options?.pack_ttl_days,
        signal: ctrl.signal,
        call: callCollect,
        onUpdate: (s) => setStates((prev) => ({ ...prev, [s.claim_id]: s })),
      });
    } finally {
      setRunning(false);
    }
  };

  const stop = () => abortRef.current?.abort();

  const finalize = async () => {
    if (!bundle) return;
    setFinalErrors([]);
    const packs = claims.map((c) => states[c.claim_id]).filter((s) => s?.status === "done" && s.pack).map((s) => s!.pack!);
    const res = await fetch("/api/finalize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_bundle: { bundle_id: bundle.bundle_id, sha256: bundle.manifest.sha256 }, packs }),
    });
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      setFinalErrors(body?.errors ?? [body?.error?.message ?? `묶음 생성 실패 (${res.status})`]);
      return;
    }
    setResult(body as FactPackBundle);
  };

  const downloadRaw = () => {
    const files: Record<string, Uint8Array> = {};
    for (const s of list) if (s.status === "done" && s.raw !== undefined) files[`${s.claim_id}.json`] = strToU8(JSON.stringify(s.raw, null, 2));
    download(`${bundle!.bundle_id}_raw_responses.zip`, zipSync(files) as BlobPart, "application/zip");
  };
  const nRaw = list.filter((s) => s.status === "done" && s.raw !== undefined).length;

  return (
    <>
      <ol className="steps" aria-label="진행 단계">
        <li className={step === 1 ? "on" : "done"}>① 반출 묶음 올리기</li>
        <li className={step === 2 ? "on" : step > 2 ? "done" : ""}>② 근거 수집</li>
        <li className={step === 3 ? "on" : ""}>③ 팩트 팩 내려받기</li>
      </ol>

      <section className="card">
        <h2>① 반출 묶음 올리기</h2>
        <div
          className={`drop ${over ? "over" : ""}`}
          role="button"
          tabIndex={0}
          aria-label="반출 묶음 파일 선택"
          onClick={() => inputRef.current?.click()}
          onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files[0]; if (f) onFile(f); }}
        >
          <input
            ref={inputRef}
            type="file"
            accept=".json,application/json"
            data-testid="bundle-input"
            onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ""; }}
          />
          {checking ? "검증 중…" : fileName ? `${fileName} — 다른 파일을 올리려면 누르거나 끌어 놓으세요` : "outbound 묶음(ob-….json)을 끌어 놓거나 눌러서 고르세요"}
        </div>
        {errors.length > 0 && (
          <div className="banner bad" style={{ marginTop: 12 }} role="alert">
            묶음을 받을 수 없습니다.
            <ul className="errors">{errors.slice(0, 20).map((e) => <li key={e}>{e}</li>)}</ul>
          </div>
        )}
        {bundle && (
          <>
            <div className="stats">
              <div className="stat"><div className="k">묶음</div><div className="v mono" style={{ fontSize: 15 }}>{bundle.bundle_id}</div></div>
              <div className="stat"><div className="k">주장 수</div><div className="v">{claims.length}</div></div>
              <div className="stat"><div className="k">언어·모드</div><div className="v" style={{ fontSize: 15 }}>{dist}</div></div>
              <div className="stat"><div className="k">내용 해시</div><div className="v" style={{ fontSize: 15, color: "var(--ok)" }}>일치 ✓</div></div>
              <div className="stat"><div className="k">남은 예상 시간</div><div className="v">{fmtDuration(est.seconds)}</div></div>
              <div className="stat"><div className="k">예상 비용{collector === "mock" ? " (모의: 0)" : ""}</div><div className="v">${est.usd.toFixed(2)}</div></div>
            </div>
            <p className="muted">
              예상치는 주장당 중간값 30초 ÷ 동시 {CONCURRENCY}건, 호출 1천 건당 약 $3 기준입니다. 팩 유효기간 {bundle.options?.pack_ttl_days ?? ttlDays}일.
            </p>
            {tooMany && <div className="banner bad">주장 {claims.length}개가 이 배포의 묶음 상한({maxClaims})을 넘습니다. 망 안에서 묶음을 나눠 다시 내보내세요.</div>}
            {restored > 0 && <div className="banner ok">이 탭에 보관된 진행분 {restored}건을 이어서 씁니다.</div>}
          </>
        )}
      </section>

      {bundle && !tooMany && (
        <section className="card">
          <h2>② 근거 수집</h2>
          <div className="row">
            <button className="primary" onClick={start} disabled={running || remaining.length === 0}>
              {remaining.length === 0 ? "모두 수집됨"
                : nFailed > 0 && !running ? `실패·남은 ${remaining.length}건 다시 실행`
                : nDone > 0 ? `남은 ${remaining.length}건 이어서 수집` : `수집 시작 (${remaining.length}건)`}
            </button>
            <button onClick={stop} disabled={!running}>중지</button>
            <span className="muted" aria-live="polite">완료 {nDone} · 실패 {nFailed} · 전체 {claims.length}</span>
          </div>
          <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={claims.length} aria-valuenow={nDone}>
            <div style={{ width: `${claims.length ? (nDone / claims.length) * 100 : 0}%` }} />
          </div>
          <table>
            <thead>
              <tr><th>상태</th><th>합성 주장</th><th>답변 요약</th><th style={{ textAlign: "right" }}>근거</th><th>출처</th></tr>
            </thead>
            <tbody>
              {claims.map((c) => {
                const s = states[c.claim_id] ?? { status: "pending" as const, attempts: 0 };
                const p = s.pack;
                const domains = p ? Array.from(new Set(p.sources.map((x) => host(x.url)))).slice(0, 3) : [];
                return (
                  <tr key={c.claim_id} data-testid={`row-${c.claim_id}`}>
                    <td>
                      <span className={`badge ${s.status}`}>{STATUS_LABEL[s.status]}</span>
                      {s.attempts > 1 && <div className="muted">{s.attempts}회 시도</div>}
                    </td>
                    <td className="claim">{c.text}<div className="muted mono">{c.claim_id}</div></td>
                    <td className="claim">
                      {p ? (p.answer ? `${p.answer.slice(0, 110)}${p.answer.length > 110 ? "…" : ""}` : "미상")
                        : s.error ? <span style={{ color: "var(--bad)" }}>{s.error.message} ({s.error.code})</span> : ""}
                    </td>
                    <td className="num">{p ? p.evidence.length : ""}</td>
                    <td>{p ? (domains.length ? domains.join(", ") : "미상") : ""}
                      {p && p.sources.some((x) => !x.date) && <div className="muted">발행일 일부 미상</div>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
      )}

      {bundle && !tooMany && nDone > 0 && !running && (
        <section className="card">
          <h2>③ 팩트 팩 내려받기</h2>
          {nFailed > 0 && (
            <div className="banner warn">
              실패한 주장 {nFailed}건은 묶음에 들어가지 않습니다. 위에서 다시 실행하거나, 이대로 만들고 망 안에서 다음 반출 때 다시 보낼 수 있습니다.
            </div>
          )}
          <div className="row">
            <button className="primary" onClick={finalize}>팩트 팩 묶음 만들기 ({nDone}건)</button>
            {result && (
              <button onClick={() => download(`${result.bundle_id}.json`, JSON.stringify(result, null, 2), "application/json")}>
                {result.bundle_id}.json 받기
              </button>
            )}
            {result && nRaw > 0 && <button onClick={downloadRaw}>응답 원본 zip 받기 ({nRaw}건)</button>}
          </div>
          {finalErrors.length > 0 && <ul className="errors">{finalErrors.map((e) => <li key={e}>{e}</li>)}</ul>}
          {result && (
            <p className="muted">
              팩 {result.manifest.pack_count}개 · 해시 <span className="mono">{result.manifest.sha256.slice(0, 16)}…</span> · 수집기 {result.collector.name}.
              이 파일을 망연계로 들여보내면 FactGate Internal 반입 게이트가 반출 기록과 대조합니다. 응답 원본 zip은 감사용이며 들여보낼 필요는 없습니다.
            </p>
          )}
        </section>
      )}
    </>
  );
}
