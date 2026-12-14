"""``/admin/accounts``, ``/me``, 단계 인증 (설계 §8.5–§8.7).

모든 상태는 ``tmp_path``의 data_dir에만 쓴다.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import require_recent_auth
from claire.api.principal import STEP_UP_WINDOW_SECONDS, Principal
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"
ORIGIN = PUBLIC_URL
USERNAME = "kim_lee"
PASSWORD = "correct-horse-battery"
NEW_PASSWORD = "brand-new-passphrase-42"


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    cors_allowed_origins: str = ""


class _Client:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def request(self, method: str, path: str, *, session: str | None = None, bearer: str | None = None,
                **kwargs: Any):
        headers = dict(kwargs.pop("headers", {}) or {})
        if session is not None:
            headers["Cookie"] = f"claire_session={session}"
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        if method not in {"GET", "HEAD"}:
            headers["Origin"] = ORIGIN
        self.client.cookies.clear()
        response = self.client.request(method, path, headers=headers, follow_redirects=False, **kwargs)
        self.client.cookies.clear()
        return response


@pytest.fixture
def settings(tmp_path: Path) -> _Settings:
    return _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)


@pytest.fixture
def client(settings: _Settings):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield _Client(tc)


def _db(settings):
    return dbm.connect_existing(settings.db_file)


def _auth(settings):
    return auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))


def _activate_admin(settings, *, with_password: bool = True) -> None:
    conn = _db(settings)
    auth = _auth(settings)
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username=USERNAME, display_name="관리자")
        if with_password:
            auth_db.set_password(auth, 1, PASSWORD, username=USERNAME)
    finally:
        auth.close()
        conn.close()


def _session(settings, account_id: int = 1, *, authenticated_ago: float = 0.0, scope: str = "owner") -> str:
    conn = _db(settings)
    try:
        return accounts_store.create_account_session(
            conn, account_id=account_id, scope=scope, now=time.time() - authenticated_ago
        )
    finally:
        conn.close()


def _add_member(settings, username: str = "member_one") -> int:
    conn = _db(settings)
    try:
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, created_at, updated_at) "
            "VALUES (?, ?, 'member', 'active', 0, 0)",
            (123456789012, username),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _session_exists(settings, token: str) -> bool:
    conn = _db(settings)
    try:
        return conn.execute("SELECT 1 FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(token),)).fetchone() is not None
    finally:
        conn.close()


# --- /admin/accounts --------------------------------------------------------------


def test_admin_accounts_hidden_from_everyone_but_the_admin(client, settings):
    _activate_admin(settings)
    member_id = _add_member(settings)
    member_session = _session(settings, member_id)
    ro_bearer = issue_oauth_token(settings, account_id=1, scope="readonly")
    owner_bearer = issue_session_token(settings, account_id=1, scope="owner")
    for path in ("/admin/accounts", "/api/admin/accounts", "/api/admin/accounts/signup-trace"):
        assert client.request("GET", path).status_code == 404
        assert client.request("GET", path, bearer=ro_bearer).status_code == 404
        assert client.request("GET", path, session=_session(settings, scope="readonly")).status_code == 404
        # 멤버의 owner 세션도 관리자 경로에서는 404다(존재를 숨긴다).
        assert client.request("GET", path, session=member_session).status_code == 404
        assert client.request("GET", path, session=_session(settings)).status_code == 200
        assert client.request("GET", path, bearer=owner_bearer).status_code == 200
    # 계정 메타데이터만 있고 쓰기·콘텐츠 경로는 없다(K5).
    assert client.request("PATCH", "/api/admin/accounts", session=_session(settings), json={}).status_code == 404


def test_admin_accounts_api_and_single_mode_card(client, settings):
    _activate_admin(settings)
    token = _session(settings)
    data = client.request("GET", "/api/admin/accounts", session=token).json()
    admin = next(a for a in data["accounts"] if a["role"] == "admin")
    assert isinstance(admin["public_id"], str) and admin["public_id"].isdigit()
    assert admin["username"] == USERNAME
    assert admin["email"] is None
    assert admin["has_idp_identity"] is False
    assert admin["status"] == "active"
    assert admin["theme_count"] >= 1
    assert admin["activated_at"] is not None
    assert set(admin) == {"public_id", "username", "email", "has_idp_identity", "status", "role", "created_at", "activated_at", "theme_count", "reputation", "moderated_kb_count", "sole_moderator"}
    assert (admin["reputation"], admin["moderated_kb_count"], admin["sole_moderator"]) == ("good", 0, False)

    page = client.request("GET", "/admin/accounts", session=token)
    assert page.status_code == 200
    assert "Administrator account" in page.text and admin["public_id"] in page.text and USERNAME in page.text
    assert 'data-active-area="admin"' in page.text and 'data-active-section="accounts"' in page.text
    assert '<script id="console-bootstrap" type="application/json">' in page.text
    assert '<script src="/static/js/console_admin.js" defer></script>' in page.text
    assert 'id="admin-members-section"' in page.text
    assert 'id="admin-retired-usernames-section"' in page.text
    assert 'id="pref-userdb-admin"' in page.text
    assert 'id="admin-invites-section"' in page.text
    assert 'href="/account/invites"' in page.text
    assert page.text.index('id="pref-userdb-admin"') < page.text.index('id="admin-invites-section"')
    assert " onsubmit=" not in page.text and " onclick=" not in page.text


# --- /me ------------------------------------------------------------------------


def test_me_requires_an_account_credential(client, settings):
    for method, path in (("GET", "/me"), ("GET", "/api/me"), ("PATCH", "/api/me"), ("POST", "/api/me/password")):
        assert client.request(method, path).status_code == 404


def test_me_read_and_display_name_update(client, settings):
    _activate_admin(settings)
    token = _session(settings)
    me = client.request("GET", "/api/me", session=token).json()
    assert me == {
        "public_id": me["public_id"],
        "username": USERNAME,
        "display_name": "관리자",
        "email": None,
        "role": "admin",
        "scope": "owner",
        "status": "active",
        "has_password": True,
        "profile_public": 0,
        "preferred_languages": None,
        "languages": [],
        "effective_locale": "en",
        "entity_language": None,
        "personal_source_public": True,
        "time_zone": None,
        "time_zone_seen": None,
        "time_zone_effective": None,
        "summary": "",
    }
    assert isinstance(me["public_id"], str)

    updated = client.request("PATCH", "/api/me", session=token, json={"display_name": "<b>김</b>"})
    assert updated.status_code == 200 and updated.json()["display_name"] == "<b>김</b>"
    # D4: /me는 /account/profile로 가는 호환용 302다. 화면은 콘솔이 그린다.
    legacy = client.request("GET", "/me", session=token)
    assert legacy.status_code == 302
    assert legacy.headers["location"] == "/account/profile"
    page = client.request("GET", "/account/profile", session=token)
    assert page.status_code == 200
    assert "&lt;b&gt;김&lt;/b&gt;" in page.text and "<b>김</b>" not in page.text
    # 인라인 이벤트 처리기를 쓰지 않는다(CSP).
    assert " onsubmit=" not in page.text and " onclick=" not in page.text

    assert client.request("PATCH", "/api/me", session=token, json={"username": "x"}).status_code == 400
    assert client.request(
        "PATCH", "/api/me", session=token, json={"display_name": "a", "role": "admin"}
    ).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"display_name": "a\nb"}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"display_name": "x" * 65}).status_code == 400
    assert client.request("GET", "/api/me", session=token).json()["display_name"] == "<b>김</b>"


def test_me_bearer_owner_reads_admin_account(client, settings):
    _activate_admin(settings)
    me = client.request("GET", "/api/me", bearer=issue_session_token(settings, account_id=1, scope="owner"))
    assert me.status_code == 200 and me.json()["username"] == USERNAME


def test_account_store_update_profile_public_unit(client, settings):
    _activate_admin(settings)
    conn = _db(settings)
    try:
        store = accounts_store.AccountStore(conn)
        acc = store.get(1)
        assert acc.profile_public is False

        updated = store.update_profile_public(1, True, now=12345.0)
        assert updated.profile_public is True
        assert updated.updated_at == 12345.0

        # Repeating the same value queues no second update_actor task.
        store.update_profile_public(1, True, now=12345.5)

        updated2 = store.update_profile_public(1, 0, now=12346.0)
        assert updated2.profile_public is False
        assert updated2.updated_at == 12346.0

        tasks = conn.execute("SELECT kind, account_id FROM federation_outbox ORDER BY id").fetchall()
        assert [(r[0], r[1]) for r in tasks] == [("update_actor", 1), ("update_actor", 1)]

        with pytest.raises(accounts_store.AccountNotFound):
            store.update_profile_public(999999, 1)
    finally:
        conn.close()


def test_me_patch_profile_public_and_combinations(client, settings):
    _activate_admin(settings)
    token = _session(settings)

    me = client.request("GET", "/api/me", session=token).json()
    assert me["profile_public"] == 0

    res1 = client.request("PATCH", "/api/me", session=token, json={"profile_public": 1})
    assert res1.status_code == 200
    assert res1.json()["profile_public"] == 1
    assert client.request("GET", "/api/me", session=token).json()["profile_public"] == 1

    res0 = client.request("PATCH", "/api/me", session=token, json={"profile_public": 0})
    assert res0.status_code == 200
    assert res0.json()["profile_public"] == 0
    assert client.request("GET", "/api/me", session=token).json()["profile_public"] == 0

    res_true = client.request("PATCH", "/api/me", session=token, json={"profile_public": True})
    assert res_true.status_code == 200 and res_true.json()["profile_public"] == 1

    res_false = client.request("PATCH", "/api/me", session=token, json={"profile_public": False})
    assert res_false.status_code == 200 and res_false.json()["profile_public"] == 0

    res_both = client.request(
        "PATCH", "/api/me", session=token, json={"display_name": "운영팀장", "profile_public": 1}
    )
    assert res_both.status_code == 200
    assert res_both.json()["display_name"] == "운영팀장"
    assert res_both.json()["profile_public"] == 1
    me_now = client.request("GET", "/api/me", session=token).json()
    assert me_now["display_name"] == "운영팀장"
    assert me_now["profile_public"] == 1

    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": 2}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": -1}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": "yes"}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": "1"}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": None}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": 1.0}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={}).status_code == 400
    assert client.request("PATCH", "/api/me", session=token, json={"profile_public": 1, "extra": "x"}).status_code == 400

    assert client.request("GET", "/api/me", session=token).json()["profile_public"] == 1


def _profile_switch_checked(html: str) -> bool:
    return re.search(r'<input id="pref-profile-public"[^>]* checked', html) is not None


def test_settings_account_profile_public_toggle_e2e(client, settings):
    _activate_admin(settings)
    token = _session(settings)

    conn = _db(settings)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()

    page = client.request("GET", "/account/profile", session=token)
    assert page.status_code == 200
    assert 'data-settings-toggle="profile-public"' in page.text
    assert '<input id="pref-profile-public" type="checkbox" switch data-settings-toggle="profile-public"' in page.text
    # The switch asks for no confirmation of identity (FEDERATION_GO_LIVE_DESIGN.md decision GD6).
    assert 'data-settings-toggle="profile-public" data-step-up="' not in page.text
    assert not _profile_switch_checked(page.text)
    assert '<dd data-account-field="profile_public">Private</dd>' in page.text
    assert "data-profile-public-hint" not in page.text

    patch_res = client.request("PATCH", "/api/me", session=token, json={"profile_public": 1})
    assert patch_res.status_code == 200
    assert patch_res.json()["profile_public"] == 1

    me_res = client.request("GET", "/api/me", session=token)
    assert me_res.status_code == 200 and me_res.json()["profile_public"] == 1

    page2 = client.request("GET", "/account/profile", session=token)
    assert page2.status_code == 200
    assert _profile_switch_checked(page2.text)
    assert '<dd data-account-field="profile_public">Public (shown in the public directory)</dd>' in page2.text

    patch_res2 = client.request("PATCH", "/api/me", session=token, json={"profile_public": 0})
    assert patch_res2.status_code == 200
    assert patch_res2.json()["profile_public"] == 0

    page3 = client.request("GET", "/account/profile", session=token)
    assert page3.status_code == 200
    assert not _profile_switch_checked(page3.text)
    assert '<dd data-account-field="profile_public">Private</dd>' in page3.text

    conn = _db(settings)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", "single", updated_by=1)
    finally:
        conn.close()

    # Single mode has the same switch: the account actor of the admin federates in single mode with the same rules (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5).
    single_page = client.request("GET", "/account/profile", session=token)
    assert single_page.status_code == 200
    assert 'data-settings-toggle="profile-public"' in single_page.text
    assert '<dd data-account-field="profile_public">Private</dd>' in single_page.text



# --- 단계 인증과 비밀번호 변경 -------------------------------------------------------------


def test_require_recent_auth_contract():
    now = 1_000_000.0
    bearer = Principal(1, "admin", "owner", "bearer", "session:1")
    stale = Principal(1, "admin", "owner", "cookie", "s", now - STEP_UP_WINDOW_SECONDS - 1)
    fresh = Principal(1, "admin", "owner", "cookie", "s", now - 5)
    denied = require_recent_auth(bearer, now=now)
    assert denied is not None and denied.status_code == 403
    denied = require_recent_auth(stale, now=now)
    assert denied is not None and denied.status_code == 401
    assert "reauth_required" in denied.body.decode()
    assert require_recent_auth(fresh, now=now) is None


def test_password_change_requires_step_up(client, settings):
    _activate_admin(settings)
    stale = _session(settings, authenticated_ago=STEP_UP_WINDOW_SECONDS + 60)
    owner_bearer = issue_session_token(settings, account_id=1, scope="owner")
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}

    response = client.request("POST", "/api/me/password", session=stale, json=body)
    assert response.status_code == 401 and response.json()["error"] == "reauth_required"
    response = client.request("POST", "/api/me/password", bearer=owner_bearer, json=body)
    assert response.status_code == 403 and response.json()["error"] == "step_up_requires_session"

    wrong = client.request("POST", "/api/auth/reauth", session=stale, json={"password": "nope-nope-nope"})
    assert wrong.status_code == 403 and wrong.json()["error"] == "invalid_password"
    assert client.request("POST", "/api/auth/reauth", bearer=owner_bearer, json={"password": PASSWORD}).status_code == 403
    ok = client.request("POST", "/api/auth/reauth", session=stale, json={"password": PASSWORD})
    assert ok.status_code == 200 and ok.json()["ok"] is True

    response = client.request("POST", "/api/me/password", session=stale, json=body)
    assert response.status_code == 200


def test_password_change_checks_current_password_and_policy(client, settings):
    _activate_admin(settings)
    token = _session(settings)
    wrong = client.request(
        "POST", "/api/me/password", session=token,
        json={"current_password": "wrong-password-1", "new_password": NEW_PASSWORD},
    )
    assert wrong.status_code == 403 and wrong.json()["error"] == "invalid_password"
    missing = client.request("POST", "/api/me/password", session=token, json={"new_password": NEW_PASSWORD})
    assert missing.status_code == 403
    short = client.request(
        "POST", "/api/me/password", session=token, json={"current_password": PASSWORD, "new_password": "q9z!x"}
    )
    assert short.status_code == 400 and short.json()["reason"] == "too_short"
    contains = client.request(
        "POST", "/api/me/password", session=token,
        json={"current_password": PASSWORD, "new_password": f"my-{USERNAME}-secret!"},
    )
    assert contains.status_code == 400 and contains.json()["reason"] == "contains_username"
    for bad in ("new password with spaces", "새비밀번호새비밀번호새비밀번호", "tab\tseparated-pass1"):
        rejected = client.request(
            "POST", "/api/me/password", session=token, json={"current_password": PASSWORD, "new_password": bad}
        )
        assert rejected.status_code == 400 and rejected.json()["reason"] == "invalid_characters"
        assert "standard special characters" in rejected.json()["message"]
    auth = _auth(settings)
    try:
        assert auth_db.verify_password(auth, 1, PASSWORD)
    finally:
        auth.close()


def test_password_change_revokes_other_sessions_only(client, settings):
    _activate_admin(settings)
    current = _session(settings)
    others = [_session(settings), _session(settings, scope="readonly")]
    member_id = _add_member(settings)
    member_session = _session(settings, member_id)
    oauth_ro = issue_oauth_token(settings, account_id=1, scope="readonly")
    member_oauth = issue_oauth_token(settings, account_id=member_id, scope="readonly")
    assert client.request("GET", f"/@{USERNAME}/whoami", bearer=oauth_ro).status_code == 200

    response = client.request(
        "POST", "/api/me/password", session=current,
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "other_sessions_revoked": 2, "oauth_tokens_revoked": 1}
    assert _session_exists(settings, current)
    assert not any(_session_exists(settings, t) for t in others)
    assert _session_exists(settings, member_session)
    # A new password also ends the OAuth tokens of the account (security review AUTH-2); the tokens of another account stay.
    assert client.request("GET", f"/@{USERNAME}/whoami", bearer=oauth_ro).status_code != 200
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.validate_oauth_binding(conn, member_oauth) is not None
    finally:
        conn.close()

    auth = _auth(settings)
    try:
        assert auth_db.verify_password(auth, 1, NEW_PASSWORD)
        actions = [e["action"] for e in auth_db.list_admin_audit(auth)]
    finally:
        auth.close()
    assert "account.password_change" in actions
    login = client.request("POST", "/login", data={"username": USERNAME, "password": NEW_PASSWORD})
    assert login.status_code == 303


def test_password_can_be_set_without_current_when_missing(client, settings):
    """설정 중 비밀번호 저장이 실패한 계정의 복구 경로(§8.4): 단계 인증만으로 설정한다."""
    _activate_admin(settings, with_password=False)
    token = _session(settings)
    assert client.request("GET", "/api/me", session=token).json()["has_password"] is False
    assert client.request(
        "POST", "/api/auth/reauth", session=token, json={"password": "anything-at-all"}
    ).status_code == 409
    response = client.request("POST", "/api/me/password", session=token, json={"new_password": NEW_PASSWORD})
    assert response.status_code == 200
    assert client.request("GET", "/api/me", session=token).json()["has_password"] is True
    # 이제는 현재 비밀번호가 필요하다.
    again = client.request("POST", "/api/me/password", session=token, json={"new_password": "another-passphrase-7"})
    assert again.status_code == 403


def test_password_change_rejected_before_setup(client, settings):
    token = _session(settings)
    response = client.request("POST", "/api/me/password", session=token, json={"new_password": NEW_PASSWORD})
    assert response.status_code == 409 and response.json()["error"] == "account_not_active"


# --- 양식 화면의 Referrer-Policy (H1), 세션 쿠키 하나 (H2), 쿠키 PATCH의 동일 origin (M4) ---------


def _session_cookies(response) -> list[str]:
    return [raw for raw in response.headers.get_list("set-cookie") if raw.startswith("claire_session=")]


def test_account_form_pages_send_same_origin_referrer_policy(client, settings):
    """양식을 담은 계정 화면은 ``Referrer-Policy: same-origin``이다. 전역 ``no-referrer``면 Chromium 양식 POST가 ``Origin: null``이 된다."""
    setup_token = _session(settings)
    setup_page = client.request("GET", "/setup", session=setup_token)
    assert setup_page.status_code == 200
    assert setup_page.headers["referrer-policy"] == "same-origin"

    _activate_admin(settings)
    token = _session(settings)
    for path in ("/account/profile", "/admin/accounts"):
        page = client.request("GET", path, session=token)
        assert page.status_code == 200, path
        assert page.headers["referrer-policy"] == "same-origin", path
        assert 'action="/logout"' in page.text
    legacy = client.request("GET", "/me", session=token)
    assert legacy.status_code == 302
    assert legacy.headers["location"] == "/account/profile"
    assert legacy.headers["referrer-policy"] == "same-origin"
    assert client.request("GET", "/login").headers["referrer-policy"] == "same-origin"
    # JSON API와 404는 전역 정책 그대로다.
    assert client.request("GET", "/api/me", session=token).headers["referrer-policy"] == "no-referrer"
    assert client.request("GET", "/me").headers["referrer-policy"] == "no-referrer"


def test_cookie_routes_emit_exactly_one_session_cookie(client, settings):
    _activate_admin(settings)
    token = _session(settings)
    # 핸들러가 쿠키를 건드리지 않는 응답: 미들웨어의 갱신 쿠키 하나.
    for method, path, kwargs, status in (
        ("GET", "/me", {}, 302),
        ("GET", "/account/profile", {}, 200),
        ("PATCH", "/api/me", {"json": {"display_name": "a"}}, 200),
        ("POST", "/api/me/password", {"json": {"current_password": PASSWORD, "new_password": NEW_PASSWORD}}, 200),
    ):
        response = client.request(method, path, session=token, **kwargs)
        assert response.status_code == status, (path, response.text)
        cookies = _session_cookies(response)
        assert len(cookies) == 1 and cookies[0].startswith(f"claire_session={token};"), (path, cookies)
    # 로그아웃은 공개 라우트다. 지우는 쿠키 하나만 낸다.
    logout = client.request("POST", "/logout", session=token)
    assert logout.status_code == 303
    cookies = _session_cookies(logout)
    assert len(cookies) == 1 and token not in cookies[0]


def test_cookie_patch_without_same_origin_is_forbidden(client, settings):
    _activate_admin(settings)
    token = _session(settings)
    headers = {"Cookie": f"claire_session={token}"}
    client.client.cookies.clear()
    no_origin = client.client.request(
        "PATCH", "/api/me", headers=headers, json={"display_name": "x"}, follow_redirects=False
    )
    assert no_origin.status_code == 403
    assert client.request("GET", "/api/me", session=token).json()["display_name"] == "관리자"


def test_admin_signup_trace_multi_hop_and_purged_intermediate(client, settings):
    _activate_admin(settings)
    admin_session = _session(settings)

    conn = _db(settings)
    try:
        store = accounts_store.AccountStore(conn)
        store.set_setting("mode", "network", updated_by=1)
        store.set_member_invites_enabled(True, updated_by=1)
        conn.commit()
    finally:
        conn.close()

    # Admin -> alice -> (bob, dave); bob -> carol
    inv_a = client.request("POST", "/api/invites", session=admin_session, json={"max_uses": 1, "note": "root-to-alice"})
    assert inv_a.status_code == 201
    code_a = inv_a.json()["code"]
    assert client.request("POST", f"/invite/{code_a}", json={"username": "alice", "display_name": "Alice", "password": PASSWORD}).status_code == 201

    conn = _db(settings)
    try:
        alice_acc = accounts_store.AccountStore(conn).find_by_username("alice")
        assert alice_acc is not None
        alice_id = alice_acc.id
    finally:
        conn.close()
    alice_session = _session(settings, alice_id)

    inv_b = client.request("POST", "/api/invites", session=alice_session, json={"max_uses": 2, "note": "alice-to-team"})
    assert inv_b.status_code == 201
    code_b = inv_b.json()["code"]
    assert client.request("POST", f"/invite/{code_b}", json={"username": "bob", "display_name": "Bob", "password": PASSWORD}).status_code == 201
    assert client.request("POST", f"/invite/{code_b}", json={"username": "dave", "display_name": "Dave", "password": PASSWORD}).status_code == 201

    conn = _db(settings)
    try:
        bob_acc = accounts_store.AccountStore(conn).find_by_username("bob")
        assert bob_acc is not None
        bob_id = bob_acc.id
    finally:
        conn.close()
    bob_session = _session(settings, bob_id)

    inv_c = client.request("POST", "/api/invites", session=bob_session, json={"max_uses": 1, "note": "bob-to-carol"})
    assert inv_c.status_code == 201
    code_c = inv_c.json()["code"]
    assert client.request("POST", f"/invite/{code_c}", json={"username": "carol", "display_name": "Carol", "password": PASSWORD}).status_code == 201

    # Purge intermediate inviter alice; full lineage must survive via username_tombstones.
    conn = _db(settings)
    try:
        accounts_store.AccountStore(conn).purge(alice_id, data_dir=settings.data_dir, skip_federated_delete=True)
    finally:
        conn.close()

    # Non-admin member cannot read the full signup trace.
    assert client.request("GET", "/api/admin/accounts/signup-trace", session=bob_session).status_code == 404

    trace_res = client.request("GET", "/api/admin/accounts/signup-trace", session=admin_session)
    assert trace_res.status_code == 200
    assert trace_res.headers.get("cache-control") == "no-store"
    data = trace_res.json()

    assert data["summary"]["total_accounts"] == 5
    assert data["summary"]["invited_accounts"] == 4
    assert data["summary"]["max_depth"] == 3
    assert data["summary"]["root_count"] == 1

    by_handle = {(n["username"] or n["retired_username"]): n for n in data["accounts"]}
    assert by_handle[USERNAME]["origin"] == "initial_setup"
    assert by_handle[USERNAME]["depth"] == 0
    assert by_handle[USERNAME]["invitee_count"] == 1
    assert by_handle[USERNAME]["descendant_count"] == 4

    alice_node = by_handle["alice"]
    assert alice_node["status"] == "purged"
    assert alice_node["username"] == "alice"
    assert alice_node["invitee_count"] == 2
    assert alice_node["descendant_count"] == 3
    assert alice_node["invite_code"] == code_a

    carol_node = by_handle["carol"]
    assert carol_node["depth"] == 3
    assert carol_node["origin"] == "invite"
    assert carol_node["invite_code"] == code_c
    assert carol_node["signup_method"] == "local"
    assert [step["username"] or step["retired_username"] for step in carol_node["path"]] == [USERNAME, "alice", "bob", "carol"]

    page = client.request("GET", "/admin/accounts", session=admin_session)
    assert page.status_code == 200
    assert 'id="admin-signup-trace-section"' in page.text
    assert 'id="admin-signup-trace-tree"' in page.text
    assert 'id="admin-signup-trace-filter"' in page.text
    assert f'@{USERNAME} → @alice → @bob → @carol' in page.text
    assert code_c in page.text
    assert " onsubmit=" not in page.text and " onclick=" not in page.text

    # Even after release_username deletes alice's accounts row, tombstone lineage survives intact.
    conn = _db(settings)
    auth = _auth(settings)
    try:
        assert accounts_store.AccountStore(conn).release_username("alice", released_by=1, auth_conn=auth) is True
    finally:
        auth.close()
        conn.close()

    after_release = client.request("GET", "/api/admin/accounts/signup-trace", session=admin_session).json()
    rel_by_handle = {(n["username"] or n["retired_username"]): n for n in after_release["accounts"]}
    assert rel_by_handle["alice"]["status"] == "released"
    assert rel_by_handle["alice"]["username"] is None
    assert rel_by_handle["alice"]["retired_username"] == "alice"
    assert [step["username"] or step["retired_username"] for step in rel_by_handle["carol"]["path"]] == [USERNAME, "alice", "bob", "carol"]
