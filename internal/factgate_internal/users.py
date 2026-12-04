"""로컬 사용자와 역할. MVP는 역할 두 개: author(작성자), security(보안 담당자).

사용자 파일은 FACTGATE_HOME/users.toml이며 비밀번호는 PBKDF2-SHA256 해시로만 저장한다.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROLES = ("author", "security")
ITERATIONS = 310_000


@dataclass(frozen=True)
class User:
    name: str
    role: str


class AuthError(PermissionError):
    pass


def _hash(password: str, salt: bytes, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations).hex()


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8")).get("users", {})


def _save(path: Path, users: dict) -> None:
    lines = ["# FactGate 사용자. factgate-internal user add 로 관리한다. 비밀번호는 해시만 저장한다.", ""]
    for name, u in sorted(users.items()):
        lines += [f'[users."{name}"]', f'role = "{u["role"]}"', f'salt = "{u["salt"]}"',
                  f'hash = "{u["hash"]}"', f'iterations = {u["iterations"]}', ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    os.chmod(path, 0o600)


def add_user(path: Path, name: str, role: str, password: str) -> User:
    if role not in ROLES:
        raise ValueError(f"역할은 {ROLES} 중 하나")
    if not name or any(c in name for c in '"\\\n') or len(password) < 8:
        raise ValueError("이름이 비었거나 쓸 수 없는 문자가 있거나, 비밀번호가 8자 미만")
    users = _load(path)
    salt = os.urandom(16)
    users[name] = {"role": role, "salt": salt.hex(), "hash": _hash(password, salt, ITERATIONS), "iterations": ITERATIONS}
    _save(path, users)
    return User(name, role)


def authenticate(path: Path, name: str, password: str) -> User:
    u = _load(path).get(name)
    if not u or not hmac.compare_digest(_hash(password, bytes.fromhex(u["salt"]), u["iterations"]), u["hash"]):
        raise AuthError("이름 또는 비밀번호가 맞지 않습니다")
    return User(name, u["role"])


def has_users(path: Path) -> bool:
    return bool(_load(path))
