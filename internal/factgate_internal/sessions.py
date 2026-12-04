"""화면 로그인 유지용 세션 토큰.

Streamlit은 브라우저를 새로고침하면 세션 상태가 새로 시작되므로, 로그인할 때 무작위 토큰을 쿠키에 넣고
새로고침 뒤에 그 쿠키로 사용자를 다시 찾는다. 서버에는 토큰 자체가 아니라 SHA-256 해시만 저장하고,
만료 시각이 지나거나 사용자가 users.toml에서 빠지면 무효가 된다. 역할은 매번 users.toml에서 다시 읽는다.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from .users import User, lookup

DEFAULT_HOURS = 8


def session_hours() -> float:
    try:
        return float(os.environ.get("FACTGATE_SESSION_HOURS", DEFAULT_HOURS))
    except ValueError:
        return DEFAULT_HOURS


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    data = {k: v for k, v in data.items() if v.get("expires", 0) > now}  # 만료된 항목은 저장할 때 정리
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(path, 0o600)


def create(path: Path, user: User, hours: float | None = None) -> str:
    token = secrets.token_urlsafe(32)
    data = _load(path)
    data[_digest(token)] = {"name": user.name, "expires": time.time() + 3600 * (hours or session_hours())}
    _save(path, data)
    return token


def resolve(path: Path, users_path: Path, token: str | None) -> User | None:
    if not token:
        return None
    s = _load(path).get(_digest(token))
    if not s or s.get("expires", 0) <= time.time():
        return None
    return lookup(users_path, s["name"])


def revoke_user(path: Path, name: str) -> int:
    """그 사용자의 로그인 유지 토큰을 모두 무효로 한다(비밀번호 초기화 때). 지운 개수를 돌려준다."""
    data = _load(path)
    keep = {k: v for k, v in data.items() if v.get("name") != name}
    if len(keep) != len(data):
        _save(path, keep)
    return len(data) - len(keep)


def revoke(path: Path, token: str | None) -> None:
    if not token:
        return
    data = _load(path)
    if data.pop(_digest(token), None) is not None:
        _save(path, data)
