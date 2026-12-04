"""검색 리다이렉트 링크를 실제 출처 주소로 푼다.

라이너 검색 에이전트는 출처 주소를 실제 사이트가 아니라 Google 리다이렉트 링크
(https://www.google.com/goto?url=<암호화된 토큰>&gsessionid=...)로 돌려준다.
이대로 들여보내면 망 안 반입 게이트가 출처 도메인을 모두 google.com으로 보게 되어
허용 목록 점검(law.go.kr, fsc.go.kr …)이 쓸모없어지고, 검토자도 실제 출처를 알 수 없다.

인터넷이 되는 외부 도구에서 링크마다 GET을 한 번 보내되 리다이렉트를 따라가지 않고,
302 응답의 Location 헤더(실제 주소)만 읽는다. 실제 사이트에는 접속하지 않는다.
풀지 못한 링크는 그대로 둔다(반입 게이트가 경고한다).
"""
from __future__ import annotations

import threading
from urllib.parse import urlparse

import requests

# Google 검색·Gemini 그라운딩이 쓰는 리다이렉트 링크
_GOOGLE_PATHS = ("/goto", "/url")
_GROUNDING_HOST = "vertexaisearch.cloud.google.com"
MAX_HOPS = 3


def is_redirect_link(url: str) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host == _GROUNDING_HOST and p.path.startswith("/grounding-api-redirect/"):
        return True
    is_google = host == "google.com" or (host.startswith(("www.google.", "google.")) and "." in host)
    return is_google and p.path in _GOOGLE_PATHS


class LinkResolver:
    """수집 한 번 동안 같은 링크를 두 번 묻지 않게 캐시한다. 여러 스레드에서 함께 써도 된다."""

    def __init__(self, timeout: float = 10.0, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.cache: dict[str, str | None] = {}
        self.lock = threading.Lock()

    def _location(self, url: str) -> str | None:
        r = self.session.get(url, allow_redirects=False, timeout=self.timeout,
                             headers={"User-Agent": "Mozilla/5.0 (FactGate External)"})
        try:
            loc = r.headers.get("Location") if 300 <= r.status_code < 400 else None
        finally:
            r.close()
        return loc if loc and urlparse(loc).scheme in ("http", "https") else None

    def resolve(self, url: str) -> str | None:
        """실제 주소. 리다이렉트 링크가 아니거나 풀지 못하면 None."""
        if not is_redirect_link(url):
            return None
        with self.lock:
            if url in self.cache:
                return self.cache[url]
        found, cur = None, url
        try:
            for _ in range(MAX_HOPS):  # 리다이렉트 링크가 또 리다이렉트 링크를 가리키는 경우까지
                nxt = self._location(cur)
                if not nxt:
                    break
                cur = nxt
                if not is_redirect_link(cur):
                    found = cur
                    break
        except requests.RequestException:
            found = None
        with self.lock:
            self.cache[url] = found
        return found

    def apply(self, pack: dict, limit: int = 2048) -> int:
        """팩의 출처·근거 주소를 실제 주소로 바꾼다. 바꾼 개수를 돌려준다."""
        changed = 0
        for item, key in [(s, "url") for s in pack.get("sources", [])] + \
                         [(e, "source_url") for e in pack.get("evidence", [])]:
            real = self.resolve(item.get(key) or "")
            if real and len(real) <= limit:
                item[key] = real
                changed += 1
        return changed
