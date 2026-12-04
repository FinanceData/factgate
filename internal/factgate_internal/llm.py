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

화면(보안 담당자)에서 저장한 연결 설정은 작업 폴더의 llm.json에 있고, 있으면 환경 변수보다 먼저 쓴다.
llm.json의 allowed_hosts는 보안 담당자가 "망 안 주소임을 확인"하고 허용한 호스트다.

불변 조건 I2: 엔드포인트는 망 안 주소여야 한다. localhost, 사설·루프백 IP, 점 없는 이름(컨테이너 서비스명),
.local/.internal/.lan 이름, 허용 목록에 있는 이름만 받고, 나머지는 기동을 거부한다.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import time
from urllib.parse import urlparse

from pathlib import Path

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

    RETRIES = 2          # 연결이 끊긴 경우만 다시 시도(Ollama가 모델을 바꿔 올리는 중에 연결을 끊기도 함)
    RETRY_WAIT = 2.0     # 초, 시도마다 늘어남

    def _post(self, path: str, body: dict, stream: bool = False, parse=None):
        """POST 하고 parse(response)를 돌려준다(기본은 JSON). stream=True면 응답을 받는 대로 읽는다."""
        parse = parse or (lambda r: r.json())
        for attempt in range(self.RETRIES + 1):
            try:
                r = requests.post(f"{self.base_url}{path}", json=body, timeout=self.timeout, stream=stream)
                try:
                    r.raise_for_status()
                    return parse(r)
                finally:
                    if hasattr(r, "close"):
                        r.close()
            except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as e:
                if attempt < self.RETRIES:
                    time.sleep(self.RETRY_WAIT * (attempt + 1))
                    continue
                raise LLMError(f"로컬 LLM 호출 실패: {e}") from e
            except requests.HTTPError as e:
                raise LLMError(f"로컬 LLM 호출 실패: {e.response.status_code} {_server_message(e.response)}") from e
            except (requests.RequestException, ValueError) as e:
                raise LLMError(f"로컬 LLM 호출 실패: {e}") from e
        raise LLMError("로컬 LLM 호출 실패")

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        """스트리밍으로 받는다. 응답이 다 만들어질 때까지 아무것도 보내지 않으면, 중간 장비(VPN·프록시 등)가
        약 10초 만에 조용한 연결을 끊는 환경이 있어서다. 스트리밍이면 생성되는 대로 바이트가 오가 끊기지 않는다."""
        return self._post("/chat/completions", {
            "model": self.model, "temperature": temperature, "stream": True,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }, stream=True, parse=_read_chat_stream)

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
                    "model_available": self.model in ids if ids else None,
                    "problems": check_model_roles(model_capabilities(self.base_url, timeout=5),
                                                  self.model, self.embed_model)}
        except (requests.RequestException, ValueError) as e:
            return {"ok": False, "model": self.model, "embed_model": self.embed_model, "error": str(e)}


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def normalize_base_url(url: str) -> str:
    """'http://host:11434', '.../v1/', '.../v1/models' 처럼 넣어도 OpenAI 호환 기준 주소(.../v1)로 맞춘다."""
    url = (url or "").strip().rstrip("/")
    for tail in ("/models", "/chat/completions", "/embeddings"):
        if url.endswith(tail):
            url = url[: -len(tail)]
    if url and not url.endswith("/v1"):
        url += "/v1"
    return url


def env_allowed_hosts() -> list[str]:
    return [h.strip().lower() for h in os.environ.get("FACTGATE_LLM_ALLOWED_HOSTS", "").split(",") if h.strip()]


def _read_chat_stream(r) -> str:
    """OpenAI 호환 스트리밍 응답(SSE: 'data: {...}' 줄들, 끝은 'data: [DONE]')에서 본문을 이어 붙인다.
    서버가 스트리밍을 무시하고 JSON 한 덩어리로 답해도 읽는다."""
    if "text/event-stream" not in r.headers.get("Content-Type", ""):
        try:
            return r.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMError("로컬 LLM 응답 형식이 OpenAI 호환이 아닙니다") from e
    parts = []
    for line in r.iter_lines(decode_unicode=False):
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        try:
            parts.append(json.loads(data)["choices"][0]["delta"].get("content") or "")
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMError("로컬 LLM 스트리밍 응답 형식이 OpenAI 호환이 아닙니다") from e
    return "".join(parts)


