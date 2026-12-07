"""The interfaces of unit AC4 of the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 11, 12.1, 12.2): the HTTP routes and their access per role, the settings ranges, the sweep through HTTP (409 while a sweep runs), the verdict, the rollback, and the confirm through HTTP, ``heal_graph(dry_run=True)``, and the graph bundle export of the new tables."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai.decisions import ChoiceAnswer, CreateDecisionResponse, NoulAnswer
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import graph_maintenance
from claire.core import ids
from claire.core.config import Settings
from claire.extract import alias_correction as ac
from claire.extract import alias_correction_engine as eng
from claire.extract import alias_correction_sweep as acs
from claire.ontology.base import Document, Entity, Relation
from claire.ops.graph_bundle_review import REVIEW_SCHEMA_VERSION, export_review_evidence
from claire.store import accounts as accounts_store
from claire.store import alias_correction as store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers

PUBLIC_URL = "http://127.0.0.1:8765"
SHARED_KB = 11
ALICE_KB = 20
SHARED_NUMBER = ids.format_public_id((1 << 56) | 11)
ALICE_NUMBER = ids.format_public_id((2 << 56) | 20)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 0, ?, ?, ?)",
        (account_id, (1 << 57) + account_id, username, username.capitalize(), now, now, now),
    )


def _kb(conn: sqlite3.Connection, kb_id: int, number: int, label: str, *, account_id: int | None, personal: bool, public: bool) -> None:
    """One knowledge base of one of the two kinds: a shared knowledge base is public and has a knowledge type."""
    now = time.time()
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, created_at, updated_at, state, knowledge_type) VALUES (?, ?, ?, ?, '', 'KB', ?, ?, ?, ?, ?, 'active', ?)",
        (kb_id, kb_id, number, label, int(personal), int(public), account_id, now, now, None if personal else "real"),
    )


def _pair(conn: sqlite3.Connection, kb_id: int, holder: str, alias: str, *, doc_id: str) -> tuple[Entity, Entity]:
    """A C1 pair: the holder has the alias, and the alias is the name of another entity. The holder has one source document without an extraction (the provenance is not known: a rollback restores the alias)."""
    dbm.insert_document(conn, Document(id=doc_id, title=f"About {holder}", raw_text=f"{holder} and {alias}.", fetched_at=1.0, content_hash=doc_id), kb_id=kb_id)
    x = Entity(type="Org", name=holder, aliases=[alias, f"{holder} Inc"], observations=[f"about {holder}"], sources=[doc_id])
    y = Entity(type="Org", name=alias, observations=[f"about {alias}"], sources=[doc_id])
    dbm.upsert_entity(conn, x, kb_id=kb_id)
    dbm.upsert_entity(conn, y, kb_id=kb_id)
    conn.commit()
    return x, y


def _fake_engine(calls: list[dict[str, Any]]) -> Any:
    """Gemini Decisions answers that route a name collision to ``move`` (rule 3)."""

    def create(**kw: Any) -> Any:
        calls.append(kw)
        answers: dict[str, Any] = {}
        for key, q in kw["questions"].items():
            if q["type"] == "noul":
                p = 0.05 if key == eng.Q_NAMES_HOLDER else 0.1
                answers[key] = NoulAnswer(type="noul", noul=p, confidence=1 - p)
            else:
                opts = list(q["criteria"])
                choice = "other_1" if "other_1" in opts else opts[-1]
                answers[key] = ChoiceAnswer(type="choice", choice=choice, confidence=0.95, probabilities={o: (0.95 if o == choice else 0.05 / (len(opts) - 1)) for o in opts})
        return CreateDecisionResponse(answers=answers, usage={"total_input_tokens": 1000})

    return create


@pytest.fixture
def env(tmp_path: Path) -> Any:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(1, username="admin_graph", display_name="Admin")
        _account(conn, 2, "alice")
        _account(conn, 3, "bob")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        _kb(conn, SHARED_KB, (1 << 56) | 11, "Shared Research", account_id=None, personal=False, public=True)
        _kb(conn, ALICE_KB, (2 << 56) | 20, "Alice Private", account_id=2, personal=True, public=False)
        # bob is a member of the shared knowledge base without the capability maintain.
        conn.execute("INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 3, 9003, 'member', 'active', 1, 1)", (SHARED_KB,))
        conn.commit()
        shared = _pair(conn, SHARED_KB, "Broadcom", "VMware", doc_id="doc_shared")
        private = _pair(conn, ALICE_KB, "SecretCorp", "HiddenName", doc_id="doc_alice")
        ac.detect(conn, SHARED_KB)
        ac.detect(conn, ALICE_KB)
    finally:
        conn.close()
    auth_db.connect_auth_db(auth_db.auth_db_path(data_dir)).close()
    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=PUBLIC_URL)
    client = TestClient(server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock"))), base_url=PUBLIC_URL)

    def headers(account_id: int) -> dict[str, str]:
        return {**bearer_headers(db_file, account_id=account_id, scope="owner"), "Origin": PUBLIC_URL}

    return SimpleNamespace(client=client, db_file=db_file, data_dir=data_dir, admin=headers(1), alice=headers(2), bob=headers(3), shared=shared, private=private)


def _conn(env: Any) -> sqlite3.Connection:
    return dbm.connect_existing(env.db_file)


def _case_of(env: Any, kb_id: int, entity_id: str) -> dict[str, Any]:
    conn = _conn(env)
    try:
        cases = [c for c in store.list_cases(conn, kb_ids=[kb_id]) if c["entity_id"] == entity_id]
    finally:
        conn.close()
    assert len(cases) == 1
    return cases[0]


def _audit_actions(env: Any) -> list[str]:
    conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.data_dir))
    try:
        return [r["action"] for r in auth_db.list_admin_audit(conn)]
    finally:
        conn.close()


ADMIN_GETS = ("/admin/graph", "/api/admin/graph/overview", "/api/admin/graph/references?kb=all", "/api/admin/alias-correction/settings", "/api/admin/alias-correction/report", "/api/admin/alias-correction/cases")


def test_a_caller_that_is_not_the_administrator_gets_404(env: Any) -> None:
    with env.client as client:
        for path in ADMIN_GETS:
            assert client.get(path, headers=env.alice, follow_redirects=False).status_code == 404, path
            assert client.get(path, follow_redirects=False).status_code == 404, path
        for method, path, body in (("POST", "/api/admin/graph/references/cleanup", {"kb": "all"}), ("PUT", "/api/admin/alias-correction/settings", {"t_c": 0.5}), ("POST", "/api/admin/alias-correction/sweep", {"kb": "all"})):
            assert client.request(method, path, headers=env.alice, json=body).status_code == 404, path
        page = client.get("/admin/graph", headers=env.admin)
        assert page.status_code == 200
        for marker in ('data-console-host="admin-graph"', 'data-console-host="alias-correction"', 'data-ac-scope="admin"', 'data-console-host="admin-graph-more"', 'href="/laboratory/shadows"', "/static/js/console_graph.js", "/static/js/console_alias_correction.js", 'data-nav-section="graph"'):
            assert marker in page.text, marker


def test_the_administrator_sees_no_content_of_a_private_personal_knowledge_base_of_another_account(env: Any) -> None:
    with env.client as client:
        overview = client.get("/api/admin/graph/overview", headers=env.admin)
        assert overview.status_code == 200
        data = overview.json()
        assert {k["kb"] for k in data["knowledge_bases"]} == {SHARED_NUMBER, ids.format_public_id(dbm_number(env, 0))}
        other = data["other_personal"]
        assert other["knowledge_bases"] == 1 and other["entities"] == 2 and other["open_cases"]["name_collision"] == 1
        shared_row = next(k for k in data["knowledge_bases"] if k["kb"] == SHARED_NUMBER)
        assert shared_row["entities"] == 2 and shared_row["open_cases"]["name_collision"] == 1 and shared_row["path"] == f"/kb/{SHARED_NUMBER}/"
        cases = client.get("/api/admin/alias-correction/cases", headers=env.admin)
        assert cases.status_code == 200
        for text in (overview.text, cases.text):
            assert "SecretCorp" not in text and "HiddenName" not in text and "Alice Private" not in text and ALICE_NUMBER not in text
        assert [c["alias"] for c in cases.json()["cases"]] == ["VMware"]
        assert client.get(f"/api/admin/alias-correction/cases?kb={ALICE_NUMBER}", headers=env.admin).status_code == 404
        assert client.get(f"/api/admin/graph/references?kb={ALICE_NUMBER}", headers=env.admin).status_code == 404
        assert client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": ALICE_NUMBER}).status_code == 404
        # The editor routes: the private knowledge base of another account does not exist for the administrator.
        assert client.get(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/cases", headers=env.admin).status_code == 404
        own = client.get(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/cases", headers=env.alice)
        assert own.status_code == 200 and [c["alias"] for c in own.json()["cases"]] == ["HiddenName"]
        assert client.get("/api/v1/kbs/personal/alias-correction/cases", headers=env.alice).json()["kb_number"] == ALICE_NUMBER


def dbm_number(env: Any, kb_id: int) -> int:
    conn = _conn(env)
    try:
        return int(conn.execute("SELECT number FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()[0])
    finally:
        conn.close()


def test_a_member_without_maintain_gets_403(env: Any) -> None:
    case = _case_of(env, SHARED_KB, env.shared[0].id)
    with env.client as client:
        listed = client.get(f"/api/v1/kbs/{SHARED_NUMBER}/alias-correction/cases", headers=env.bob)
        assert listed.status_code == 403 and listed.json()["error"]["code"] == "kb_capability_required"
        verdict = client.post(f"/api/v1/kbs/{SHARED_NUMBER}/alias-correction/cases/{case['id']}/verdict", headers=env.bob, json={"verdict": "reject"})
        assert verdict.status_code == 403
        # Alice is not a member: the shared knowledge base is public, thus 403 (not 404).
        assert client.get(f"/api/v1/kbs/{SHARED_NUMBER}/alias-correction/cases", headers=env.alice).status_code == 403
        assert client.get(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/cases", headers=env.bob).status_code == 404


def test_the_settings_check_the_ranges_and_write_admin_audit(env: Any) -> None:
    with env.client as client:
        got = client.get("/api/admin/alias-correction/settings", headers=env.admin).json()
        assert got["settings"]["required_streak.remove"] == 10 and got["settings"]["sweep_enabled"] is False and got["settings"]["t_same"] is None
        assert got["ranges"]["required_streak"] == [1, 1000]
        for bad in ({"required_streak.remove": 0}, {"required_streak.move": 1001}, {"t_same": 1.5}, {"role.move": "always"}, {"sweep_interval_hours": 0}, {"required_streak.remove": None}, {"nope": 1}, {"t_c": 0.5, "run_cap.remove": -1}):
            res = client.put("/api/admin/alias-correction/settings", headers=env.admin, json=bad)
            assert res.status_code == 400, bad
        # The valid value of a refused request was not written.
        assert client.get("/api/admin/alias-correction/settings", headers=env.admin).json()["settings"]["t_c"] is None
        ok = client.put("/api/admin/alias-correction/settings", headers=env.admin, json={"required_streak.remove": 1000, "t_same": 0.9, "t_keep": 0.8, "t_drop": 0.2, "t_c": 0.7, "role.move": "auto", "run_cap.move": 3, "sweep_enabled": True})
        assert ok.status_code == 200
        s = ok.json()["settings"]
        assert (s["required_streak.remove"], s["t_same"], s["role.move"], s["run_cap.move"], s["sweep_enabled"]) == (1000, 0.9, "auto", 3, True)
        assert client.put("/api/admin/alias-correction/settings", headers=env.admin, json={"t_same": None}).json()["settings"]["t_same"] is None
        no_origin = {k: v for k, v in env.admin.items() if k != "Origin"}
        assert client.put("/api/admin/alias-correction/settings", headers={**no_origin, "Origin": "https://evil.example"}, json={"t_c": 0.1}).status_code == 403
    assert _audit_actions(env).count(graph_maintenance.AUDIT_SETTINGS) == 2


def _wait_for_sweep(client: TestClient, headers: dict[str, str], before: int) -> dict[str, Any]:
    for _ in range(200):
        rep = client.get("/api/admin/alias-correction/report", headers=headers).json()
        last = rep["last_sweep"]
        if not rep["running"] and last and last["id"] > before and last["finished_at"]:
            return rep
        time.sleep(0.05)
    raise AssertionError("the sweep did not finish")


def test_the_sweep_runs_in_the_background_and_gives_409_while_it_runs(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(graph_maintenance, "sweep_engine", lambda ctx: ("test-key", _fake_engine(calls)))
    with env.client as client:
        client.put("/api/admin/alias-correction/settings", headers=env.admin, json={"t_same": 0.9, "t_keep": 0.8, "t_drop": 0.2, "t_c": 0.7})
        assert acs._SWEEP_LOCK.acquire(blocking=False)
        try:
            busy = client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": SHARED_NUMBER})
            assert (busy.status_code, busy.json()["error"]) == (409, "sweep_running")
            assert client.get("/api/admin/alias-correction/report", headers=env.admin).json()["running"] is True
        finally:
            acs._SWEEP_LOCK.release()
        assert client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": "nope"}).status_code == 404
        started = client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": SHARED_NUMBER})
        assert started.status_code == 202 and started.json() == {"started": True, "kb": SHARED_NUMBER, "no_key": False}
        rep = _wait_for_sweep(client, env.admin, 0)
        assert rep["last_sweep"]["trigger"] == "admin" and rep["last_sweep"]["requests"] == 1 and len(calls) == 1
        # The scope of the last sweep has the public number and the label, not the internal ID.
        assert rep["last_sweep"]["kb_scope"] == SHARED_NUMBER and rep["last_sweep"]["scope"] == {"all": False, "knowledge_bases": [{"kb": SHARED_NUMBER, "label": "Shared Research"}], "other_personal": 0}
        case = _case_of(env, SHARED_KB, env.shared[0].id)
        assert (case["status"], case["proposal"]) == ("proposed", "move")
        # A stored setting out of its range: the request gets 409 and no sweep starts.
        conn = _conn(env)
        try:
            conn.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, '0', 1, 1) ON CONFLICT(key) DO UPDATE SET value='0'", (store.SETTINGS_PREFIX + "required_streak.move",))
            conn.commit()
        finally:
            conn.close()
        bad = client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": "all"})
        assert (bad.status_code, bad.json()["error"]) == (409, "invalid_stored_setting")
        assert acs.sweep_is_running() is False
        assert client.get("/api/admin/alias-correction/report", headers=env.admin).status_code == 409
    assert graph_maintenance.AUDIT_SWEEP in _audit_actions(env)


def test_the_sweep_request_takes_the_lock_and_the_thread_releases_it(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock is taken in the request: a second request before the thread runs gets 409, and a failure of the thread releases the lock."""
    import threading

    gate = threading.Event()
    done = threading.Event()
    real_worker = graph_maintenance._sweep_worker

    def held_worker(*args: Any) -> None:
        gate.wait(10)
        try:
            real_worker(*args)
        finally:
            done.set()

    def no_database(*_a: Any, **_kw: Any) -> Any:
        raise sqlite3.OperationalError("unable to open")

    monkeypatch.setattr(graph_maintenance, "sweep_engine", lambda settings: ("", None))
    monkeypatch.setattr(graph_maintenance, "_sweep_worker", held_worker)
    with env.client as client:
        first = client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": SHARED_NUMBER})
        assert first.status_code == 202 and first.json()["no_key"] is True
        assert client.get("/api/admin/alias-correction/report", headers=env.admin).json()["running"] is True
        second = client.post("/api/admin/alias-correction/sweep", headers=env.admin, json={"kb": SHARED_NUMBER})
        assert (second.status_code, second.json()["error"]) == (409, "sweep_running")
        # The thread cannot open the database: it releases the lock.
        monkeypatch.setattr(graph_maintenance.dbm, "connect_existing", no_database)
        gate.set()
        assert done.wait(10)
        assert acs.sweep_is_running() is False


