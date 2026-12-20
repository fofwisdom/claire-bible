"""Quotes (FEP-044f, unit FP4-9Q): the I/O of the quote schema (``client.db`` version 6, ``claire.db`` version 24), and the internal federation API against the shared contract fixtures (contract 1.7).

The sidecar tests read the same fixture files (``sidecar/fedify/tests/internal_api_test.ts``, ``sidecar/fedify/tests/quotes_test.ts``). The behavior of quotes from the routes of the owner is in ``tests/test_e2e_federation_quotes.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

from claire.federation import notes as note_text
from claire.api import federation_note_routes, federation_quote_routes
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_notes as notes_store
from claire.store import federation_quotes as quotes_store
from tests.test_federation_routes import FP49Q_FIXTURES, _isolate, _store_fixture_keys, fixture, internal  # noqa: F401  (pytest fixtures)
from tests.typing_helpers import need

ORIGIN = "https://claire.example.com"
BOB = "https://remote.example/users/bob"
CAROL = "https://remote.example/users/carol"
PARENT = f"{CAROL}/notes/1"
QUOTED_NOTE_ID = 816412345678901240
QUOTING_NOTE_ID = 816412345678901242
CLOSED_NOTE_ID = 816412345678901243


def _seed(internal) -> None:  # noqa: F811
    """The rows of the contract 1.7 fixtures. Notes of ``alice``: one that remote actors can quote (policy ``public``), one that quotes a note of ``carol`` (the quote waits), and one that nobody can quote. Two requests of ``bob`` for the first note: one approved and one revoked. Three tasks."""
    _store_fixture_keys(internal, internal.alice, "actor_keys")
    # The address token of the note of the fixture (contract 1.17: ``url`` of the note record).
    main = dbm.connect_existing(internal.settings.db_file)
    try:
        main.execute("INSERT INTO permalinks (token, kind, account_id, target, link_access, created_at) VALUES ('qntetkn234567abc', 'note', ?, ?, 0, 1)", (internal.alice, str(QUOTING_NOTE_ID)))
        main.commit()
    finally:
        main.close()
    html = note_text.render_note("Look at this", origin=ORIGIN, quote_url=PARENT).html
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        for public_id, text, body, policy in ((QUOTED_NOTE_ID, "Quote me", "<p>Quote me</p>", "public"), (CLOSED_NOTE_ID, "Not this one", "<p>Not this one</p>", "nobody")):
            client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, language, published_at, updated_at, quote_policy) VALUES (?, ?, ?, ?, 'en', 1800000370.0, 1800000370.0, ?)", (public_id, internal.alice, text, body, policy))
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, language, published_at, updated_at, quote_of_iri, quote_author_iri, quote_state, quote_policy) VALUES (?, ?, 'Look at this', ?, 'en', 1800000389.0, 1800000389.0, ?, ?, 'pending', 'followers')",
            (QUOTING_NOTE_ID, internal.alice, html, PARENT, CAROL),
        )
        for row_id, number, state, updated_at in ((1, 9, "approved", 1800000391.0), (2, 8, "revoked", 1800000392.0)):
            client.execute(
                "INSERT INTO federation_quote_authorizations (id, account_id, object_public_id, quoting_object_iri, quoting_actor_iri, request_iri, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1800000388.0, ?)",
                (row_id, internal.alice, QUOTED_NOTE_ID, f"https://remote.example/notes/{number}", BOB, f"{BOB}#quote-requests/{number}", state, updated_at),
            )
        for task_id, kind, target, ref_id, created_at in ((20, "quote_request", PARENT, QUOTING_NOTE_ID, 1800000390.0), (21, "quote_authorize", BOB, 1, 1800000391.0), (22, "quote_revoke", BOB, 2, 1800000392.0)):
            client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)", (task_id, internal.alice, kind, target, ref_id, created_at))
        client.commit()
    finally:
        client.close()


def _client_rows(internal, sql: str, params: tuple = ()) -> list[tuple]:  # noqa: F811
    conn = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file), readonly=True)
    try:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


# --- Each endpoint agrees with its fixture (module interface) ---


def test_quote_endpoints_agree_with_the_fixtures(internal):  # noqa: F811
    _seed(internal)
    assert FP49Q_FIXTURES == ["quote_tasks", "quote_note", "quote_authorization", "quote_authorization_gone", "quote_event_request", "quote_event_nobody", "quote_event_accept"]
    for name in FP49Q_FIXTURES:
        internal.assert_fixture(name)
    tasks = lambda: _client_rows(internal, "SELECT kind, ref_id, status FROM federation_client_outbox WHERE id>22 ORDER BY id")  # noqa: E731
    # The request for the note with the policy ``public`` made an approved row and its task; the request for the ``nobody`` note made a refused row and the task of the Reject.
    assert _client_rows(internal, "SELECT id, object_public_id, state FROM federation_quote_authorizations WHERE id>2 ORDER BY id") == [(3, QUOTED_NOTE_ID, "approved"), (4, CLOSED_NOTE_ID, "refused")]
    # The Accept of ``carol`` made the quote of the own note approved, and the followers get the note again with the authorization.
    assert tasks() == [("quote_authorize", 3, "pending"), ("quote_reject", 4, "pending"), ("update_note", QUOTING_NOTE_ID, "pending")]
    record = internal.get(f"/notes/{QUOTING_NOTE_ID}").json()
    assert (record["quote"], record["quote_authorization"]) == (PARENT, "https://remote.example/users/carol/quote-authorizations/1")
    # A repeated Accept changes nothing.
    assert internal.call(fixture("quote_event_accept")["request"]).json() == {"decision": "accepted", "reason": None, "state": None}
    assert len(tasks()) == 3


def test_quote_models_are_sealed_and_untrusted_input_is_refused(internal):  # noqa: F811
    _seed(internal)
    for model, name in ((federation_note_routes.InteractionTasksResponse, "quote_tasks"), (federation_quote_routes.QuoteAuthorizationRecord, "quote_authorization"), (federation_quote_routes.QuoteEventResponse, "quote_event_request")):
        body = fixture(name)["response"]
        model.model_validate(body)
        try:
            model.model_validate({**body, "extra": 1})
        except ValueError:
            continue
        raise AssertionError(f"{name}: an extra field was accepted")
    accept = fixture("quote_event_accept")["request"]
    body = accept["body"]

    def send(change: dict) -> dict:
        return internal.call({**accept, "body": {**body, **change}}).json()

    dan = {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": None}
    # Only the author of the quoted object can answer the request.
    assert send({"actor": dan}) == {"decision": "rejected", "reason": "not_the_author", "state": None}
    # The authorization must be on the origin of the author, and it must name the quoting note and the quoted object.
    for authorization in (
        None,
        {**body["authorization"], "iri": "https://other.example/quote-authorizations/1"},
        {**body["authorization"], "interacting_object": f"{ORIGIN}/ap/objects/{QUOTED_NOTE_ID}"},
        {**body["authorization"], "interacting_object": None},
        {**body["authorization"], "interaction_target": f"{CAROL}/notes/2"},
        {**body["authorization"], "attributed_to": dan["iri"]},
    ):
        assert send({"authorization": authorization}) == {"decision": "rejected", "reason": "invalid_authorization", "state": None}
    # An answer to an activity that is not a quote request of a note, and an answer for a note without a quote.
    assert send({"object_iri": f"{ORIGIN}/ap/objects/{QUOTING_NOTE_ID}#create"})["reason"] == "unsupported_type"
    assert send({"object_iri": f"{ORIGIN}/ap/objects/{QUOTED_NOTE_ID}#quote-request"})["reason"] == "no_quote"
    assert _client_rows(internal, "SELECT quote_state, quote_authorization_iri FROM federation_notes WHERE public_id=?", (QUOTING_NOTE_ID,)) == [("pending", None)]
    # A blocked domain, and a body outside the model.
    blocked = {"iri": "https://blocked.example/users/x", "inbox": "https://blocked.example/users/x/inbox", "shared_inbox": None}
    assert send({"actor": blocked})["reason"] == "blocked_domain"
    assert internal.call({**accept, "body": {**body, "extra": 1}}).status_code == 400
    request = fixture("quote_event_request")["request"]
    # The quoting object must be on the host of the actor that asks; an object path without an object gets no answer.
    assert internal.call({**request, "body": {**request["body"], "instrument_iri": "https://other.example/notes/1"}}).json()["reason"] == "invalid_object"
    assert internal.call({**request, "body": {**request["body"], "instrument_iri": None}}).json()["reason"] == "invalid_object"
    assert internal.call({**request, "body": {**request["body"], "object_iri": f"{ORIGIN}/ap/objects/816412345678901999"}}).json()["reason"] == "no_object"
    assert _client_rows(internal, "SELECT COUNT(*) FROM federation_quote_authorizations") == [(2,)]
    # The path of an authorization: a number that is not valid, and a request that waits.
    assert internal.get("/quote-authorizations/0").status_code == 404
    assert internal.get("/quote-authorizations/99").status_code == 404
    # A revoked authorization is gone in all states, the same as a deleted object.
    assert internal.get("/quote-authorizations/2").status_code == 410


# --- Schema (I/O) ---


def test_version_5_file_gets_the_quote_schema_and_keeps_its_rows(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "client.db"
    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 5)
        m.setattr(client_db, "_migrate_v6", lambda conn: None)
        conn = client_db.connect_client_db(path)
        conn.execute("DROP TABLE federation_notes")
        conn.execute(
            """
            CREATE TABLE federation_notes (
                public_id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL,
                in_reply_to_iri TEXT,
                audience_iri TEXT,
                content_text TEXT NOT NULL,
                content_html TEXT NOT NULL,
                mentions_json TEXT NOT NULL DEFAULT '[]',
                summary TEXT,
                sensitive INTEGER NOT NULL DEFAULT 0,
                language TEXT,
                tags_json TEXT NOT NULL DEFAULT '[]',
                edited_at REAL,
                published_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                deleted_at REAL
            )
            """
        )
        conn.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (901, 1, 't', '<p>t</p>', 1, 1)")
        # Data that this code does not know stays (a table of a later tool).
        conn.execute("CREATE TABLE unexpected_table (x INTEGER)")
        conn.execute("INSERT INTO unexpected_table VALUES (7)")
        conn.commit()
        assert client_db.stored_client_version(conn) == 5
        assert not {r[1] for r in conn.execute("PRAGMA table_info(federation_notes)") if r[1].startswith("quote")}
        conn.close()
    # The migration completes itself at the start, and a second start changes nothing.
    for _ in range(2):
        conn = client_db.connect_client_db(path)
        try:
            assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION
            assert {"quote_of_iri", "quote_author_iri", "quote_state", "quote_authorization_iri", "quote_policy"} <= {r[1] for r in conn.execute("PRAGMA table_info(federation_notes)")}
            assert {"id", "account_id", "object_public_id", "quoting_object_iri", "quoting_actor_iri", "request_iri", "state"} <= {r[1] for r in conn.execute("PRAGMA table_info(federation_quote_authorizations)")}
            # A note of version 5 has no quote and the default policy of a note.
            note = notes_store.get_note(conn, 901)
            assert (note.quote_of_iri, note.quote_state, note.quote_policy) == (None, None, "public")
            assert conn.execute("SELECT x FROM unexpected_table").fetchone()[0] == 7
        finally:
            conn.close()


def test_version_49_drops_the_document_quote_policy_and_approves_document_requests(tmp_path: Path) -> None:
    """``claire.db`` version 49 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.7): a file of version 48 has the column ``quote_policy`` and requests that wait or were refused."""
    path = tmp_path / "claire.db"
    conn = dbm.connect(path)
    dbm.init_db(conn)
    conn.execute("ALTER TABLE federation_objects ADD COLUMN quote_policy TEXT NOT NULL DEFAULT 'manual' CHECK (quote_policy IN ('public', 'followers', 'manual', 'nobody'))")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (11, 11, 'physics', 0, 1, 1, 1, 1, 516412345678901234)")
    for public_id, document, policy in ((801, "doc-a", "manual"), (802, "doc-b", "public"), (803, "doc-c", "nobody")):
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, quote_policy) VALUES (?, 1, 11, ?, 1, 1, 1, ?)", (public_id, document, policy))
    conn.commit()
    conn.close()
    client = client_db.connect_client_db(client_db.client_db_path(path))
    rows = {}
    # 801 and 803 are published documents; 990 is not (an own note has its number in ``client.db``).
    for name, object_id, state in (("waits", 801, "pending"), ("refused", 803, "refused"), ("revoked", 801, "revoked"), ("approved", 802, "approved"), ("note", 990, "pending")):
        rows[name] = quotes_store.add_authorization(client, account_id=1, object_public_id=object_id, quoting_object_iri=f"https://remote.example/notes/{name}", quoting_actor_iri="https://remote.example/users/bob", request_iri=f"https://remote.example/requests/{name}", state=state, now=5.0).id
    client.execute("DELETE FROM federation_client_outbox")
    client.commit()
    client.close()
    for _ in range(2):
        conn = dbm.connect(path)
        try:
            dbm.init_db(conn)
            conn.commit()
            assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
            assert "quote_policy" not in {r[1] for r in conn.execute("PRAGMA table_info(federation_objects)")}
            # Each object whose policy was not ``public`` sends ``Update`` one time.
            assert [tuple(r) for r in conn.execute("SELECT kind, object_public_id, status FROM federation_outbox ORDER BY object_public_id")] == [("update", 801, "pending"), ("update", 803, "pending")]
        finally:
            conn.close()
        client = client_db.connect_client_db(client_db.client_db_path(path))
        try:
            states = {name: need(quotes_store.get_authorization(client, row_id)).state for name, row_id in rows.items()}
            assert states == {"waits": "approved", "refused": "approved", "revoked": "revoked", "approved": "approved", "note": "pending"}
            assert sorted((r[0], r[1]) for r in client.execute("SELECT kind, ref_id FROM federation_client_outbox")) == sorted([("quote_authorize", rows["waits"]), ("quote_authorize", rows["refused"])])
        finally:
            client.close()
            conn.close()


# --- The severity ``limit`` (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3) ---


def test_a_quote_request_of_a_limited_author_that_the_account_does_not_follow_is_stored_without_a_notification(internal):  # noqa: F811
    _seed(internal)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        # A request for this note waits for the manual approval of the owner.
        client.execute("UPDATE federation_notes SET quote_policy='manual' WHERE public_id=?", (QUOTED_NOTE_ID,))
        client.commit()
    finally:
        client.close()
    main = dbm.connect_existing(internal.settings.db_file)
    try:
        federation_store.set_moderation_rule(main, "remote.example", severity="limit", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=1.0)
        main.commit()
    finally:
        main.close()
    request = fixture("quote_event_request")["request"]
    body = request["body"]
    dan = {"iri": "https://open.example/users/dan", "inbox": "https://open.example/users/dan/inbox", "shared_inbox": None}

    limited = internal.call({**request, "body": {**body, "event_id": f"{BOB}#quote-requests/20", "instrument_iri": "https://remote.example/notes/20"}}).json()
    other = internal.call({**request, "body": {**body, "event_id": f"{dan['iri']}#quote-requests/1", "actor": dan, "instrument_iri": "https://open.example/notes/1"}}).json()

    # The two requests are processed as before: each one waits.
    assert limited == {"decision": "accepted", "reason": None, "state": "pending"}
    assert other == {"decision": "accepted", "reason": None, "state": "pending"}
    # Only the request of the author on a domain without ``limit`` makes a notification event (the events of one group join one notification: its count is the number of events).
    rows = _client_rows(internal, "SELECT params_json, count FROM notifications WHERE kind='ap_quote_request'")
    assert [(json.loads(row[0])["actor"], row[1]) for row in rows] == [("dan@open.example", 1)]
