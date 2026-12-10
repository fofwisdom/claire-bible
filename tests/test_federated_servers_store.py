"""Store of the federated servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6, 7, 8.2, 8.4, and 14.2; unit FS1).

The tests use a real ``claire.db`` and a real ``client.db`` in ``tmp_path``: the migration step v76 (``store.db``), the known servers (``federation.known_servers``), the moderation rules and the purge records (``store.federation``), and ``federation.moderation.limit_hides``. Each store function gets its time from the test.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from claire.federation import known_servers, moderation
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as fed
from tests.knowledge_federation_servers import KfServer

DAY = 86400.0
# 2027-01-15T08:00:00Z.
T0 = 1_800_000_000.0
A = "a.example"

# The tables of ``claire.db`` version 75 that the step v76 changes, as the steps v29 and v17 made them.
V75_KNOWN_SERVERS = "CREATE TABLE kf_known_servers (domain TEXT PRIMARY KEY, source TEXT NOT NULL, added_by INTEGER, created_at REAL NOT NULL, last_contact_at REAL, server_actor_iri TEXT, software_name TEXT, software_version TEXT, shared_kb_count INTEGER, last_read_at REAL, read_lease_until REAL, error_count INTEGER NOT NULL DEFAULT 0, last_error TEXT, last_error_at REAL)"
V75_DOMAIN_BLOCKS = "CREATE TABLE federation_domain_blocks (domain TEXT PRIMARY KEY, created_at REAL NOT NULL, created_by INTEGER NOT NULL REFERENCES accounts(id), note TEXT NOT NULL DEFAULT '')"


@pytest.fixture
def conn(tmp_path: Path):
    connection = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(connection)
    connection.commit()
    yield connection
    connection.close()


@pytest.fixture
def client(tmp_path: Path):
    connection = client_db.connect_client_db(tmp_path / "client.db")
    yield connection
    connection.close()


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _rule(conn: sqlite3.Connection, domain: str, severity: Any, *, reject_media: bool = False, reject_reports: bool = False, obfuscate: bool = False, note: str = "", public_comment: str = "", by: int = 1, now: float = T0):
    return fed.set_moderation_rule(conn, domain, severity=severity, reject_media=reject_media, reject_reports=reject_reports, obfuscate=obfuscate, note=note, public_comment=public_comment, by=by, now=now)


def _get(conn: sqlite3.Connection, domain: str) -> known_servers.KnownServer:
    server = known_servers.get_server(conn, domain)
    assert server is not None
    return server


def _fail(conn: sqlite3.Connection, at: float, *, error: str = "503", domain: str = A) -> known_servers.KnownServer:
    return known_servers.record_delivery_results(conn, domain, succeeded=0, failed=1, last_success_at=None, last_failure_at=at, last_error=error, now=at)


def _ok(conn: sqlite3.Connection, at: float, *, domain: str = A) -> known_servers.KnownServer:
    return known_servers.record_delivery_results(conn, domain, succeeded=1, failed=0, last_success_at=at, last_failure_at=None, last_error=None, now=at)


def _make_unavailable(conn: sqlite3.Connection, *, start: float = T0, domain: str = A) -> known_servers.KnownServer:
    """Seven UTC days in sequence with a failed delivery."""
    server = None
    for day in range(known_servers.UNAVAILABLE_FAILURE_DAYS):
        server = _fail(conn, start + day * DAY, domain=domain)
    assert server is not None and known_servers.availability(server) == "unavailable"
    return server


# --- Migration step v76 ---------------------------------------------------------


def _make_v75_database(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``claire.db`` of version 75 with known servers, a domain block, and data of the federation, and a ``client.db`` with follows and received posts. This server is ``b.example``."""
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 75)
        m.setattr(dbm, "_migrate_v76_federated_servers", lambda conn: None)
        conn = dbm.connect(path)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == 75
            assert not {"federation_known_servers", "federation_domain_moderation", "federation_server_purges", "kf_known_servers", "federation_domain_blocks"} & _tables(conn)
            conn.execute(V75_KNOWN_SERVERS)
            conn.execute(V75_DOMAIN_BLOCKS)
            conn.execute("INSERT INTO kf_known_servers (domain, source, added_by, created_at) VALUES ('peer.example', 'admin', 1, 100)")
            conn.execute("INSERT INTO kf_known_servers (domain, source, created_at, last_contact_at, server_actor_iri, software_name, software_version, shared_kb_count, last_read_at, error_count, last_error, last_error_at) VALUES ('claire.example', 'remote_contribution', 200, 250, 'https://claire.example/ap/actors/server', 'claire-bible', '1.0', 3, 260, 2, 'nodeinfo_unreachable', 270)")
            conn.execute("INSERT INTO federation_domain_blocks (domain, created_at, created_by, note) VALUES ('spam.example', 300, 1, 'spam wave')")
            followers = [(1, "https://mastodon.example/users/bob", 400), (2, "https://mastodon.example/users/eve", 350), (3, "https://b.example/ap/actors/9", 10), (4, "https://peer.example/users/x", 50)]
            conn.executemany("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (?, 1, ?, 'https://inbox.invalid/', ?, ?)", [(public_id, actor, at, at) for public_id, actor, at in followers])
            conn.execute("INSERT INTO kf_kb_followers (kb_number, actor_iri, domain, follow_iri, created_at) VALUES (7, 'https://kbfollower.example/ap/actors/server', 'kbfollower.example', 'https://kbfollower.example/f/1', 500)")
            conn.execute("INSERT INTO kf_follows (kb_iri, domain, follow_iri, state, created_at) VALUES ('https://followed.example/ap/kb/1', 'followed.example', 'https://b.example/f/1', 'accepted', 600)")
            conn.execute("INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at) VALUES ('https://remotekb.example/ap/kb/1', 'remotekb.example', 'https://remotekb.example/kb/1', 'KB', '', 'real', 0, 0, 0, '{}', 700, 750, 750)")
            conn.commit()
        finally:
            conn.close()
    client = client_db.connect_client_db(client_db.client_db_path(path))
    try:
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (1, '@a@misskey.example', 'https://misskey.example/users/a', 'accepted', 800, 800)")
        # A follow that the sidecar did not resolve has no actor.
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (1, '@x@pending.example', NULL, 'pending', 810, 810)")
        for object_iri, author, at in (("https://lemmy.example/post/1", "https://lemmy.example/u/c", 900), ("https://mastodon.example/notes/1", "https://mastodon.example/users/zed", 300)):
            client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at) VALUES (1, ?, 'Note', ?, '{}', '', ?)", (object_iri, author, at))
        client.commit()
    finally:
        client.close()


