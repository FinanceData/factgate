"""망 안 LLM 어댑터.

- LocalLLM: OpenAI 호환 /v1/chat/completions 엔드포인트를 쓰는 로컬 모델
  (Ollama, LM Studio, vLLM, MLX 서버 등). 망 안에서만 호출한다.
- 엔드포인트가 없으면 None을 돌려주고, 각 모듈은 규칙 기반 대체 로직으로 동작한다.

환경 변수 (프로토타입의 FACTPACK_LLM_* 이름도 읽는다)
  FACTGATE_LLM_URL      예: http://localhost:11434/v1   (Ollama)
  FACTGATE_LLM_MODEL    예: qwen2.5:14b
  FACTGATE_LLM_TIMEOUT  초, 기본 120
"""
from __future__ import annotations

import json
import os
import re

import requests


class LocalLLM:
    def __init__(self, base_url: str, model: str, timeout: int = 120):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        r = requests.post(
            f"{self.base_url}/chat/completions",
            json={
                "model": self.model,
                "temperature": temperature,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    def chat_json(self, system: str, user: str):
        """JSON 응답을 기대하는 호출. 코드펜스나 앞뒤 설명이 섞여도 파싱한다."""
        text = self.chat(system + "\n반드시 JSON만 출력하라.", user)
        m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if not m:
            raise ValueError(f"LLM이 JSON을 돌려주지 않음: {text[:200]}")
        return json.loads(m.group(1))


def get_llm() -> LocalLLM | None:
    url = os.environ.get("FACTGATE_LLM_URL") or os.environ.get("FACTPACK_LLM_URL")
    model = os.environ.get("FACTGATE_LLM_MODEL") or os.environ.get("FACTPACK_LLM_MODEL")
    if not url or not model:
        return None
    return LocalLLM(url, model, int(os.environ.get("FACTGATE_LLM_TIMEOUT", "120")))