def test_verdict_rollback_and_confirm_through_http(env: Any) -> None:
    x, y = env.shared
    case = _case_of(env, SHARED_KB, x.id)
    base = f"/api/v1/kbs/{SHARED_NUMBER}/alias-correction"
    with env.client as client:
        listed = client.get(f"{base}/cases", headers=env.admin).json()
        view = listed["cases"][0]
        assert view["alias"] == "VMware" and view["holder"]["name"] == "Broadcom" and view["others"][0]["name"] == "VMware" and view["open"] is True
        assert client.post(f"{base}/cases/{case['id']}/verdict", headers=env.admin, json={"verdict": "apply"}).json()["error"]["code"] == "action_required"
        assert client.post(f"{base}/cases/{case['id']}/verdict", headers=env.admin, json={"verdict": "apply", "action": "move"}).status_code == 400
        assert client.post(f"{base}/cases/999999/verdict", headers=env.admin, json={"verdict": "reject"}).status_code == 404
        unsure = client.post(f"{base}/cases/{case['id']}/verdict", headers=env.admin, json={"verdict": "unsure", "note": "later"})
        assert unsure.status_code == 200 and unsure.json()["case"]["verdicts"]["own"]["verdict"] == "unsure" and unsure.json()["case"]["open"] is True

        applied = client.post(f"{base}/cases/{case['id']}/verdict", headers=env.admin, json={"verdict": "apply", "action": "move", "target_entity_id": y.id})
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert body["result"]["status"] == "applied" and body["case"]["status"] == "applied"
        assert "VMware" not in body["case"]["holder"]["aliases"] and body["case"]["exclusion"]["alias"] == "VMware"
        action_id = body["result"]["action_id"]
        assert client.post(f"{base}/cases/{case['id']}/verdict", headers=env.admin, json={"verdict": "reject"}).json()["error"]["code"] == "case_closed"
        # The own action of a person: another person must confirm it.
        assert client.post(f"{base}/actions/{action_id}/confirm", headers=env.admin).json()["error"]["code"] == "own_action"
        # The action of another knowledge base is not found through this path.
        assert client.post(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/actions/{action_id}/rollback", headers=env.alice).status_code == 404

        rolled = client.post(f"{base}/actions/{action_id}/rollback", headers=env.admin)
        assert rolled.status_code == 200
        assert rolled.json()["result"]["restored"] is True and "VMware" in rolled.json()["case"]["holder"]["aliases"]
        assert rolled.json()["case"]["exclusion"] is None and rolled.json()["case"]["status"] == "rolled_back"
        assert client.post(f"{base}/actions/{action_id}/rollback", headers=env.admin).json()["error"]["code"] == "already_rolled_back"

        # An automatic correction gets a confirm from a person.
        ax, _ay = env.private
        auto_case = _case_of(env, ALICE_KB, ax.id)
        conn = _conn(env)
        try:
            res = ac.apply_case(conn, auto_case["id"], action="remove", actor=acs.AUTO_ACTOR, account_id=None)
        finally:
            conn.close()
        auto_list = client.get(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/cases?auto=1", headers=env.alice).json()["cases"]
        assert [c["id"] for c in auto_list] == [auto_case["id"]] and auto_list[0]["actions"][0]["actor"] == "auto"
        confirmed = client.post(f"/api/v1/kbs/{ALICE_NUMBER}/alias-correction/actions/{res.action_id}/confirm", headers=env.alice)
        assert confirmed.status_code == 200 and confirmed.json()["case"]["verdicts"]["own"]["verdict"] == "confirm"
        assert confirmed.json()["case"]["verdicts"]["counts"] == {"confirm": 1}


# --- broken reference cleanup -----------------------------------------------


def _graph_fixture(conn: sqlite3.Connection) -> None:
    """Knowledge base 11 with each kind of broken reference; knowledge base 12 with no document."""
    dbm.insert_document(conn, Document(id="doc_ok", title="ok", raw_text="ok", fetched_at=1.0, content_hash="ok"), kb_id=SHARED_KB)
    dbm.upsert_entity(conn, Entity(id="ent_ok", type="Org", name="Kept", sources=["doc_ok"]), kb_id=SHARED_KB)
    dbm.upsert_entity(conn, Entity(id="ent_stale", type="Org", name="Stale", sources=["doc_ok", "doc_gone"]), kb_id=SHARED_KB)
    dbm.upsert_entity(conn, Entity(id="ent_ghost", type="Org", name="Ghost", sources=["doc_gone"]), kb_id=SHARED_KB)
    dbm.upsert_relation(conn, Relation(id="rel_ok", type="uses", source_id="ent_ok", target_id="ent_stale", sources=["doc_ok"]), kb_id=SHARED_KB)
    dbm.upsert_relation(conn, Relation(id="rel_ghost", type="uses", source_id="ent_ok", target_id="ent_ghost", sources=["doc_ok"]), kb_id=SHARED_KB)
    dbm.upsert_relation(conn, Relation(id="rel_stale", type="cites", source_id="ent_stale", target_id="ent_ok", sources=["doc_gone"]), kb_id=SHARED_KB)
    dbm.upsert_relation(conn, Relation(id="rel_half", type="near", source_id="ent_stale", target_id="ent_ok", sources=["doc_ok", "doc_gone"]), kb_id=SHARED_KB)
    for owner in ("ent_ok", "ent_ghost", "nobody"):
        conn.execute("INSERT INTO embeddings (owner_id, kb_id, space_id, dim, vector, model, updated_at) VALUES (?, ?, '', 1, x'00000000', 'm', 1)", (owner, SHARED_KB))
    _kb(conn, 12, (1 << 56) | 12, "Empty", account_id=None, personal=False, public=True)
    dbm.upsert_entity(conn, Entity(id="ent_lonely", type="Org", name="Lonely", sources=["doc_x"]), kb_id=12)
    conn.commit()


def _dump(conn: sqlite3.Connection) -> list[Any]:
    return [list(map(tuple, conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall())) for t in ("entities", "relations", "embeddings", "entities_fts")]


@pytest.mark.parametrize("kb_id", [SHARED_KB, 12, None])
def test_heal_graph_dry_run_changes_nothing_and_gives_the_counts_of_the_run(tmp_path: Path, kb_id: int | None) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    _kb(conn, SHARED_KB, (1 << 56) | 11, "Shared", account_id=None, personal=False, public=True)
    _graph_fixture(conn)
    before = _dump(conn)
    checked = dbm.heal_graph(conn, kb_id=kb_id, dry_run=True)
    assert _dump(conn) == before and not conn.in_transaction
    healed = dbm.heal_graph(conn, kb_id=kb_id)
    assert checked == healed
    assert _dump(conn) != before
    if kb_id == SHARED_KB:
        assert healed["ghost_entities_pruned"] == 1 and healed["stale_entity_sources_cleaned"] == 2 and healed["dangling_relations_removed"] == 2 and healed["orphan_embeddings_removed"] == 1
    # A second run finds nothing more to remove.
    again = dbm.heal_graph(conn, kb_id=kb_id, dry_run=True)
    assert sum(v for k, v in again.items() if k != "fts_reindexed") == 0
    conn.close()


def test_the_dry_run_of_many_knowledge_bases_reads_once_and_gives_the_counts_of_each_dry_run(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    _kb(conn, SHARED_KB, (1 << 56) | 11, "Shared", account_id=None, personal=False, public=True)
    _graph_fixture(conn)
    kb_ids = [SHARED_KB, 12, 0, 99]
    many = dbm.heal_graph_dry_run_many(conn, kb_ids)
    assert many == {k: dbm.heal_graph(conn, kb_id=k, dry_run=True) for k in kb_ids}
    assert many[SHARED_KB]["ghost_entities_pruned"] == 1 and many[12]["ghost_entities_pruned"] == 1
    conn.close()


def test_the_cleanup_route_checks_then_runs_and_writes_admin_audit(env: Any) -> None:
    conn = _conn(env)
    try:
        _graph_fixture(conn)
    finally:
        conn.close()
    with env.client as client:
        check = client.get(f"/api/admin/graph/references?kb={SHARED_NUMBER}", headers=env.admin).json()
        assert check["dry_run"] is True and check["counts"]["ghost_entities_pruned"] == 1
        again = client.get(f"/api/admin/graph/references?kb={SHARED_NUMBER}", headers=env.admin).json()
        assert again["counts"] == check["counts"]
        run = client.post("/api/admin/graph/references/cleanup", headers=env.admin, json={"kb": SHARED_NUMBER}).json()
        assert run["dry_run"] is False and run["counts"] == check["counts"] and run["broken_references"] == check["broken_references"]
        assert client.get(f"/api/admin/graph/references?kb={SHARED_NUMBER}", headers=env.admin).json()["broken_references"] == 0
        assert client.post("/api/admin/graph/references/cleanup", headers=env.admin, json={"kb": SHARED_NUMBER, "x": 1}).status_code == 400
        assert set(client.get("/api/admin/graph/references?kb=all", headers=env.admin).json()["counts"]) == set(check["counts"])
    assert graph_maintenance.AUDIT_CLEANUP in _audit_actions(env)


# --- graph bundle export -----------------------------------------------------


def test_the_graph_bundle_exports_the_alias_correction_tables_without_account_note_and_text(tmp_path: Path) -> None:
    source = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(source)
    x, y = _pair(source, 0, "Broadcom", "VMware", doc_id="doc_b")
    case_id = ac.detect(source, 0).created[0]
    evidence = [{"document_id": "doc_b", "title": "About Broadcom", "extracted": {"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}, "windows": ["RAW TEXT WINDOW MUST NOT BE EXPORTED"]}]
    store.set_case_build(source, case_id, snapshot={"holder": {"name": "Broadcom"}}, evidence=evidence, rule_version="r1")
    store.insert_query(source, case_id=case_id, engine="gemini-decisions", model="gemini-decision-1", status="ok", answers={"a": 1}, input_tokens=10, latency_ms=5.0, sweep_id=None)
    store.set_verdict(source, case_id=case_id, account_id=2, verdict="unsure", note="PRIVATE NOTE")
    source.commit()
    res = ac.apply_case(source, case_id, action="move", target_entity_id=y.id, actor="account:2", account_id=2)
    ac.rollback_action(source, res.action_id, by="account:5")
    export = sqlite3.connect(":memory:")
    summary = export_review_evidence(source, export, settings=SimpleNamespace(), data_dir=tmp_path, entity_ids={x.id, y.id}, document_ids={"doc_b"}, now_epoch=time.time())
    assert summary["schema_version"] == REVIEW_SCHEMA_VERSION == 6 and summary["alias_correction_cases"] == 1
    tables = {r[0] for r in export.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"review_alias_correction_cases", "review_alias_correction_queries", "review_alias_correction_actions", "review_alias_correction_verdicts"} <= tables
    blob = json.dumps([list(map(list, export.execute(f"SELECT * FROM {t}").fetchall())) for t in sorted(tables)], ensure_ascii=False)
    assert "RAW TEXT WINDOW" not in blob and "PRIVATE NOTE" not in blob and "account:" not in blob
    evidence_out = json.loads(export.execute("SELECT evidence FROM review_alias_correction_cases").fetchone()[0])
    assert evidence_out == [{"document_id": "doc_b", "title": "About Broadcom", "extracted": {"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}, "windows": 1}]
    assert export.execute("SELECT contributor, verdict FROM review_alias_correction_verdicts").fetchall() == [(1, "apply")]
    assert export.execute("SELECT actor, rolled_back_by FROM review_alias_correction_actions").fetchall() == [("contributor:1", "contributor:2")]
    assert export.execute("SELECT COUNT(*) FROM review_alias_correction_queries").fetchone()[0] == 1
    meta = json.loads(export.execute("SELECT value FROM review_meta WHERE key='alias_correction'").fetchone()[0])
    assert meta["cases"] == 1 and meta["actions"] == 1
    # A case of an entity that is not in the bundle stays out.
    other = sqlite3.connect(":memory:")
    assert export_review_evidence(source, other, settings=SimpleNamespace(), data_dir=tmp_path, entity_ids=set(), document_ids=set(), now_epoch=time.time())["alias_correction_cases"] == 0
    source.close()


def test_the_notification_of_an_automatic_correction_gets_the_database_file_and_never_fails_the_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.notifications import events

    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(events, "alias_correction_auto", lambda db_file, **kw: seen.append((str(db_file), kw)))
    acs.notify_auto_correction(conn, {"id": 5, "kb_id": 0, "alias": "VMware"})
    assert seen == [(str(tmp_path / "claire.db"), {"kb_id": 0, "case_id": 5})]

    def broken(db_file: Any, **kw: Any) -> None:
        raise RuntimeError("client.db is broken")

    monkeypatch.setattr(events, "alias_correction_auto", broken)
    acs.notify_auto_correction(conn, {"id": 6, "kb_id": 0, "alias": "VMware"})  # logged, no exception
    conn.close()