def _backfill(path: Path, *, now: float) -> int | None:
    """The step of the start of the ``api`` process, with this server as ``b.example``."""
    conn = dbm.connect_existing(path)
    client = client_db.connect_client_existing(client_db.client_db_path(path), readonly=True)
    try:
        made = known_servers.backfill_existing_data(conn, client, own_host="b.example", now=now)
        conn.commit()
        return made
    finally:
        client.close()
        conn.close()


def test_a_version_75_database_keeps_its_rows_and_the_hosts_of_its_data_become_known_servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "claire.db"
    _make_v75_database(path, monkeypatch)

    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION >= 76
        tables = _tables(conn)
        assert {"federation_known_servers", "federation_domain_moderation", "federation_server_purges"} <= tables
        assert not {"kf_known_servers", "federation_domain_blocks"} & tables
        assert set(known_servers.COLUMNS) <= dbm._column_names(conn, known_servers.TABLE)

        # Each known server stays with its values, and it is verified from the time at which it became known.
        peer, claire = _get(conn, "peer.example"), _get(conn, "claire.example")
        assert peer is not None and (peer.source, peer.added_by, peer.created_at, peer.verified_at, peer.last_contact_at) == ("admin", 1, 100.0, 100.0, None)
        assert claire is not None and (claire.source, claire.created_at, claire.verified_at, claire.last_contact_at, claire.shared_kb_count, claire.last_read_at, claire.error_count, claire.last_error, claire.last_error_at) == ("remote_contribution", 200.0, 200.0, 250.0, 3, 260.0, 2, "nodeinfo_unreachable", 270.0)
        assert known_servers.is_claire(claire) and known_servers.availability(claire) == "available" and (claire.rejected_count, claire.delivery_failure_days) == (0, 0)

        # Each block is a rule with ``suspend`` and keeps its effect.
        assert fed.list_moderation_rules(conn) == [fed.ModerationRule("spam.example", "suspend", False, False, False, "spam wave", "", 300.0, 1, 300.0, 1)]
        assert fed.blocking_domain(conn, "sub.spam.example") == "spam.example"
        assert fed.recent_server_purges(conn, now=T0) == []
        # The migration does not know the host of this server, so it makes no known server from the data.
        assert [s.domain for s in known_servers.list_servers(conn)] == ["claire.example", "peer.example"]
    finally:
        conn.close()

    assert _backfill(path, now=5000.0) == 6
    conn = dbm.connect(path)
    try:
        servers = {s.domain: s for s in known_servers.list_servers(conn)}
        # The oldest time of the rows of a host is its ``created_at``. This server (``b.example``) gets no row, and a follow without an actor gives no host.
        assert {d: (s.source, s.created_at, s.verified_at, s.last_contact_at) for d, s in servers.items() if s.source == "existing_data"} == {
            "mastodon.example": ("existing_data", 300.0, 300.0, None),
            "kbfollower.example": ("existing_data", 500.0, 500.0, None),
            "followed.example": ("existing_data", 600.0, 600.0, None),
            "remotekb.example": ("existing_data", 700.0, 700.0, None),
            "misskey.example": ("existing_data", 800.0, 800.0, None),
            "lemmy.example": ("existing_data", 900.0, 900.0, None),
        }
        # A server that was known keeps how it became known.
        assert sorted(servers) == ["claire.example", "followed.example", "kbfollower.example", "lemmy.example", "mastodon.example", "misskey.example", "peer.example", "remotekb.example"]
        assert servers["peer.example"].source == "admin"
        conn.commit()
        first = list(conn.iterdump())

        # A second start changes nothing, also for a server that the admin removes after the first one.
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert list(conn.iterdump()) == first
        assert known_servers.remove_server(conn, "lemmy.example")
        conn.commit()
    finally:
        conn.close()
    assert _backfill(path, now=6000.0) is None
    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        assert known_servers.get_server(conn, "lemmy.example") is None
        assert len(known_servers.list_servers(conn)) == 7
    finally:
        conn.close()


def test_the_backfill_waits_for_the_host_of_this_server_and_reads_no_client_db_that_is_absent(conn) -> None:
    conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (1, 1, 'https://mastodon.example/users/bob', 'https://mastodon.example/inbox', 400, 400)")
    # Without the host of this server the step does nothing and stays open.
    assert known_servers.backfill_existing_data(conn, None, own_host=None, now=T0) is None
    assert known_servers.list_servers(conn) == []
    assert known_servers.backfill_existing_data(conn, None, own_host="b.example", now=T0) == 1
    assert [(s.domain, s.source) for s in known_servers.list_servers(conn)] == [("mastodon.example", "existing_data")]
    assert known_servers.backfill_existing_data(conn, None, own_host="b.example", now=T0 + 1) is None


