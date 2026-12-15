"""Bilateral seed-entity automatic contribution, search-only validation, moderator private auto-denials, and schema v90 migration."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.test_contributions import _graph, world  # noqa: F401 (fixtures)

from claire.collaboration import auto_contribution, contributions, theme_judgement
from claire.core import ids
from claire.ontology.base import normalize_name
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager, _stored_seed_entities

ANN, BEN, CHO = 2, 3, 4
KOREA = ["Korea", "Seoul", "Busan"]
SPACE = ["Mars", "Jupiter", "Saturn"]


def _seed_personal_entity(
    world,
    account_id: int,
    *,
    name: str,
    entity_type: str = "Concept",
    aliases: list[str] | None = None,
    worldview: str | None = "real",
    sources: list[str] | None = None,
    entity_id: str | None = None,
) -> None:
    kb_id = world.manager.personal_kb_for(account_id).id
    conn = dbm.connect(world.settings.db_file)
    try:
        eid = entity_id or f"ent_{account_id}_{entity_type}_{normalize_name(name)}"
        conn.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, worldview, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1) "
            "ON CONFLICT(id) DO UPDATE SET aliases=excluded.aliases, sources=excluded.sources, worldview=excluded.worldview",
            (eid, kb_id, entity_type, name, normalize_name(name), json.dumps(aliases or []), json.dumps(sources or []), worldview),
        )
        conn.commit()
    finally:
        conn.close()


def _document(
    world,
    account_id: int,
    name: str,
    entities: list[str],
    *,
    entity_type: str = "Concept",
    aliases: dict[str, list[str]] | None = None,
    worldviews: dict[str, str | None] | None = None,
    source_type: str = "web",
    url: bool = True,
    hidden: int = 0,
    extraction_status: str = "extracted",
) -> str:
    """Insert a personal KB document with extraction and entities."""
    kb_id = world.manager.personal_kb_for(account_id).id
    document_id = f"doc_{name}"
    address = f"https://example.org/{name}" if url else None
    aliases = aliases or {}
    worldviews = worldviews or {}
    ext_entities = []
    for e in entities:
        wv = worldviews.get(e, "real")
        entry: dict = {"name": e, "type": entity_type, "aliases": aliases.get(e, []), "observations": [f"{e} in {name}."]}
        if wv is not None:
            entry["worldview"] = wv
        ext_entities.append(entry)
    extraction = {"summary": name, "key_claims": [], "entities": ext_entities, "relations": []}
    conn = dbm.connect(world.settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, raw_text, url, canonical_url, source_type, content_hash, hidden, extraction_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (document_id, kb_id, name, f"The text of {name}.", address, address, source_type, f"hash-{name}", hidden, extraction_status),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'test', ?, ?)",
            (kb_id, document_id, json.dumps(extraction), time.time()),
        )
        for entity in entities:
            wv = worldviews.get(entity, "real")
            row = conn.execute("SELECT id, sources, aliases FROM entities WHERE kb_id=? AND type=? AND norm_name=?", (kb_id, entity_type, normalize_name(entity))).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, worldview, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1)",
                    (f"ent_{account_id}_{entity_type}_{normalize_name(entity)}", kb_id, entity_type, entity, normalize_name(entity), json.dumps(aliases.get(entity, [])), json.dumps([document_id]), wv),
                )
            else:
                merged_sources = list(dict.fromkeys([*json.loads(row["sources"] or "[]"), document_id]))
                merged_aliases = list(dict.fromkeys([*json.loads(row["aliases"] or "[]"), *aliases.get(entity, [])]))
                conn.execute("UPDATE entities SET sources=?, aliases=? WHERE id=?", (json.dumps(merged_sources), json.dumps(merged_aliases), row["id"]))
        conn.commit()
    finally:
        conn.close()
    return document_id


def _number(world, account_id: int) -> str:
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        return ids.format_public_id(int(conn.execute("SELECT public_id FROM accounts WHERE id=?", (account_id,)).fetchone()[0]))
    finally:
        conn.close()


def _contributions(world, kb_id: int) -> list[tuple]:
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        return [(r["source_document_id"], r["origin"], r["state"], r["approved_at"] is not None) for r in kb_collab.list_contributions(conn, kb_id)]
    finally:
        conn.close()


def test_e2e_bilateral_seed_auto_contribution_and_exclusions(world) -> None:
    """Bilateral exact + alias seed matching runs locally without server switch, respects modes/blocks/uploads/exclusions, and requires no step-up."""
    client = world.client

    # Seed entities in Ann's and Ben's personal KBs.
    _seed_personal_entity(world, ANN, name="Korea")
    _seed_personal_entity(world, ANN, name="VMware ESXi", aliases=["ESXi"])
    _seed_personal_entity(world, ANN, name="Korea", entity_type="Person")

    match = _document(world, BEN, "match", KOREA)
    alias_doc = _document(world, BEN, "alias_doc", ["ESXi"])
    person_doc = _document(world, BEN, "person_doc", ["Korea"], entity_type="Person")
    blocked = _document(world, BEN, "blocked", KOREA)
    _document(world, BEN, "pasted", KOREA, source_type="text", url=False)
    upload = _document(world, BEN, "upload", KOREA, source_type="pdf", url=False)
    _document(world, BEN, "hidden", KOREA, hidden=1)
    _document(world, BEN, "pending_doc", KOREA, extraction_status="pending")
    _document(world, BEN, "space", SPACE)

    # Initial GET /api/auto-rule returns server_switch=False, rule=None, empty matches.
    assert client.get("/api/auto-rule", headers=world.ben).json() == {
        "server_switch": False,
        "rule": None,
        "matches": {"edges": [], "matched_kbs": [], "candidates": []},
    }

    # Ann sets seeds on Cities (where Ben is already an active member -> mode "direct") and creates Virt (Ben not a member -> mode "pending") and PersonKB (type Person).
    assert client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}]}, headers=world.ann).status_code == 200
    virt = client.post("/kb", json={"label": "Virtualization", "knowledge_type": "real", "seed_entities": [{"type": "Concept", "name": "VMware ESXi"}]}, headers=world.ann).json()["knowledge_base"]
    person_kb = client.post("/kb", json={"label": "People", "knowledge_type": "real", "seed_entities": [{"type": "Person", "name": "Korea"}]}, headers=world.ann).json()["knowledge_base"]

    # Ben blocks one document.
    assert client.put(f"/api/contribution-blocks/{blocked}", headers=world.ben).json() == {"ok": True, "document": blocked, "blocked": True}

    # Personal seed search finds Korea (matching Cities) and ESXi (alias-matching Virtualization), omitting People because Concept != Person.
    search_res = client.get("/api/seed-entities/search?scope=personal&q=esx", headers=world.ben)
    assert search_res.status_code == 200
    assert search_res.json()["entities"] == [
        {"type": "Concept", "name": "ESXi", "norm_name": "esxi", "aliases": [], "source": "personal_kb", "matching_kb_count": 1},
    ]
    search_korea = client.get("/api/seed-entities/search?scope=personal&q=Korea", headers=world.ben).json()["entities"]
    by_type = {e["type"]: e for e in search_korea}
    assert by_type["Concept"]["matching_kb_count"] == 1
    assert by_type["Person"]["matching_kb_count"] == 1

    # Dry run shows exact + alias edges and eligible candidates (excluding blocked, pasted, hidden, pending, upload, space).
    payload = {
        "state": "active",
        "include_uploads": False,
        "seed_entities": [{"type": "Concept", "name": "Korea"}, {"type": "Concept", "name": "ESXi"}],
        "excluded_kbs": [],
    }
    dry = client.post("/api/auto-rule/dry-run", json=payload, headers=world.ben)
    assert dry.status_code == 200, dry.text
    dry_json = dry.json()
    assert dry_json["server_switch"] is False
    edges = {(e["user_name"], e["kb_label"], e["kb_seed_name"], e["match_kind"], e["excluded"]) for e in dry_json["matches"]["edges"]}
    assert edges == {
        ("Korea", "Cities", "Korea", "exact", False),
        ("ESXi", "Virtualization", "VMware ESXi", "alias", False),
    }
    matched_kbs = {k["label"]: (k["mode"], k["excluded"], k["candidate_count"]) for k in dry_json["matches"]["matched_kbs"]}
    assert matched_kbs == {"Cities": ("direct", False, 1), "Virtualization": ("pending", False, 1)}
    assert {(c["document"], c["kb_label"]) for c in dry_json["matches"]["candidates"]} == {(match, "Cities"), (alias_doc, "Virtualization")}

    # PUT /api/auto-rule requires NO step-up (bearer auth succeeds) and runs immediately even with server_switch=False!
    saved = client.put("/api/auto-rule", json=payload, headers=world.ben)
    assert saved.status_code == 200, saved.text
    saved_json = saved.json()
    assert saved_json["ok"] is True and saved_json["server_switch"] is False and saved_json["contributions"] == 2
    assert _contributions(world, world.kb["id"]) == [(match, "auto", "visible", False)]
    assert _contributions(world, virt["id"]) == [(alias_doc, "auto", "pending", False)]
    assert _contributions(world, person_kb["id"]) == []
    assert set(_graph(world, world.kb["id"])[0]) == set(KOREA)

    # Excluding Virtualization keeps it in edges/matched_kbs with excluded=True, candidate_count=0, and skips future uploads.
    excl_payload = {
        "state": "active",
        "include_uploads": True,
        "seed_entities": [{"type": "Concept", "name": "Korea"}, {"type": "Concept", "name": "ESXi"}],
        "excluded_kbs": [virt["number"]],
    }
    dry_excl = client.post("/api/auto-rule/dry-run", json=excl_payload, headers=world.ben).json()
    virt_kb_info = next(k for k in dry_excl["matches"]["matched_kbs"] if k["number"] == virt["number"])
    assert (virt_kb_info["excluded"], virt_kb_info["candidate_count"]) == (True, 0)
    assert next(e for e in dry_excl["matches"]["edges"] if e["kb_number"] == virt["number"])["excluded"] is True
    assert [(c["document"], c["kb_label"]) for c in dry_excl["matches"]["candidates"]] == [(upload, "Cities")]

    saved_excl = client.put("/api/auto-rule", json=excl_payload, headers=world.ben)
    assert saved_excl.status_code == 200 and saved_excl.json()["contributions"] == 1
    assert _contributions(world, world.kb["id"]) == [(match, "auto", "visible", False), (upload, "auto", "visible", False)]
    assert [e["number"] for e in saved_excl.json()["rule"]["excluded_kbs"]] == [virt["number"]]

    # Cho (moderator/founder) creates a new shared KB matching Korea -> _after_kb_founded runs Ben's rule immediately.
    _seed_personal_entity(world, CHO, name="Korea")
    peninsula = client.post("/kb", json={"label": "Peninsula", "knowledge_type": "real", "seed_entities": [{"type": "Concept", "name": "Korea"}]}, headers=world.cho).json()["knowledge_base"]
    assert _contributions(world, peninsula["id"]) == [(match, "auto", "pending", False), (upload, "auto", "pending", False)]
    assert person_doc not in {c[0] for c in _contributions(world, peninsula["id"])}

    # Reviewer rejects one -> it is never auto-contributed again.
    pen_pending = client.get(f"/kb/{peninsula['number']}/contributions?state=pending", headers=world.cho).json()["contributions"]
    target_c = next(c for c in pen_pending if c["title"] == "match")
    assert client.patch(f"/kb/{peninsula['number']}/contributions/{target_c['number']}", json={"action": "reject", "reason": "off_subject"}, headers=world.cho).status_code == 200
    assert client.put("/api/auto-rule", json=excl_payload, headers=world.ben).json()["contributions"] == 0
    assert (match, "auto", "rejected", False) in _contributions(world, peninsula["id"])


def test_bilateral_worldview_firewall_and_reputation_limits(world) -> None:
    """Unit worldview filters matched entities per document; firewall refusals and reputation limits apply."""
    _seed_personal_entity(world, ANN, name="Korea")
    _seed_personal_entity(world, ANN, name="Dragon")
    assert world.client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}]}, headers=world.ann).status_code == 200
    fic_kb = world.client.post("/kb", json={"label": "FicLore", "knowledge_type": "fictional", "seed_entities": [{"type": "Concept", "name": "Dragon"}]}, headers=world.ann).json()["knowledge_base"]

    # Mixed documents: fic_korea has Korea with worldview=fictional (no real unit); real_korea has a real statement about Korea; unjudged_korea has unjudged Korea (refused by firewall).
    _document(world, BEN, "fic_korea", ["Korea"], worldviews={"Korea": "fictional"})
    unjudged = _document(world, BEN, "unjudged_korea", ["Korea"], worldviews={"Korea": None})
    real_korea = _document(world, BEN, "real_korea", ["Korea"], worldviews={"Korea": "real"})
    fic_dragon = _document(world, BEN, "fic_dragon", ["Dragon"], worldviews={"Dragon": "fictional"})
    # Ensure Korea entity starts unjudged/fictional in personal KB while doc_real_korea asserts a real statement about Korea.
    conn_fix = dbm.connect(world.settings.db_file)
    try:
        ben_pkb = world.manager.personal_kb_for(BEN).id
        korea_eid = f"ent_{BEN}_Concept_korea"
        conn_fix.execute("UPDATE entities SET worldview='fictional' WHERE id=?", (korea_eid,))
        conn_fix.execute(
            "INSERT INTO propositions (id, kb_id, subject_entity_id, predicate, literal_text, origin, recorded_at, worldview) VALUES ('prop_real_korea', ?, ?, 'described_as', 'country', 'asserted', 1.0, 'real')",
            (ben_pkb, korea_eid),
        )
        conn_fix.execute(
            "INSERT INTO proposition_evidence (proposition_id, kb_id, document_id, quote, recorded_at, worldview) VALUES ('prop_real_korea', ?, ?, 'Korea is a country.', 1.0, 'real')",
            (ben_pkb, real_korea),
        )
        # Keep doc_unjudged_korea genuinely unjudged in entities/extractions by using its own distinct entity.
        conn_fix.commit()
    finally:
        conn_fix.close()
    # Give unjudged its own unjudged entity so it passes seed matching for unjudged_korea? Wait: unjudged_korea also has Korea, and since Korea is fictional, unjudged_korea has no real unit for Korea!
    # To test firewall refusal on unjudged, use a separate entity "Busan" that is unjudged (worldview=None) on Cities!
    _seed_personal_entity(world, ANN, name="Busan")
    assert world.client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}, {"type": "Concept", "name": "Busan"}]}, headers=world.ann).status_code == 200
    unjudged_busan = _document(world, BEN, "unjudged_busan", ["Busan"], worldviews={"Busan": None})

    rule = {
        "state": "active",
        "include_uploads": False,
        "seed_entities": [{"type": "Concept", "name": "Korea"}, {"type": "Concept", "name": "Busan"}, {"type": "Concept", "name": "Dragon"}],
        "excluded_kbs": [],
    }
    dry = world.client.post("/api/auto-rule/dry-run", json=rule, headers=world.ben).json()
    cands = {(c["document"], c["kb_label"]) for c in dry["matches"]["candidates"]}
    # fic_korea (fictional unit) does not match real Cities; unjudged_busan fails firewall (worldview_unjudged) and is omitted.
    assert cands == {(real_korea, "Cities"), (fic_dragon, "FicLore")}

    # Ensure unjudged is rejected by transfer_preview in candidates() too.
    assert unjudged not in {c["document"] for c in dry["matches"]["candidates"]}
    assert unjudged_busan not in {c["document"] for c in dry["matches"]["candidates"]}

    # Reputation low pauses bilateral matching.
    conn = dbm.connect(world.settings.db_file)
    try:
        now_ts = time.time()
        for i in range(10):
            conn.execute(
                "INSERT INTO kb_contributions (public_id, kb_id, document_id, origin, contributor_account_id, state, decision_reason, decided_at, contributed_at, updated_at) "
                "VALUES (?, ?, NULL, 'direct', ?, 'rejected', 'spam', ?, ?, ?)",
                (900000000000000000 + i, fic_kb["id"], BEN, now_ts, now_ts, now_ts),
            )
        conn.commit()
        saved_low = auto_contribution.bilateral_matches(conn, BEN, {"include_uploads": False, "seed_entities": [{"type": "Concept", "name": "Korea", "norm_name": "korea", "aliases": []}], "excluded_kb_ids": []})
        assert saved_low["candidates"] == []
        assert len(saved_low["matched_kbs"]) == 1 and saved_low["matched_kbs"][0]["candidate_count"] == 0
    finally:
        conn.close()


def test_moderator_private_auto_denials_and_silent_omission(world) -> None:
    """Moderator denials block future auto-contributions privately and silently disappear from search/rule matches."""
    client = world.client
    ben_number = _number(world, BEN)
    _seed_personal_entity(world, ANN, name="Korea")
    assert client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}]}, headers=world.ann).status_code == 200
    doc1 = _document(world, BEN, "doc1", KOREA)

    # Non-moderator gets 403 on auto-denials routes.
    assert client.get(f"{world.base}/auto-denials", headers=world.ben).status_code == 403
    assert client.put(f"{world.base}/auto-denials/{ben_number}", headers=world.ben).status_code == 403

    # Ben activates rule -> doc1 is auto-contributed to Cities.
    rule = {"state": "active", "include_uploads": False, "seed_entities": [{"type": "Concept", "name": "Korea"}], "excluded_kbs": []}
    assert client.put("/api/auto-rule", json=rule, headers=world.ben).json()["contributions"] == 1
    assert _contributions(world, world.kb["id"]) == [(doc1, "auto", "visible", False)]

    # Moderator lists auto-denials (sees Ben as contributor), then privately denies Ben (NO step-up needed).
    before = client.get(f"{world.base}/auto-denials", headers=world.ann)
    assert before.status_code == 200
    assert before.json()["denials"] == []
    assert [c["account"] for c in before.json()["contributors"]] == [ben_number]

    denied = client.put(f"{world.base}/auto-denials/{ben_number}", headers=world.ann)
    assert denied.status_code == 200 and denied.json() == {"ok": True, "denied": True}

    after = client.get(f"{world.base}/auto-denials", headers=world.ann).json()
    assert [d["account"] for d in after["denials"]] == [ben_number]
    assert after["contributors"][0]["denied"] is True

    # Existing contribution stays (future-only!).
    assert _contributions(world, world.kb["id"]) == [(doc1, "auto", "visible", False)]

    # A new matching document from Ben does NOT auto-contribute to Cities, and Cities is SILENTLY omitted from search & /api/auto-rule*!
    doc2 = _document(world, BEN, "doc2", KOREA)
    assert client.get("/api/seed-entities/search?scope=personal&q=Korea", headers=world.ben).json()["entities"][0]["matching_kb_count"] == 0
    rule_view = client.get("/api/auto-rule", headers=world.ben).json()
    assert rule_view["matches"] == {"edges": [], "matched_kbs": [], "candidates": []}
    dry = client.post("/api/auto-rule/dry-run", json=rule, headers=world.ben).json()
    assert dry["matches"] == {"edges": [], "matched_kbs": [], "candidates": []}
    assert client.put("/api/auto-rule", json=rule, headers=world.ben).json()["contributions"] == 0
    assert _contributions(world, world.kb["id"]) == [(doc1, "auto", "visible", False)]

    # Moderator re-allows Ben -> Cities reappears and doc2 is auto-contributed.
    allowed = client.delete(f"{world.base}/auto-denials/{ben_number}", headers=world.ann)
    assert allowed.status_code == 200 and allowed.json() == {"ok": True, "denied": False}
    assert client.get("/api/seed-entities/search?scope=personal&q=Korea", headers=world.ben).json()["entities"][0]["matching_kb_count"] == 1
    assert client.put("/api/auto-rule", json=rule, headers=world.ben).json()["contributions"] == 1
    assert _contributions(world, world.kb["id"]) == [(doc1, "auto", "visible", False), (doc2, "auto", "visible", False)]

    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        actions = [r["action"] for r in kb_collab.list_moderation_log(conn, world.kb["id"]) if r["action"] in ("auto_deny", "auto_allow")]
        assert actions == ["auto_deny", "auto_allow"]
    finally:
        conn.close()


def test_structured_seed_validation_across_http_and_v1_and_removed_threshold(world) -> None:
    """HTTP/v1 endpoints enforce structured {type, name} search-only validation against the allowed DB pool and reject seed_match_threshold."""
    client = world.client
    _seed_personal_entity(world, ANN, name="SharedOnly")
    _seed_personal_entity(world, BEN, name="PersonalOnly")

    # Shared search pool includes target KB + personal KB + public shared KBs.
    shared_kb = client.post("/kb", json={"label": "SharedPool", "knowledge_type": "real", "seed_entities": [{"type": "Concept", "name": "SharedOnly"}]}, headers=world.ann).json()["knowledge_base"]
    res_shared = client.get(f"/api/seed-entities/search?scope=shared&kb={shared_kb['number']}&q=Only", headers=world.ben).json()["entities"]
    sources = {e["name"]: (e["source"], e["matching_kb_count"]) for e in res_shared}
    assert sources["PersonalOnly"] == ("personal_kb", None)

    # Free-text strings, malformed dicts, >20 items, and entities outside allowed pool are rejected on /kb and /api/auto-rule*.
    for bad in ("Korea", ["Korea"], [{"name": "Korea"}], [{"type": "", "name": "Korea"}]):
        r1 = client.post("/kb", json={"label": "Bad", "knowledge_type": "real", "seed_entities": bad}, headers=world.ben)
        assert (r1.status_code, r1.json()) == (400, {"error": "seed_entities_invalid"})
        r2 = client.put("/api/auto-rule", json={"state": "paused", "include_uploads": False, "seed_entities": bad, "excluded_kbs": []}, headers=world.ben)
        assert (r2.status_code, r2.json()) == (400, {"error": "seed_entities_invalid"})

    too_many = [{"type": "Concept", "name": f"E{i}"} for i in range(21)]
    assert (client.post("/kb", json={"label": "TooMany", "knowledge_type": "real", "seed_entities": too_many}, headers=world.ben).status_code, ) == (400,)
    assert client.post("/kb", json={"label": "TooMany", "knowledge_type": "real", "seed_entities": too_many}, headers=world.ben).json() == {"error": "seed_entities_too_many"}

    # Auto-rule pool is caller's personal KB ONLY -> SharedOnly (in Ann's personal KB) is rejected for Ben!
    r_rule_not_found = client.put("/api/auto-rule", json={"state": "paused", "include_uploads": False, "seed_entities": [{"type": "Concept", "name": "SharedOnly"}], "excluded_kbs": []}, headers=world.ben)
    assert (r_rule_not_found.status_code, r_rule_not_found.json()) == (400, {"error": "seed_entity_not_found"})

    # /api/v1/kbs enforces structured seeds and pool lookup too.
    v1_bad = client.post("/api/v1/kbs", json={"label": "V1Bad", "knowledge_type": "real", "seed_entities": [{"type": "Concept", "name": "MissingEverywhere"}]}, headers=world.ben)
    assert v1_bad.status_code == 400 and v1_bad.json()["error"]["code"] == "seed_entity_not_found"
    v1_ok = client.post("/api/v1/kbs", json={"label": "V1Ok", "knowledge_type": "real", "seed_entities": [{"type": "Concept", "name": "PersonalOnly"}]}, headers=world.ben)
    assert v1_ok.status_code == 201
    assert v1_ok.json()["knowledge_base"]["seed_entities"] == [{"type": "Concept", "name": "PersonalOnly", "norm_name": "personalonly", "aliases": []}]

    # seed_match_threshold is removed from theme_judgement.SETTINGS and rejected by /api/admin/themes/settings.
    assert "seed_match_threshold" not in theme_judgement.SETTINGS
    thr_res = client.put("/api/admin/themes/settings", json={"seed_match_threshold": 0.5}, headers=world.admin)
    assert (thr_res.status_code, thr_res.json()) == (400, {"error": "settings_invalid"})


def test_the_new_document_hook_runs_bilateral_rule_for_that_document_only(world) -> None:
    """New document extraction triggers bilateral auto-contribution for that document only, with server_switch=False."""
    _seed_personal_entity(world, ANN, name="Korea")
    _seed_personal_entity(world, BEN, name="Korea")
    assert world.client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}]}, headers=world.ann).status_code == 200
    rule = {"state": "active", "include_uploads": False, "seed_entities": [{"type": "Concept", "name": "Korea"}], "excluded_kbs": []}
    assert world.client.put("/api/auto-rule", json=rule, headers=world.ben).json()["contributions"] == 0

    personal_id = world.manager.personal_kb_for(BEN).id
    second = _document(world, BEN, "second", KOREA)
    conn = dbm.connect(world.settings.db_file)
    try:
        from claire.ingest.pipeline import _auto_contribute_document

        _auto_contribute_document(conn, world.settings, kb_id=personal_id, document_id=second)
        assert [(r["source_document_id"], r["origin"], r["state"]) for r in kb_collab.list_contributions(conn, world.kb["id"])] == [(second, "auto", "merging")]
    finally:
        conn.close()


def test_mcp_tools_give_candidates_and_submit_with_the_scope_write(world) -> None:
    """Design Section 9.9 rule 7: the AI agent selects with ``contrib_candidates`` (read) and contributes with ``contrib_submit`` (scope ``write``)."""
    from claire.store import themes as themes_store

    _seed_personal_entity(world, ANN, name="Korea")
    _seed_personal_entity(world, ANN, name="Seoul")
    match = _document(world, BEN, "match", KOREA)
    _document(world, BEN, "space", SPACE)
    assert world.client.patch(f"{world.base}/", json={"seed_entities": [{"type": "Concept", "name": "Korea"}, {"type": "Concept", "name": "Seoul"}]}, headers=world.ann).status_code == 200
    conn = dbm.connect(world.settings.db_file)
    try:
        theme = themes_store.create_theme(conn, label="Places", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=world.kb["id"], source="admin", pinned=True)
        conn.commit()
    finally:
        conn.close()
    number = ids.format_public_id(theme["number"])
    readonly, write = world.bearer("ben", "readonly"), world.bearer("ben", "write")

    def _mcp(headers: dict, name: str, arguments: dict) -> dict:
        response = world.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}, headers=headers)
        assert response.status_code == 200, response.text
        return json.loads(response.json()["result"]["content"][0]["text"])

    by_kb = _mcp(readonly, "contrib_candidates", {"kb": world.kb["number"]})
    assert [(t["label"], [(d["document"], d["score"]) for d in t["documents"]]) for t in by_kb["targets"]] == [("Cities", [(match, 1.0)])]
    assert _mcp(readonly, "contrib_candidates", {"theme": number}) == by_kb
    assert _mcp(readonly, "contrib_submit", {"document_ids": [match], "theme": number}) == {"error": "scope_insufficient"}
    made = _mcp(write, "contrib_submit", {"document_ids": [match], "theme": number})
    assert [(i["document"], i["routed_by"], i["targets"]) for i in made["items"]] == [(match, "account", [{"kb": world.kb["number"], "label": "Cities", "state": "pending"}])]


def test_v90_migration_resets_legacy_seeds_pauses_rules_and_removes_threshold(tmp_path: Path) -> None:
    """Upgrading from < v90 clears legacy seed_entities, pauses active rules, deletes seed_match_threshold, and creates v90 tables idempotently."""
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, created_at, updated_at) VALUES (2, 1000002, 'ann', 'member', 'active', 'Ann', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, seed_entities, created_at, updated_at) VALUES (10, 10, 'Legacy', 0, 1, 'real', ?, 1, 1)", (json.dumps(["Korea", "Seoul"]),))
        conn.execute("INSERT INTO kb_auto_rules (account_id, state, to_memberships, to_mutual, include_uploads, updated_at) VALUES (2, 'active', 1, 0, 0, 1.0)")
        conn.execute("INSERT INTO server_settings (key, value, updated_at) VALUES ('seed_match_threshold', '0.5', 1.0)")
        for tbl in ("kb_auto_rule_seeds", "kb_auto_rule_excluded_kbs", "kb_auto_contribution_denials"):
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")
        conn.execute("UPDATE meta SET value='89' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION == 90
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"kb_auto_rule_seeds", "kb_auto_rule_excluded_kbs", "kb_auto_contribution_denials"} <= tables
        assert conn.execute("SELECT seed_entities FROM knowledge_bases WHERE id=10").fetchone()[0] == "[]"
        assert conn.execute("SELECT state FROM kb_auto_rules WHERE account_id=2").fetchone()[0] == "paused"
        assert conn.execute("SELECT 1 FROM server_settings WHERE key='seed_match_threshold'").fetchone() is None
        # Second init_db must NOT wipe newly saved v90 seeds or pause newly activated v90 rules!
        conn.execute("UPDATE knowledge_bases SET seed_entities=? WHERE id=10", (json.dumps([{"type": "Concept", "name": "Korea", "norm_name": "korea", "aliases": []}]),))
        conn.execute("UPDATE kb_auto_rules SET state='active' WHERE account_id=2")
        conn.commit()
    finally:
        conn.close()

    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert conn.execute("SELECT seed_entities FROM knowledge_bases WHERE id=10").fetchone()[0] != "[]"
        assert conn.execute("SELECT state FROM kb_auto_rules WHERE account_id=2").fetchone()[0] == "active"
    finally:
        conn.close()

    # _stored_seed_entities ignores legacy bare strings cleanly while reading structured dicts.
    assert _stored_seed_entities(json.dumps(["Korea", {"type": "Concept", "name": "Seoul", "norm_name": "seoul", "aliases": ["S"]}])) == (
        {"type": "Concept", "name": "Seoul", "norm_name": "seoul", "aliases": ["S"]},
    )
    assert _stored_seed_entities(json.dumps(["Korea"])) == ()
