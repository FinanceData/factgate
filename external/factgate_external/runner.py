"""수집 실행기 (EX-3). 주장마다 외부 API를 한 번씩, 동시성 N으로 부른다.

재시도는 retryable 오류에 한해 최대 max_retries회, 지수 백오프(3초, 6초, Retry-After가 있으면 그 값).
한 주장이 실패해도 나머지는 계속한다. cancel 이벤트가 켜지면 새 호출을 시작하지 않는다.
"""
from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from .collectors import CollectError, Collector
from .contracts import sha256_text
from .factpack import build_factpack
from .fulltext import FullTextFetcher
from .redirects import LinkResolver


@dataclass
class ClaimState:
    claim_id: str
    status: str = "pending"   # pending | running | retrying | done | failed | cancelled
    attempts: int = 0
    pack: dict | None = None
    raw: Any = None
    error: dict | None = field(default=None)


def collect_one(collector: Collector, claim: dict, ttl_days: int,
                resolver: LinkResolver | None = None,
                fulltext: FullTextFetcher | None = None) -> tuple[dict, Any]:
    """주장 1건 = 외부 호출 1회 → (팩, 응답 원본). 실패는 CollectError.

    resolver가 있으면 출처의 검색 리다이렉트 링크(google.com/goto …)를 실제 주소로 바꾼다.
    fulltext가 있으면 근거 지문(발췌)을 출처 페이지의 본문으로 바꾼다. 본문을 제대로 얻은 경우에만 바꾸고,
    얻지 못하면 라이너 발췌를 그대로 둔다(fulltext.py).
    응답 원본(raw)과 raw_response_sha256은 바꾸기 전 그대로 남는다.
    """
    try:
        raw = collector.ask(claim["text"], claim.get("lang", "ko"), claim.get("mode", "general"))
    except CollectError:
        raise
    except Exception:  # 어댑터의 예상 못 한 오류도 주장 텍스트 없이 돌려준다
        raise CollectError("internal", "처리 중 오류", True) from None
    pack = build_factpack(claim["claim_id"], claim["text"], raw.data, sha256_text(raw.text), ttl_days=ttl_days)
    if resolver is not None:
        try:
            resolver.apply(pack)
        except Exception:  # 주소 풀기는 덤이다: 실패해도 팩은 그대로 쓴다(반입 게이트가 경고)
            pass
    if fulltext is not None:
        try:
            fulltext.apply(pack)
        except Exception:  # 본문 가져오기도 덤이다: 실패하면 발췌를 그대로 쓴다
            pass
    return pack, raw.data


def run_collect(claims: list[dict], collector: Collector, ttl_days: int = 90, *,
                concurrency: int = 3, max_retries: int = 2, base_delay: float = 3.0,
                on_update: Callable[[ClaimState], None] | None = None,
                cancel: threading.Event | None = None,
                sleep: Callable[[float], None] | None = None,
                skip: dict[str, ClaimState] | None = None,
                resolver: LinkResolver | None | str = "auto",
                fulltext: FullTextFetcher | None = None) -> list[ClaimState]:
    """skip: 이미 끝난 주장(claim_id → done 상태)은 다시 부르지 않는다(같은 화면에서 이어 하기).

    resolver: 출처 리다이렉트 링크를 풀 LinkResolver. "auto"면 하나 만들어 이번 수집 동안 함께 쓰고, None이면 풀지 않는다.
    fulltext: 근거 지문을 출처 본문으로 바꿀 FullTextFetcher. None이면 라이너 발췌를 그대로 쓴다.
    """
    resolver = LinkResolver() if resolver == "auto" else resolver
    cancel = cancel or threading.Event()
    sleep = sleep or (lambda s: cancel.wait(s))
    lock = threading.Lock()
    states = [replace(skip[c["claim_id"]]) if skip and c["claim_id"] in skip and skip[c["claim_id"]].status == "done"
              else ClaimState(c["claim_id"]) for c in claims]

    def emit(st: ClaimState) -> None:
        if on_update:
            with lock:
                on_update(replace(st))

    def one(i: int) -> None:
        st, claim = states[i], claims[i]
        if st.status == "done":
            return
        while True:
            if cancel.is_set():
                st.status = "cancelled"
                emit(st)
                return
            st.attempts += 1
            st.status = "retrying" if st.attempts > 1 else "running"
            emit(st)
            try:
                st.pack, st.raw = collect_one(collector, claim, ttl_days, resolver, fulltext)
                st.status, st.error = "done", None
                emit(st)
                return
            except CollectError as e:
                err = e.to_dict()
            if err["retryable"] and st.attempts <= max_retries and not cancel.is_set():
                st.error = err
                sleep(err.get("retry_after") or base_delay * 2 ** (st.attempts - 1))
                continue
            st.status, st.error = "failed", err
            emit(st)
            return

    workers = max(1, min(concurrency, len(claims) or 1))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, range(len(claims))))
    return states


def estimate(n: int, concurrency: int = 3) -> dict:
    """실행 전 미리보기 (EX-2): 주장당 중간값 30초 ÷ 동시성, 호출 1천 건당 약 $3."""
    return {"seconds": math.ceil(n / max(1, concurrency)) * 30, "usd": round(n / 1000 * 3, 2)}