def test_a_table_that_is_not_as_expected_is_kept_under_another_name_and_the_start_continues(tmp_path: Path) -> None:
    path = tmp_path / "claire.db"
    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        known_servers.note_contact(conn, "both.example", source="admin", added_by=1, now=T0)
        _rule(conn, "kept.example", "limit")
        # Not expected: a table of the old name next to the new table, with one row of a new domain and one row of a domain that the new table has with other values.
        conn.execute(V75_KNOWN_SERVERS)
        conn.execute("INSERT INTO kf_known_servers (domain, source, created_at) VALUES ('both.example', 'remote_curation', 5), ('only-old.example', 'local_read', 6)")
        # Not expected: a table of the domain blocks with one more column.
        conn.execute(V75_DOMAIN_BLOCKS)
        conn.execute("ALTER TABLE federation_domain_blocks ADD COLUMN extra TEXT")
        conn.execute("INSERT INTO federation_domain_blocks (domain, created_at, created_by, note, extra) VALUES ('spam.example', 300, 1, 'wave', 'kept'), ('kept.example', 301, 1, 'old', 'kept')")
        conn.commit()
    finally:
        conn.close()

    for _ in range(2):
        conn = dbm.connect(path)
        try:
            dbm.init_db(conn)
            tables = _tables(conn)
            assert {"kf_known_servers_retired_v76", "federation_domain_blocks_retired_v76"} <= tables and not {"kf_known_servers", "federation_domain_blocks"} & tables
            assert not [name for name in tables if name.endswith("_retired_v76_2")]
            # The new table keeps its row, gets the row of the new domain, and the old table stays with all its rows.
            assert [(s.domain, s.source, s.created_at, s.verified_at) for s in known_servers.list_servers(conn)] == [("both.example", "admin", T0, T0), ("only-old.example", "local_read", 6.0, 6.0)]
            assert conn.execute("SELECT COUNT(*) FROM kf_known_servers_retired_v76").fetchone()[0] == 2
            # A block of a domain without a rule becomes a rule; a rule that exists stays; the extra column stays in the kept table.
            assert [(r.domain, r.severity, r.note) for r in fed.list_moderation_rules(conn)] == [("kept.example", "limit", ""), ("spam.example", "suspend", "wave")]
            assert [tuple(row) for row in conn.execute("SELECT domain, extra FROM federation_domain_blocks_retired_v76 ORDER BY domain")] == [("kept.example", "kept"), ("spam.example", "kept")]
        finally:
            conn.close()


def test_the_start_after_the_upgrade_shows_the_servers_of_the_existing_data_to_the_admin(tmp_path: Path) -> None:
    """End to end: the start of the app on a ``claire.db`` of version 75 does the migration and the step for the existing data. The admin routes and the internal route that exist show the result."""
    b = KfServer(tmp_path, "https://b.example", username="bora")

    def _to_version_75(conn: sqlite3.Connection) -> None:
        conn.execute("DROP TABLE federation_known_servers")
        conn.execute("DROP TABLE federation_domain_moderation")
        conn.execute("DROP TABLE federation_server_purges")
        conn.execute(V75_KNOWN_SERVERS)
        conn.execute(V75_DOMAIN_BLOCKS)
        conn.execute("INSERT INTO kf_known_servers (domain, source, added_by, created_at) VALUES ('peer.example', 'admin', 1, 100)")
        conn.execute("INSERT INTO federation_domain_blocks (domain, created_at, created_by, note) VALUES ('spam.example', 300, 1, 'spam wave')")
        conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (1, 1, 'https://mastodon.example/users/bob', 'https://mastodon.example/inbox', 400, 400), (2, 1, 'https://b.example/ap/actors/9', 'https://b.example/inbox', 10, 10)")
        conn.execute("DELETE FROM meta WHERE key=?", (known_servers.BACKFILL_DONE_KEY,))
        conn.execute("UPDATE meta SET value='75' WHERE key='schema_version'")

    b.db(_to_version_75)
    client = client_db.connect_client_existing(client_db.client_db_path(b.settings.db_file))
    try:
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (1, '@a@misskey.example', 'https://misskey.example/users/a', 'accepted', 800, 800)")
        client.commit()
    finally:
        client.close()

    b.restart()
    session = b.admin_session()
    servers = b.request("GET", "/api/admin/federation/servers?filter=all", session=session).json()["servers"]
    # The block of an older version is a rule with "suspend" and makes no known server: the list shows it with ``known`` false.
    assert [(s["domain"], s["known"], s.get("source"), s.get("verified"), s.get("created_at"), s.get("availability")) for s in servers] == [
        ("mastodon.example", True, "existing_data", True, 400.0, "available"),
        ("misskey.example", True, "existing_data", True, 800.0, "available"),
        ("peer.example", True, "admin", True, 100.0, "available"),
        ("spam.example", False, None, None, None, None),
    ]
    rule = servers[-1]["moderation"]
    assert (rule["domain"], rule["severity"], rule["note"], rule["created_at"]) == ("spam.example", "suspend", "spam wave", 300.0)
    assert b.internal("GET", "/server-rules").json()["suspended"] == ["spam.example"]
    # The sidecar gets each verified server for a read.
    assert b.internal("GET", "/knowledge-server-reads").json()["servers"] == [{"domain": "mastodon.example"}, {"domain": "misskey.example"}, {"domain": "peer.example"}]


# --- Availability (design Section 7.1) --------------------------------------------


