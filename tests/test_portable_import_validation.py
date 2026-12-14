"""A portable bundle import refuses note IRIs that are not http(s), cleans note HTML with the note allowlist, and the note page links only an http(s) reply target (security review 2026-12-14, XSS-3)."""

from __future__ import annotations

import copy
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_notes as notes_store
from claire.store import permalinks
from tests.test_federation_console import PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401

PORTABLE_API = "/api/account/federation/portable"
PASSPHRASE = "strong-migration-pass"
NOW = 1800003000.0


@pytest.fixture
def env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, beta)))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(client=_Client(tc), raw=tc, settings=settings, alpha=alpha, beta=beta, alpha_session=_session(settings, alpha), beta_session=_session(settings, beta))


def _add_note(settings: Any, account_id: int, *, in_reply_to_iri: str | None, content_html: str) -> int:
    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        salt = accounts_store.AccountStore(conn).id_salt()
        note = notes_store.add_note(
            client, account_id=account_id, salt=salt, taken=lambda _: False, in_reply_to_iri=in_reply_to_iri, audience_iri=None,
            content_text="Note text", content_html=content_html, mentions=[], summary=None, sensitive=False, language="en", tags=[], now=NOW,
        )
        client.commit()
        return note.public_id
    finally:
        client.close()
        conn.close()


def _export_alpha_bundle(env: Any) -> dict[str, Any]:
    _add_note(env.settings, env.alpha, in_reply_to_iri="https://remote.example/notes/1", content_html="<p>Exported note</p>")
    # An alias, as in tests/test_federation_portable_migration.py.
    patched = env.client.request("PATCH", PORTABLE_API, session=env.alpha_session, json={"aliases": ["https://old.example/users/alice"]})
    assert patched.status_code == 200, patched.text
    _db(env.settings, lambda conn: (conn.execute("UPDATE auth_sessions SET authenticated_at=?", (time.time(),)), conn.commit()))
    exported = env.client.request("POST", f"{PORTABLE_API}/export", session=env.alpha_session, json={"passphrase": PASSPHRASE})
    assert exported.status_code == 200, exported.text
    bundle = exported.json()
    assert len(bundle["notes"]) == 1
    # The bundle goes to another account: the DID must be free (another server in real use).
    _db(env.settings, lambda conn: (conn.execute("UPDATE accounts SET portable_did=NULL WHERE id=?", (env.alpha,)), conn.commit()))
    return bundle


def _import(env: Any, bundle: dict[str, Any]):
    return env.client.request("POST", f"{PORTABLE_API}/import", session=env.beta_session, json={"mode": "bundle", "bundle": bundle, "passphrase": PASSPHRASE})


def _beta_did(env: Any) -> str | None:
    return _db(env.settings, lambda conn: conn.execute("SELECT portable_did FROM accounts WHERE id=?", (env.beta,)).fetchone()[0])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("in_reply_to_iri", "javascript:alert(1)"),
        ("quote_of_iri", "data:text/html,<script>alert(1)</script>"),
        ("audience_iri", "vbscript:x"),
        ("quote_author_iri", " https://remote.example/users/a"),
        ("attachments", [{"id": "fm_1", "kind": "image", "url": "javascript:alert(1)"}]),
        ("attachments", ["not an object"]),
        ("mentions", "not-a-list"),
        ("mentions", ["not-a-dict"]),
        ("mentions", [{"name": "@x@example.org", "iri": "javascript:alert(1)"}]),
        ("mentions", [{"name": "@x@example.org", "iri": " https://remote.example/users/x"}]),
    ],
)
def test_import_refuses_a_note_with_an_unsafe_iri(env: Any, field: str, value: Any) -> None:
    bundle = _export_alpha_bundle(env)
    before = _beta_did(env)
    bad = copy.deepcopy(bundle)
    bad["notes"][0][field] = value
    res = _import(env, bad)
    assert res.status_code == 400 and res.json()["error"] == "invalid_bundle"
    # The refusal comes before the first write: the identity of the account did not change.
    assert _beta_did(env) == before


