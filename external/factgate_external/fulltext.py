"""근거 지문(evidence.content)을 출처 페이지의 본문으로 바꾼다. 제대로 얻은 경우에만.

라이너가 주는 근거 지문은 출처의 일부를 줄인 발췌다. 인터넷이 되는 외부 도구에서 출처 주소를 열어
본문 텍스트를 뽑고, 아래를 모두 만족할 때만 발췌를 본문으로 바꾼다. 하나라도 어긋나면 발췌를 그대로 둔다.

  1. 응답이 200이고 HTML·텍스트다(봇 차단 403, 오류 페이지, PDF·이미지는 제외)
  2. 메뉴·스크립트를 뺀 본문이 충분히 길다(MIN_CHARS 이상, 발췌보다 길다)
  3. 발췌의 내용이 그 본문 안에 실제로 있다(발췌 글자 n-gram의 MIN_OVERLAP 이상이 본문에 있음)
     → 메뉴만 있는 페이지, 다른 글로 바뀐 페이지, 점검 화면을 걸러낸다

본문이 계약 상한(20,000자)보다 길면 발췌가 나오는 곳을 중심으로 잘라 넣는다.
"""
from __future__ import annotations

import re
import threading
from html.parser import HTMLParser
from urllib.parse import urlparse

import requests

MAX_BYTES = 3_000_000       # 이보다 큰 응답은 읽지 않는다
MIN_CHARS = 400             # 본문으로 인정할 최소 길이
MIN_OVERLAP = 0.6           # 발췌 n-gram 중 본문에 있어야 하는 비율
NGRAM = 8
CONTENT_LIMIT = 20000       # 계약 상한(evidence.content maxLength)

_SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside", "form", "button", "select",
         "svg", "iframe", "template"}
_BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table",
          "blockquote", "pre", "dd", "dt"}


class _Text(HTMLParser):
    """본문 후보를 모은다. <article>·<main>이 있으면 그 안의 텍스트를 따로 모아 우선 쓴다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.all: list[str] = []
        self.main: list[str] = []
        self.skip = 0
        self.in_main = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag in ("article", "main"):
            self.in_main += 1
        if tag in _BLOCK and not self.skip:
            self._add("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP and self.skip:
            self.skip -= 1
        elif tag in ("article", "main") and self.in_main:
            self.in_main -= 1
        if tag in _BLOCK and not self.skip:
            self._add("\n")

    def handle_data(self, data):
        if not self.skip and data.strip():
            self._add(data)

    def _add(self, s):
        self.all.append(s)
        if self.in_main:
            self.main.append(s)


def _tidy(parts: list[str]) -> str:
    text = "".join(parts)
    text = re.sub(r"[ \t\r\f\v ]+", " ", text)
    text = re.sub(r" *\n[ \n]*", "\n", text)
    return text.strip()


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    p.close()
    main = _tidy(p.main)
    return main if len(main) >= MIN_CHARS else _tidy(p.all)


def _norm(s: str) -> str:
    """비교용: 공백·문장부호를 빼고 소문자로."""
    return re.sub(r"[\W_]+", "", s).lower()


def overlap(excerpt: str, text: str) -> float:
    """발췌의 글자 n-gram 중 본문에 있는 비율."""
    a, b = _norm(excerpt), _norm(text)
    if len(a) < NGRAM:
        return 1.0 if a and a in b else 0.0
    grams = {a[i:i + NGRAM] for i in range(len(a) - NGRAM + 1)}
    return sum(g in b for g in grams) / len(grams)


def window(text: str, excerpt: str, limit: int = CONTENT_LIMIT) -> str:
    """본문이 상한보다 길면 발췌가 처음 나오는 곳을 중심으로 자른다."""
    if len(text) <= limit:
        return text
    a = _norm(excerpt)
    pos = 0
    for i in range(0, max(1, len(a) - NGRAM + 1), NGRAM):
        probe = a[i:i + NGRAM]
        # 원문 위치를 찾으려고 정규화 전 텍스트에서 앞 글자 몇 개로 다시 찾는다
        m = re.search(r"[\W_]*".join(map(re.escape, probe)), text, re.I) if probe else None
        if m:
            pos = m.start()
            break
    start = max(0, min(pos - limit // 4, len(text) - limit))
    return text[start:start + limit]


class FullTextFetcher:
    """수집 한 번 동안 같은 주소는 한 번만 연다. 여러 스레드에서 함께 써도 된다."""

    def __init__(self, timeout: float = 15.0, session: requests.Session | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.cache: dict[str, str | None] = {}
        self.lock = threading.Lock()

    def _download(self, url: str) -> str | None:
        r = self.session.get(url, timeout=self.timeout, stream=True,
                             headers={"User-Agent": "Mozilla/5.0 (FactGate External)",
                                      "Accept": "text/html,text/plain;q=0.9"})
        try:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if r.status_code != 200 or not ctype.startswith(("text/html", "application/xhtml", "text/plain")):
                return None
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    return None
            enc = r.encoding if r.encoding and "charset" in ctype else (r.apparent_encoding or "utf-8")
            raw = body.decode(enc, errors="replace")
        finally:
            r.close()
        return raw if ctype.startswith("text/plain") else html_to_text(raw)

    def page_text(self, url: str) -> str | None:
        if urlparse(url).scheme not in ("http", "https"):
            return None
        with self.lock:
            if url in self.cache:
                return self.cache[url]
        try:
            text = self._download(url)
        except (requests.RequestException, ValueError, LookupError):
            text = None
        with self.lock:
            self.cache[url] = text
        return text

    def full_text(self, url: str, excerpt: str) -> str | None:
        """조건을 모두 만족하면 넣을 본문, 아니면 None(발췌 유지)."""
        text = self.page_text(url)
        if not text or len(text) < MIN_CHARS or len(text) <= len(excerpt):
            return None
        if overlap(excerpt, text) < MIN_OVERLAP:
            return None
        return window(text, excerpt)

    def apply(self, pack: dict) -> int:
        """팩의 근거 지문을 본문으로 바꾼다. 바꾼 개수를 돌려준다."""
        changed = 0
        for e in pack.get("evidence", []):
            full = self.full_text(e.get("source_url") or "", e.get("content") or "")
            if full:
                e["content"] = full
                changed += 1
        return changed