def test_a_failed_delivery_makes_a_server_failing_and_a_good_delivery_makes_it_available(conn) -> None:
    first = _fail(conn, T0)
    # A delivery to a domain that is not known makes the row. A failed delivery proves nothing about the host: the row is not verified.
    assert (first.source, first.verified_at, first.last_contact_at) == ("local_delivery", None, None)
    assert known_servers.availability(first) == "failing"
    assert (first.delivery_failing_since, first.delivery_failure_days, first.delivery_last_failure_day, first.delivery_last_failure_at, first.delivery_last_error) == (T0, 1, "2027-01-15", T0, "503")

    # A second failure on the same UTC day changes the last failure only.
    same_day = _fail(conn, T0 + 3600, error="timeout")
    assert (same_day.delivery_failing_since, same_day.delivery_failure_days, same_day.delivery_last_failure_at, same_day.delivery_last_error) == (T0, 1, T0 + 3600, "timeout")
    # 2027-01-15T23:59:59Z and 2027-01-16T00:00:00Z are two UTC days.
    assert _fail(conn, T0 + 16 * 3600 - 1).delivery_failure_days == 1
    next_day = _fail(conn, T0 + 16 * 3600)
    assert (next_day.delivery_failure_days, next_day.delivery_last_failure_day) == (2, "2027-01-16")

    good = _ok(conn, T0 + 2 * DAY)
    assert known_servers.availability(good) == "available"
    # A good delivery makes the row verified.
    assert good.verified_at == T0 + 2 * DAY
    assert (good.delivery_last_success_at, good.delivery_failing_since, good.delivery_failure_days, good.delivery_last_failure_day) == (T0 + 2 * DAY, None, 0, None)
    # The last failure stays as a record.
    assert (good.delivery_last_failure_at, good.delivery_last_error) == (T0 + 16 * 3600, "503")
    # The count starts again at day 1.
    assert _fail(conn, T0 + 3 * DAY).delivery_failure_days == 1


def test_the_two_results_of_one_report_are_applied_in_the_order_of_their_times(conn) -> None:
    def report(success_at: float | None, failure_at: float | None) -> known_servers.KnownServer:
        return known_servers.record_delivery_results(conn, A, succeeded=2, failed=3, last_success_at=success_at, last_failure_at=failure_at, last_error="500", now=T0 + 60)

    # A failure, then a success: deliveries work.
    assert known_servers.availability(report(T0 + 30, T0 + 10)) == "available"
    # A success, then a failure.
    failing = report(T0 + 10, T0 + 30)
    assert (known_servers.availability(failing), failing.delivery_failure_days, failing.delivery_failing_since, failing.delivery_last_success_at) == ("failing", 1, T0 + 30, T0 + 10)
    # The same time: the failure is first.
    assert known_servers.availability(report(T0 + 40, T0 + 40)) == "available"
    # A report without a result changes no delivery column, and a number below 0 is an error.
    before = _get(conn, A)
    assert known_servers.record_delivery_results(conn, A, succeeded=0, failed=0, last_success_at=None, last_failure_at=None, last_error=None, now=T0 + 90) == before
    with pytest.raises(ValueError):
        known_servers.record_delivery_results(conn, A, succeeded=-1, failed=0, last_success_at=None, last_failure_at=None, last_error=None, now=T0)


def test_a_delivery_row_is_verified_only_by_a_good_delivery_and_the_limit_of_unverified_rows_does_not_stop_it(conn) -> None:
    # 100 refused requests without a valid signature use the limit of decision A4 for this hour.
    for number in range(known_servers.UNVERIFIED_ROWS_PER_HOUR):
        assert known_servers.note_rejected(conn, f"h{number}.example", reason="noSignature", verified=False, count=1, now=T0 + number)
    # A failed delivery of this server still makes its row, which is not verified; the sidecar does not read it.
    failed = _fail(conn, T0 + 200, domain="down.example")
    assert (failed.source, failed.verified_at, failed.delivery_failure_days) == ("local_delivery", None, 1)
    assert "down.example" not in [s.domain for s in known_servers.lease_reads(conn, now=T0 + 300, limit=500)]
    # A later good delivery makes the row verified, and the sidecar reads it.
    good = _ok(conn, T0 + 400, domain="down.example")
    assert good.verified_at == T0 + 400
    assert "down.example" in [s.domain for s in known_servers.lease_reads(conn, now=T0 + 500, limit=500)]
    # A report with a good delivery makes a verified row at once.
    assert _ok(conn, T0 + 600, domain="up.example").verified_at == T0 + 600


def test_failures_out_of_order_and_failures_before_the_last_success_do_not_count_new_days(conn) -> None:
    # Day 2, day 1, day 2: only a day that is later than the last counted day is a new day. The failure of day 1 came late and is not counted.
    _fail(conn, T0 + DAY)
    _fail(conn, T0, error="old")
    server = _fail(conn, T0 + DAY + 60)
    assert (server.delivery_failure_days, server.delivery_last_failure_day) == (1, "2027-01-16")
    assert _fail(conn, T0 + 2 * DAY).delivery_failure_days == 2
    # The older failure does not replace the newest failure.
    assert (server.delivery_last_failure_at, server.delivery_last_error) == (T0 + DAY + 60, "503")
    # A failure that is not later than the last good delivery has no effect.
    _ok(conn, T0 + 3 * DAY)
    for at in (T0 + 2 * DAY, T0 + 3 * DAY):
        late = _fail(conn, at)
        assert (known_servers.availability(late), late.delivery_failure_days, late.delivery_failing_since, late.delivery_last_failure_at) == ("available", 0, None, T0 + 2 * DAY)
    assert _fail(conn, T0 + 4 * DAY).delivery_failure_days == 1