def _server_message(r) -> str:
    """오류 응답에서 서버가 준 설명을 꺼낸다(예: Ollama의 '"x" does not support chat')."""
    try:
        err = r.json().get("error")
        return str(err.get("message") if isinstance(err, dict) else err or r.text)[:300]
    except ValueError:
        return (r.text or r.reason or "")[:300]


def model_capabilities(base_url: str, timeout: int = 10) -> dict[str, set[str]]:
    """Ollama라면 모델별 능력(completion=채팅, embedding=임베딩)을 돌려준다. 모르면 빈 dict.

    OpenAI 호환 /models 에는 능력 정보가 없어 Ollama 고유 /api/tags 를 읽는다. 다른 서버면 조용히 빈 dict.
    망 안 주소 검사는 호출하는 쪽(list_models·LocalLLM)에서 이미 했다고 본다.
    """
    root = normalize_base_url(base_url)[: -len("/v1")]
    try:
        r = requests.get(f"{root}/api/tags", timeout=timeout)
        r.raise_for_status()
        return {m["name"]: set(m["capabilities"]) for m in r.json().get("models", [])
                if m.get("name") and isinstance(m.get("capabilities"), list)}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {}


def check_model_roles(caps: dict[str, set[str]], model: str, embed_model: str | None) -> list[str]:
    """채팅 모델이 채팅을, 임베딩 모델이 임베딩을 지원하는지. 능력 정보가 없는 모델은 통과."""
    problems = []
    if model in caps and "completion" not in caps[model]:
        problems.append(f"'{model}'는 채팅을 지원하지 않는 모델입니다(임베딩 전용?). 채팅 모델을 고르세요")
    if embed_model and embed_model in caps and "embedding" not in caps[embed_model]:
        problems.append(f"'{embed_model}'는 임베딩을 지원하지 않는 모델입니다")
    return problems


def list_models(base_url: str, allowed_hosts: list[str] | None = None, timeout: int = 10) -> list[str]:
    """엔드포인트의 모델 목록. 망 안 주소 검사(I2)를 먼저 하고, 실패하면 LLMConfigError·LLMError."""
    base_url = normalize_base_url(base_url)
    host = urlparse(base_url).hostname or ""
    if not is_internal_host(host, env_allowed_hosts() + list(allowed_hosts or [])):
        raise LLMConfigError(f"'{host}'는 망 안 주소로 확인되지 않았습니다")
    try:
        r = requests.get(f"{base_url}/models", timeout=timeout)
        r.raise_for_status()
        return sorted(m["id"] for m in r.json().get("data", []) if m.get("id"))
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        raise LLMError(f"모델 목록을 가져오지 못했습니다: {e}") from e


def load_llm_config(path: Path | None) -> dict | None:
    if not path or not Path(path).exists():
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:
        raise LLMConfigError(f"{path} 를 읽을 수 없습니다: {e}") from e


def llm_from_config(cfg: dict) -> LocalLLM | None:
    """llm.json 내용으로 만든다. url이나 model이 비었으면 None(규칙 기반, 화면에서 '사용 안 함'으로 저장한 경우)."""
    if not cfg.get("url") or not cfg.get("model"):
        return None
    return LocalLLM(normalize_base_url(cfg["url"]), cfg["model"], cfg.get("embed_model") or None,
                    int(cfg.get("timeout") or os.environ.get("FACTGATE_LLM_TIMEOUT", "120")),
                    env_allowed_hosts() + [h.lower() for h in cfg.get("allowed_hosts", [])])


def get_llm(config_path: Path | None = None) -> LocalLLM | None:
    """llm.json(화면에서 저장)이 있으면 그것을, 없으면 환경변수를 쓴다.
    둘 다 없으면 None(규칙 기반 데모 모드). 주소가 망 밖이면 LLMConfigError."""
    if (cfg := load_llm_config(config_path)) is not None:
        return llm_from_config(cfg)
    url = os.environ.get("FACTGATE_LLM_URL") or os.environ.get("FACTPACK_LLM_URL")
    model = os.environ.get("FACTGATE_LLM_MODEL") or os.environ.get("FACTPACK_LLM_MODEL")
    if not url or not model:
        return None
    allowed = env_allowed_hosts()
    return LocalLLM(url, model, os.environ.get("FACTGATE_EMBED_MODEL") or None,
                    int(os.environ.get("FACTGATE_LLM_TIMEOUT", "120")), allowed)
