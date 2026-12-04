"""FactGate Internal 업무 단계. CLI와 Streamlit 화면이 같은 함수를 쓴다.

모든 단계는 SQLite 트랜잭션 하나로 기록되고, 같은 트랜잭션 안에서 감사 로그가 한 줄씩 붙는다.
경계를 넘는 파일(반출 묶음)은 보안 담당자의 승인 기록(approval_id)이 있어야만 만들어진다(I5).
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import audit
from .apply import Finding, apply_factpacks, report_markdown
from .config import Settings, read_list
from .contracts import ContractError, now_iso
from .extract import extract_from_blocks
from .gates import (batch_check, export_outbound, inbound_bundle_check, inbound_check, load_allowed_domains,
                    outbound_check)
from .ingest import IngestError, ingest_bytes
from .llm import LLMConfigError, LocalLLM, check_model_roles, get_llm, llm_from_config, model_capabilities, normalize_base_url
from .models import Claim, FactPack, MappingRow, OutboundClaim, new_id
from .store import Store, dumps, loads
from .synthesize import SynthOptions, synthesize
from .users import User, set_password


class WorkflowError(ValueError):
    pass


@dataclass
class IngestReport:
    filename: str
    doc_id: str | None
    status: str  # "ok" | "duplicate" | "error"
    message: str = ""
    text_blocks: int = 0
    table_blocks: int = 0


@dataclass
class Progress:
    """주장 추출 진행 상황. done_blocks / total_blocks 가 전체 진행률."""
    total_blocks: int
    total_docs: int
    done_blocks: int = 0
    doc_no: int = 0
    filename: str = ""
    location: str = ""

    @property
    def ratio(self) -> float:
        return self.done_blocks / self.total_blocks if self.total_blocks else 1.0


@dataclass
class StepProgress:
    """합성·점검처럼 단계가 있는 작업의 진행 상황. 단계(stage)마다 done / total."""
    stage: str
    done: int
    total: int
    detail: str = ""

    @property
    def ratio(self) -> float:
        return self.done / self.total if self.total else 1.0


def _status_counts(results: list[dict]) -> dict:
    c = Counter(r["status"] for r in results)
    return {k: c.get(k, 0) for k in ("pass", "warn", "block")}


class FactGate:
    def __init__(self, settings: Settings | None = None, llm: LocalLLM | None | str = "auto"):
        self.s = settings or Settings()
        self.s.ensure_dirs()
        self.store = Store(self.s.db_path)
        self.llm = get_llm(self.s.llm_config_path) if llm == "auto" else llm

    # ---------------- 설정 파일 ----------------

    def sensitive_terms(self) -> list[str]:
        return read_list(self.s.sensitive_terms_path)

    def decoy_pool(self) -> list[str]:
        return read_list(self.s.decoys_path)

    def allowed_domains(self) -> list[str]:
        return load_allowed_domains(self.s.allowed_domains_path)

    # ---------------- ① 수집 ----------------

    def ingest(self, files: list[tuple[str, bytes]], actor: str) -> list[IngestReport]:
        reports = []
        for filename, data in files:
            try:
                doc = ingest_bytes(filename, data)
            except IngestError as e:
                reports.append(IngestReport(filename, None, "error", str(e)))
                continue
            dup = self.store.one("SELECT doc_id FROM documents WHERE sha256 = ?", doc.sha256)
            if dup:
                reports.append(IngestReport(filename, dup["doc_id"], "duplicate", "이미 올린 문서"))
                continue
            doc_id = new_id("d")
            (self.s.uploads_dir / f"{doc_id}.{doc.fmt}").write_bytes(data)
            with self.store.tx() as c:
                c.execute("INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (doc_id, doc.filename, doc.fmt, doc.sha256, actor, now_iso(),
                           len(doc.text_blocks), len(doc.table_blocks)))
                c.executemany("INSERT INTO blocks VALUES (?, ?, ?, ?, ?)",
                              [(doc_id, i, b.kind, b.location, b.text) for i, b in enumerate(doc.blocks)])
                audit.append(c, actor, "ingest", {"doc_id": doc_id, "filename": doc.filename, "sha256": doc.sha256,
                                                  "text_blocks": len(doc.text_blocks),
                                                  "table_blocks": len(doc.table_blocks)})
            reports.append(IngestReport(filename, doc_id, "ok", "", len(doc.text_blocks), len(doc.table_blocks)))
        return reports

    # ---------------- ① 주장 추출 ----------------

    def extract(self, actor: str, doc_ids: list[str] | None = None, on_progress=None) -> dict:
        """아직 주장을 뽑지 않은 문서에서 추출한다. 표 블록은 정형 데이터라 MVP에서는 건너뛴다.

        on_progress(Progress)는 시작할 때와 블록 하나를 끝낼 때마다 불린다(화면 진행 표시용).
        """
        rows = self.store.all("SELECT doc_id, filename FROM documents "
                              "WHERE doc_id NOT IN (SELECT DISTINCT doc_id FROM claims) ORDER BY rowid")
        targets = [(r["doc_id"], r["filename"]) for r in rows if doc_ids is None or r["doc_id"] in doc_ids]
        work = {doc_id: [(b["location"], b["text"]) for b in self.store.all(
            "SELECT location, text FROM blocks WHERE doc_id = ? AND kind = 'text' ORDER BY idx", doc_id)]
            for doc_id, _ in targets}
        prog = Progress(total_blocks=sum(len(b) for b in work.values()), total_docs=len(targets))
        if on_progress:
            on_progress(prog)
        summary = {}
        for doc_no, (doc_id, filename) in enumerate(targets, 1):
            blocks = work[doc_id]
            prog.doc_no, prog.filename = doc_no, filename

            def tick(location, prog=prog):
                prog.done_blocks += 1
                prog.location = location
                if on_progress:
                    on_progress(prog)

            fallbacks: list[str] = []
            claims = extract_from_blocks(doc_id, blocks, self.llm, on_fallback=lambda loc, why: fallbacks.append(loc),
                                         on_block=tick)
            with self.store.tx() as c:
                c.executemany("INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                              [(x.claim_id, x.doc_id, x.location, x.text, x.kind, x.reason, x.method) for x in claims])
                info = {"doc_id": doc_id, "claims": len(claims),
                        "external": sum(x.kind == "external" for x in claims), "llm_fallback_blocks": len(fallbacks)}
                audit.append(c, actor, "extract", info)
            summary[doc_id] = info
        return summary

    def reclassify(self, claim_id: str, kind: str, actor: str) -> None:
        if kind not in ("external", "internal"):
            raise WorkflowError("kind는 external 또는 internal")
        if self.store.one("SELECT 1 FROM mapping WHERE source_claim_id = ?", claim_id):
            raise WorkflowError("이미 합성한 주장은 분류를 바꿀 수 없습니다")
        with self.store.tx() as c:
            n = c.execute("UPDATE claims SET kind = ?, edited_by = ? WHERE claim_id = ?", (kind, actor, claim_id)).rowcount
            if not n:
                raise WorkflowError(f"없는 주장: {claim_id}")
            audit.append(c, actor, "reclassify", {"claim_id": claim_id, "kind": kind})

    # ---------------- ② 합성 + 반출 게이트 점검 ----------------

    def synthesize(self, actor: str, opts: SynthOptions | None = None, doc_ids: list[str] | None = None,
                   on_progress=None) -> str:
        """외부 검증 가능 주장을 합성하고 반출 게이트 자동 점검까지 한다.

        on_progress(StepProgress)는 단계 '합성'(원 주장마다)과 '점검'(페이크 포함 반출 후보마다)에서 불린다.
        """
        opts = opts or SynthOptions(decoy_ratio=self.s.decoy_ratio)
        rows = self.store.all("SELECT * FROM claims WHERE kind = 'external' "
                              "AND claim_id NOT IN (SELECT source_claim_id FROM mapping) ORDER BY rowid")
        claims = [Claim(r["claim_id"], r["doc_id"], r["location"], r["text"], r["kind"], r["reason"], r["method"])
                  for r in rows if doc_ids is None or r["doc_id"] in doc_ids]
        if not claims:
            raise WorkflowError("합성할 외부 검증 가능 주장이 없습니다 (추출을 먼저 하거나, 이미 모두 합성됨)")
        terms = self.sensitive_terms()
        report = on_progress or (lambda p: None)
        done = [0]
        report(StepProgress("합성", 0, len(claims)))

        def claim_done(c):
            done[0] += 1
            report(StepProgress("합성", done[0], len(claims), c.location))

        res = synthesize(claims, terms, self.decoy_pool(), opts, self.llm, on_claim=claim_done)
        mp = {m.out_claim_id: m for m in res.mapping}
        checks = []
        report(StepProgress("점검", 0, len(res.outbound)))
        for i, o in enumerate(res.outbound, 1):
            checks.append(outbound_check(o, mp, terms, self.llm, self.s.sim_jaccard, self.s.sim_cosine))
            report(StepProgress("점검", i, len(res.outbound)))
        batch = batch_check(res.outbound, res.mapping, opts.decoy_ratio, self.s.max_claims_per_bundle)
        run_id = new_id("run")
        now = now_iso()
        with self.store.tx() as c:
            c.execute("INSERT INTO synth_runs VALUES (?, ?, ?, ?)", (run_id, now, actor, dumps(asdict(opts))))
            c.executemany("INSERT INTO synth_claims VALUES (?, ?, ?, ?, ?, ?, ?)",
                          [(o.claim_id, run_id, o.text, o.lang, o.mode, int(o.is_decoy),
                            mp[o.claim_id].level if o.claim_id in mp else 0) for o in res.outbound])
            c.executemany("INSERT INTO mapping VALUES (?, ?, ?, ?, ?, ?, ?)",
                          [(m.out_claim_id, m.source_claim_id, m.doc_id, m.original_text, m.generalized_text,
                            m.level, dumps(m.changes)) for m in res.mapping])
            c.executemany("INSERT INTO gate_results VALUES (?, 'out', ?, ?, ?, ?, ?)",
                          [(r["claim_id"], r["status"], dumps(r["blocks"]), dumps(r["warns"]),
                            dumps({"similarity": r["similarity"], "cosine": r["cosine"], "redteam": r["redteam"]}), now)
                           for r in checks])
            c.execute("INSERT INTO gate_results VALUES (?, 'out_batch', ?, '[]', ?, ?, ?)",
                      (run_id, batch["status"], dumps(batch["warns"]), dumps({**batch, "notes": res.notes}), now))
            audit.append(c, actor, "synthesize", {"run_id": run_id, "real": batch["real"], "decoys": batch["decoys"],
                                                  "options": asdict(opts), "checks": _status_counts(checks),
                                                  "llm": bool(self.llm)})
        return run_id

    # ---------------- 승인 (반출·반입 공통) ----------------

    def approve(self, gate: str, target_ids: list[str] | str, approver: User, ack_warn: bool = False,
                note: str = "") -> str:
        """target_ids='all'이면 대기 중인 pass 항목 전부(+ack_warn이면 warn까지).

        block은 승인할 수 없다. warn을 승인하려면 ack_warn(사유를 확인했다는 표시)이 필요하다.
        """
        if approver.role != "security":
            raise PermissionError("승인은 보안 담당자(security)만 할 수 있습니다")
        if gate not in ("out", "in"):
            raise WorkflowError("gate는 out 또는 in")
        pending = {r["target_id"]: r["status"] for r in self.store.all(
            "SELECT target_id, status FROM gate_results WHERE gate = ?", gate)}
        done = self._approved_ids(gate)
        if target_ids == "all":
            ids = [i for i, st in pending.items() if i not in done and (st == "pass" or (ack_warn and st == "warn"))]
        else:
            ids = list(dict.fromkeys(target_ids))
        if not ids:
            raise WorkflowError("승인할 항목이 없습니다")
        problems = []
        for i in ids:
            st = pending.get(i)
            if st is None:
                problems.append(f"{i}: 점검 기록이 없음")
            elif i in done:
                problems.append(f"{i}: 이미 승인됨")
            elif st == "block":
                problems.append(f"{i}: block 항목은 승인할 수 없음")
            elif st == "warn" and not ack_warn:
                problems.append(f"{i}: warn 항목은 사유 확인(ack_warn)이 필요")
        if problems:
            raise WorkflowError("; ".join(problems))
        approval_id = new_id("ap")
        with self.store.tx() as c:
            c.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?)",
                      (approval_id, gate, dumps(ids), approver.name, now_iso(), note))
            audit.append(c, approver.name, f"approve_{gate}",
                         {"approval_id": approval_id, "count": len(ids), "ids": ids, "ack_warn": ack_warn, "note": note})
        return approval_id

    def _approved_ids(self, gate: str) -> set[str]:
        out: set[str] = set()
        for r in self.store.all("SELECT target_ids FROM approvals WHERE gate = ?", gate):
            out |= set(loads(r["target_ids"]))
        return out

    # ---------------- ③ 반출 묶음 만들기 ----------------

    def export(self, approval_id: str, actor: str) -> list[dict]:
        ap = self.store.one("SELECT * FROM approvals WHERE approval_id = ? AND gate = 'out'", approval_id)
        if ap is None:
            raise WorkflowError("반출 승인 기록이 없습니다. 반출 묶음은 승인 없이 만들 수 없습니다")
        exported = {i for r in self.store.all("SELECT claim_ids FROM bundles WHERE direction = 'out'")
                    for i in loads(r["claim_ids"])}
        approved = [i for i in loads(ap["target_ids"]) if i not in exported]
        if not approved:
            raise WorkflowError("이 승인 건은 이미 모두 반출 묶음으로 만들어졌습니다")
        rows = {r["out_claim_id"]: r for r in self.store.all(
            f"SELECT * FROM synth_claims WHERE out_claim_id IN ({','.join('?' * len(approved))})", *approved)}
        claims = [OutboundClaim(i, rows[i]["text"], rows[i]["lang"], rows[i]["mode"]) for i in approved]
        size = self.s.max_claims_per_bundle
        chunks = [claims[k:k + size] for k in range(0, len(claims), size)]
        start = datetime.now(timezone.utc)
        out = []
        for n, chunk in enumerate(chunks):
            bundle = export_outbound(chunk, {x.claim_id for x in chunk}, self.s.pack_ttl_days)
            path = self.s.outbox_dir / f"{bundle['bundle_id']}.json"
            path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
            send_after = (start + timedelta(hours=n * self.s.send_interval_hours)).replace(microsecond=0)
            send_after_s = send_after.isoformat().replace("+00:00", "Z")
            ids = [x.claim_id for x in chunk]
            with self.store.tx() as c:
                c.execute("INSERT INTO bundles VALUES (?, 'out', ?, ?, ?, NULL, ?, ?, ?)",
                          (bundle["bundle_id"], bundle["manifest"]["sha256"], str(path), approval_id, dumps(ids),
                           bundle["created_at"], send_after_s))
                audit.append(c, actor, "export", {"bundle_id": bundle["bundle_id"], "sha256": bundle["manifest"]["sha256"],
                                                  "approval_id": approval_id, "claims": len(ids),
                                                  "send_after": send_after_s})
            out.append({"bundle_id": bundle["bundle_id"], "path": str(path), "claims": len(ids),
                        "sha256": bundle["manifest"]["sha256"], "send_after": send_after_s})
        return out

    def export_records(self) -> list[dict]:
        return [{"bundle_id": r["bundle_id"], "sha256": r["sha256"], "claim_ids": loads(r["claim_ids"])}
                for r in self.store.all("SELECT * FROM bundles WHERE direction = 'out'")]

    # ---------------- ⑤ 반입 게이트 점검 ----------------

    def receive(self, bundle: dict, actor: str) -> dict:
        errors, known = inbound_bundle_check(bundle, self.export_records())
        if not errors and self.store.one("SELECT 1 FROM bundles WHERE bundle_id = ?", bundle["bundle_id"]):
            errors = ["이미 받은 팩트 팩 묶음"]
        if errors:
            with self.store.tx() as c:
                audit.append(c, actor, "inbound_rejected",
                             {"bundle_id": bundle.get("bundle_id") if isinstance(bundle, dict) else None, "errors": errors})
            raise ContractError(errors)
        allowed = self.allowed_domains()
        checks = [inbound_check(p, known, allowed) for p in bundle["packs"]]
        path = self.s.inbox_dir / f"{bundle['bundle_id']}.json"
        path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        now = now_iso()
        with self.store.tx() as c:
            c.execute("INSERT INTO bundles VALUES (?, 'in', ?, ?, NULL, ?, ?, ?, NULL)",
                      (bundle["bundle_id"], bundle["manifest"]["sha256"], str(path),
                       bundle["source_bundle"]["bundle_id"], dumps([p["claim_id"] for p in bundle["packs"]]),
                       bundle["created_at"]))
            c.executemany("INSERT INTO factpacks VALUES (?, ?, ?, ?)",
                          [(p["pack_id"], bundle["bundle_id"], p["claim_id"], dumps(p)) for p in bundle["packs"]])
            c.executemany("INSERT INTO gate_results VALUES (?, 'in', ?, ?, ?, '{}', ?)",
                          [(r["pack_id"], r["status"], dumps(r["blocks"]), dumps(r["warns"]), now) for r in checks])
            audit.append(c, actor, "inbound", {"bundle_id": bundle["bundle_id"], "packs": len(checks),
                                               "source_bundle": bundle["source_bundle"]["bundle_id"],
                                               "checks": _status_counts(checks)})
        return {"bundle_id": bundle["bundle_id"], "packs": len(checks), "checks": _status_counts(checks)}

    # ---------------- ⑥ 내부 적용 ----------------

    def apply(self, approval_id: str, actor: str) -> list[Finding]:
        ap = self.store.one("SELECT * FROM approvals WHERE approval_id = ? AND gate = 'in'", approval_id)
        if ap is None:
            raise WorkflowError("반입 승인 기록이 없습니다")
        done = {r["pack_id"] for r in self.store.all("SELECT pack_id FROM findings")}
        ids = [i for i in loads(ap["target_ids"]) if i not in done]
        packs = [FactPack.from_dict(loads(r["json"])) for r in self.store.all(
            f"SELECT json FROM factpacks WHERE pack_id IN ({','.join('?' * len(ids))})", *ids)] if ids else []
        mapping = [MappingRow(r["out_claim_id"], r["doc_id"], r["source_claim_id"], r["original_text"],
                              r["generalized_text"], r["level"], loads(r["changes"]))
                   for r in self.store.all("SELECT * FROM mapping")]
        findings = apply_factpacks(packs, mapping, self.llm)  # 페이크 팩은 대응표에 없어 여기서 버려진다
        src = {m.out_claim_id: m.source_claim_id for m in mapping}
        pack_claim = {p.pack_id: p.claim_id for p in packs}
        now = now_iso()
        with self.store.tx() as c:
            c.executemany("INSERT INTO findings VALUES (?, ?, ?, ?, ?)",
                          [(f.pack_id, src[pack_claim[f.pack_id]], f.verdict, dumps(asdict(f)), now) for f in findings])
            audit.append(c, actor, "apply", {"approval_id": approval_id, "packs": len(packs),
                                             "findings": len(findings),
                                             "verdicts": dict(Counter(f.verdict for f in findings))})
        return findings

    def findings(self) -> list[Finding]:
        return [Finding(**loads(r["json"])) for r in self.store.all("SELECT json FROM findings ORDER BY rowid")]

    def report(self) -> str:
        names = {r["doc_id"]: r["filename"] for r in self.store.all("SELECT doc_id, filename FROM documents")}
        fs = self.findings()
        for f in fs:
            f.doc_id = f"{names.get(f.doc_id, f.doc_id)} ({f.doc_id})"
        return report_markdown(fs)

    def update_sensitive_terms(self, text: str, actor: str) -> int:
        """민감어 사전 저장. 감사 로그에는 단어가 아니라 개수와 해시만 남긴다."""
        import hashlib
        terms = [t.strip() for t in text.splitlines() if t.strip() and not t.strip().startswith("#")]
        header = "# 회사·거래처·프로젝트 고유명사 사전 (반출 문장에 남으면 차단)\n"
        self.s.sensitive_terms_path.write_text(header + "\n".join(terms) + "\n", encoding="utf-8")
        with self.store.tx() as c:
            audit.append(c, actor, "sensitive_terms_update",
                         {"count": len(terms), "sha256": hashlib.sha256("\n".join(terms).encode()).hexdigest()})
        return len(terms)

    # ---------------- 로컬 LLM 연결 ----------------

    def set_llm(self, actor: User, url: str, model: str, embed_model: str | None = None,
                allowed_hosts: list[str] | None = None) -> LocalLLM | None:
        """화면에서 고른 로컬 LLM 연결을 llm.json에 저장하고 바로 쓴다. url이나 model이 비면 LLM을 끈다.

        LLM에는 원문 문서가 그대로 들어가므로 보안 담당자만 바꿀 수 있고, 주소는 망 안 주소 검사(I2)를 거친다.
        """
        if actor.role != "security":
            raise PermissionError("로컬 LLM 연결은 보안 담당자(security)만 바꿀 수 있습니다")
        cfg = {"url": normalize_base_url(url) if url else "", "model": (model or "").strip(),
               "embed_model": (embed_model or "").strip(),
               "allowed_hosts": sorted({h.strip().lower() for h in allowed_hosts or [] if h.strip()})}
        llm = llm_from_config(cfg)  # 망 밖 주소면 여기서 LLMConfigError, 저장하지 않는다
        if llm is not None:
            # 임베딩 전용 모델을 채팅 모델로 고르는 실수를 막는다(Ollama가 능력 정보를 줄 때만)
            if problems := check_model_roles(model_capabilities(llm.base_url), llm.model, llm.embed_model):
                raise LLMConfigError("; ".join(problems))
        self.s.home.mkdir(parents=True, exist_ok=True)
        self.s.llm_config_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        with self.store.tx() as c:
            audit.append(c, actor.name, "llm_config", {k: cfg[k] for k in ("url", "model", "embed_model", "allowed_hosts")})
        self.llm = llm
        return llm

    # ---------------- 사용자 ----------------

    def reset_password(self, actor: User | None, name: str, password: str, actor_name: str | None = None) -> User:
        """비밀번호 초기화. 화면에서는 보안 담당자(actor)만 할 수 있다.

        CLI처럼 작업 폴더에 직접 접근하는 관리자는 actor=None, actor_name으로 부른다.
        그 사용자의 로그인 유지 토큰은 모두 무효가 되고, 감사 로그에는 비밀번호 없이 누가 누구를 초기화했는지만 남는다.
        """
        from . import sessions
        if actor is not None and actor.role != "security":
            raise PermissionError("비밀번호 초기화는 보안 담당자(security)만 할 수 있습니다")
        user = set_password(self.s.users_path, name, password)
        ended = sessions.revoke_user(self.s.sessions_path, name)
        with self.store.tx() as c:
            audit.append(c, actor.name if actor else (actor_name or "cli"), "password_reset",
                         {"user": name, "sessions_ended": ended})
        return user

    # ---------------- 초기화 ----------------

    # 외래 키 순서(참조하는 쪽부터). 감사 로그·사용자·설정 파일은 지우지 않는다.
    RESET_TABLES = ("findings", "factpacks", "bundles", "approvals", "gate_results", "mapping",
                    "synth_claims", "synth_runs", "claims", "blocks", "documents")

    def reset_documents(self, actor: User) -> dict:
        """가져온 문서와 거기서 나온 주장·합성·승인·묶음·팩트 팩·대조 결과를 모두 지운다.

        올린 원본 파일(uploads)과 반출·반입 묶음 파일(outbox·inbox)도 지운다. 감사 로그는 남기고,
        초기화했다는 기록(지운 건수)을 한 줄 덧붙인다.
        """
        if actor.role != "security":
            raise PermissionError("초기화는 보안 담당자(security)만 할 수 있습니다")
        files = [p for d in (self.s.uploads_dir, self.s.outbox_dir, self.s.inbox_dir) for p in d.glob("*") if p.is_file()]
        with self.store.tx() as c:
            counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in self.RESET_TABLES}
            for t in self.RESET_TABLES:
                c.execute(f"DELETE FROM {t}")
            counts["files"] = len(files)
            audit.append(c, actor.name, "reset_documents", counts)
        # DB 기록이 확정된 뒤에 파일을 지운다(트랜잭션이 실패하면 파일도 남는다)
        for p in files:
            p.unlink(missing_ok=True)
        return counts

    # ---------------- 감사 ----------------

    def audit_rows(self, limit: int = 200) -> list[dict]:
        return [dict(r) for r in self.store.all("SELECT seq, ts, actor, action, payload, hash FROM audit_log "
                                                "ORDER BY seq DESC LIMIT ?", limit)]

    def verify_audit(self) -> list[str]:
        return audit.verify(self.store.conn)