def test_seven_utc_days_with_a_failure_and_no_success_between_them_make_a_server_unavailable(conn) -> None:
    # One failure, and failures a month later: the days count, not the time since the first failure (decision A1).
    _fail(conn, T0)
    for day in range(30, 35):
        server = _fail(conn, T0 + day * DAY)
    assert (known_servers.availability(server), server.delivery_failure_days, server.delivery_unavailable_at) == ("failing", 6, None)
    # A good delivery between the failures starts the count again.
    _ok(conn, T0 + 35 * DAY)
    for day in range(36, 42):
        server = _fail(conn, T0 + day * DAY)
    assert (known_servers.availability(server), server.delivery_failure_days) == ("failing", 6)
    assert known_servers.unavailable_domains(conn) == []

    seventh = _fail(conn, T0 + 42 * DAY)
    assert known_servers.availability(seventh) == "unavailable"
    assert (seventh.delivery_failure_days, seventh.delivery_unavailable_at, seventh.delivery_failing_since) == (7, T0 + 42 * DAY, T0 + 36 * DAY)
    _make_unavailable(conn, domain="0.example")
    assert known_servers.unavailable_domains(conn) == ["0.example", A]

    # A later result of a delivery that was in the queue does not end the state: only an inbound request or the admin does.
    later_failure = _fail(conn, T0 + 50 * DAY)
    assert (later_failure.delivery_failure_days, later_failure.delivery_unavailable_at, later_failure.delivery_last_failure_at) == (7, T0 + 42 * DAY, T0 + 50 * DAY)
    assert known_servers.availability(_ok(conn, T0 + 51 * DAY)) == "unavailable"


def test_a_verified_inbound_request_ends_unavailable_and_changes_nothing_while_failing(conn) -> None:
    _fail(conn, T0)
    failing, _made = known_servers.note_contact(conn, A, source="remote_activity", now=T0 + 10, inbound=True)
    # While the state is ``failing``, only a good delivery shows that deliveries work.
    assert (known_servers.availability(failing), failing.delivery_failure_days, failing.delivery_restarted_at, failing.last_contact_at) == ("failing", 1, None, T0 + 10)

    _make_unavailable(conn, start=T0 + DAY)
    end = T0 + 10 * DAY
    # A request without a valid signature can come from a third party (decision A3). An action of this server is not a request from that server.
    unsigned, _made = known_servers.note_contact(conn, A, source="remote_rejected", now=end, verified=False, inbound=True)
    local, _made = known_servers.note_contact(conn, A, source="local_follow", now=end, inbound=False)
    assert (known_servers.availability(unsigned), known_servers.availability(local), local.last_contact_at) == ("unavailable", "unavailable", T0 + 10)
    assert known_servers.note_rejected(conn, A, reason="invalidSignature", verified=False, count=1, now=end)
    assert known_servers.availability(_get(conn, A)) == "unavailable"

    restarted, made = known_servers.note_contact(conn, A, source="remote_activity", now=end, inbound=True)
    assert not made and known_servers.availability(restarted) == "available"
    assert (restarted.delivery_failing_since, restarted.delivery_failure_days, restarted.delivery_last_failure_day, restarted.delivery_unavailable_at) == (None, 0, None, None)
    assert (restarted.delivery_restarted_at, restarted.delivery_restarted_by, restarted.last_contact_at, restarted.source) == (end, "inbound", end, "local_delivery")
    # If the next deliveries fail, the count starts again at day 1.
    assert _fail(conn, end + DAY).delivery_failure_days == 1


def test_a_verified_refusal_ends_unavailable_only_without_a_suspend_rule(conn) -> None:
    _make_unavailable(conn)
    _make_unavailable(conn, domain="sub.suspended.example")
    _rule(conn, "suspended.example", "suspend")
    end = T0 + 10 * DAY
    assert known_servers.note_rejected(conn, A, reason="reports_rejected", verified=True, count=2, now=end)
    assert known_servers.note_rejected(conn, "sub.suspended.example", reason="blocked_domain", verified=True, count=2, now=end)
    a, suspended = _get(conn, A), _get(conn, "sub.suspended.example")
    assert (known_servers.availability(a), a.delivery_restarted_by, a.last_rejected_at, a.last_rejected_reason, a.rejected_count) == ("available", "inbound", end, "reports_rejected", 2)
    assert (known_servers.availability(suspended), suspended.delivery_restarted_by, suspended.rejected_count) == ("unavailable", None, 2)
    # A refused request is not an exchange.
    assert a.last_contact_at is None


def test_the_admin_restarts_the_deliveries_of_an_unavailable_server(conn) -> None:
    _fail(conn, T0, domain="failing.example")
    _make_unavailable(conn)
    end = T0 + 10 * DAY
    assert not known_servers.restart_delivery(conn, "failing.example", by="admin:1", now=end)
    assert not known_servers.restart_delivery(conn, "unknown.example", by="admin:1", now=end)
    with pytest.raises(ValueError):
        known_servers.restart_delivery(conn, A, by="bora", now=end)
    assert known_servers.restart_delivery(conn, A, by="admin:1", now=end)
    restarted = _get(conn, A)
    assert (known_servers.availability(restarted), restarted.delivery_failure_days, restarted.delivery_unavailable_at, restarted.delivery_restarted_at, restarted.delivery_restarted_by) == ("available", 0, None, end, "admin:1")
    assert not known_servers.restart_delivery(conn, A, by="admin:1", now=end + 1)
    assert known_servers.availability(_get(conn, "failing.example")) == "failing"


# --- Refused requests (design Section 6.2, decision A4) ----------------------------


