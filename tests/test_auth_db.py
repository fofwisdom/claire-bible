"""auth.db: 스키마, scrypt 비밀번호, 로그인 실패 제한, 관리자 감사 기록 (설계 §8.5, §13.3).

scrypt를 실제 매개변수(n=2^15)로 돌리는 테스트는 ``test_real_params_*`` 몇 개로 줄이고, 나머지는 ``fast_scrypt``로 n을 낮춘다.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat

import pytest

from claire.store import auth_db as adb

T0 = 1_800_000_000.0
TABLES_13_3 = {
    "meta",
    "account_passwords",
    "account_identities",
    "account_provider_keys",
    "invitations",
    "invitation_redemptions",
    "oidc_states",
    "login_throttle",
    "account_usage",
    "rauthy_admin_gates",
    "admin_audit",
}


@pytest.fixture
def conn(tmp_path):
    c = adb.connect_auth_db(adb.auth_db_path(tmp_path))
    yield c
    c.close()


@pytest.fixture
def fast_scrypt(monkeypatch):
    monkeypatch.setattr(adb, "SCRYPT_N", 1 << 4)


def _schema_snapshot(c: sqlite3.Connection) -> list[tuple]:
    return c.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()


# --- 스키마 ---------------------------------------------------------------------


def test_path_is_data_auth_auth_db(tmp_path):
    assert adb.auth_db_path(tmp_path) == tmp_path / "auth" / "auth.db"
    assert adb.auth_db_path(str(tmp_path)) == tmp_path / "auth" / "auth.db"


def test_schema_creates_all_tables_and_is_idempotent(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES_13_3 <= names
    before = [tuple(r) for r in _schema_snapshot(conn)]
    adb.init_auth_db(conn)
    adb.init_auth_db(conn)
    assert [tuple(r) for r in _schema_snapshot(conn)] == before
    rows = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchall()
    assert [r[0] for r in rows] == [str(adb.AUTH_DB_SCHEMA_VERSION)] == ["12"]


def test_reconnect_keeps_data(tmp_path, fast_scrypt):
    path = adb.auth_db_path(tmp_path)
    c = adb.connect_auth_db(path)
    adb.set_password(c, 1, "a-long-enough-secret", username="alice")
    c.close()
    c = adb.connect_auth_db(path)
    assert adb.has_password(c, 1)
    c.close()


def test_newer_schema_version_is_refused(tmp_path):
    path = adb.auth_db_path(tmp_path)
    c = adb.connect_auth_db(path)
    c.execute(
        "UPDATE meta SET value=? WHERE key='schema_version'", (str(adb.AUTH_DB_SCHEMA_VERSION + 1),)
    )
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="newer"):
        adb.connect_auth_db(path)
    raw = sqlite3.connect(path)
    with pytest.raises(RuntimeError, match="newer"):
        adb.init_auth_db(raw)
    raw.close()


def test_invalid_schema_version_is_refused(tmp_path):
    raw = sqlite3.connect(":memory:")
    raw.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    raw.execute("INSERT INTO meta VALUES ('schema_version', 'abc')")
    with pytest.raises(RuntimeError, match="invalid"):
        adb.init_auth_db(raw)


@pytest.mark.skipif(os.name != "posix", reason="POSIX 권한")
def test_file_permissions(tmp_path):
    old = os.umask(0o022)
    try:
        path = adb.auth_db_path(tmp_path)
        adb.connect_auth_db(path).close()
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX 권한")
def test_existing_loose_permissions_are_tightened(tmp_path):
    path = adb.auth_db_path(tmp_path)
    path.parent.mkdir()
    os.chmod(path.parent, 0o755)
    path.touch()
    os.chmod(path, 0o644)
    adb.connect_auth_db(path).close()
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# --- 비밀번호 -------------------------------------------------------------------


def test_real_params_roundtrip_and_stored_params(conn):
    adb.set_password(conn, 7, "correct-horse-battery", username="alice", now=T0)
    row = conn.execute(
        "SELECT algo, params, salt, hash, updated_at FROM account_passwords WHERE account_id=7"
    ).fetchone()
    assert row["algo"] == "scrypt"
    assert json.loads(row["params"]) == {"n": 1 << 15, "r": 8, "p": 1, "dklen": 64}
    assert len(row["salt"]) == adb.SALT_BYTES == 16
    assert len(row["hash"]) == 64
    assert row["updated_at"] == T0
    assert adb.verify_password(conn, 7, "correct-horse-battery") is True
    assert adb.verify_password(conn, 7, "correct-horse-batterY") is False


def test_real_params_missing_account_does_dummy_work(conn, monkeypatch):
    calls = []
    real = adb._scrypt

    def spy(password, salt, params):
        calls.append(dict(params))
        return real(password, salt, params)

    monkeypatch.setattr(adb, "_scrypt", spy)
    assert adb.verify_password(conn, 999, "whatever-password") is False
    assert adb.verify_password(conn, None, "whatever-password") is False
    assert calls == [{"n": 1 << 15, "r": 8, "p": 1, "dklen": 64}] * 2


def test_wrong_password_and_fresh_salt(conn, fast_scrypt):
    adb.set_password(conn, 1, "a-long-enough-secret", username="alice")
    adb.set_password(conn, 2, "a-long-enough-secret", username="bob")
    r1, r2 = (
        conn.execute("SELECT salt, hash FROM account_passwords WHERE account_id=?", (i,)).fetchone()
        for i in (1, 2)
    )
    assert r1["salt"] != r2["salt"] and r1["hash"] != r2["hash"]
    assert adb.verify_password(conn, 1, "a-long-enough-secret") is True
    assert adb.verify_password(conn, 1, "a-long-enough-secreT") is False
    assert adb.verify_password(conn, 1, "") is False


def test_set_password_replaces_with_new_salt(conn, fast_scrypt):
    adb.set_password(conn, 1, "first-long-password", username="alice")
    salt1 = conn.execute("SELECT salt FROM account_passwords WHERE account_id=1").fetchone()[0]
    adb.set_password(conn, 1, "second-long-password", username="alice")
    salt2 = conn.execute("SELECT salt FROM account_passwords WHERE account_id=1").fetchone()[0]
    assert salt1 != salt2
    assert conn.execute("SELECT COUNT(*) FROM account_passwords").fetchone()[0] == 1
    assert adb.verify_password(conn, 1, "first-long-password") is False
    assert adb.verify_password(conn, 1, "second-long-password") is True


def test_verify_uses_stored_params_not_current(conn, monkeypatch):
    monkeypatch.setattr(adb, "SCRYPT_N", 1 << 4)
    adb.set_password(conn, 1, "a-long-enough-secret", username="alice")
    monkeypatch.setattr(adb, "SCRYPT_N", 1 << 15)  # 비용을 올린 뒤에도 옛 해시를 검증한다
    seen = []
    real = adb._scrypt
    monkeypatch.setattr(adb, "_scrypt", lambda pw, s, p: (seen.append(p["n"]), real(pw, s, p))[1])
    assert adb.verify_password(conn, 1, "a-long-enough-secret") is True
    assert seen == [1 << 4]


def test_has_password(conn, fast_scrypt):
    assert adb.has_password(conn, 1) is False
    adb.set_password(conn, 1, "a-long-enough-secret", username="alice")
    assert adb.has_password(conn, 1) is True


def test_unknown_algo_fails_loudly(conn, fast_scrypt):
    adb.set_password(conn, 1, "a-long-enough-secret", username="alice")
    conn.execute("UPDATE account_passwords SET algo='md5'")
    with pytest.raises(RuntimeError, match="algo"):
        adb.verify_password(conn, 1, "a-long-enough-secret")


def test_policy_too_short():
    with pytest.raises(adb.PasswordRejected) as e:
        adb.check_password_policy("x" * 11, username="alice")
    assert e.value.reason == "too_short"
    adb.check_password_policy("x" * 12, username="alice")


ASCII_PUNCTUATION = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


def test_policy_rejects_characters_outside_printable_ascii():
    # 비ASCII는 길이와 관계없이 먼저 거부한다(검사 순서: invalid_characters → too_short → contains_username).
    for password in (
        "가" * 12,
        "가",
        "long enough password",     # 공백
        "long\tenough\tpassword",   # 탭
        "Ｐassword-long-1",          # 전각 문자
        "password-long-1\x7f",      # DEL(0x7F)
        "password-long-1\x00",
        "password-long-1\n",
        "alice\u00a0password-1",     # NBSP
    ):
        with pytest.raises(adb.PasswordRejected) as e:
            adb.check_password_policy(password, username="alice")
        assert e.value.reason == "invalid_characters", password


def test_policy_accepts_each_ascii_punctuation():
    assert len(ASCII_PUNCTUATION) == 32
    assert set(ASCII_PUNCTUATION) == {
        chr(c) for c in range(0x21, 0x7F) if not chr(c).isalnum()
    }
    for ch in ASCII_PUNCTUATION:
        adb.check_password_policy(f"Abcdef123456{ch}", username="alice")
    adb.check_password_policy("AZaz09" + ASCII_PUNCTUATION, username="alice")


def test_policy_reason_order():
    with pytest.raises(adb.PasswordRejected) as e:
        adb.check_password_policy("al ce", username="alice")  # 공백 + 짧음
    assert e.value.reason == "invalid_characters"
    with pytest.raises(adb.PasswordRejected) as e:
        adb.check_password_policy("alice1", username="alice")  # 짧음 + 이름 포함
    assert e.value.reason == "too_short"


def test_verify_password_does_not_apply_character_policy(conn, fast_scrypt):
    # 정책 이전에 저장된 해시(공백 포함 비밀번호)도 그대로 검증된다.
    adb.set_password(conn, 1, "legacy-placeholder-1", username="alice")
    salt = b"s" * adb.SALT_BYTES
    params = adb._current_params()
    conn.execute(
        "UPDATE account_passwords SET salt=?, hash=? WHERE account_id=1",
        (salt, adb._scrypt("legacy pass with spaces", salt, params)),
    )
    conn.commit()
    assert adb.verify_password(conn, 1, "legacy pass with spaces") is True


def test_policy_contains_username_case_insensitive():
    with pytest.raises(adb.PasswordRejected) as e:
        adb.check_password_policy("my-ALICE-password", username="alice")
    assert e.value.reason == "contains_username"
    adb.check_password_policy("my-alic-password", username="alice")
    adb.check_password_policy("my-alice-password", username=None)


def test_set_password_enforces_policy(conn, fast_scrypt):
    with pytest.raises(adb.PasswordRejected) as e:
        adb.set_password(conn, 1, "short", username="alice")
    assert e.value.reason == "too_short"
    with pytest.raises(adb.PasswordRejected) as e:
        adb.set_password(conn, 1, "xxAlice-long-enough", username="alice")
    assert e.value.reason == "contains_username"
    assert adb.has_password(conn, 1) is False


# --- 로그인 실패 제한 -----------------------------------------------------------


def _fail(c, n, *, username="alice", ip="203.0.113.5", now=T0):
    d = None
    for _ in range(n):
        d = adb.record_login_failure(c, username=username, ip=ip, now=now)
    return d


def test_free_failures_then_blocked(conn):
    free = adb.THROTTLE_FREE_FAILURES
    for _ in range(free):
        d = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=T0)
        assert d == adb.ThrottleDecision(allowed=True, retry_after=None)
    assert adb.check_login_throttle(conn, username="alice", ip="203.0.113.5", now=T0).allowed
    d = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=T0)
    assert d.allowed is False and d.retry_after == T0 + 1.0
    assert adb.check_login_throttle(conn, username="alice", ip="203.0.113.5", now=T0) == d
    assert adb.check_login_throttle(conn, username="alice", ip="203.0.113.5", now=T0 + 1.0).allowed


def test_delay_grows_exponentially_and_caps(conn):
    _fail(conn, adb.THROTTLE_FREE_FAILURES)
    delays = []
    now = T0
    for _ in range(14):
        d = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=now)
        delays.append(d.retry_after - now)
        now = d.retry_after  # 대기가 끝나자마자 다시 실패한다
    assert delays[:10] == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 512.0]
    assert delays[10:] == [float(adb.THROTTLE_MAX_DELAY_SECONDS)] * 4


def test_window_expiry_resets_count(conn):
    _fail(conn, adb.THROTTLE_FREE_FAILURES)
    later = T0 + adb.THROTTLE_WINDOW_SECONDS
    d = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=later)
    assert d.allowed is True
    rows = conn.execute("SELECT failures, window_start FROM login_throttle").fetchall()
    assert [tuple(r) for r in rows] == [(1, later)] * 3


def test_blocked_key_needs_a_quiet_window_after_its_wait(conn):
    _fail(conn, adb.THROTTLE_FREE_FAILURES + 3)  # 대기 4초
    w = adb.THROTTLE_WINDOW_SECONDS
    # window_start에서 창이 지났어도, 대기가 끝난 뒤 창 길이만큼 조용하지 않았으면 이어서 센다.
    d2 = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=T0 + w)
    assert d2.allowed is False and d2.retry_after == T0 + w + 8.0
    quiet = d2.retry_after + w
    d3 = adb.record_login_failure(conn, username="alice", ip="203.0.113.5", now=quiet)
    assert d3.allowed is True
    assert {r[0] for r in conn.execute("SELECT failures FROM login_throttle")} == {1}


def test_ip_key_accumulates_across_usernames(conn):
    free = adb.THROTTLE_FREE_FAILURES
    for i in range(free):
        assert adb.record_login_failure(conn, username=f"user{i}", ip="203.0.113.5", now=T0).allowed
    d = adb.record_login_failure(conn, username="fresh_name", ip="203.0.113.5", now=T0)
    assert d.allowed is False
    assert not adb.check_login_throttle(conn, username="another", ip="203.0.113.5", now=T0).allowed
    assert adb.check_login_throttle(conn, username="another", ip="198.51.100.7", now=T0).allowed


def test_success_clears_user_ip_key_only(conn):
    _fail(conn, adb.THROTTLE_FREE_FAILURES + 1)
    adb.record_login_success(conn, username="alice", ip="203.0.113.5")
    assert conn.execute("SELECT COUNT(*) FROM login_throttle").fetchone()[0] == 2  # (IP) and (username)
    # IP 키는 남아 있으므로 같은 IP에서는 여전히 기다려야 한다.
    assert not adb.check_login_throttle(conn, username="alice", ip="203.0.113.5", now=T0).allowed
    d = adb.record_login_failure(conn, username="bob", ip="203.0.113.5", now=T0 + 1.0)
    assert d.allowed is False and d.retry_after == T0 + 1.0 + 2.0


def test_unknown_username_is_counted_the_same(conn):
    # 계정 존재 여부를 이 모듈은 모른다. 어떤 이름이든 같은 규칙이다.
    d1 = _fail(conn, adb.THROTTLE_FREE_FAILURES + 1, username="nobody_here", ip="198.51.100.1")
    d2 = _fail(conn, adb.THROTTLE_FREE_FAILURES + 1, username="alice", ip="198.51.100.2")
    assert d1 == d2


def test_throttle_key_does_not_contain_username(conn):
    _fail(conn, 1, username="secretname", ip="203.0.113.5")
    _fail(conn, 1, username="SecretName", ip="203.0.113.5")
    keys = [r[0] for r in conn.execute("SELECT key FROM login_throttle")]
    assert len(keys) == 3  # 대소문자만 다른 이름은 같은 (username, IP) 키와 같은 (username) 키
    for k in keys:
        assert "secretname" not in k.lower()
    dump = "\n".join(conn.iterdump()).lower()
    assert "secretname" not in dump


def test_shared_ip_key_cannot_block_another_user_longer_than_the_ip_cap(conn):
    """Security review RATE-1: behind a reverse proxy without CLAIRE_TRUSTED_PROXIES all clients have one address. An attacker who fails without end on that address slows the others for at most THROTTLE_IP_MAX_DELAY_SECONDS."""
    shared = "192.168.10.5"
    cap = float(adb.THROTTLE_IP_MAX_DELAY_SECONDS)
    now = T0
    delays = []
    for i in range(60):
        # One name again and again, and new names: the (IP) key counts both.
        name = "alice" if i % 2 else f"guess{i}"
        decision = adb.check_login_throttle(conn, username=name, ip=shared, now=now)
        if not decision.allowed:
            assert decision.retry_after is not None
            now = decision.retry_after
        d = adb.record_login_failure(conn, username=name, ip=shared, now=now)
        if d.retry_after is not None:
            delays.append(d.retry_after - now)
    _, ip_key, _ = adb._throttle_keys("victim", shared)
    ip_retry = conn.execute("SELECT retry_after FROM login_throttle WHERE key=?", (ip_key,)).fetchone()[0]
    assert ip_retry - now == cap
    blocked = adb.check_login_throttle(conn, username="victim", ip=shared, now=now)
    assert blocked.allowed is False and blocked.retry_after is not None and blocked.retry_after - now <= cap
    assert adb.check_login_throttle(conn, username="victim", ip=shared, now=now + cap).allowed
    # The (username, IP) key of the repeated name keeps its long cap: it stops only that pair.
    user_ip_alice = adb._throttle_keys("alice", shared)[0]
    assert conn.execute("SELECT retry_after FROM login_throttle WHERE key=?", (user_ip_alice,)).fetchone()[0] - now > cap


def test_rate_limit_address_group_groups_ipv6_by_64():
    assert adb.rate_limit_address_group("203.0.113.5") == "203.0.113.5"
    assert adb.rate_limit_address_group("::ffff:203.0.113.5") == "203.0.113.5"
    assert adb.rate_limit_address_group("2001:db8:1:2:aaaa:bbbb:cccc:dddd") == "2001:db8:1:2::/64"
    assert adb.rate_limit_address_group("2001:DB8:1:2::1") == "2001:db8:1:2::/64"
    assert adb.rate_limit_address_group("-") == "-"


def test_ipv6_addresses_of_one_64_share_the_throttle_keys(conn):
    one = adb._throttle_keys("alice", "2001:db8:1:2::1")
    assert one == adb._throttle_keys("alice", "2001:db8:1:2:ffff:ffff:ffff:9")
    other = adb._throttle_keys("alice", "2001:db8:1:3::1")
    assert one[:2] != other[:2] and one[2] == other[2]
    assert adb._throttle_keys("alice", "::ffff:203.0.113.5") == adb._throttle_keys("alice", "203.0.113.5")
    # Each address of a /64 counts on the same (IP) key.
    for i in range(adb.THROTTLE_FREE_FAILURES):
        assert adb.record_login_failure(conn, username=f"user{i}", ip=f"2001:db8:1:2::{i + 1:x}", now=T0).allowed
    assert not adb.record_login_failure(conn, username="fresh", ip="2001:db8:1:2::abcd", now=T0).allowed
    assert adb.check_login_throttle(conn, username="another", ip="2001:db8:1:3::1", now=T0).allowed


def test_username_key_slows_guessing_from_many_addresses_with_a_short_cap(conn):
    """Security review AUTH-1a: an attacker who changes the address for each guess still meets the (username) key. Its cap is short, so the attacker cannot lock the owner out for long."""
    free = adb.THROTTLE_USER_FREE_FAILURES
    for i in range(free):
        assert adb.record_login_failure(conn, username="Alice", ip=f"198.51.100.{i + 1}", now=T0).allowed
    d = adb.record_login_failure(conn, username="alice", ip="198.51.100.200", now=T0)
    assert d == adb.ThrottleDecision(allowed=False, retry_after=T0 + 1.0)
    # Another name and the owner on a new address after the wait are not stopped by this key.
    assert adb.check_login_throttle(conn, username="bob", ip="198.51.100.201", now=T0).allowed
    assert not adb.check_login_throttle(conn, username="alice", ip="198.51.100.201", now=T0).allowed
    now = T0
    delays = []
    for i in range(12):
        assert d.retry_after is not None
        now = d.retry_after
        d = adb.record_login_failure(conn, username="alice", ip=f"192.0.2.{i + 1}", now=now)
        assert d.retry_after is not None
        delays.append(d.retry_after - now)
    assert delays[:5] == [2.0, 4.0, 8.0, 16.0, 30.0]
    assert max(delays) == float(adb.THROTTLE_USER_MAX_DELAY_SECONDS)
    assert adb.check_login_throttle(conn, username="alice", ip="192.0.2.200", now=now + adb.THROTTLE_USER_MAX_DELAY_SECONDS).allowed


def test_invite_throttle_groups_ipv6_by_64_and_ends_with_its_window(conn):
    for i in range(adb.INVITATION_RATE_LIMIT_MAX_FAILURES):
        assert adb.record_invite_failure(conn, ip=f"2001:db8:7:7::{i + 1:x}", now=T0).allowed
    d = adb.record_invite_failure(conn, ip="2001:db8:7:7::ffff", now=T0)
    assert d.allowed is False and d.retry_after == T0 + adb.INVITATION_RATE_LIMIT_WINDOW_SECONDS
    assert not adb.check_invite_throttle(conn, ip="2001:db8:7:7::1234", now=T0).allowed
    assert adb.check_invite_throttle(conn, ip="2001:db8:7:8::1", now=T0).allowed
    assert adb.check_invite_throttle(conn, ip="2001:db8:7:7::1234", now=T0 + adb.INVITATION_RATE_LIMIT_WINDOW_SECONDS).allowed


# --- 관리자 감사 기록 -----------------------------------------------------------


def test_audit_roundtrip_newest_first(conn):
    a = adb.record_admin_audit(conn, actor_account_id=1, action="account.suspend",
                               target_account_id=2, detail={"reason": "spam"}, now=T0)
    b = adb.record_admin_audit(conn, actor_account_id=1, action="mode.switch", now=T0 + 5)
    rows = adb.list_admin_audit(conn)
    assert [r["id"] for r in rows] == [b, a]
    assert rows[1] == {
        "id": a, "at": T0, "actor_account_id": 1, "action": "account.suspend",
        "target_account_id": 2, "detail": {"reason": "spam"},
    }
    assert rows[0]["detail"] is None and rows[0]["target_account_id"] is None
    raw = conn.execute("SELECT detail_json FROM admin_audit WHERE id=?", (a,)).fetchone()[0]
    assert json.loads(raw) == {"reason": "spam"}
    assert [r["id"] for r in adb.list_admin_audit(conn, limit=1)] == [b]
    with pytest.raises(ValueError):
        adb.list_admin_audit(conn, limit=0)


@pytest.mark.parametrize(
    "detail",
    [{"username": "alice"}, {"Username": "alice"}, {"nested": {"username": "alice"}},
     {"items": [{"username": "alice"}]}],
)
def test_audit_rejects_username_in_detail(conn, detail):
    with pytest.raises(ValueError, match="username"):
        adb.record_admin_audit(conn, actor_account_id=1, action="x", detail=detail)
    assert conn.execute("SELECT COUNT(*) FROM admin_audit").fetchone()[0] == 0


# --- 원자적 시도 기록 (begin_login_attempt) -----------------------------------------


def test_begin_attempt_counts_before_verification_and_rejects_without_counting(conn):
    free = adb.THROTTLE_FREE_FAILURES
    for _ in range(free + 1):
        assert adb.begin_login_attempt(conn, username="alice", ip="203.0.113.5", now=T0).allowed
    # 무료 범위를 넘긴 시도까지 미리 셌으므로 같은 순간의 다음 시도는 거부한다.
    d = adb.begin_login_attempt(conn, username="alice", ip="203.0.113.5", now=T0)
    assert d == adb.ThrottleDecision(allowed=False, retry_after=T0 + 1.0)
    # 거부한 시도는 세지 않는다.
    assert {r[0] for r in conn.execute("SELECT failures FROM login_throttle")} == {free + 1}
    assert not conn.in_transaction


def test_begin_attempt_is_atomic_across_connections(tmp_path):
    """동시 요청이 확인과 기록 사이에 끼어들지 못한다: 무료 범위 + 1개만 검증 단계에 닿는다."""
    import threading

    path = adb.auth_db_path(tmp_path)
    adb.connect_auth_db(path).close()
    attempts = 40
    barrier = threading.Barrier(attempts)
    allowed: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        c = adb.connect_auth_db(path)
        try:
            barrier.wait()
            d = adb.begin_login_attempt(c, username="alice", ip="203.0.113.5", now=T0)
            with lock:
                allowed.append(d.allowed)
        finally:
            c.close()

    threads = [threading.Thread(target=worker) for _ in range(attempts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(allowed) == attempts
    # 6번째(무료 5회 다음) 시도가 첫 지연을 만든다. 같은 순간의 나머지는 모두 거부된다.
    assert allowed.count(True) == adb.THROTTLE_FREE_FAILURES + 1


def test_settle_success_deletes_user_ip_key_and_refunds_only_this_attempt(conn):
    ip = "203.0.113.5"
    _fail(conn, 2, username="bob", ip=ip)  # 같은 IP의 다른 이름 실패 2회
    assert adb.begin_login_attempt(conn, username="alice", ip=ip, now=T0).allowed
    adb.settle_login_success(conn, username="alice", ip=ip)
    rows = {r[0]: r[1] for r in conn.execute("SELECT key, failures FROM login_throttle")}
    user_ip_alice, ip_key, user_alice = adb._throttle_keys("alice", ip)
    assert user_ip_alice not in rows
    assert rows[ip_key] == 2  # bob의 실패 2회만 남는다
    assert rows[user_alice] == 0  # the attempt of alice is refunded


def test_settle_success_clears_delay_only_when_back_in_free_range(conn):
    ip = "203.0.113.5"
    _, ip_key, _ = adb._throttle_keys("alice", ip)
    _fail(conn, adb.THROTTLE_FREE_FAILURES, username="bob", ip=ip)
    assert adb.begin_login_attempt(conn, username="alice", ip=ip, now=T0).allowed  # 6번째: 1초 지연
    adb.settle_login_success(conn, username="alice", ip=ip)
    row = conn.execute("SELECT failures, retry_after FROM login_throttle WHERE key=?", (ip_key,)).fetchone()
    assert tuple(row) == (adb.THROTTLE_FREE_FAILURES, None)

    _fail(conn, 2, username="bob", ip=ip)  # 7회: 지연 2초
    d = adb.begin_login_attempt(conn, username="alice", ip=ip, now=T0 + 10)
    assert d.allowed
    adb.settle_login_success(conn, username="alice", ip=ip, prior_retry_after=d.prior_retry_after)
    row = conn.execute("SELECT failures, retry_after FROM login_throttle WHERE key=?", (ip_key,)).fetchone()
    assert row[0] == adb.THROTTLE_FREE_FAILURES + 2 and row[1] == T0 + 2.0


def test_settle_success_restores_expired_prior_retry_after_without_rearming_lockout(conn):
    ip = "203.0.113.5"
    _, ip_key, _ = adb._throttle_keys("alice", ip)
    _fail(conn, adb.THROTTLE_FREE_FAILURES + 3, username="bob", ip=ip)
    prior_row = conn.execute("SELECT failures, retry_after FROM login_throttle WHERE key=?", (ip_key,)).fetchone()
    assert prior_row is not None and prior_row[1] is not None
    prior_retry = float(prior_row[1])

    attempt_at = prior_retry + 5.0
    decision = adb.begin_login_attempt(conn, username="alice", ip=ip, now=attempt_at)
    assert decision.allowed
    assert decision.prior_retry_after[ip_key] == prior_retry
    adb.settle_login_success(conn, username="alice", ip=ip, prior_retry_after=decision.prior_retry_after)
    after_row = conn.execute("SELECT failures, retry_after FROM login_throttle WHERE key=?", (ip_key,)).fetchone()
    assert after_row is not None and int(after_row[0]) == int(prior_row[0])
    assert float(after_row[1]) == prior_retry
    assert adb.begin_login_attempt(conn, username="carol", ip=ip, now=attempt_at + 0.1).allowed


def test_auth_db_v12_migration_fails_closed_on_sqlite_error(tmp_path):
    path = adb.auth_db_path(tmp_path)
    conn = adb.connect_auth_db(path)
    try:
        conn.execute("INSERT INTO idp_sessions (session_nonce, account_id, provider_id, iss, sub, sid, id_token, created_at, expires_at) VALUES ('raw-nonce', 1, 'kc', 'https://idp', 'sub', 'sid', '', 100.0, 200.0)")
        conn.execute("UPDATE meta SET value='11' WHERE key='schema_version'")
        conn.execute("CREATE TRIGGER fail_v12_nonce BEFORE UPDATE ON idp_sessions BEGIN SELECT RAISE(ABORT, 'forced v12 failure'); END;")
        conn.commit()

        with pytest.raises(sqlite3.Error, match="forced v12 failure"):
            adb.init_auth_db(conn)
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "11"
        assert conn.execute("SELECT session_nonce FROM idp_sessions").fetchone()[0] == "raw-nonce"
    finally:
        conn.close()


def test_begin_attempt_refuses_an_open_transaction(conn):
    conn.execute("BEGIN")
    try:
        with pytest.raises(RuntimeError, match="own transaction"):
            adb.begin_login_attempt(conn, username="alice", ip="203.0.113.5", now=T0)
    finally:
        conn.rollback()


# --- scrypt 동시 계산 상한 -----------------------------------------------------------


def test_scrypt_concurrency_is_bounded_and_dummy_path_shares_it(conn, monkeypatch):
    import threading
    import time as _time

    active = 0
    peak = 0
    lock = threading.Lock()
    real = adb.hashlib.scrypt

    def slow_scrypt(*args, **kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            _time.sleep(0.02)
            return real(*args, **{**kwargs, "n": 16})
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(adb.hashlib, "scrypt", slow_scrypt)
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]

    def worker(i: int) -> None:
        c = adb.connect_auth_db(db_path)
        try:
            # 짝수는 없는 계정(더미 계산), 홀수는 행 없는 계정 id — 둘 다 같은 세마포어를 거친다.
            adb.verify_password(c, None if i % 2 == 0 else 99, "whatever-password")
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert 1 <= peak <= adb.SCRYPT_MAX_CONCURRENCY


# --- OIDC state 및 신원 연결 테스트 (P5 L5-b) ----------------------------------------


def test_oidc_state_save_and_consume(conn):
    adb.save_oidc_state(
        conn,
        key="key1",
        provider_id="google",
        state="state123",
        nonce="nonce456",
        code_verifier="verifier789",
        purpose="link",
        account_id=42,
        expires_at=T0 + 600,
    )

    # 1. State mismatch -> raises OidcStateMismatchError and removes state
    with pytest.raises(adb.OidcStateMismatchError):
        adb.consume_oidc_state(conn, key="key1", state="wrong_state", now=T0)

    # State was consumed/deleted on mismatch to prevent replay
    with pytest.raises(adb.OidcStateNotFoundError):
        adb.consume_oidc_state(conn, key="key1", state="state123", now=T0)

    # 2. Expiry check
    adb.save_oidc_state(
        conn,
        key="key2",
        provider_id="google",
        state="state999",
        nonce="nonce999",
        code_verifier="verifier999",
        purpose="login",
        expires_at=T0 + 10,
    )
    with pytest.raises(adb.OidcStateNotFoundError):
        adb.consume_oidc_state(conn, key="key2", state="state999", now=T0 + 20)

    # 3. Successful consume
    adb.save_oidc_state(
        conn,
        key="key3",
        provider_id="keycloak",
        state="state_ok",
        nonce="nonce_ok",
        code_verifier="verifier_ok",
        purpose="signup",
        invitation_id=7,
        expires_at=T0 + 600,
    )
    rec = adb.consume_oidc_state(conn, key="key3", state="state_ok", now=T0)
    assert rec.key == "key3"
    assert rec.provider_id == "keycloak"
    assert rec.purpose == "signup"
    assert rec.invitation_id == 7
    assert rec.account_id is None

    # Replay fails
    with pytest.raises(adb.OidcStateNotFoundError):
        adb.consume_oidc_state(conn, key="key3", state="state_ok", now=T0)


def test_account_identities_linking_and_unlinking(conn):
    # Link first identity
    adb.link_account_identity(conn, iss="https://idp1.example", sub="sub-100", account_id=1, provider_id="idp1", now=T0, created_account=False)

    # Duplicate link fails
    with pytest.raises(adb.IdentityAlreadyLinkedError):
        adb.link_account_identity(conn, iss="https://idp1.example", sub="sub-100", account_id=2, provider_id="idp1", now=T0, created_account=False)

    # Query identity
    found = adb.find_account_identity(conn, iss="https://idp1.example", sub="sub-100")
    assert found is not None
    assert found.account_id == 1
    assert found.provider_id == "idp1"
    assert found.last_login_at is None

    # Record login
    adb.record_identity_login(conn, iss="https://idp1.example", sub="sub-100", now=T0 + 100)
    found = adb.find_account_identity(conn, iss="https://idp1.example", sub="sub-100")
    assert found.last_login_at == T0 + 100

    # Unlink safety: cannot unlink if only credential (no password and only 1 identity)
    with pytest.raises(adb.IdentityUnlinkForbiddenError):
        adb.unlink_account_identity(conn, account_id=1, provider_id="idp1", iss="https://idp1.example", sub="sub-100")

    # Link a second identity
    adb.link_account_identity(conn, iss="https://idp2.example", sub="99999", account_id=1, provider_id="idp2", now=T0, created_account=False)
    identities = adb.list_account_identities(conn, account_id=1)
    assert len(identities) == 2

    # Now unlinking idp1 succeeds because idp2 remains
    ok = adb.unlink_account_identity(conn, account_id=1, provider_id="idp1", iss="https://idp1.example", sub="sub-100")
    assert ok is True
    assert adb.find_account_identity(conn, iss="https://idp1.example", sub="sub-100") is None


def test_idp_providers_load_and_save(tmp_path, monkeypatch):
    providers = [
        adb.IdpProviderMeta(
            id="keycloak",
            type="oidc",
            display_name="Campus SSO",
            client_id="claire-client-id-123",
            issuer="https://sso.example/realms/main",
            scopes=("openid", "email", "profile"),
            tenant_id="tenant-123",
        )
    ]
    adb.save_idp_providers(tmp_path, providers)

    # No stored secret: secret_configured is False. The variable is not read (XD2): only the one-time import reads it.
    monkeypatch.setenv("CLAIRE_OIDC_KEYCLOAK_CLIENT_SECRET", "variable-secret")
    loaded = adb.load_idp_providers(tmp_path, include_secrets=True)
    assert len(loaded) == 1
    assert loaded[0].id == "keycloak"
    assert loaded[0].client_id == "claire-client-id-123"
    assert loaded[0].tenant_id == "tenant-123"
    assert loaded[0].secret_configured is False
    assert loaded[0].client_secret is None



# --- version 8: IdP completion (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.1) ---

_V7_IDENTITIES_SQL = """
CREATE TABLE account_identities (
    iss TEXT NOT NULL, sub TEXT NOT NULL,
    account_id INTEGER NOT NULL, provider_id TEXT NOT NULL,
    linked_at REAL NOT NULL, last_login_at REAL,
    PRIMARY KEY (iss, sub)
);
"""


def test_v8_migration_from_v7_data_flags_the_link_of_an_idp_signup(tmp_path):
    """The upgrade adds `created_account` and sets it on the earliest link of each account that an `oidc` redemption created. A second connection does not set it again."""
    path = adb.auth_db_path(tmp_path)
    conn = adb.connect_auth_db(path)
    try:
        # Make the version 7 form of the table, with data.
        conn.executescript("DROP TABLE account_identities; DROP TABLE idp_sessions; DROP TABLE idp_client_secrets; DROP TABLE idp_account_grants; DROP TABLE idp_logout_jti;" + _V7_IDENTITIES_SQL)
        conn.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
        conn.execute("INSERT INTO invitations (id, public_id, code_hmac, code_ciphertext, code_nonce, key_version, created_by, created_at, expires_at, max_uses) VALUES (1, 1001, 'h', x'00', x'00', 1, 1, ?, ?, 5)", (T0, T0 + 3600))
        # Account 2: IdP signup (old method name), then a second link. Account 3: IdP signup with the new method name. Account 4: local signup, then a link. Account 5: a failed IdP redemption.
        for account_id, method, status in ((2, "oidc", "completed"), (3, "oidc:keycloak", "completed"), (4, "local", "completed"), (5, "oidc", "failed")):
            conn.execute("INSERT INTO invitation_redemptions (invitation_id, account_id, method, status, started_at, finished_at) VALUES (1, ?, ?, ?, ?, ?)", (account_id, method, status, T0, T0))
        # The later link of account 2 goes in first: the rule reads `linked_at`, not the insert order.
        for iss, sub, account_id, linked_at in (("https://github.com", "a2-second", 2, T0 + 50), ("https://idp", "a2-first", 2, T0), ("https://idp", "a3", 3, T0), ("https://idp", "a4", 4, T0), ("https://idp", "a5", 5, T0)):
            conn.execute("INSERT INTO account_identities (iss, sub, account_id, provider_id, linked_at) VALUES (?, ?, ?, 'keycloak', ?)", (iss, sub, account_id, linked_at))
        conn.commit()
    finally:
        conn.close()

    conn = adb.connect_auth_db(path)
    try:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "12"
        flags = {r[0]: r[1] for r in conn.execute("SELECT sub, created_account FROM account_identities")}
        assert flags == {"a2-first": 1, "a2-second": 0, "a3": 1, "a4": 0, "a5": 0}
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"idp_client_secrets", "idp_sessions", "idp_account_grants", "idp_logout_jti"} <= names
        # The flag of old data is set one time only: a change after the upgrade stays.
        conn.execute("UPDATE account_identities SET created_account = 0 WHERE sub = 'a3'")
        conn.commit()
    finally:
        conn.close()
    conn = adb.connect_auth_db(path)
    try:
        assert conn.execute("SELECT created_account FROM account_identities WHERE sub = 'a3'").fetchone()[0] == 0
    finally:
        conn.close()


def _insert_idp_session(conn, nonce: str, account_id: int, *, expires_at: float) -> None:
    conn.execute("INSERT INTO idp_sessions (session_nonce, account_id, provider_id, iss, sub, sid, id_token, created_at, expires_at) VALUES (?, ?, 'keycloak', 'https://idp', 'sub', 'sid', 'token', ?, ?)", (nonce, account_id, T0, expires_at))


def test_prune_of_expired_idp_rows(conn):
    _insert_idp_session(conn, "old", 2, expires_at=T0 - 1)
    _insert_idp_session(conn, "live", 2, expires_at=T0 + 100)
    conn.execute("INSERT INTO idp_logout_jti (iss, jti, expires_at) VALUES ('https://idp', 'old', ?), ('https://idp', 'live', ?)", (T0 - 1, T0 + 100))
    conn.commit()
    assert adb.prune_expired_idp_rows(conn, now=T0) == 2
    assert [r[0] for r in conn.execute("SELECT session_nonce FROM idp_sessions")] == ["live"]
    assert [r[0] for r in conn.execute("SELECT jti FROM idp_logout_jti")] == ["live"]


def test_connection_prunes_expired_idp_rows(tmp_path):
    """Each `connect_auth_db` deletes the expired rows of `idp_sessions` and `idp_logout_jti`."""
    path = adb.auth_db_path(tmp_path)
    first = adb.connect_auth_db(path)
    try:
        _insert_idp_session(first, "old", 2, expires_at=1.0)
        first.execute("INSERT INTO idp_logout_jti (iss, jti, expires_at) VALUES ('https://idp', 'old', 1.0)")
        first.commit()
    finally:
        first.close()
    second = adb.connect_auth_db(path)
    try:
        assert second.execute("SELECT COUNT(*) FROM idp_sessions").fetchone()[0] == 0
        assert second.execute("SELECT COUNT(*) FROM idp_logout_jti").fetchone()[0] == 0
    finally:
        second.close()


def test_delete_account_sign_in_rows_removes_only_that_account(conn, fast_scrypt):
    for account_id in (2, 3):
        adb.set_password(conn, account_id, "CorrectHorse#2026", username=None)
        adb.link_account_identity(conn, iss="https://idp", sub=f"sub-{account_id}", account_id=account_id, provider_id="keycloak", now=T0, created_account=False)
        _insert_idp_session(conn, f"nonce-{account_id}", account_id, expires_at=T0 + 100)
        conn.execute("INSERT INTO idp_account_grants (account_id, provider_id, iss, sub, ciphertext, nonce, key_version, updated_at) VALUES (?, 'keycloak', 'https://idp', 'sub', x'00', x'00', 1, ?)", (account_id, T0))
    conn.commit()
    assert adb.list_sign_in_account_ids(conn) == {2, 3}
    assert adb.delete_account_sign_in_rows(conn, 2) == {"account_identities": 1, "account_passwords": 1, "idp_sessions": 1, "idp_account_grants": 1}
    assert adb.list_sign_in_account_ids(conn) == {3}
    assert adb.find_account_identity(conn, iss="https://idp", sub="sub-2") is None
    assert adb.has_password(conn, 3) is True


def test_idp_providers_file_versions(tmp_path):
    """XI8, XI14, and BO5: `save_idp_providers` writes version 3 with the trusted signup fields and step-up settings, and no secret. Legacy github entries and hosted_domain fields are skipped/ignored cleanly."""
    adb.save_idp_providers(tmp_path, [adb.IdpProviderMeta(id="kc", type="oidc", display_name="Keycloak", client_id="claire", issuer="https://kc.example.org/realms/a", trusted_signup=True, signup_claim="groups", signup_claim_values=("claire-users",), client_secret="never-in-the-file", reauth_max_age=1, reauth_session="new"), adb.IdpProviderMeta(id="authentik", type="oidc", display_name="Authentik", client_id="auth", issuer="https://auth.example.org")])
    path = tmp_path / "auth" / "idp_providers.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["version"] == 3
    assert (stored["providers"][0]["trusted_signup"], stored["providers"][0]["signup_claim"], stored["providers"][0]["signup_claim_values"]) == (True, "groups", ["claire-users"])
    assert (stored["providers"][0]["reauth_max_age"], stored["providers"][0]["reauth_session"], stored["providers"][1]["reauth_max_age"], stored["providers"][1]["reauth_session"]) == (1, "new", None, None)
    assert "never-in-the-file" not in path.read_text(encoding="utf-8")
    loaded, second = adb.load_idp_providers(tmp_path)
    assert (loaded.trusted_signup, loaded.signup_claim, loaded.signup_claim_values, loaded.reauth_max_age, loaded.reauth_session) == (True, "groups", ("claire-users",), 1, "new")
    assert (second.reauth_max_age, second.reauth_session) == (None, None)

    # Version 1 and version 2 files have no step-up settings: an `oidc` entry keeps the behavior of before (`max_age=0`, the same session); legacy `github` entries are skipped and `hosted_domain` is ignored.
    old_entries = [{"id": "old", "type": "oidc", "display_name": "Old", "client_id": "c", "enabled": True, "allow_signup": True, "issuer": "https://old.example.org", "scopes": ["openid"], "hosted_domain": "legacy.example"}, {"id": "gh", "type": "github", "display_name": "GitHub", "client_id": "gh", "enabled": True, "allow_signup": True, "issuer": "", "scopes": []}]
    for version in (1, 2):
        path.write_text(json.dumps({"version": version, "providers": old_entries}), encoding="utf-8")
        providers = adb.load_idp_providers(tmp_path)
        assert len(providers) == 1
        old = providers[0]
        assert (old.trusted_signup, old.signup_claim, old.signup_claim_values, old.reauth_max_age, old.reauth_session) == (False, None, (), 0, "same")
        # Settings that the administrator wrote into an old file by hand are read as they are; a value that is not readable turns the step-up off, with no default.
        path.write_text(json.dumps({"version": version, "providers": [{**old_entries[0], "reauth_max_age": 1, "reauth_session": "new"}]}), encoding="utf-8")
        by_hand = adb.load_idp_providers(tmp_path)[0]
        assert (by_hand.reauth_max_age, by_hand.reauth_session) == (1, "new")
        path.write_text(json.dumps({"version": version, "providers": [{**old_entries[0], "reauth_max_age": 1}]}), encoding="utf-8")
        half = adb.load_idp_providers(tmp_path)[0]
        assert (half.reauth_max_age, half.reauth_session) == (None, None)
    # No `version` is version 1. A `version` that is not an integer gets the strict rule: no settings from an older version.
    path.write_text(json.dumps({"providers": old_entries}), encoding="utf-8")
    assert adb.load_idp_providers(tmp_path)[0].reauth_session == "same"
    for odd_version in ("3", 3.0, True, [3]):
        path.write_text(json.dumps({"version": odd_version, "providers": old_entries}), encoding="utf-8")
        odd = adb.load_idp_providers(tmp_path)[0]
        assert (odd.reauth_max_age, odd.reauth_session) == (None, None), odd_version

    # Version 3: the settings are those of the file. Values that are not set, or not readable, mean "no step-up through this entry".
    for stored_settings in ({}, {"reauth_max_age": None, "reauth_session": None}, {"reauth_max_age": 0}, {"reauth_max_age": "0", "reauth_session": "same"}, {"reauth_max_age": 999, "reauth_session": "same"}, {"reauth_max_age": 0, "reauth_session": "other"}):
        path.write_text(json.dumps({"version": 3, "providers": [{**old_entries[0], **stored_settings}]}), encoding="utf-8")
        entry = adb.load_idp_providers(tmp_path)[0]
        assert (entry.reauth_max_age, entry.reauth_session) == (None, None), stored_settings


def test_idp_client_secret_store_and_one_time_import(tmp_path, monkeypatch, caplog):
    """XI9 (XD2, XA10): the client secret of an IdP entry is in auth.db, encrypted. The start imports the variable one time; a removed secret does not come back; a variable that is still set gives a warning."""
    from claire.store.secrets import SecretService

    sec = SecretService(key_path=tmp_path / "auth" / "master.key")
    adb.save_idp_providers(tmp_path, [adb.IdpProviderMeta(id="key-cloak", type="oidc", display_name="Keycloak", client_id="claire", issuer="https://kc.example.org/realms/a"), adb.IdpProviderMeta(id="authentik", type="oidc", display_name="Authentik", client_id="ak", issuer="https://ak.example.org")])
    conn = adb.connect_auth_db(adb.auth_db_path(tmp_path))
    try:
        # Round trip, write-only for each reader without `include_secrets`.
        adb.set_idp_client_secret(conn, "authentik", "ak-secret-1", secret_service=sec)
        adb.set_idp_client_secret(conn, "authentik", "ak-secret-2", secret_service=sec)
        assert adb.get_idp_client_secret(conn, "authentik", secret_service=sec) == "ak-secret-2"
        assert b"ak-secret-2" not in bytes(conn.execute("SELECT ciphertext FROM idp_client_secrets WHERE provider_id='authentik'").fetchone()[0])
        by_id = {entry.id: entry for entry in adb.load_idp_providers(tmp_path)}
        assert (by_id["authentik"].secret_configured, by_id["authentik"].client_secret, by_id["key-cloak"].secret_configured) == (True, None, False)
        assert {entry.id: entry.client_secret for entry in adb.load_idp_providers(tmp_path, include_secrets=True)} == {"key-cloak": None, "authentik": "ak-secret-2"}

        # The one-time import: the variable of an entry with no stored secret goes in; a stored secret stays.
        monkeypatch.setenv("CLAIRE_OIDC_KEY_CLOAK_CLIENT_SECRET", "kc-from-variable")
        monkeypatch.setenv("CLAIRE_OIDC_AUTHENTIK_CLIENT_SECRET", "ak-from-variable")
        with caplog.at_level("WARNING", logger="claire.store.auth_db"):
            assert adb.import_idp_client_secrets_once(conn, tmp_path, secret_service=sec) == ["key-cloak"]
        assert "CLAIRE_OIDC_KEY_CLOAK_CLIENT_SECRET" in caplog.text and "kc-from-variable" not in caplog.text
        assert adb.get_idp_client_secret(conn, "key-cloak", secret_service=sec) == "kc-from-variable"
        assert adb.get_idp_client_secret(conn, "authentik", secret_service=sec) == "ak-secret-2"

        # A removed secret does not come back at the next start, also with the variable still set.
        assert adb.delete_idp_client_secret(conn, "key-cloak") is True
        assert adb.import_idp_client_secrets_once(conn, tmp_path, secret_service=sec) == []
        assert adb.get_idp_client_secret(conn, "key-cloak", secret_service=sec) is None

        # A removed IdP entry leaves no secret.
        assert adb.delete_idp_client_secrets_except(conn, ["key-cloak"]) == 1
        assert adb.idp_client_secret_entry_ids(conn) == set()
    finally:
        conn.close()


def test_idp_account_grant_store(tmp_path):
    """XI13 (XA13 to XA16): the grant of an account created through an IdP is in auth.db, encrypted, with the state of the status check. The grant goes away with the origin link."""
    from claire.store.secrets import SecretService

    sec = SecretService(key_path=tmp_path / "auth" / "master.key")
    conn = adb.connect_auth_db(adb.auth_db_path(tmp_path))
    try:
        adb.link_account_identity(conn, iss="https://kc.example.org/realms/a", sub="alice", account_id=7, provider_id="key-cloak", created_account=True)
        adb.link_account_identity(conn, iss="https://ak.example.org", sub="1234", account_id=7, provider_id="authentik", created_account=False)
        adb.link_account_identity(conn, iss="https://ak.example.org", sub="5678", account_id=8, provider_id="authentik", created_account=False)
        assert [(link.account_id, link.provider_id) for link in adb.accounts_created_through_idp(conn)] == [(7, "key-cloak")]

        adb.store_idp_account_grant(conn, account_id=7, provider_id="key-cloak", iss="https://kc.example.org/realms/a", sub="alice", token="refresh-token-1", secret_service=sec, now=100.0)
        assert b"refresh-token-1" not in bytes(conn.execute("SELECT ciphertext FROM idp_account_grants WHERE account_id = 7").fetchone()[0])
        grant = adb.get_idp_account_grant(conn, 7, secret_service=sec)
        assert grant is not None and (grant.token, grant.provider_id, grant.sub, grant.updated_at, grant.last_check_at, grant.last_check_result, grant.suspended_by_idp_at) == ("refresh-token-1", "key-cloak", "alice", 100.0, None, None, None)
        # The list has no token.
        assert [(g.account_id, g.token) for g in adb.list_idp_account_grants(conn)] == [(7, None)]
        assert adb.get_idp_account_grant(conn, 8, secret_service=sec) is None

        # A new grant keeps the state of the check.
        adb.record_idp_grant_check(conn, 7, "error:network", now=200.0)
        adb.set_idp_grant_suspended(conn, 7, 250.0)
        adb.store_idp_account_grant(conn, account_id=7, provider_id="key-cloak", iss="https://kc.example.org/realms/a", sub="alice", token="refresh-token-2", secret_service=sec, now=300.0)
        grant = adb.get_idp_account_grant(conn, 7, secret_service=sec)
        assert grant is not None and (grant.token, grant.updated_at, grant.last_check_at, grant.last_check_result, grant.suspended_by_idp_at) == ("refresh-token-2", 300.0, 200.0, "error:network", 250.0)

        # A stored value that another key or another account encrypted gives no token, not an error.
        other = SecretService(key_path=tmp_path / "other" / "master.key")
        unreadable = adb.get_idp_account_grant(conn, 7, secret_service=other)
        assert unreadable is not None and unreadable.token is None

        # The unlink of a link that is not the origin link keeps the grant; the unlink of the origin link deletes it.
        assert adb.unlink_account_identity(conn, account_id=7, provider_id="authentik", iss="https://ak.example.org", sub="1234")
        assert adb.get_idp_account_grant(conn, 7, secret_service=sec) is not None
        adb.link_account_identity(conn, iss="https://ak.example.org", sub="1234", account_id=7, provider_id="authentik", created_account=False)
        assert adb.unlink_account_identity(conn, account_id=7, provider_id="key-cloak", iss="https://kc.example.org/realms/a", sub="alice")
        assert adb.get_idp_account_grant(conn, 7, secret_service=sec) is None

        # A purge deletes the grant with the other sign-in rows of the account.
        adb.store_idp_account_grant(conn, account_id=8, provider_id="authentik", iss="https://ak.example.org", sub="5678", token="ak_token", secret_service=sec)
        adb.delete_account_sign_in_rows(conn, 8)
        assert adb.get_idp_account_grant(conn, 8, secret_service=sec) is None
    finally:
        conn.close()


def test_identity_lookup_and_login_trailing_slash_normalization(conn):
    """Exact iss matches first, then the trailing-slash normalized sibling matches for lookup, login update, and unlink."""
    adb.link_account_identity(conn, iss="https://ak.example.org/application/o/claire/", sub="sub-ak", account_id=1, provider_id="authentik", created_account=False)
    adb.link_account_identity(conn, iss="https://kc.example.org/realms/claire", sub="sub-kc", account_id=1, provider_id="keycloak", created_account=False)
    adb.set_password(conn, 1, "ValidPassphrase!123", username="owner")

    found_ak = adb.find_account_identity(conn, iss="https://ak.example.org/application/o/claire", sub="sub-ak")
    assert found_ak is not None and found_ak.account_id == 1 and found_ak.iss == "https://ak.example.org/application/o/claire/"
    found_kc = adb.find_account_identity(conn, iss="https://kc.example.org/realms/claire/", sub="sub-kc")
    assert found_kc is not None and found_kc.account_id == 1 and found_kc.iss == "https://kc.example.org/realms/claire"

    adb.record_identity_login(conn, iss="https://ak.example.org/application/o/claire", sub="sub-ak", now=1234.0)
    adb.record_identity_login(conn, iss="https://kc.example.org/realms/claire/", sub="sub-kc", now=5678.0)
    found_ak_after = adb.find_account_identity(conn, iss="https://ak.example.org/application/o/claire/", sub="sub-ak")
    assert found_ak_after is not None and found_ak_after.last_login_at == 1234.0
    found_kc_after = adb.find_account_identity(conn, iss="https://kc.example.org/realms/claire", sub="sub-kc")
    assert found_kc_after is not None and found_kc_after.last_login_at == 5678.0

    assert adb.unlink_account_identity(conn, account_id=1, provider_id="authentik", iss="https://ak.example.org/application/o/claire", sub="sub-ak") is True
    assert adb.find_account_identity(conn, iss="https://ak.example.org/application/o/claire/", sub="sub-ak") is None


def test_orphaned_issuer_summaries(conn):
    """Summaries group by issuer_key and exclude issuers currently served by configured entries."""
    adb.link_account_identity(conn, iss="https://old-kc.example.org/realms/a", sub="s1", account_id=1, provider_id="kc-old", created_account=True)
    adb.link_account_identity(conn, iss="https://old-kc.example.org/realms/a/", sub="s2", account_id=2, provider_id="keycloak", created_account=False)
    adb.link_account_identity(conn, iss="https://old-kc.example.org/realms/a", sub="s3", account_id=2, provider_id="keycloak", created_account=False)
    adb.link_account_identity(conn, iss="https://active.example.org/realms/a/", sub="s4", account_id=3, provider_id="active", created_account=False)

    entries = [adb.IdpProviderMeta(id="active", type="oidc", display_name="Active", client_id="c", issuer="https://active.example.org/realms/a")]
    assert adb.orphaned_issuer_summaries(conn, entries) == [
        {"issuer": "https://old-kc.example.org/realms/a", "linked_accounts": 2, "identities": 3, "provider_ids": ["kc-old", "keycloak"]},
    ]


def test_migrate_idp_issuer_dry_run_apply_and_conflict(tmp_path):
    """Migration updates identities, clears active grants, preserves suspended grants, ends sessions, and rolls back on conflict."""
    from claire.store.secrets import SecretService

    sec = SecretService(key_path=tmp_path / "auth" / "master.key")
    conn = adb.connect_auth_db(adb.auth_db_path(tmp_path))
    try:
        old_iss = "https://old-id.example.org/realms/claire"
        new_iss = "https://new-id.example.org/realms/claire"

        # Two accounts on old issuer (account 1 has active grant; account 2 is suspended by IdP).
        adb.link_account_identity(conn, iss=old_iss, sub="sub-1", account_id=1, provider_id="old-kc", created_account=True, now=10.0)
        adb.record_identity_login(conn, iss=old_iss, sub="sub-1", now=20.0)
        adb.link_account_identity(conn, iss=old_iss + "/", sub="sub-2", account_id=2, provider_id="old-kc", created_account=True, now=30.0)
        adb.store_idp_account_grant(conn, account_id=1, provider_id="old-kc", iss=old_iss, sub="sub-1", token="active-rt", secret_service=sec, now=40.0)
        adb.record_idp_grant_check(conn, 1, "ok", now=41.0)
        adb.store_idp_account_grant(conn, account_id=2, provider_id="old-kc", iss=old_iss + "/", sub="sub-2", token="susp-rt", secret_service=sec, now=50.0)
        adb.record_idp_grant_check(conn, 2, "invalid_grant", now=51.0)
        adb.set_idp_grant_suspended(conn, 2, 52.0)
        adb.record_idp_session(conn, session_nonce="sha256:n1", account_id=1, provider_id="old-kc", iss=old_iss, sub="sub-1", sid="sid1", id_token="id1", expires_at=9999999999.0)
        adb.record_idp_session(conn, session_nonce="sha256:n2", account_id=2, provider_id="old-kc", iss=old_iss + "/", sub="sub-2", sid="sid2", id_token="id2", expires_at=9999999999.0)

        with pytest.raises(ValueError, match="invalid_issuer"):
            adb.migrate_idp_issuer(conn, from_issuer="", to_issuer=new_iss, target_provider_id="new-kc")
        with pytest.raises(ValueError, match="same_issuer"):
            adb.migrate_idp_issuer(conn, from_issuer=old_iss, to_issuer=old_iss + "/", target_provider_id="new-kc")

        empty = adb.migrate_idp_issuer(conn, from_issuer="https://none.example.org", to_issuer=new_iss, target_provider_id="new-kc")
        assert empty.migrated_identities == 0 and empty.affected_accounts == 0

        # Dry-run reports exact counts without mutating DB or calling delete_sessions.
        deleted_batches: list[list[str]] = []
        dry = adb.migrate_idp_issuer(conn, from_issuer=old_iss, to_issuer=new_iss, target_provider_id="new-kc", delete_sessions=deleted_batches.append, dry_run=True)
        assert dry == adb.IdpIssuerMigrationResult(
            from_issuer=old_iss,
            to_issuer=new_iss,
            provider_id="new-kc",
            migrated_identities=2,
            affected_accounts=2,
            cleared_grants=1,
            updated_suspended_grants=1,
            ended_sessions=2,
            dry_run=True,
        )
        assert deleted_batches == []
        assert adb.find_account_identity(conn, iss=old_iss, sub="sub-1") is not None

        # Conflict check aborts atomically before any update.
        adb.link_account_identity(conn, iss=new_iss + "/", sub="sub-2", account_id=99, provider_id="new-kc", created_account=False)
        with pytest.raises(adb.IdpIssuerMigrationConflictError) as exc_info:
            adb.migrate_idp_issuer(conn, from_issuer=old_iss, to_issuer=new_iss, target_provider_id="new-kc", delete_sessions=deleted_batches.append, dry_run=False)
        assert exc_info.value.conflict_count == 1
        assert exc_info.value.conflicts == ({"sub": "sub-2", "account_id": 2, "existing_account_id": 99},)
        assert deleted_batches == []
        assert adb.find_account_identity(conn, iss=old_iss, sub="sub-1") is not None
        assert adb.get_idp_account_grant(conn, 1, secret_service=sec) is not None
        assert adb.get_idp_session(conn, "sha256:n1") is not None
        conn.execute("DELETE FROM account_identities WHERE iss = ? AND sub = ?", (new_iss + "/", "sub-2"))
        conn.commit()

        # Apply migrates identities, deletes active grant, repoints suspended grant, and ends sessions.
        applied = adb.migrate_idp_issuer(conn, from_issuer=old_iss, to_issuer=new_iss, target_provider_id="new-kc", delete_sessions=deleted_batches.append, dry_run=False)
        assert applied.dry_run is False
        assert applied.migrated_identities == 2
        assert applied.affected_accounts == 2
        assert applied.cleared_grants == 1
        assert applied.updated_suspended_grants == 1
        assert applied.ended_sessions == 2
        assert len(deleted_batches) == 1 and sorted(deleted_batches[0]) == ["sha256:n1", "sha256:n2"]

        id1 = adb.find_account_identity(conn, iss=new_iss, sub="sub-1")
        assert id1 is not None and (id1.iss, id1.provider_id, id1.account_id, id1.linked_at, id1.last_login_at, id1.created_account) == (new_iss, "new-kc", 1, 10.0, 20.0, True)
        id2 = adb.find_account_identity(conn, iss=new_iss, sub="sub-2")
        assert id2 is not None and (id2.iss, id2.provider_id, id2.account_id, id2.linked_at, id2.created_account) == (new_iss, "new-kc", 2, 30.0, True)

        assert adb.get_idp_account_grant(conn, 1, secret_service=sec) is None
        grant2 = adb.get_idp_account_grant(conn, 2, secret_service=sec)
        assert grant2 is not None and grant2.iss == new_iss and grant2.provider_id == "new-kc" and grant2.last_check_result is None and grant2.suspended_by_idp_at == 52.0
        assert adb.get_idp_session(conn, "sha256:n1") is None
        assert adb.get_idp_session(conn, "sha256:n2") is None
    finally:
        conn.close()
