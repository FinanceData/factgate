import sqlite3

import pytest

from factgate_internal import audit
from factgate_internal.store import Store
from factgate_internal.users import AuthError, add_user, authenticate


def _store(tmp_path):
    s = Store(tmp_path / "a.db")
    for i in range(3):
        with s.tx() as c:
            audit.append(c, "kim", "act", {"i": i, "ratio": 0.5})
    return s


def test_chain_verifies(tmp_path):
    assert audit.verify(_store(tmp_path).conn) == []


def test_update_and_delete_are_blocked(tmp_path):
    s = _store(tmp_path)
    with pytest.raises(sqlite3.DatabaseError):
        s.conn.execute("UPDATE audit_log SET actor='lee' WHERE seq=2")
    with pytest.raises(sqlite3.DatabaseError):
        s.conn.execute("DELETE FROM audit_log WHERE seq=2")


def test_tampering_is_detected(tmp_path):
    s = _store(tmp_path)
    s.conn.execute("DROP TRIGGER audit_no_update")  # 파일을 직접 고치는 공격을 흉내
    s.conn.execute("UPDATE audit_log SET payload='{\"i\":99}' WHERE seq=2")
    problems = audit.verify(s.conn)
    assert any("seq 2" in p and "payload" in p for p in problems)


def test_deleted_row_is_detected(tmp_path):
    s = _store(tmp_path)
    s.conn.execute("DROP TRIGGER audit_no_delete")
    s.conn.execute("DELETE FROM audit_log WHERE seq=2")
    assert any("누락" in p for p in audit.verify(s.conn))


def test_users(tmp_path):
    p = tmp_path / "users.toml"
    add_user(p, "kim", "security", "correct horse")
    assert authenticate(p, "kim", "correct horse").role == "security"
    with pytest.raises(AuthError):
        authenticate(p, "kim", "wrong password")
    with pytest.raises(ValueError):
        add_user(p, "lee", "admin", "longenough")
    with pytest.raises(ValueError):
        add_user(p, "lee", "author", "short")
    assert "correct horse" not in p.read_text()