def test_a_refused_request_makes_a_known_server_that_is_not_verified_until_a_verified_contact(conn) -> None:
    assert known_servers.note_rejected(conn, "Unsigned.Example.", reason="noSignature", verified=False, count=3, now=T0)
    server = _get(conn, "unsigned.example")
    assert (server.source, server.created_at, server.verified_at, server.last_contact_at, server.last_rejected_at, server.last_rejected_reason, server.rejected_count) == ("remote_rejected", T0, None, None, T0, "noSignature", 3)
    assert known_servers.note_rejected(conn, "unsigned.example", reason="invalidSignature", verified=False, count=2, now=T0 + 5)
    server = _get(conn, "unsigned.example")
    assert (server.verified_at, server.last_rejected_at, server.last_rejected_reason, server.rejected_count) == (None, T0 + 5, "invalidSignature", 5)
    # A verified contact keeps how the server became known and makes it verified.
    verified, made = known_servers.note_contact(conn, "unsigned.example", source="remote_activity", now=T0 + 9, inbound=True)
    assert not made and (verified.source, verified.verified_at, verified.last_contact_at, verified.rejected_count) == ("remote_rejected", T0 + 9, T0 + 9, 5)

    # A refusal because of a rule has a valid signature.
    assert known_servers.note_rejected(conn, "ruled.example", reason="blocked_domain", verified=True, count=1, now=T0)
    assert _get(conn, "ruled.example").verified_at == T0
    with pytest.raises(ValueError):
        known_servers.note_rejected(conn, "ruled.example", reason="blocked_domain", verified=True, count=0, now=T0)
    with pytest.raises(ValueError):
        known_servers.note_rejected(conn, "https://ruled.example/", reason="blocked_domain", verified=True, count=1, now=T0)


def test_at_most_100_new_rows_that_are_not_verified_are_made_in_one_hour(conn) -> None:
    limit = known_servers.UNVERIFIED_ROWS_PER_HOUR
    assert limit == 100
    for number in range(limit):
        assert known_servers.note_rejected(conn, f"h{number}.example", reason="noSignature", verified=False, count=1, now=T0 + number)
    # The limit stops a new row, and nothing is stored.
    assert not known_servers.note_rejected(conn, "more.example", reason="noSignature", verified=False, count=1, now=T0 + 200)
    assert known_servers.get_server(conn, "more.example") is None
    assert len(known_servers.list_servers(conn)) == limit
    # A row that exists is changed, and a verified refusal has no limit.
    assert known_servers.note_rejected(conn, "h0.example", reason="noSignature", verified=False, count=4, now=T0 + 200)
    assert _get(conn, "h0.example").rejected_count == 5
    assert known_servers.note_rejected(conn, "ruled.example", reason="blocked_domain", verified=True, count=1, now=T0 + 200)
    # The count is from the table: one hour after the first row there is room for one new row.
    assert known_servers.note_rejected(conn, "more.example", reason="noSignature", verified=False, count=1, now=T0 + 3600)
    assert not known_servers.note_rejected(conn, "more2.example", reason="noSignature", verified=False, count=1, now=T0 + 3600)


def test_a_new_unverified_row_removes_the_old_unverified_rows_without_a_refused_request_for_30_days(conn) -> None:
    retention = known_servers.UNVERIFIED_RETENTION_SECONDS
    assert retention == 30 * DAY
    for domain in ("old.example", "ruled.example", "asked.example", "recent.example"):
        assert known_servers.note_rejected(conn, domain, reason="noSignature", verified=False, count=1, now=T0)
    _rule(conn, "ruled.example", "limit")
    assert known_servers.request_read(conn, "asked.example", now=T0)
    # A refused request on day 20 keeps the row.
    assert known_servers.note_rejected(conn, "recent.example", reason="noSignature", verified=False, count=1, now=T0 + 20 * DAY)
    # The admin added a row; a verified row; a failed delivery of this server (an unavailable server keeps its state).
    known_servers.note_contact(conn, "added.example", source="admin", added_by=1, now=T0)
    known_servers.note_contact(conn, "verified.example", source="remote_activity", now=T0, inbound=True)
    _make_unavailable(conn, start=T0 - 10 * DAY, domain="unavailable.example")
    _fail(conn, T0 - 5 * DAY, domain="delivery.example")

    # A row on the last moment of the time stays.
    assert known_servers.note_rejected(conn, "new1.example", reason="noSignature", verified=False, count=1, now=T0 + retention)
    assert known_servers.get_server(conn, "old.example") is not None
    # A new unverified row after the time removes the old rows only.
    assert known_servers.note_rejected(conn, "new2.example", reason="noSignature", verified=False, count=1, now=T0 + retention + 1)
    domains = {s.domain for s in known_servers.list_servers(conn)}
    assert "old.example" not in domains and "delivery.example" not in domains
    assert {"ruled.example", "asked.example", "recent.example", "added.example", "verified.example", "unavailable.example", "new1.example", "new2.example"} <= domains


# --- Reads (design Section 6.4) -----------------------------------------------------


def test_a_read_is_for_a_verified_server_that_is_not_suspended_and_not_unavailable(conn) -> None:
    known_servers.note_contact(conn, "verified.example", source="remote_activity", now=T0, inbound=True)
    known_servers.note_contact(conn, "kb.suspended.example", source="admin", added_by=1, now=T0)
    known_servers.note_rejected(conn, "unverified.example", reason="noSignature", verified=False, count=1, now=T0)
    _make_unavailable(conn, start=T0 - 10 * DAY, domain="unavailable.example")
    _rule(conn, "suspended.example", "suspend")
    # A rule with ``limit`` does not stop the read.
    _rule(conn, "verified.example", "limit")
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0, limit=10)] == ["verified.example"]

    # The request of the admin is the only read of a server that is not verified. It does not start a read of a suspended or an unavailable server.
    for domain in ("unverified.example", "kb.suspended.example", "unavailable.example"):
        assert known_servers.request_read(conn, domain, now=T0 + 1)
    assert not known_servers.request_read(conn, "unknown.example", now=T0 + 1)
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0 + 1, limit=10)] == ["unverified.example"]
    assert known_servers.record_read_error(conn, "unverified.example", error="nodeinfo_unreachable", now=T0 + 2)
    unverified = _get(conn, "unverified.example")
    assert (unverified.read_requested_at, unverified.verified_at, unverified.error_count, known_servers.availability(unverified)) == (None, None, 1, "available")
    # The result removed the request: the server is not read again.
    assert known_servers.lease_reads(conn, now=T0 + 30 * DAY, limit=10)[0].domain != "unverified.example"
    assert "unverified.example" not in [s.domain for s in known_servers.lease_reads(conn, now=T0 + 60 * DAY, limit=10)]


