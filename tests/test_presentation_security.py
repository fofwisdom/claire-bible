"""Security of the presentation routes (security review 2026-12-14: AUTHZ-1, PATH-1, XSS-1, AUTHZ-2).

- A document ID must have the form ``doc_`` and 12 hexadecimal digits; a path or a bad ID gives 400 before any file work.
- The document must be in the selected knowledge base: an account cannot read, compose, overwrite, or compile the presentation of a document of another knowledge base.
- A hidden document gives 404 to an anonymous reader of a public knowledge base.
- The deck source cannot put raw HTML or script into the compiled deck, and only the scripts of the converter get the script nonce.
- The app origin serves a deck only with a sandbox policy, or redirects it to the usercontent host.
- Files of the old flat layout move to the folder of the knowledge base of their document.

No external calls: composition and compilation are replaced. State goes only to ``tmp_path``.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import ids
from claire.core.config import Settings
from claire.extract.presentation_service import PresentationService, relocate_flat_presentation_files
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"
UC_HOST = "127.0.0.1:8767"
ADMIN_KB, ALICE_KB, BOB_KB = 10, 21, 31
ALICE_DOC = "doc_a11ce0000001"
ALICE_HIDDEN_DOC = "doc_a11ce0000002"
ADMIN_DOC = "doc_ad0000000001"
ALICE_SECRET_DECK = "= Alice private deck\n\n== Secret slide\nconfidential-plan"
DECK_HTML = "<!DOCTYPE html><html><head><title>Deck</title></head><body><div class=\"reveal\"><div class=\"slides\"><section><h2>alice-slide</h2><script>window.pwned=1</script></section></div></div><script src=\"/static/vendor/reveal.js/dist/reveal.js\"></script><script>Reveal.initialize({});</script></body></html>"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "GEMINI_", "GOOGLE_API")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "33" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def _add_account(conn: sqlite3.Connection, account_id: int, username: str, role: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'active', ?, 1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET username=excluded.username, role=excluded.role, status=excluded.status",
        (account_id, (1 << 57) + account_id, username, role, username.capitalize(), now, now),
    )


def _add_kb(conn: sqlite3.Connection, db_file: Path, *, kb_id: int, seq: int, account_id: int, label: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, db_path, default_focus, presentation_enabled, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, '', '📁', 0, 1, ?, ?, '', 1, ?, ?)",
        (kb_id, seq, (account_id << 56) | seq, label, account_id, str(db_file), now, now),
    )


def _add_doc(conn: sqlite3.Connection, doc_id: str, kb_id: int, *, hidden: bool = False) -> None:
    conn.execute(
        "INSERT INTO documents (id, kb_id, title, url, raw_text, detail, detail_format, hidden, fetched_at) VALUES (?, ?, ?, ?, 'body', '= T\n\n== S\nBody', 'adoc', ?, 0)",
        (doc_id, kb_id, f"Title {doc_id}", f"https://example.com/{doc_id}", 1 if hidden else 0),
    )


def _ready_presentation(conn: sqlite3.Connection, data_dir: Path, doc_id: str, kb_id: int) -> Path:
    html_file = data_dir / "presentations" / str(kb_id) / f"{doc_id}.html"
    html_file.parent.mkdir(parents=True, exist_ok=True)
    html_file.write_text(DECK_HTML, encoding="utf-8")
    dbm.save_document_presentation(
        conn, document_id=doc_id, kb_id=kb_id, content_hash="h", cache_key="k", file_path=str(html_file), file_size=10, status="ready",
        presentation_adoc=ALICE_SECRET_DECK, adoc_hash="a", authoring_provider="manual", authoring_model="user-edit", prompt_version="pres-v2",
    )
    return html_file


def _build(tmp_path: Path, *, usercontent: bool = False) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    _add_account(conn, 1, "admin", "admin")
    _add_account(conn, 2, "alice", "member")
    _add_account(conn, 3, "bob", "member")
    _add_kb(conn, db_file, kb_id=ADMIN_KB, seq=1, account_id=1, label="Admin Talks")
    _add_kb(conn, db_file, kb_id=ALICE_KB, seq=2, account_id=2, label="Alice Talks")
    _add_kb(conn, db_file, kb_id=BOB_KB, seq=3, account_id=3, label="Bob Talks")
    _add_doc(conn, ADMIN_DOC, ADMIN_KB)
    _add_doc(conn, ALICE_DOC, ALICE_KB)
    _add_doc(conn, ALICE_HIDDEN_DOC, ALICE_KB, hidden=True)
    conn.commit()
    _ready_presentation(conn, data_dir, ALICE_DOC, ALICE_KB)
    _ready_presentation(conn, data_dir, ALICE_HIDDEN_DOC, ALICE_KB)
    conn.close()

    values: dict[str, Any] = dict(CLAIRE_DB_PATH=str(db_file), CLAIRE_DATA_DIR=str(data_dir), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="127.0.0.1:8765")
    if usercontent:
        values["CLAIRE_USERCONTENT_FQDN"] = UC_HOST
    settings = Settings(**values)
    KnowledgeBaseManager(settings).reload()
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    return SimpleNamespace(
        settings=settings, db_file=db_file, data_dir=data_dir, client=TestClient(app, base_url=PUBLIC_URL, raise_server_exceptions=False),
        admin=issue_session_token(db_file, account_id=1, scope="owner"),
        alice=issue_session_token(db_file, account_id=2, scope="owner"),
        bob=issue_session_token(db_file, account_id=3, scope="owner"),
    )


def _kb_path(e: SimpleNamespace, kb_id: int) -> str:
    conn = dbm.connect_existing(e.db_file)
    try:
        number = conn.execute("SELECT number FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()[0]
    finally:
        conn.close()
    return f"/kb/{ids.format_public_id(int(number))}"


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _files(root: Path) -> dict[str, bytes]:
    """The deck files below ``root`` (``.adoc``, ``.html``, and each file in a ``presentations`` folder) with their content. Schedulers of the app write other files."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() and (p.suffix in (".adoc", ".html") or "presentations" in p.parts)}


