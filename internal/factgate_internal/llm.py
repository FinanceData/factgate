"""망 안 LLM 어댑터.

- LocalLLM: OpenAI 호환 /v1/chat/completions, /v1/embeddings 엔드포인트를 쓰는 로컬 모델
  (Ollama, LM Studio, vLLM, MLX 서버 등). 망 안에서만 호출한다.
- 엔드포인트가 없으면 None을 돌려주고, 각 모듈은 규칙 기반 대체 로직으로 동작한다.
- JSON 응답을 못 읽으면 한 번 다시 묻고, 그래도 안 되면 LLMError를 낸다. 호출하는 쪽이 규칙 기반으로 폴백한다.

환경 변수 (프로토타입의 FACTPACK_LLM_* 이름도 읽는다)
  FACTGATE_LLM_URL            예: http://localhost:11434/v1   (Ollama)
  FACTGATE_LLM_MODEL          예: qwen2.5:14b
  FACTGATE_EMBED_MODEL        예: bge-m3 (없으면 임베딩 유사도 점검을 건너뜀)
  FACTGATE_LLM_TIMEOUT        초, 기본 120
  FACTGATE_LLM_ALLOWED_HOSTS  사내 DNS 이름처럼 사설 IP가 아닌 호스트를 허용할 때, 쉼표로 구분

불변 조건 I2: 엔드포인트는 망 안 주소여야 한다. localhost, 사설·루프백 IP, 점 없는 이름(컨테이너 서비스명),
.local/.internal/.lan 이름, 허용 목록에 있는 이름만 받고, 나머지는 기동을 거부한다.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import re
from urllib.parse import urlparse

import requests


class LLMError(RuntimeError):
    pass


class LLMConfigError(ValueError):
    pass


def is_internal_host(host: str, allowed: list[str] | None = None) -> bool:
    host = (host or "").lower().strip("[]")
    if not host:
        return False
    if host in (allowed or []) or host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        pass
    return "." not in host or host.endswith((".local", ".internal", ".lan", ".localhost"))


class LocalLLM:
    def __init__(self, base_url: str, model: str, embed_model: str | None = None, timeout: int = 120,
                 allowed_hosts: list[str] | None = None):
        host = urlparse(base_url).hostname or ""
        if not is_internal_host(host, allowed_hosts):
            raise LLMConfigError(f"LLM 엔드포인트 '{host}'는 망 안 주소가 아닙니다. "
                                 "사내 DNS 이름이면 FACTGATE_LLM_ALLOWED_HOSTS에 넣으세요")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embed_model = embed_model
        self.timeout = timeout

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = requests.post(f"{self.base_url}{path}", json=body, timeout=self.timeout)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            raise LLMError(f"로컬 LLM 호출 실패: {e}") from e

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        data = self._post("/chat/completions", {
            "model": self.model, "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        })
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("로컬 LLM 응답 형식이 OpenAI 호환이 아닙니다") from e

    def chat_json(self, system: str, user: str):
        """JSON 응답을 기대하는 호출. 코드펜스나 앞뒤 설명이 섞여도 파싱하고, 실패하면 한 번 다시 묻는다."""
        last = ""
        for _ in range(2):
            text = self.chat(system + "\n반드시 JSON만 출력하라.", user)
            m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
            if m:
                try:
                    return json.loads(m.group(1))
                except json.JSONDecodeError:
                    pass
            last = text[:200]
        raise LLMError(f"LLM이 JSON을 돌려주지 않음: {last}")

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not self.embed_model:
            return None
        data = self._post("/embeddings", {"model": self.embed_model, "input": texts})
        try:
            return [d["embedding"] for d in sorted(data["data"], key=lambda d: d.get("index", 0))]
        except (KeyError, TypeError) as e:
            raise LLMError("임베딩 응답 형식이 OpenAI 호환이 아닙니다") from e

    def status(self) -> dict:
        """화면 표시용 연결 상태."""
        try:
            r = requests.get(f"{self.base_url}/models", timeout=5)
            r.raise_for_status()
            ids = [m.get("id") for m in r.json().get("data", [])]
            return {"ok": True, "model": self.model, "embed_model": self.embed_model,
                    "model_available": self.model in ids if ids else None}
        except (requests.RequestException, ValueError) as e:
            return {"ok": False, "model": self.model, "embed_model": self.embed_model, "error": str(e)}


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def get_llm() -> LocalLLM | None:
    """환경변수가 없으면 None(규칙 기반 데모 모드). 주소가 망 밖이면 LLMConfigError."""
    url = os.environ.get("FACTGATE_LLM_URL") or os.environ.get("FACTPACK_LLM_URL")
    model = os.environ.get("FACTGATE_LLM_MODEL") or os.environ.get("FACTPACK_LLM_MODEL")
    if not url or not model:
        return None
    allowed = [h.strip().lower() for h in os.environ.get("FACTGATE_LLM_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return LocalLLM(url, model, os.environ.get("FACTGATE_EMBED_MODEL") or None,
                    int(os.environ.get("FACTGATE_LLM_TIMEOUT", "120")), allowed)