def test_a_claire_server_is_read_each_day_and_another_server_each_7_days(conn) -> None:
    for domain in ("claire.example", "mastodon.example"):
        known_servers.note_contact(conn, domain, source="remote_activity", now=T0, inbound=True)
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0, limit=10)] == ["claire.example", "mastodon.example"]
    assert known_servers.record_read(conn, "claire.example", server_actor_iri="https://claire.example/ap/actors/server", software_name="claire-bible", software_version="1.0", shared_kb_count=2, user_count=5, now=T0)
    # A server of another software has no server actor, and that is no error.
    assert known_servers.record_read(conn, "mastodon.example", server_actor_iri=None, software_name="mastodon", software_version="4.5.0", shared_kb_count=None, user_count=1200, now=T0)
    claire, mastodon = _get(conn, "claire.example"), _get(conn, "mastodon.example")
    assert (known_servers.is_claire(claire), claire.user_count, known_servers.is_claire(mastodon), mastodon.user_count, mastodon.server_actor_iri, mastodon.error_count) == (True, 5, False, 1200, None, 0)
    assert [s.domain for s in known_servers.claire_servers(conn)] == ["claire.example"]

    assert known_servers.lease_reads(conn, now=T0 + DAY - 1, limit=10) == []
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0 + DAY, limit=10)] == ["claire.example"]
    assert known_servers.record_read(conn, "claire.example", server_actor_iri="https://claire.example/ap/actors/server", software_name="claire-bible", software_version="1.0", shared_kb_count=2, user_count=5, now=T0 + DAY)
    assert known_servers.lease_reads(conn, now=T0 + 7 * DAY - 1, limit=10)[0].domain == "claire.example"
    known_servers.record_read(conn, "claire.example", server_actor_iri="https://claire.example/ap/actors/server", software_name="claire-bible", software_version="1.0", shared_kb_count=2, user_count=5, now=T0 + 7 * DAY - 1)
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0 + 7 * DAY, limit=10)] == ["mastodon.example"]
    # A request of the admin makes a server due before its interval, and it is first.
    known_servers.record_read(conn, "mastodon.example", server_actor_iri=None, software_name="mastodon", software_version="4.5.1", shared_kb_count=None, user_count=None, now=T0 + 7 * DAY)
    assert known_servers.lease_reads(conn, now=T0 + 7 * DAY + 1, limit=10) == []
    assert known_servers.request_read(conn, "mastodon.example", now=T0 + 7 * DAY + 2)
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0 + 7 * DAY + 3, limit=1)] == ["mastodon.example"]
    # The lease stops a second read until the result comes or the lease ends.
    assert known_servers.lease_reads(conn, now=T0 + 7 * DAY + 4, limit=10) == []
    assert [s.domain for s in known_servers.lease_reads(conn, now=T0 + 7 * DAY + 4 + known_servers.READ_LEASE_SECONDS, limit=10)] == ["mastodon.example"]


# --- Moderation rules (design Sections 8.2 and 8.4) ---------------------------------


def test_the_highest_severity_of_the_rules_of_a_host_applies(conn) -> None:
    _rule(conn, "Example.ORG.", "suspend", reject_media=True, reject_reports=True)
    _rule(conn, "social.example.org", "limit", reject_media=True)
    _rule(conn, "quiet.example", "limit")
    _rule(conn, "media.quiet.example", "none", reject_media=True)
    _rule(conn, "192.0.2.7", "none", reject_reports=True)

    def applies(host: str) -> str | None:
        rule = fed.moderation_rule(conn, host)
        return None if rule is None else rule.domain

    # A weaker rule of a subdomain does not end the ``suspend`` of the parent domain.
    assert [applies(host) for host in ("example.org", "other.example.org", "social.example.org", "a.social.example.org", "notexample.org", "org", "192.0.2.7", "2.7")] == ["example.org", "example.org", "example.org", "example.org", None, None, "192.0.2.7", None]
    assert (fed.blocking_domain(conn, "a.social.example.org"), fed.limiting_domain(conn, "a.social.example.org")) == ("example.org", None)
    # The two options have no added effect with ``suspend``.
    assert (fed.rejects_media(conn, "a.social.example.org"), fed.rejects_reports(conn, "other.example.org")) == (False, False)
    # The severity comes from the parent domain, and the option from the subdomain.
    assert (fed.blocking_domain(conn, "a.media.quiet.example"), fed.limiting_domain(conn, "a.media.quiet.example"), fed.rejects_media(conn, "a.media.quiet.example")) == (None, "quiet.example", True)
    assert (fed.limiting_domain(conn, "quiet.example"), fed.rejects_media(conn, "quiet.example")) == ("quiet.example", False)
    assert (fed.rejects_media(conn, "192.0.2.7"), fed.rejects_reports(conn, "192.0.2.7"), fed.blocking_domain(conn, "192.0.2.7")) == (False, True, None)
    assert (fed.rejects_media(conn, "free.example"), fed.rejects_reports(conn, "free.example"), fed.limiting_domain(conn, "free.example")) == (False, False, None)
    # The lists for the sidecar are exact with a comparison of the domain and its subdomains.
    rules = fed.server_rules(conn)
    assert (rules["suspended"], rules["reject_media"]) == (["example.org"], ["media.quiet.example", "social.example.org"])