@pytest.mark.parametrize(
    ("section", "value"),
    [
        ("followers", "not-a-list"),
        ("followers", ["not-a-dict"]),
        ("followers", [{"actor_iri": "javascript:alert(1)", "inbox_iri": "https://remote.example/inbox"}]),
        ("followers", [{"actor_iri": "https://remote.example/u/a", "inbox_iri": "file:///etc/passwd"}]),
        ("followers", [{"actor_iri": "https://remote.example/u/a", "inbox_iri": "https://remote.example/inbox", "shared_inbox_iri": "ftp://remote.example/shared"}]),
        ("following", "not-a-list"),
        ("following", ["not-a-dict"]),
        ("following", [{"actor_iri": "https://remote.example/u/a"}]),
        ("following", [{"request": "req-1", "actor_iri": "javascript:alert(1)"}]),
        ("following", [{"request": "req-1", "actor_iri": "https://remote.example/u/a", "inbox_iri": "data:text/html,hi"}]),
        ("following", [{"request": "req-1", "actor_iri": "https://remote.example/u/a", "inbox_iri": "https://remote.example/inbox", "shared_inbox_iri": " https://remote.example/shared"}]),
    ],
)
def test_import_refuses_unsafe_followers_or_following_before_writes(env: Any, section: str, value: Any) -> None:
    bundle = _export_alpha_bundle(env)
    before = _beta_did(env)
    bad = copy.deepcopy(bundle)
    bad[section] = value
    res = _import(env, bad)
    assert res.status_code == 400 and res.json()["error"] == "invalid_bundle"
    assert _beta_did(env) == before


def test_import_accepts_valid_mentions_followers_and_following(env: Any) -> None:
    bundle = _export_alpha_bundle(env)
    bundle["notes"][0]["mentions"] = [{"name": "@bob@remote.example", "iri": "https://remote.example/users/bob"}]
    bundle["followers"] = [{"actor_iri": "https://remote.example/users/carol", "inbox_iri": "https://remote.example/users/carol/inbox", "shared_inbox_iri": None}]
    bundle["following"] = [{"request": "req-ok", "actor_iri": "https://remote.example/users/dave", "inbox_iri": "https://remote.example/users/dave/inbox", "shared_inbox_iri": "https://remote.example/inbox", "state": "accepted"}]
    res = _import(env, bundle)
    assert res.status_code == 200, res.text
    assert res.json()["imported"] == {"notes": 1, "followers": 1, "following": 1}


def test_import_cleans_note_html(env: Any) -> None:
    bundle = _export_alpha_bundle(env)
    bundle["notes"][0]["content_html"] = '<p onclick="alert(1)">Hello <img src=x onerror=alert(1)><script>alert(2)</script><a href="javascript:alert(3)">x</a> <a href="https://ok.example/">ok</a></p>'
    res = _import(env, bundle)
    assert res.status_code == 200, res.text
    assert res.json()["imported"]["notes"] == 1
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        stored = [row[0] for row in client.execute("SELECT content_html FROM federation_notes WHERE account_id=?", (env.beta,))]
    finally:
        client.close()
    assert len(stored) == 1
    html_text = stored[0]
    for absent in ("onclick", "<img", "onerror", "<script", "javascript:"):
        assert absent not in html_text
    assert 'href="https://ok.example/"' in html_text


def test_note_page_links_only_an_http_reply_target(env: Any) -> None:
    unsafe = _add_note(env.settings, env.alpha, in_reply_to_iri="javascript:alert(1)", content_html="<p>Old note</p>")
    safe = _add_note(env.settings, env.alpha, in_reply_to_iri="https://remote.example/notes/2", content_html="<p>Reply</p>")
    unsafe_token = permalinks.ensure_note_token(env.settings.db_file, unsafe, env.alpha)
    safe_token = permalinks.ensure_note_token(env.settings.db_file, safe, env.alpha)
    unsafe_page = env.raw.get(f"/silvercord/{unsafe_token}", headers={"Accept": "text/html"})
    assert unsafe_page.status_code == 200, unsafe_page.text
    assert 'href="javascript:' not in unsafe_page.text
    assert "javascript:alert(1)" in unsafe_page.text  # shown as text
    safe_page = env.raw.get(f"/silvercord/{safe_token}", headers={"Accept": "text/html"})
    assert safe_page.status_code == 200, safe_page.text
    assert 'href="https://remote.example/notes/2"' in safe_page.text