@pytest.fixture
def never_compose_or_compile(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _never(*_a: Any, **_k: Any) -> dict:
        raise AssertionError("presentation work reached for a refused request")

    for name in ("compose_presentation", "compile_presentation", "get_or_create_presentation"):
        monkeypatch.setattr(PresentationService, name, _never)


def test_account_cannot_use_the_presentation_of_a_document_of_another_knowledge_base(tmp_path: Path, never_compose_or_compile: None):
    """AUTHZ-1: Bob selects his own knowledge base and names Alice's document. Each route gives 404, no file changes, and Alice's deck does not leak."""
    e = _build(tmp_path)
    before = _files(tmp_path)
    bob_kb = _kb_path(e, BOB_KB)
    with e.client as client:
        assert client.get(f"{bob_kb}/document/presentation?id={ALICE_DOC}", headers=_h(e.bob)).status_code == 404
        r = client.get(f"{bob_kb}/document/presentation/adoc?id={ALICE_DOC}", headers=_h(e.bob))
        assert r.status_code == 404 and "confidential-plan" not in r.text
        r = client.put(f"{bob_kb}/document/presentation/adoc", json={"id": ALICE_DOC, "presentation_adoc": "= Owned\n\n++++\n<script>alert(1)</script>\n++++"}, headers=_h(e.bob))
        assert r.status_code == 404
        for route in ("compose", "compile", "generate"):
            assert client.post(f"{bob_kb}/document/presentation/{route}", json={"id": ALICE_DOC}, headers=_h(e.bob)).status_code == 404, route
        r = client.get(f"/p/presentation?id={ALICE_DOC}&kb={ids.format_public_id((3 << 56) | 3)}")
        assert r.status_code == 404 and "alice-slide" not in r.text
        # Bob cannot write through the path of Alice's knowledge base either.
        r = client.put(f"{_kb_path(e, ALICE_KB)}/document/presentation/adoc", json={"id": ALICE_DOC, "presentation_adoc": "= Owned"}, headers=_h(e.bob))
        assert r.status_code in (403, 404)
    assert _files(tmp_path) == before
    conn = dbm.connect_existing(e.db_file)
    try:
        assert dbm.get_presentation_adoc(conn, ALICE_DOC, kb_id=ALICE_KB) == ALICE_SECRET_DECK
        assert dbm.get_presentation_adoc(conn, ALICE_DOC, kb_id=BOB_KB) is None
    finally:
        conn.close()


def test_get_adoc_does_not_read_files_on_the_disk(tmp_path: Path):
    """AUTHZ-1: the knowledge base has no row for the document, and a file of the old flat layout exists. GET gives 404 and does not send the file."""
    e = _build(tmp_path)
    flat = e.data_dir / "presentations" / f"{ADMIN_DOC}.adoc"
    flat.write_text("= flat file secret", encoding="utf-8")
    kb_file = e.data_dir / "presentations" / str(ADMIN_KB) / f"{ADMIN_DOC}.adoc"
    kb_file.parent.mkdir(parents=True, exist_ok=True)
    kb_file.write_text("= per kb file secret", encoding="utf-8")
    with e.client as client:
        r = client.get(f"{_kb_path(e, ADMIN_KB)}/document/presentation/adoc?id={ADMIN_DOC}", headers=_h(e.admin))
    assert r.status_code == 404
    assert "secret" not in r.text


@pytest.mark.parametrize("bad_id", ["../../evil", "../presentations/x", "/tmp/evil", "doc_ZZ0000000000", "doc_0000000000001", "doc_a11ce0000001/../x", "evil"])
def test_bad_document_ids_are_refused_before_any_file_is_written(tmp_path: Path, bad_id: str, never_compose_or_compile: None):
    """PATH-1: a path or an ID of another form gives 400 on each route, before a file is written."""
    e = _build(tmp_path)
    before = _files(tmp_path)
    admin_kb = _kb_path(e, ADMIN_KB)
    with e.client as client:
        r = client.put(f"{admin_kb}/document/presentation/adoc", json={"id": bad_id, "presentation_adoc": "= Evil"}, headers=_h(e.admin))
        assert r.status_code == 400, r.text
        assert client.get(f"{admin_kb}/document/presentation/adoc", params={"id": bad_id}, headers=_h(e.admin)).status_code == 400
        assert client.get(f"{admin_kb}/document/presentation", params={"id": bad_id}, headers=_h(e.admin)).status_code == 400
        for route in ("compose", "compile", "generate"):
            assert client.post(f"{admin_kb}/document/presentation/{route}", json={"id": bad_id}, headers=_h(e.admin)).status_code == 400, route
        assert client.get("/p/presentation", params={"id": bad_id, "kb": admin_kb.rsplit("/", 1)[1]}).status_code == 400
    assert _files(tmp_path) == before
    assert not list(tmp_path.parent.glob("evil*"))


def test_unknown_theme_or_transition_is_refused(tmp_path: Path, never_compose_or_compile: None):
    """XSS-1: the theme and the transition go into attribute lines of the deck, so only known values pass."""
    e = _build(tmp_path)
    admin_kb = _kb_path(e, ADMIN_KB)
    with e.client as client:
        r = client.put(f"{admin_kb}/document/presentation/adoc", json={"id": ADMIN_DOC, "presentation_adoc": "= T", "theme": "night\n++++\n<script>x</script>"}, headers=_h(e.admin))
        assert r.status_code == 400 and r.json()["error"] == "invalid_presentation_style"
        r = client.post(f"{admin_kb}/document/presentation/compile", json={"id": ADMIN_DOC, "transition": "slide;alert(1)"}, headers=_h(e.admin))
        assert r.status_code == 400
    assert not (e.data_dir / "presentations" / str(ADMIN_KB) / f"{ADMIN_DOC}.adoc").exists()


def test_hidden_document_gives_404_to_anonymous_reader(tmp_path: Path):
    """AUTHZ-2: an anonymous reader of a public knowledge base does not see the presentation of a hidden document; the record has no server path."""
    e = _build(tmp_path)
    alice_kb = _kb_path(e, ALICE_KB)
    kb_param = alice_kb.rsplit("/", 1)[1]
    with e.client as client:
        visible = client.get(f"{alice_kb}/document/presentation?id={ALICE_DOC}")
        assert visible.status_code == 200 and visible.json()["status"] == "ready"
        assert "file_path" not in visible.json()
        assert str(e.data_dir) not in visible.text
        assert client.get(f"{alice_kb}/document/presentation?id={ALICE_HIDDEN_DOC}").status_code == 404
        assert client.get(f"{alice_kb}/document/presentation/adoc?id={ALICE_HIDDEN_DOC}").status_code == 404
        page = client.get(f"/p/presentation?id={ALICE_HIDDEN_DOC}&kb={kb_param}")
        assert page.status_code == 404 and "alice-slide" not in page.text
        # The account of the knowledge base sees its hidden document.
        assert client.get(f"{alice_kb}/document/presentation?id={ALICE_HIDDEN_DOC}", headers=_h(e.alice)).status_code == 200


def test_deck_on_the_app_origin_is_sandboxed_and_only_converter_scripts_have_the_nonce(tmp_path: Path):
    """XSS-1: without a usercontent host the deck has a sandbox policy (opaque origin) and a strict script policy."""
    e = _build(tmp_path)
    kb_param = _kb_path(e, ALICE_KB).rsplit("/", 1)[1]
    with e.client as client:
        r = client.get(f"/p/presentation?id={ALICE_DOC}&kb={kb_param}")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "sandbox allow-scripts" in csp and "allow-same-origin" not in csp
    script_src = next(part.strip() for part in csp.split(";") if part.strip().startswith("script-src"))
    assert script_src.startswith("script-src 'nonce-") and "unsafe-inline" not in script_src and "'self'" not in script_src
    nonce = script_src.split("'nonce-")[1].split("'")[0]
    assert "<script>window.pwned=1</script>" in r.text
    assert f'<script nonce="{nonce}" src="/static/vendor/reveal.js/dist/reveal.js">' in r.text
    assert f'<script nonce="{nonce}">Reveal.initialize' in r.text


def test_deck_with_usercontent_host_redirects_with_a_viewing_token(tmp_path: Path):
    """XSS-1 & SD12: with a usercontent host the app origin never sends the deck; public decks redirect without a viewing token and private decks redirect with a viewing token."""
    from claire.store import permalinks

    e = _build(tmp_path / "pub", usercontent=True)
    kb_param = _kb_path(e, ALICE_KB).rsplit("/", 1)[1]
    with e.client as client:
        r = client.get(f"/p/presentation?id={ALICE_DOC}&kb={kb_param}&embed=true", follow_redirects=False)
        assert r.status_code == 303
        target = urlsplit(r.headers["location"])
        assert f"{target.scheme}://{target.netloc}" == f"http://{UC_HOST}"
        query = parse_qs(target.query)
        assert query["id"] == [ALICE_DOC] and query["embed"] == ["true"] and "token" not in query
        assert "alice-slide" not in r.text
        deck = client.get(f"{target.path}?{target.query}", headers={"host": UC_HOST})
        assert deck.status_code == 200
        assert "alice-slide" in deck.text
        assert "script-src 'nonce-" in deck.headers["content-security-policy"]

    # Private KB deck shared via ?s=<share_token> redirects with a viewing token.
    e_priv = _build(tmp_path / "priv", usercontent=True)
    conn = dbm.connect_existing(e_priv.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET is_personal = 1, account_id = 2, knowledge_type = NULL, is_public = 0 WHERE id = ?", (ALICE_KB,))
        share_token = permalinks.ensure_document(conn, ALICE_DOC, ALICE_KB)
        assert permalinks.set_link_access(conn, "document", ALICE_DOC, True) is True
        conn.commit()
    finally:
        conn.close()
    KnowledgeBaseManager(e_priv.settings).reload()
    priv_app = server.create_app(e_priv.settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    with TestClient(priv_app, base_url=PUBLIC_URL, raise_server_exceptions=False) as priv_client:
        r_priv = priv_client.get(f"/p/presentation?s={share_token}", follow_redirects=False)
        assert r_priv.status_code == 303
        priv_target = urlsplit(r_priv.headers["location"])
        assert f"{priv_target.scheme}://{priv_target.netloc}" == f"http://{UC_HOST}"
        priv_query = parse_qs(priv_target.query)
        assert priv_query["id"] == [ALICE_DOC] and priv_query["token"]
        assert "alice-slide" not in r_priv.text
        priv_deck = priv_client.get(f"{priv_target.path}?{priv_target.query}", headers={"host": UC_HOST})
        assert priv_deck.status_code == 200
        assert "alice-slide" in priv_deck.text
        assert "script-src 'nonce-" in priv_deck.headers["content-security-policy"]
        # Without the viewing token, usercontent rejects the private deck with 403.
        assert priv_client.get(f"{priv_target.path}?id={ALICE_DOC}", headers={"host": UC_HOST}).status_code == 403


def test_deck_source_passthrough_is_neutralised():
    """XSS-1: passthrough blocks, inline passthroughs, raw block styles, and unsafe attributes of the deck source do not reach the HTML."""
    from bible.slides.preprocessor import prepare_presentation_adoc_for_compile

    source = "\n".join([
        "= Deck pass:[<b>x</b>]",
        ":revealjs_hash: true'});alert(1);//",
        ":highlightjsdir: https://evil.example",
        ":revealjs_plugins: /etc/passwd",
        ":revealjs_slideNumber: c/t",
        "",
        "== Slide",
        "",
        "++++",
        "<script>alert(1)</script>",
        "++++",
        "",
        "[subs=none]",
        "----",
        "<script>alert(2)</script>",
        "----",
        "",
        "Text +++<img src=x onerror=alert(3)>+++ and $$<i>y</i>$$ and {set:revealjs_x:y}.",
        "",
        "[pass]",
        "<script>alert(4)</script>",
        "",
        "[source,python]",
        "----",
        "x = '$$' + '+++'",
        "----",
    ])
    out = prepare_presentation_adoc_for_compile(source)
    lines = out.splitlines()
    assert "++++" not in lines
    assert "...." in lines
    assert "// [blocked-attr] [subs=none]" in lines and "// [blocked-attr] [pass]" in lines
    assert "// [blocked-attr] :revealjs_hash: true'});alert(1);//" in lines
    assert "// [blocked-attr] :highlightjsdir: https://evil.example" in lines
    assert "// [blocked-attr] :revealjs_plugins: /etc/passwd" in lines
    assert ":revealjs_slideNumber: c/t" in lines
    assert "pass:[" not in out and "pass&#58;[" in out
    assert "Text &#43;&#43;&#43;<img" in out and "&#36;&#36;<i>" in out and "&#123;set:" in out
    # The content of a listing block does not change.
    assert "x = '$$' + '+++'" in lines
    with pytest.raises(ValueError):
        prepare_presentation_adoc_for_compile("= T", theme="night\n:docinfo: shared")


def test_nonce_only_for_scripts_around_the_slides():
    """XSS-1: the nonce goes to scripts in <head> and after the last slide; a script inside a slide or from another origin gets none, and a nonce in the file is removed."""
    from bible.slides.hud import nonce_trusted_deck_scripts

    html = (
        '<html><head><script>head()</script></head><body><div class="slides">'
        '<section><script nonce="guess">a()</script><script src="/static/vendor/reveal.js/x.js"></script></section>'
        '<section><p>x</p></section></div>'
        '<script src="/static/vendor/reveal.js/dist/reveal.js"></script><script src="//evil.example/x.js"></script>'
        '<script src="/static/../document/raw"></script><script>Reveal.initialize()</script></body></html>'
    )
    out = nonce_trusted_deck_scripts(html, "N0NCE")
    assert '<script nonce="N0NCE">head()</script>' in out
    assert "<script>a()</script>" in out and 'nonce="guess"' not in out
    assert '<section><script>a()</script><script src="/static/vendor/reveal.js/x.js"></script></section>' in out
    assert '<script nonce="N0NCE" src="/static/vendor/reveal.js/dist/reveal.js">' in out
    assert '<script src="//evil.example/x.js">' in out
    assert '<script src="/static/../document/raw">' in out
    assert '<script nonce="N0NCE">Reveal.initialize()</script>' in out


def test_flat_presentation_files_move_to_the_folder_of_their_knowledge_base(tmp_path: Path):
    """PATH-1: the start of the server moves the files of the old layout. A file without a document stays where it is; the move never raises."""
    data_dir = tmp_path / "data"
    flat = data_dir / "presentations"
    flat.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    _add_account(conn, 1, "admin", "admin")
    _add_account(conn, 2, "alice", "member")
    _add_kb(conn, db_file, kb_id=ADMIN_KB, seq=1, account_id=1, label="Admin Talks")
    _add_kb(conn, db_file, kb_id=ALICE_KB, seq=2, account_id=2, label="Alice Talks")
    _add_doc(conn, ALICE_DOC, ALICE_KB)
    _add_doc(conn, ADMIN_DOC, ADMIN_KB)
    conn.commit()
    dbm.save_document_presentation(conn, document_id=ALICE_DOC, kb_id=ALICE_KB, content_hash="h", cache_key="k", file_path=str(flat / f"{ALICE_DOC}.html"), file_size=1, status="ready")
    conn.close()
    (flat / f"{ALICE_DOC}.html").write_text("alice html", encoding="utf-8")
    (flat / f"{ALICE_DOC}.adoc").write_text("alice adoc", encoding="utf-8")
    (flat / f"{ADMIN_DOC}.adoc").write_text("admin adoc", encoding="utf-8")
    (flat / "doc_000000000999.html").write_text("orphan", encoding="utf-8")
    (flat / "legacy-name.html").write_text("odd name", encoding="utf-8")
    # The new path of the admin deck is in use: the flat file stays.
    (flat / str(ADMIN_KB)).mkdir()
    (flat / str(ADMIN_KB) / f"{ADMIN_DOC}.adoc").write_text("admin adoc new", encoding="utf-8")

    stats = relocate_flat_presentation_files(data_dir, db_file)

    assert stats == {"moved": 2, "kept": 3}
    assert (flat / str(ALICE_KB) / f"{ALICE_DOC}.html").read_text(encoding="utf-8") == "alice html"
    assert (flat / str(ALICE_KB) / f"{ALICE_DOC}.adoc").read_text(encoding="utf-8") == "alice adoc"
    assert not (flat / f"{ALICE_DOC}.html").exists()
    assert (flat / f"{ADMIN_DOC}.adoc").read_text(encoding="utf-8") == "admin adoc"
    assert (flat / str(ADMIN_KB) / f"{ADMIN_DOC}.adoc").read_text(encoding="utf-8") == "admin adoc new"
    assert (flat / "doc_000000000999.html").exists() and (flat / "legacy-name.html").exists()
    conn = dbm.connect_existing(db_file)
    try:
        row = dbm.get_document_presentation(conn, ALICE_DOC, kb_id=ALICE_KB)
        assert row is not None and row["file_path"] == str(flat / str(ALICE_KB) / f"{ALICE_DOC}.html")
    finally:
        conn.close()
    # A second run finds nothing more to move.
    assert relocate_flat_presentation_files(data_dir, db_file) == {"moved": 0, "kept": 3}
    # A missing database does not raise.
    assert relocate_flat_presentation_files(data_dir, tmp_path / "missing.db")["moved"] == 0


def test_server_start_moves_flat_presentation_files(tmp_path: Path):
    """PATH-1: the lifespan of the app runs the move, so an update needs no operator step."""
    e = _build(tmp_path)
    flat_file = e.data_dir / "presentations" / f"{ADMIN_DOC}.html"
    flat_file.write_text("admin deck", encoding="utf-8")
    with e.client:
        pass
    assert not flat_file.exists()
    assert (e.data_dir / "presentations" / str(ADMIN_KB) / f"{ADMIN_DOC}.html").read_text(encoding="utf-8") == "admin deck"


def test_preprocessor_blocks_all_xss1_bypasses():
    """XSS-1 Layer 1: verify all 6 preprocessor bypasses are neutralised."""
    from bible.slides.preprocessor import prepare_presentation_adoc_for_compile

    source = "\n".join([
        "= Security Deck",
        ":author: Alice \\",
        ":description: Desc \\ \\",
        "++++",
        "<script>alert('continuation')</script>",
        "++++",
        "",
        "== Slide 1",
        ":imagesdir: https://evil.example",
        ":author: Body Override",
        "",
        '[pass,x="]"]',
        "<script>alert('bracket')</script>",
        "",
        '["pass"]',
        "<script>alert('dq')</script>",
        "",
        "['pass']",
        "<script>alert('sq')</script>",
        "",
        "[a=b,pass]",
        "<script>alert('pos2')</script>",
        "",
        '[a="]", \'latexmath\']',
        "$$x$$",
        "",
        '[source, "subs"=none]',
        "----",
        "<script>alert('subs')</script>",
        "----",
        "",
        '[title="{evil_ref}"]',
        "Paragraph",
        "",
        '[title="+++<img src=x onerror=alert(1)>+++"]',
        "Paragraph",
        "",
        "|===",
        "| cell",
        "----",
        "|===",
        "++++",
        "<script>alert('after-table')</script>",
        "++++",
        "",
        "|===",
        "a|",
        "++++",
        "<script>alert('in-table')</script>",
        "++++",
        "|===",
    ])

    out = prepare_presentation_adoc_for_compile(source)
    lines = out.splitlines()

    # 1. Trailing line-continuation backslashes stripped on allowed header attributes.
    assert ":author: Alice" in lines
    assert ":description: Desc" in lines
    assert ":author: Alice \\" not in lines
    assert ":description: Desc \\ \\" not in lines

    # 2. All attribute entries after header_ended are commented out.
    assert "// [blocked-attr] :imagesdir: https://evil.example" in lines
    assert "// [blocked-attr] :author: Body Override" in lines

    # 3 & 4. Bracket-inside-quotes, quoted styles, non-first positional styles, subs=, and { refs blocked.
    assert '// [blocked-attr] [pass,x="]"]' in lines
    assert '// [blocked-attr] ["pass"]' in lines
    assert "// [blocked-attr] ['pass']" in lines
    assert "// [blocked-attr] [a=b,pass]" in lines
    assert """// [blocked-attr] [a="]", 'latexmath']""" in lines
    assert '// [blocked-attr] [source, "subs"=none]' in lines
    assert '// [blocked-attr] [title="{evil_ref}"]' in lines

    # 5. Inline neutralisation applied to allowed block attribute lines.
    assert '[title="&#43;&#43;&#43;<img src=x onerror=alert(1)>&#43;&#43;&#43;"]' in lines

    # 6. Passthrough delimiters after and inside tables are converted to literal delimiters.
    assert "++++" not in lines
    assert "<script>alert('continuation')</script>" in lines
    assert lines.count("....") >= 6


def test_sanitize_compiled_deck_slides_strips_dangerous_markup_and_preserves_reveal():
    """XSS-1 Layer 2: nh3 cleans only <div class='slides'>...</div> and preserves safe slide markup and tail scripts."""
    from bible.slides.converter import sanitize_compiled_deck_slides

    raw_html = (
        '<!DOCTYPE html><html><head><title>Deck</title></head><body>'
        '<div class="reveal"><div class="slides">'
        '<section data-transition="fade" data-background-image="/image?p=images/bg.png">'
        '<h2 class="title">Slide</h2>'
        '<p><mark>Note</mark> <a href="#/1/2">Next</a> <a href="javascript:alert(1)">Bad</a></p>'
        '<img src="/image?p=images/pic.png" onerror="alert(1)" alt="pic">'
        '<pre><code class="language-python" data-trim="">print(1)</code></pre>'
        '<aside class="notes"><p>Speaker note</p></aside>'
        '<video src="/static/demo.mp4" controls></video>'
        '<script>window.evil1=1;</script>'
        '<iframe src="https://evil.example">fallback</iframe>'
        '<svg onload="alert(2)"><circle/></svg>'
        '<math><mi>x</mi></math>'
        '<form><input type="text"></form>'
        '<style>body{display:none}</style>'
        '</div></div><script>window.evilBreakout=1;</script>'
        '</section></div></div>'
        '<script src="/static/vendor/reveal.js/dist/reveal.js"></script>'
        '<script>Reveal.initialize({hash: true});</script>'
        '</body></html>'
    )

    cleaned = sanitize_compiled_deck_slides(raw_html)
    assert "<script>window.evil1=1;</script>" not in cleaned
    assert "window.evilBreakout" not in cleaned
    assert "<iframe" not in cleaned
    assert "<svg" not in cleaned
    assert "<math" not in cleaned
    assert "<form" not in cleaned
    assert "<input" not in cleaned
    assert "<style>" not in cleaned
    assert "onerror" not in cleaned
    assert "javascript:" not in cleaned

    # Safe slide markup, reveal data-* attributes, relative URLs, and tail scripts survive.
    assert 'data-transition="fade"' in cleaned
    assert 'data-background-image="/image?p=images/bg.png"' in cleaned
    assert 'src="/image?p=images/pic.png"' in cleaned
    assert 'href="#/1/2"' in cleaned
    assert '<aside class="notes"><p>Speaker note</p></aside>' in cleaned
    assert '<video src="/static/demo.mp4" controls=""></video>' in cleaned
    assert '<script src="/static/vendor/reveal.js/dist/reveal.js"></script>' in cleaned
    assert "<script>Reveal.initialize({hash: true});</script>" in cleaned


@pytest.mark.asyncio
async def test_compile_presentation_html_locks_cli_attributes_and_sanitizes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """XSS-1 & SD11: compile_presentation_html validates theme/transition, locks CLI -a attributes, and runs nh3 + HUD injection."""
    import asyncio
    from bible.slides import converter

    captured_cmds: list[list[str]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            out_idx = captured_cmds[-1].index("-o") + 1
            Path(captured_cmds[-1][out_idx]).write_text(
                '<!DOCTYPE html><html><head><title>Compiled</title></head><body>'
                '<div class="reveal"><div class="slides">'
                '<section><h2>Safe</h2><script>evil()</script><img src="images/a.png" onerror="x()"></section>'
                '</div></div>'
                '<script src="reveal.js/dist/reveal.js"></script>'
                '<script>Reveal.initialize({hash: true});</script>'
                '</body></html>',
                encoding="utf-8",
            )
            return b"", b""

    async def _fake_exec(*cmd: str, **_kwargs: Any) -> _FakeProc:
        captured_cmds.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr(converter, "find_asciidoctor_executable", lambda: ["asciidoctor-revealjs"])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    with pytest.raises(ValueError, match="unknown presentation theme"):
        await converter.compile_presentation_html("= T", tmp_path / "bad.html", theme="evil", transition="slide")
    assert captured_cmds == []

    output_html = tmp_path / "deck.html"
    _, _ms = await converter.compile_presentation_html("= T\n\n== S1\nBody", output_html, theme="moon", transition="fade")
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]

    a_values = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "-a"]
    for expected in (
        "revealjsdir=/static/vendor/reveal.js",
        "customcss=/static/css/reveal-claire.css",
        "allow-uri-read!",
        "docinfo!",
        "docinfosubs!",
        "stem!",
        "stylesheet!",
        "highlightjsdir!",
        "revealjs_plugins!",
        "revealjs_plugins_configuration!",
        "revealjs_customtheme!",
        "revealjs_autoslide!",
        "revealjs_width=1280",
        "revealjs_height=720",
        "revealjs_margin=0.04",
        "revealjs_center=false",
        "revealjs_pdfseparatefragments=false",
        "revealjs_pdfmaxpagesperslide=1",
        "revealjs_theme=moon",
        "revealjs_transition=fade",
    ):
        assert expected in a_values

    rendered = output_html.read_text(encoding="utf-8")
    assert "<script>evil()</script>" not in rendered
    assert "onerror" not in rendered
    assert 'src="/image?p=images/a.png"' in rendered
    assert 'src="/static/vendor/reveal.js/dist/reveal.js"' in rendered
    assert "<!-- Claire Bible HUD Script -->" in rendered


def test_nonce_trusted_deck_scripts_rejects_tail_injections_and_slide_trailing_scripts():
    """XSS-1 Layer 3: only HUD marker scripts, clean Reveal.initialize(...), and /static/ scripts in tail receive nonces."""
    from bible.slides.hud import inject_hud_toolbar, needs_hud_upgrade, nonce_trusted_deck_scripts

    base_html = (
        '<html><head><script>head()</script></head><body>'
        '<div class="reveal"><div class="slides">'
        '<section><p>S1</p></section><script>afterSectionInsideSlides()</script>'
        '</div></div>'
        '<script src="/static/vendor/reveal.js/dist/reveal.js"></script>'
        '<script>Reveal.initialize({hash: true});</script>'
        '<script>Reveal.initialize({}); alert(1);</script>'
        '<script>arbitraryTail()</script>'
        '</body></html>'
    )
    assert needs_hud_upgrade(base_html) is True
    upgraded = inject_hud_toolbar(base_html)
    assert needs_hud_upgrade(upgraded) is False

    out = nonce_trusted_deck_scripts(upgraded, "N0NCE")
    assert '<script nonce="N0NCE">head()</script>' in out
    assert "<script>afterSectionInsideSlides()</script>" in out
    assert '<script nonce="N0NCE" src="/static/vendor/reveal.js/dist/reveal.js"></script>' in out
    assert '<script nonce="N0NCE">Reveal.initialize({hash: true});</script>' in out
    assert "<script>Reveal.initialize({}); alert(1);</script>" in out
    assert "<script>arbitraryTail()</script>" in out
    assert "<!-- Claire Bible HUD Script -->\n<script nonce=\"N0NCE\">" in out


def test_permalink_share_revocation_bumps_visibility_epoch(tmp_path: Path):
    """SD12: revoking document link access increments knowledge_bases.visibility_epoch in the same transaction."""
    from claire.api.usercontent import create_viewing_token, verify_viewing_token
    from claire.store import permalinks
    from claire.store.secrets import SecretService

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    _add_account(conn, 2, "alice", "member")
    _add_kb(conn, db_file, kb_id=ALICE_KB, seq=2, account_id=2, label="Alice Talks")
    _add_doc(conn, ALICE_DOC, ALICE_KB)
    permalinks.ensure_document(conn, ALICE_DOC, ALICE_KB)
    assert permalinks.set_link_access(conn, "document", ALICE_DOC, True) is True
    conn.commit()

    epoch_before = conn.execute("SELECT visibility_epoch FROM knowledge_bases WHERE id=?", (ALICE_KB,)).fetchone()[0]
    sec = SecretService(master_key=bytes.fromhex("33" * 32))
    token = create_viewing_token(2, ALICE_KB, ALICE_DOC, epoch_before, secret_service=sec)
    assert verify_viewing_token(token, 2, ALICE_KB, ALICE_DOC, epoch_before, secret_service=sec) is True

    assert permalinks.set_link_access(conn, "document", ALICE_DOC, False) is True
    conn.commit()
    epoch_after = conn.execute("SELECT visibility_epoch FROM knowledge_bases WHERE id=?", (ALICE_KB,)).fetchone()[0]
    conn.close()

    assert epoch_after == epoch_before + 1
    assert verify_viewing_token(token, 2, ALICE_KB, ALICE_DOC, epoch_after, secret_service=sec) is False