def test_a_rule_keeps_its_maker_and_a_rule_without_severity_and_options_is_deleted(conn) -> None:
    before, made = _rule(conn, "a.example", "limit", note="private", public_comment="spam", by=1, now=T0)
    assert before is None and made == fed.ModerationRule("a.example", "limit", False, False, False, "private", "spam", T0, 1, T0, 1)
    conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (7, 'second', 'member', 'active', '', 1, ?, ?, ?)", (T0, T0, T0))
    second = int(conn.execute("SELECT id FROM accounts WHERE username='second'").fetchone()[0])
    before, changed = _rule(conn, "a.example", "none", reject_reports=True, note="private", by=second, now=T0 + 5)
    assert before == made and changed == fed.ModerationRule("a.example", "none", False, True, False, "private", "", T0, 1, T0 + 5, second)
    assert fed.get_moderation_rule(conn, "a.example") == changed

    # The severity ``none`` with no option is no rule: the row goes.
    before, after = _rule(conn, "a.example", "none", note="private", by=second, now=T0 + 9)
    assert (before, after) == (changed, None)
    assert fed.list_moderation_rules(conn) == [] and fed.moderation_rule(conn, "a.example") is None
    assert _rule(conn, "a.example", "none") == (None, None)
    # ``obfuscate`` alone is an option.
    assert _rule(conn, "a.example", "none", obfuscate=True)[1] is not None
    assert fed.remove_moderation_rule(conn, "A.Example") and not fed.remove_moderation_rule(conn, "a.example")

    for change in ({"severity": "silence"}, {"public_comment": "x" * (fed.PUBLIC_COMMENT_MAX_LENGTH + 1)}, {"domain": "https://a.example/"}):
        with pytest.raises(ValueError):
            _rule(conn, change.get("domain", "a.example"), change.get("severity", "limit"), public_comment=change.get("public_comment", ""))
    assert fed.list_moderation_rules(conn) == []


def test_an_obfuscated_domain_keeps_the_first_character_of_each_label_and_the_last_label() -> None:
    assert fed.obfuscated_domain("social.example.org") == "s*****.e******.org"
    assert [fed.obfuscated_domain(domain) for domain in ("a.example", "example.org", "localhost", "xn--bcher-kva.example")] == ["a.example", "e******.org", "localhost", "x************.example"]


def test_the_server_rules_have_the_suspended_the_unavailable_the_media_rules_and_the_purges(conn) -> None:
    empty = fed.server_rules(conn)
    assert empty == {"suspended": [], "unavailable": [], "reject_media": [], "purged": [], "private_allowlist": []}
    tag = fed.server_rules_etag(conn)
    assert tag.startswith('"') and tag.endswith('"') and tag == fed.server_rules_etag(conn)

    _rule(conn, "z.example", "suspend", reject_media=True)
    _rule(conn, "b.example.org", "suspend")
    _rule(conn, "media.example", "none", reject_media=True)
    _rule(conn, "limited.example", "limit")
    _make_unavailable(conn, domain="gone.example")
    fed.record_server_purge(conn, "purged.example", now=T0)
    fed.record_server_purge(conn, "old.example", now=T0 - 3 * 3600)
    assert fed.server_rules(conn) == {"suspended": ["b.example.org", "z.example"], "unavailable": ["gone.example"], "reject_media": ["media.example"], "purged": [{"host": "old.example", "at": T0 - 3 * 3600}, {"host": "purged.example", "at": T0}], "private_allowlist": []}
    changed = fed.server_rules_etag(conn)
    assert changed != tag
    known_servers.restart_delivery(conn, "gone.example", by="admin:1", now=T0 + 10 * DAY)
    assert fed.server_rules_etag(conn) != changed

    # A record of a purge stays for one day. A second purge of a host replaces its time.
    assert fed.recent_server_purges(conn, now=T0 + 1) == [("old.example", T0 - 3 * 3600), ("purged.example", T0)]
    assert fed.recent_server_purges(conn, now=T0 + 22 * 3600) == [("purged.example", T0)]
    fed.record_server_purge(conn, "purged.example", now=T0 + 22 * 3600)
    assert fed.server_rules(conn)["purged"] == [{"host": "purged.example", "at": T0 + 22 * 3600}]


# --- The effect of ``limit`` on a reader (design Section 14.2) -----------------------


def test_limit_hides_a_post_from_a_reader_that_does_not_follow_the_author(conn, client) -> None:
    author = "https://social.limited.example/users/a"
    _rule(conn, "limited.example", "limit")
    _rule(conn, "suspended.example", "suspend")
    client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (1, '@a@social.limited.example', ?, 'accepted', ?, ?), (2, '@a@social.limited.example', ?, 'pending', ?, ?)", (author, T0, T0, author, T0, T0))

    def hides(account_id: int | None, author_iri: str = author) -> bool:
        return moderation.limit_hides(conn, client, account_id=account_id, author_iri=author_iri)

    # A reader that is not signed in, an account without a follow, and an account whose follow is not accepted do not see the post.
    assert [hides(None), hides(3), hides(2), hides(1)] == [True, True, True, False]
    # The follow is of the author, not of the server.
    assert hides(1, "https://social.limited.example/users/other")
    # No rule with ``limit`` applies: a free server, a suspended server (its posts are not stored), and an address without a host.
    assert [hides(None, "https://free.example/users/a"), hides(None, "https://suspended.example/users/a"), hides(None, "not an iri")] == [False, False, False]
