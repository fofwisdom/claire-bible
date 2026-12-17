"""Unit and integration tests for the Private Network Federation Allowlist (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import EllipsisType, SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from starlette.testclient import TestClient

from claire.api import federation_internal, federation_routes, server
from claire.api.accounts_routes import federation_private_allowlist
from claire.api.federation_internal import AUDIENCE_FEDERATION_API, INTERNAL_PREFIX, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, signed_headers
from claire.federation import media_proxy, private_network
from claire.federation.media_proxy import MediaFetcher
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.test_federation_console import PUBLIC_URL, STALE, _Client, _prepare, _session

ALLOWLIST_PATH = "/api/admin/federation/private-allowlist"
TEST_ORIGIN = "https://app.claire.test"
NOW = 1_800_000_500.0
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"p" * 64


class _OriginClient:
    """Wrapper around TestClient with configurable default Origin and session cookie."""

    def __init__(self, tc: TestClient, origin: str = TEST_ORIGIN) -> None:
        self._tc = tc
        self._origin = origin

    def request(self, method: str, path: str, *, session: str | None = None, headers: dict[str, str] | None = None, origin: str | None | EllipsisType = ..., **kwargs: Any):
        hdrs = dict(headers or {})
        use_origin = self._origin if isinstance(origin, EllipsisType) else origin
        if use_origin is not None:
            hdrs.setdefault("Origin", use_origin)
        if session is not None:
            hdrs["Cookie"] = f"claire_session={session}"
        self._tc.cookies.clear()
        return self._tc.request(method, path, headers=hdrs, **kwargs)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "56" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


@pytest.fixture
def conn(tmp_path: Path):
    c = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(c)
    try:
        yield c
    finally:
        c.close()


class _InternalSidecarClient:
    """Signed client for the internal federation API."""

    def __init__(self, settings: Any, *, now_val: float = NOW) -> None:
        self.settings = settings
        self.now = now_val
        ensure_service_key(service_key_path(settings.data_dir))
        self.key = load_service_key(service_key_path(settings.data_dir))
        routes = federation_routes.federation_internal_routes(settings, now=lambda: self.now)
        self.client = TestClient(create_internal_federation_app(settings, routes=routes, now=lambda: self.now))

    def call(self, method: str, path: str, body: dict[str, Any] | None = None):
        target = f"{INTERNAL_PREFIX}{path}"
        content = b"" if body is None else json.dumps(body).encode("utf-8")
        ts = str(int(self.now))
        headers = signed_headers(self.key, method, target, content, audience=AUDIENCE_FEDERATION_API, now=float(ts))
        return self.client.request(method, target, content=content, headers=headers)


@pytest.fixture
def env(tmp_path: Path):
    settings, alpha, _beta = _prepare(tmp_path)
    settings.public_url = TEST_ORIGIN
    settings.fqdn = "app.claire.test"
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=TEST_ORIGIN) as tc:
        yield SimpleNamespace(
            client=_OriginClient(tc),
            raw=tc,
            settings=settings,
            sidecar=_InternalSidecarClient(settings),
            admin=_session(settings, 1),
            stale_admin=_session(settings, 1, authenticated_ago=STALE),
            member=_session(settings, alpha),
            alpha=alpha,
        )


def _audit_rows(settings: Any) -> list[tuple[str, dict[str, Any] | None]]:
    aconn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        return [(str(row[0]), None if row[1] is None else json.loads(row[1])) for row in aconn.execute("SELECT action, detail_json FROM admin_audit ORDER BY id").fetchall()]
    finally:
        aconn.close()


# --- 1. FQDN normalization and validation (Section 3.1) ----------------------


def test_fqdn_normalization_accepts_valid_hosts_and_idna() -> None:
    assert private_network.normalize_private_allowlist_host("ap.internal.example") == "ap.internal.example"
    assert private_network.normalize_private_allowlist_host("  AP.Internal.Example.  ") == "ap.internal.example"
    assert private_network.normalize_private_allowlist_host("bücher.internal.example") == "xn--bcher-kva.internal.example"
    assert private_network.normalize_private_allowlist_host("a-1.b-2.corp.local") == "a-1.b-2.corp.local"


@pytest.mark.parametrize(
    "raw",
    [
        "10.0.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "10.0.0.1.",
        "::1",
        "[::1]",
        "fd00::1",
        "[fd00::1]",
        "::ffff:10.0.0.1",
        "fe80::1%eth0",
        "2130706433",
        "10.0.1",
        "host.123",
    ],
)
def test_fqdn_normalization_rejects_ip_literals(raw: str) -> None:
    with pytest.raises(private_network.PrivateHostError) as exc:
        private_network.normalize_private_allowlist_host(raw)
    assert exc.value.code == "ip_literal_not_allowed"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        123,
        "*.internal.example",
        "https://ap.internal.example",
        "http://ap.internal.example/path",
        "ap.internal.example/path",
        "ap.internal.example?x=1",
        "ap.internal.example#frag",
        "ap.internal.example:8443",
        "user:pass@ap.internal.example",
        "user@ap.internal.example",
        "ap internal.example",
        "ap.internal.example\n",
        "ap.internal.example\x00",
        "localhost",
        "sub.localhost",
        "db",
        "fedify",
        "ap.internal.example..",
        ".ap.internal.example",
        "ap..internal.example",
        "-bad.internal.example",
        "bad-.internal.example",
        "a" * 64 + ".example",
        ("a" * 50 + ".") * 5 + "example",
    ],
)
def test_fqdn_normalization_rejects_invalid_hosts(raw: Any) -> None:
    with pytest.raises(private_network.PrivateHostError) as exc:
        private_network.normalize_private_allowlist_host(raw)
    assert exc.value.code == "invalid_host"


def test_own_host_rejection_covers_origin_handle_host_and_subdomain_parent() -> None:
    own = ("https://app.corp.example:8443", "corp.example")
    assert private_network.is_own_host("app.corp.example", include_subdomains=False, own_hosts=own) is True
    assert private_network.is_own_host("corp.example", include_subdomains=False, own_hosts=own) is True
    assert private_network.is_own_host("other.corp.example", include_subdomains=False, own_hosts=own) is False
    # Exact parent of own origin does not cover own host when include_subdomains is False, but covers it when True.
    assert private_network.is_own_host("corp.example", include_subdomains=False, own_hosts=("app.corp.example",)) is False
    assert private_network.is_own_host("corp.example", include_subdomains=True, own_hosts=("app.corp.example",)) is True


# --- 2. Exact 3-way IP classification and DNS evaluation (Sections 3.3-3.4) --


@pytest.mark.parametrize(
    "ip",
    [
        "10.0.0.1",
        "10.255.255.254",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.0.1",
        "192.168.255.254",
        "100.64.0.1",
        "100.127.255.254",
        "fc00::1",
        "fd12:3456:789a::1",
        "::ffff:10.0.0.5",
        "::ffff:172.20.1.2",
        "::ffff:192.168.10.20",
        "::ffff:100.100.100.100",
    ],
)
def test_classify_ip_permitted_private(ip: str) -> None:
    assert private_network.classify_ip(ip) == "permitted_private"


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.255.255.254",
        "::1",
        "::ffff:127.0.0.1",
        "169.254.169.254",
        "169.254.0.1",
        "::ffff:169.254.169.254",
        "fe80::1",
        "fe80::1%eth0",
        "0.0.0.0",
        "0.1.2.3",
        "::",
        "224.0.0.1",
        "239.255.255.250",
        "ff02::1",
        "240.0.0.1",
        "255.255.255.255",
        "192.0.0.1",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        "198.18.0.1",
        "100::1",
        "2001:db8::1",
        "2001:2::1",
        "fec0::1",
        "::10.0.0.1",
        "64:ff9b::10.0.0.1",
        "64:ff9b:1::1",
        "2002:0a00:0001::1",
        "2001::1",
        "100.100.100.200",
        "::ffff:100.100.100.200",
        "fd00:ec2::254",
        "not-an-ip",
        "",
    ],
)
def test_classify_ip_strictly_prohibited(ip: str) -> None:
    assert private_network.classify_ip(ip) == "strictly_prohibited"


@pytest.mark.parametrize(
    "ip",
    [
        "93.184.216.34",
        "1.1.1.1",
        "8.8.8.8",
        "::ffff:93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    ],
)
def test_classify_ip_public(ip: str) -> None:
    assert private_network.classify_ip(ip) == "public"


def test_evaluate_host_addresses_mixed_dns_and_parent_matching() -> None:
    allowlist = [
        private_network.PrivateAllowlistEntry(host="corp.local", include_subdomains=False),
        private_network.PrivateAllowlistEntry(host="ap.corp.local", include_subdomains=False),
        private_network.PrivateAllowlistEntry(host="zone.corp.local", include_subdomains=True),
    ]
    # Empty DNS result fails closed.
    assert private_network.evaluate_host_addresses("ap.corp.local", [], allowlist).reason == "dns_failure"
    # Mixed public + IMDS is always prohibited, even for an allowlisted host.
    mixed_imds = private_network.evaluate_host_addresses("ap.corp.local", ["93.184.216.34", "169.254.169.254"], allowlist)
    assert mixed_imds.allowed is False and mixed_imds.reason == "prohibited_ip" and mixed_imds.blocked_parent is None
    # Mixed public + private allowed for allowlisted host, denied for non-allowlisted host.
    assert private_network.evaluate_host_addresses("ap.corp.local", ["93.184.216.34", "10.0.0.5"], allowlist).allowed is True
    denied_sub = private_network.evaluate_host_addresses("media.ap.corp.local", ["93.184.216.34", "10.0.0.5"], allowlist)
    assert denied_sub.allowed is False and denied_sub.reason == "blocked_private_host"
    # Most specific parent wins (ap.corp.local over corp.local).
    assert denied_sub.blocked_parent is not None and denied_sub.blocked_parent.host == "ap.corp.local"
    # Subdomain toggle allows strict subdomains.
    assert private_network.evaluate_host_addresses("media.zone.corp.local", ["10.0.0.5"], allowlist).allowed is True
    # IP literal never matches FQDN allowlist.
    assert private_network.evaluate_host_addresses("10.0.0.5", ["10.0.0.5"], allowlist).allowed is False


# --- 3. Persistent storage CRUD, limit 100, and fail-closed corruption -------


def test_storage_crud_limit_and_corrupted_json_fail_closed(conn) -> None:
    assert private_network.get_private_allowlist(conn) == []

    added, existing, entries = private_network.add_private_allowlist_entries(
        conn,
        [("z.internal.example", False, "Z host"), ("a.internal.example", True, "A host"), ("Z.INTERNAL.EXAMPLE.", True, "dup ignored")],
        by=1,
        now=100.0,
    )
    conn.commit()
    assert added == ["z.internal.example", "a.internal.example"]
    assert existing == []
    assert [e.host for e in entries] == ["a.internal.example", "z.internal.example"]
    assert entries[1].include_subdomains is False and entries[1].note == "Z host"

    # Second add reports existing without error.
    added2, existing2, _ = private_network.add_private_allowlist_entries(conn, [("a.internal.example", False, "")], by=1, now=110.0)
    assert added2 == [] and existing2 == ["a.internal.example"]

    # Update preserves created_at/created_by and updates updated_at/updated_by.
    before, after, entries = private_network.update_private_allowlist_entry(conn, "z.internal.example", include_subdomains=True, note="Updated", by=2, now=200.0)
    conn.commit()
    assert before.include_subdomains is False and after.include_subdomains is True
    assert (after.created_at, after.created_by, after.updated_at, after.updated_by, after.note) == (100.0, 1, 200.0, 2, "Updated")

    # Remove works and missing entry raises allowlist_entry_not_found.
    removed, remaining = private_network.remove_private_allowlist_entry(conn, "a.internal.example", by=2, now=210.0)
    conn.commit()
    assert removed.host == "a.internal.example" and [e.host for e in remaining] == ["z.internal.example"]
    with pytest.raises(private_network.PrivateHostError) as exc_nf:
        private_network.remove_private_allowlist_entry(conn, "missing.internal.example", by=2, now=210.0)
    assert exc_nf.value.code == "allowlist_entry_not_found"

    # Max 100 entries limit enforced.
    bulk = [(f"h{i:03d}.internal.example", False, "") for i in range(99)]
    added_bulk, _, all_entries = private_network.add_private_allowlist_entries(conn, bulk, by=1, now=300.0)
    conn.commit()
    assert len(added_bulk) == 99 and len(all_entries) == 100
    with pytest.raises(private_network.PrivateHostError) as exc_lim:
        private_network.add_private_allowlist_entries(conn, [("overflow.internal.example", False, "")], by=1, now=301.0)
    assert exc_lim.value.code == "allowlist_limit_reached"

    # Corrupted JSON fails closed with RuntimeError.
    conn.execute("UPDATE server_settings SET value=? WHERE key=?", ("{not valid json", private_network.PRIVATE_ALLOWLIST_KEY))
    with pytest.raises(RuntimeError):
        private_network.get_private_allowlist(conn)
    conn.execute("UPDATE server_settings SET value=? WHERE key=?", (json.dumps({"version": 99, "entries": []}), private_network.PRIVATE_ALLOWLIST_KEY))
    with pytest.raises(RuntimeError):
        private_network.get_private_allowlist(conn)


# --- 4. Ephemeral blocked-subdomain ring buffer (Section 4.2) ----------------


def test_blocked_subdomain_ring_buffer_ttl_dedup_and_prune(tmp_path: Path) -> None:
    data_dir = tmp_path
    # Fill 55 distinct hosts to verify ring-buffer cap of 50 (evicts oldest last_seen_at).
    batch: list[tuple[str, str, private_network.BlockedSource, private_network.BlockedContext, int, float]] = [(f"sub{i:02d}.ap.internal.example", "ap.internal.example", "sidecar", "fetch", 1, NOW - 100 + i) for i in range(55)]
    private_network.record_private_blocked_batch(data_dir, batch, now=NOW)
    events = private_network.read_private_blocked(data_dir, now=NOW)
    assert len(events) == 50
    hosts = {e["host"] for e in events}
    assert "sub00.ap.internal.example" not in hosts and "sub04.ap.internal.example" not in hosts
    assert "sub05.ap.internal.example" in hosts and "sub54.ap.internal.example" in hosts
    # Atomic write leaves no .tmp files behind.
    assert not list((data_dir / "run").glob("*.tmp"))

    # Deduplication aggregates count and tracks first_seen_at / last_seen_at.
    private_network.record_private_blocked(data_dir, host="sub54.ap.internal.example", parent_host="ap.internal.example", source="media_proxy", context="media_proxy", count=4, last_at=NOW + 50, now=NOW + 50)
    after_dup = private_network.read_private_blocked(data_dir, now=NOW + 50)
    top = after_dup[0]
    assert top["host"] == "sub54.ap.internal.example" and top["count"] == 5 and top["source"] == "media_proxy" and top["first_seen_at"] == NOW - 100 + 54 and top["last_seen_at"] == NOW + 50

    # 24h TTL expiry hides old notices.
    assert private_network.read_private_blocked(data_dir, now=NOW + private_network.PRIVATE_BLOCKED_TTL_SECONDS + 100) == []

    # Auto-prune removes host when newly allowed, when parent enables include_subdomains, or when parent is removed.
    allow_parent = [private_network.PrivateAllowlistEntry(host="ap.internal.example", include_subdomains=False)]
    allow_child = [*allow_parent, private_network.PrivateAllowlistEntry(host="sub54.ap.internal.example", include_subdomains=False)]
    pruned = private_network.prune_allowed_blocked(data_dir, allow_child, now=NOW + 50)
    assert all(e["host"] != "sub54.ap.internal.example" for e in pruned)
    assert len(pruned) == 49
    # Enabling include_subdomains on parent prunes all children of that parent.
    assert private_network.prune_allowed_blocked(data_dir, [private_network.PrivateAllowlistEntry(host="ap.internal.example", include_subdomains=True)], now=NOW + 50) == []


# --- 5. Internal API contract (Section 5) ------------------------------------


def test_internal_server_rules_etag_rotation_and_private_blocked_endpoint(env) -> None:
    sc = env.sidecar
    cfg1 = sc.call("GET", "/config").json()
    assert cfg1["contract_version"] == federation_routes.CONTRACT_VERSION
    assert sc.call("GET", "/server-rules").json()["private_allowlist"] == []

    # Adding an allowlist entry rotates server_rules_etag and updates /server-rules.
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        private_network.add_private_allowlist_entries(conn, [("z.internal.example", False, ""), ("a.internal.example", True, "")], by=1, now=NOW)
        conn.commit()
    finally:
        conn.close()
    cfg2 = sc.call("GET", "/config").json()
    assert cfg2["server_rules_etag"] != cfg1["server_rules_etag"]
    assert sc.call("GET", "/server-rules").json()["private_allowlist"] == [
        {"host": "a.internal.example", "include_subdomains": True},
        {"host": "z.internal.example", "include_subdomains": False},
    ]

    # Toggling include_subdomains rotates server_rules_etag again.
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        private_network.update_private_allowlist_entry(conn, "a.internal.example", include_subdomains=False, by=1, now=NOW + 1)
        conn.commit()
    finally:
        conn.close()
    cfg3 = sc.call("GET", "/config").json()
    assert cfg3["server_rules_etag"] != cfg2["server_rules_etag"]

    # POST /private-blocked stores valid blocked subdomains and skips invalid / own / unrelated / already-allowed hosts.
    resp = sc.call(
        "POST",
        "/private-blocked",
        {
            "events": [
                {"host": "media.z.internal.example", "parent_host": "z.internal.example", "context": "fetch", "count": 2, "last_at": NOW + 9999.0},
                {"host": "z.internal.example", "parent_host": "z.internal.example", "context": "fetch", "count": 1, "last_at": NOW},
                {"host": "unrelated.other.example", "parent_host": "z.internal.example", "context": "delivery", "count": 1, "last_at": NOW},
                {"host": "app.claire.test", "parent_host": "z.internal.example", "context": "webfinger", "count": 1, "last_at": NOW},
                {"host": "10.0.0.5", "parent_host": "z.internal.example", "context": "key_fetch", "count": 1, "last_at": NOW},
            ]
        },
    )
    assert resp.status_code == 200 and resp.json() == {"stored": 1, "skipped": 4}
    stored = private_network.read_private_blocked(env.settings.data_dir, now=NOW)
    assert len(stored) == 1
    assert stored[0]["host"] == "media.z.internal.example" and stored[0]["last_seen_at"] == NOW

    # Unsealed or invalid body returns 400.
    assert sc.call("POST", "/private-blocked", {"events": []}).status_code == 400
    assert sc.call("POST", "/private-blocked", {"events": [{"host": "m.z.internal.example", "parent_host": "z.internal.example", "context": "media_proxy", "count": 1, "last_at": NOW}]}).status_code == 400
    assert sc.call("POST", "/private-blocked", {"events": [{"host": "m.z.internal.example", "parent_host": "z.internal.example", "context": "fetch", "count": 1, "last_at": NOW, "extra": 1}]}).status_code == 400


# --- 6. Admin REST API routes (Section 6) ------------------------------------


def test_admin_api_guards_reauth_and_origin(env) -> None:
    c = env.client
    # Non-admin principals get 404 on every route.
    routes_and_bodies = [
        ("GET", ALLOWLIST_PATH, None),
        ("POST", ALLOWLIST_PATH, {"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": ""}]}),
        ("POST", ALLOWLIST_PATH + "/discover", {"target": "ap.internal.example"}),
        ("PATCH", ALLOWLIST_PATH + "/ap.internal.example", {"include_subdomains": True}),
        ("DELETE", ALLOWLIST_PATH + "/ap.internal.example", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked/media.ap.internal.example", None),
    ]
    for method, path, body in routes_and_bodies:
        assert c.request(method, path, json=body).status_code == 404
        assert c.request(method, path, session=env.member, json=body).status_code == 404
        assert c.request(method, path, headers=bearer_headers(env.settings.db_file, account_id=env.alpha, scope="owner"), json=body).status_code == 404

    # Admin bearer credential is denied step-up mutations with 403 step_up_requires_session.
    for method, path, body in [
        ("POST", ALLOWLIST_PATH, {"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": ""}]}),
        ("PATCH", ALLOWLIST_PATH + "/ap.internal.example", {"include_subdomains": True}),
        ("DELETE", ALLOWLIST_PATH + "/ap.internal.example", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked/media.ap.internal.example", None),
    ]:
        bearer = c.request(method, path, headers=bearer_headers(env.settings.db_file, account_id=1, scope="owner"), json=body)
        assert (bearer.status_code, bearer.json()["error"]) == (403, "step_up_requires_session")

    # Cross-origin mutation rejected with 403.
    bad_origin = c.request("POST", ALLOWLIST_PATH, session=env.admin, origin="https://evil.example", json={"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": ""}]})
    assert bad_origin.status_code == 403

    # Stale admin session gets 401 reauth_required on mutations, but NOT on GET or /discover.
    assert c.request("GET", ALLOWLIST_PATH, session=env.stale_admin).status_code == 200
    for method, path, body in [
        ("POST", ALLOWLIST_PATH, {"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": ""}]}),
        ("PATCH", ALLOWLIST_PATH + "/ap.internal.example", {"include_subdomains": True}),
        ("DELETE", ALLOWLIST_PATH + "/ap.internal.example", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked", None),
        ("DELETE", ALLOWLIST_PATH + "/blocked/media.ap.internal.example", None),
    ]:
        r = c.request(method, path, session=env.stale_admin, json=body)
        assert r.status_code == 401 and r.json()["error"] == "reauth_required"
        assert r.headers["cache-control"] == "no-store"
    # /discover does not require step-up reauth (returns 503 when sidecar not configured).
    disc = c.request("POST", ALLOWLIST_PATH + "/discover", session=env.stale_admin, json={"target": "ap.internal.example"})
    assert disc.status_code == 503 and disc.json()["error"] == "discovery_unavailable"


def test_admin_api_crud_blocked_dismiss_and_audit(env) -> None:
    c = env.client
    # Initial GET.
    initial = c.request("GET", ALLOWLIST_PATH, session=env.admin)
    assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
    assert initial.json() == {
        "entries": [],
        "blocked_events": [],
        "max_entries": 100,
        "dev_allow_all_private": False,
        "sidecar_available": False,
    }

    # Validation errors on POST.
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": []}).json()["error"] == "invalid_request"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "10.0.0.1", "include_subdomains": False, "note": ""}]}).json()["error"] == "ip_literal_not_allowed"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "*.internal.example", "include_subdomains": False, "note": ""}]}).json()["error"] == "invalid_host"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "app.claire.test", "include_subdomains": False, "note": ""}]}).json()["error"] == "own_host_not_allowed"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "claire.test", "include_subdomains": True, "note": ""}]}).json()["error"] == "own_host_not_allowed"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": "x" * 201}]}).json()["error"] == "invalid_note"
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "ap.internal.example", "include_subdomains": False, "note": "bad\nline"}]}).json()["error"] == "invalid_note"

    # Add two entries (201).
    post1 = c.request(
        "POST",
        ALLOWLIST_PATH,
        session=env.admin,
        json={
            "entries": [
                {"host": "ap.internal.example", "include_subdomains": False, "note": "Main peer"},
                {"host": "chat.internal.example", "include_subdomains": False, "note": ""},
            ]
        },
    )
    assert post1.status_code == 201 and post1.headers["cache-control"] == "no-store"
    assert post1.json()["added"] == ["ap.internal.example", "chat.internal.example"] and post1.json()["existing"] == []
    assert [e["host"] for e in post1.json()["entries"]] == ["ap.internal.example", "chat.internal.example"]

    # Adding already-existing host returns 200 with added=[] and writes no extra audit row.
    post2 = c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "ap.internal.example", "include_subdomains": True, "note": "ignored"}]})
    assert post2.status_code == 200 and post2.json()["added"] == [] and post2.json()["existing"] == ["ap.internal.example"]

    # Record two blocked-subdomain notices and verify they appear in GET.
    private_network.record_private_blocked(env.settings.data_dir, host="media.ap.internal.example", parent_host="ap.internal.example", source="sidecar", context="fetch", count=3, now=time.time())
    private_network.record_private_blocked(env.settings.data_dir, host="cdn.ap.internal.example", parent_host="ap.internal.example", source="media_proxy", context="media_proxy", count=1, now=time.time())
    listed = c.request("GET", ALLOWLIST_PATH, session=env.admin).json()
    assert {e["host"] for e in listed["blocked_events"]} == {"media.ap.internal.example", "cdn.ap.internal.example"}

    # Dismiss one blocked notice.
    d1 = c.request("DELETE", ALLOWLIST_PATH + "/blocked/cdn.ap.internal.example", session=env.admin)
    assert d1.status_code == 200 and d1.json()["cleared"] == 1
    assert [e["host"] for e in d1.json()["blocked_events"]] == ["media.ap.internal.example"]
    assert c.request("DELETE", ALLOWLIST_PATH + "/blocked/not_a_host", session=env.admin).status_code == 400

    # Clear all blocked notices, then re-add one and auto-prune via PATCH include_subdomains=True.
    d_all = c.request("DELETE", ALLOWLIST_PATH + "/blocked", session=env.admin)
    assert d_all.status_code == 200 and d_all.json()["cleared"] == 1 and d_all.json()["blocked_events"] == []
    private_network.record_private_blocked(env.settings.data_dir, host="media.ap.internal.example", parent_host="ap.internal.example", source="sidecar", context="fetch", count=2, now=time.time())

    # PATCH updates include_subdomains and prunes blocked_events.
    patched = c.request("PATCH", ALLOWLIST_PATH + "/ap.internal.example", session=env.admin, json={"include_subdomains": True, "note": "Zone enabled"})
    assert patched.status_code == 200 and patched.json()["entry"]["include_subdomains"] is True and patched.json()["entry"]["note"] == "Zone enabled"
    assert patched.json()["blocked_events"] == []
    assert c.request("PATCH", ALLOWLIST_PATH + "/missing.internal.example", session=env.admin, json={"note": "x"}).status_code == 404
    assert c.request("PATCH", ALLOWLIST_PATH + "/ap.internal.example", session=env.admin, json={}).status_code == 400

    # PATCH rejects enabling include_subdomains when it would cover own origin host (app.claire.test).
    assert c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "claire.test", "include_subdomains": False, "note": ""}]}).status_code == 201
    own_patch = c.request("PATCH", ALLOWLIST_PATH + "/claire.test", session=env.admin, json={"include_subdomains": True})
    assert own_patch.status_code == 400 and own_patch.json()["error"] == "own_host_not_allowed"
    deleted = c.request("DELETE", ALLOWLIST_PATH + "/chat.internal.example", session=env.admin)
    assert deleted.status_code == 200 and deleted.json()["removed"] is True and deleted.json()["host"] == "chat.internal.example"
    assert c.request("DELETE", ALLOWLIST_PATH + "/chat.internal.example", session=env.admin).status_code == 404

    # Verify audit trail recorded every mutation with exact action names.
    actions = [action for action, _detail in _audit_rows(env.settings)]
    assert actions == [
        "federation.private_allowlist.add",
        "federation.private_allowlist.blocked_dismiss",
        "federation.private_allowlist.blocked_dismiss",
        "federation.private_allowlist.update",
        "federation.private_allowlist.add",
        "federation.private_allowlist.remove",
    ]


def test_admin_discover_proxy_candidate_enrichment_and_rate_limit(env, monkeypatch: pytest.MonkeyPatch) -> None:
    c = env.client
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    # Pre-allow one host to verify already_allowed enrichment.
    c.request("POST", ALLOWLIST_PATH, session=env.admin, json={"entries": [{"host": "already.internal.example", "include_subdomains": False, "note": ""}]})

    seen_targets: list[str] = []

    def _fake_sidecar_get(target: str, *, sidecar_url: str, service_key: bytes, timeout: float, max_bytes: int, now: float | None = None) -> tuple[int, bytes]:
        seen_targets.append(target)
        payload = {
            "target": "alice@ap.internal.example",
            "seed_host": "ap.internal.example",
            "software": {"name": "mastodon", "version": "4.3.0"},
            "steps": [
                {"step": "host_meta", "status": "ok", "host": "ap.internal.example"},
                {"step": "webfinger", "status": "ok", "host": "ap.internal.example"},
                {"step": "nodeinfo", "status": "ok", "host": "ap.internal.example"},
                {"step": "actor", "status": "ok", "host": "ap.internal.example"},
            ],
            "candidates": [
                {"host": "ap.internal.example", "sources": ["seed", "actor.id"], "ip_class": "private"},
                {"host": "already.internal.example", "sources": ["actor.inbox"], "ip_class": "private"},
                {"host": "app.claire.test", "sources": ["actor.sharedInbox"], "ip_class": "private"},
                {"host": "public.example.org", "sources": ["actor.icon"], "ip_class": "public"},
                {"host": "imds.internal.example", "sources": ["actor.image"], "ip_class": "prohibited"},
                {"host": "pending.internal.example", "sources": ["actor.publicKey"], "ip_class": "unresolved"},
            ],
        }
        return 200, json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(federation_internal, "sidecar_get", _fake_sidecar_get)

    # Validation errors on target.
    assert c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "10.0.0.1"}).json()["error"] == "ip_literal_not_allowed"
    assert c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "app.claire.test"}).json()["error"] == "own_host_not_allowed"
    assert c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "localhost"}).json()["error"] == "invalid_target"

    # Successful discovery enriches every candidate class and never mutates claire.db.
    res = c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "@alice@ap.internal.example"})
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    assert seen_targets == ["/internal/discover-hosts?target=alice%40ap.internal.example"]
    by_host = {cand["host"]: cand for cand in res.json()["candidates"]}
    assert (by_host["ap.internal.example"]["already_allowed"], by_host["ap.internal.example"]["selectable"], by_host["ap.internal.example"]["reason"]) == (False, True, None)
    assert (by_host["already.internal.example"]["already_allowed"], by_host["already.internal.example"]["selectable"], by_host["already.internal.example"]["reason"]) == (True, False, "already_allowed")
    assert (by_host["app.claire.test"]["selectable"], by_host["app.claire.test"]["reason"]) == (False, "own_host")
    assert (by_host["public.example.org"]["selectable"], by_host["public.example.org"]["reason"]) == (False, "public_host")
    assert (by_host["imds.internal.example"]["selectable"], by_host["imds.internal.example"]["reason"]) == (False, "prohibited_ip")
    assert (by_host["pending.internal.example"]["selectable"], by_host["pending.internal.example"]["reason"]) == (True, "dns_unresolved")
    # Allowlist still contains only the pre-added entry (never auto-added).
    assert [e["host"] for e in c.request("GET", ALLOWLIST_PATH, session=env.admin).json()["entries"]] == ["already.internal.example"]

    # Rate limit: 10 requests per 60 seconds per admin (1 already sent above -> 9 more succeed, 11th gets 429).
    for _ in range(9):
        assert c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "ap.internal.example"}).status_code == 200
    limited = c.request("POST", ALLOWLIST_PATH + "/discover", session=env.admin, json={"target": "ap.internal.example"})
    assert limited.status_code == 429 and limited.json()["error"] == "rate_limited" and limited.headers["retry-after"] == "60"


# --- 7. Media proxy integration (Section 8) ----------------------------------


def test_media_fetcher_private_allowlist_and_strict_no_loopback_or_imds() -> None:
    blocked_calls: list[tuple[str, str]] = []
    allowlist = [
        private_network.PrivateAllowlistEntry(host="ap.internal.example", include_subdomains=False),
        private_network.PrivateAllowlistEntry(host="zone.internal.example", include_subdomains=True),
    ]
    dns_map = {
        "ap.internal.example": {"10.0.1.10"},
        "media.ap.internal.example": {"100.64.2.5"},
        "sub.zone.internal.example": {"fd00::10"},
        "loop.ap.internal.example": {"127.0.0.1"},
        "loop.zone.internal.example": {"::1"},
        "imds.zone.internal.example": {"169.254.169.254"},
        "linklocal.zone.internal.example": {"fe80::1"},
        "mapped-loop.zone.internal.example": {"::ffff:127.0.0.1"},
        "mapped-priv.ap.internal.example": {"::ffff:192.168.1.50"},
        "evil-other.internal.example": {"10.0.9.9"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redir-private":
            return httpx.Response(302, headers={"location": "https://evil-other.internal.example/secret.png"})
        if request.url.path == "/redir-imds":
            return httpx.Response(302, headers={"location": "http://imds.zone.internal.example/latest/meta-data/"})
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG_BYTES)

    fetcher = MediaFetcher(
        image_max_bytes=1024,
        av_max_bytes=2048,
        user_agent="ClaireBible-MediaProxy/1.0",
        allow_private=False,
        private_allowlist=allowlist,
        on_blocked_subdomain=lambda h, p: blocked_calls.append((h, p)),
        resolver=lambda host: dns_map[host],
        transport=httpx.MockTransport(handler),
    )

    # Exact allowlisted private host and include_subdomains=True child succeed.
    assert fetcher.fetch("https://ap.internal.example/a.png").state == "stored"
    assert fetcher.fetch("https://sub.zone.internal.example/a.png").state == "stored"

    # Strict subdomain of include_subdomains=False parent is blocked and records a blocked-subdomain notice.
    sub_res = fetcher.fetch("https://media.ap.internal.example/a.png")
    assert sub_res.state == "failed" and sub_res.error == "blocked_address"
    assert blocked_calls == [("media.ap.internal.example", "ap.internal.example")]

    # Loopback, IPv6 loopback, IPv4-mapped loopback, IMDS, and link-local are ALWAYS blocked even when matching allowlist, and NEVER record blocked-subdomain notices.
    blocked_calls.clear()
    for url in (
        "https://loop.zone.internal.example/a.png",
        "https://mapped-loop.zone.internal.example/a.png",
        "https://imds.zone.internal.example/a.png",
        "https://linklocal.zone.internal.example/a.png",
        "https://loop.ap.internal.example/a.png",
    ):
        res = fetcher.fetch(url)
        assert res.state == "failed" and res.error == "blocked_address", url
    assert blocked_calls == []

    # Redirect from allowlisted private host to unallowed private host or IMDS is blocked on the redirect hop.
    assert fetcher.fetch("https://ap.internal.example/redir-private").error == "blocked_address"
    assert fetcher.fetch("https://ap.internal.example/redir-imds").error == "blocked_address"

    # env_allow_private=True (CLAIRE_ALLOW_PRIVATE_NETWORKS) does not permit loopback (SSRF-5); an explicit CLAIRE_PRIVATE_NETWORK_ALLOWLIST entry does. IMDS stays blocked.
    def env_fetcher(**changes):
        return MediaFetcher(image_max_bytes=1024, av_max_bytes=2048, user_agent="ClaireBible-MediaProxy/1.0", resolver=lambda host: dns_map[host], transport=httpx.MockTransport(handler), **changes)

    assert env_fetcher(allow_private=True).fetch("https://loop.ap.internal.example/a.png").error == "blocked_address"
    assert env_fetcher(allow_private=True).fetch("https://mapped-priv.ap.internal.example/a.png").state == "stored"
    assert env_fetcher(allowlist=["127.0.0.1"]).fetch("https://loop.ap.internal.example/a.png").state == "stored"
    assert env_fetcher(allow_private=True, allowlist=["127.0.0.1"]).fetch("https://imds.zone.internal.example/a.png").error == "blocked_address"


def test_media_proxy_loads_private_allowlist_from_db_and_records_blocked_subdomain(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        private_network.add_private_allowlist_entries(conn, [("ap.internal.example", False, "")], by=1, now=NOW)
        conn.commit()
    finally:
        conn.close()
    settings = SimpleNamespace(db_file=db_file, data_dir=tmp_path, public_url="https://claire.example", allow_private_networks=False, private_network_allowlist="")
    proxy = media_proxy.MediaProxy(settings, store=cast(Any, SimpleNamespace()), now=lambda: NOW)
    fetcher = proxy._fetcher()
    assert [e.host for e in fetcher.private_allowlist] == ["ap.internal.example"]
    assert fetcher.on_blocked_subdomain is not None
    # Invoke callback via MediaFetcher with injected resolver to confirm end-to-end recording to data/run/federation_private_blocked.json.
    fetcher._addresses.resolver = lambda _h: {"10.0.2.3"}
    res = fetcher.fetch("https://cdn.ap.internal.example/pic.png")
    assert res.error == "blocked_address"
    events = private_network.read_private_blocked(tmp_path, now=NOW)
    assert len(events) == 1 and (events[0]["host"], events[0]["parent_host"], events[0]["source"], events[0]["context"]) == ("cdn.ap.internal.example", "ap.internal.example", "media_proxy", "media_proxy")
