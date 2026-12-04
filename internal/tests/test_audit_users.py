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
        add_user(p, "lee", "author", "")   # 길이 제한은 없고 빈 비밀번호만 거부
    assert "correct horse" not in p.read_text(encoding="utf-8")


def test_login_sessions(tmp_path):
    from factgate_internal import sessions
    from factgate_internal.users import add_user
    up, sp = tmp_path / "users.toml", tmp_path / "sessions.json"
    u = add_user(up, "sec1", "security", "password-2")
    tok = sessions.create(sp, u)
    assert sessions.resolve(sp, up, tok) == u
    assert tok not in sp.read_text(encoding="utf-8")  # 토큰은 해시로만 저장
    assert sessions.resolve(sp, up, "wrong") is None and sessions.resolve(sp, up, None) is None
    # 역할은 매번 사용자 파일에서 다시 읽는다
    add_user(up, "sec1", "author", "password-2")
    assert sessions.resolve(sp, up, tok).role == "author"
    # 로그아웃하면 무효
    sessions.revoke(sp, tok)
    assert sessions.resolve(sp, up, tok) is None
    # 만료되면 무효
    old = sessions.create(sp, u, hours=-1)
    assert sessions.resolve(sp, up, old) is None


def test_password_reset(fg, users, settings):
    from factgate_internal import sessions
    from factgate_internal.users import User, add_user
    author, sec = users
    # 길이 제한 없음(빈 비밀번호만 거부)
    add_user(settings.users_path, "short", "author", "1")
    assert authenticate(settings.users_path, "short", "1").name == "short"
    with pytest.raises(ValueError):
        add_user(settings.users_path, "empty", "author", "")

    tok = sessions.create(settings.sessions_path, author)
    with pytest.raises(PermissionError):
        fg.reset_password(author, "sec1", "x")
    fg.reset_password(sec, "author1", "new")
    assert authenticate(settings.users_path, "author1", "new").role == "author"
    with pytest.raises(AuthError):
        authenticate(settings.users_path, "author1", "password-1")
    assert sessions.resolve(settings.sessions_path, settings.users_path, tok) is None   # 로그인 유지 끊김
    row = fg.audit_rows(1)[0]
    assert row["action"] == "password_reset" and "new" not in row["payload"]
    with pytest.raises(ValueError):
        fg.reset_password(sec, "nobody", "x")


def test_cli_passwd(settings, users, monkeypatch, capsys):
    import io
    from factgate_internal.cli import main
    monkeypatch.setattr("sys.stdin", io.StringIO("abc\n"))
    assert main(["--home", str(settings.home), "user", "passwd", "--name", "sec1", "--password-stdin"]) == 0
    assert authenticate(settings.users_path, "sec1", "abc").role == "security"
