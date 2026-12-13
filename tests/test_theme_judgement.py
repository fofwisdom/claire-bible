"""Subject judgement and document match (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8.2, 8.3, 8.5; unit CT-5).

Completion criteria: two shared knowledge bases with overlapping entities and the same type are in one theme; with different types they are not; adjustments survive a new run; theme numbers stay across runs; a document with the entities of a theme matches that theme.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from claire.collaboration import contributions
from claire.collaboration import theme_judgement as tj
from claire.core.config import Settings
from claire.ontology.base import normalize_name
from claire.store import db as dbm
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import bearer_headers

KOREA = ["Seoul", "Busan", "Incheon", "Daegu", "Han River", "Jeju"]
SPACE = ["Mars", "Jupiter", "Saturn", "Voyager", "Apollo", "Hubble"]


@pytest.fixture
def env(tmp_path: Path):
    (tmp_path / "data").mkdir()
    settings = Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (2, 902, 'ann', 'member', 'active', 'Ann', 1, 1, 1)")
    conn.commit()
    conn.close()
    return settings, KnowledgeBaseManager(settings)


def _fill(settings: Settings, kb_id: int, names: list[str], *, documents: int = 6, prefix: str = "") -> list[str]:
    """Give a knowledge base ``documents`` visible documents; each entity of ``names`` has all of them as sources, and the first names have more weight."""
    conn = dbm.connect(settings.db_file)
    try:
        doc_ids = [f"doc_{prefix or kb_id}_{i}" for i in range(documents)]
        for doc_id in doc_ids:
            conn.execute("INSERT INTO documents (id, kb_id, title, raw_text, hidden) VALUES (?, ?, ?, 'text', 0)", (doc_id, kb_id, doc_id))
        for rank, name in enumerate(names):
            sources = doc_ids[: max(1, documents - rank)]
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1, 1)",
                (f"ent_{prefix or kb_id}_{rank}", kb_id, name, normalize_name(name), json.dumps(sources)),
            )
        conn.commit()
        return doc_ids
    finally:
        conn.close()


def _run(settings: Settings) -> tj.RunReport:
    conn = dbm.connect(settings.db_file)
    try:
        report = tj.run_judgement(conn)
        conn.commit()
        return report
    finally:
        conn.close()


def _themes(settings: Settings) -> dict[int, dict]:
    """Active themes: number → label, type, and the member knowledge bases (not the excluded rows)."""
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        out = {}
        for theme in themes_store.list_themes(conn):
            if theme["state"] != "active":
                continue
            out[theme["number"]] = {"id": theme["id"], "label": theme["label"], "type": theme["knowledge_type"], "members": sorted(m["kb_id"] for m in themes_store.theme_members(conn, theme["id"]))}
        return out
    finally:
        conn.close()


def test_pure_functions() -> None:
    a = tj.Signature(1, "real", True, {("Concept", "seoul"): 3.0, ("Concept", "busan"): 1.0})
    b = tj.Signature(2, "real", True, {("Concept", "seoul"): 30.0, ("Concept", "busan"): 10.0})
    c = tj.Signature(3, "real", True, {("Concept", "mars"): 2.0})
    idf = tj.idf_table([a, b, c])
    # A key of each signature still counts (the design formula ln(N/df) gives 0 for it).
    assert idf[("Concept", "seoul")] > 0 and idf[("Concept", "mars")] > idf[("Concept", "seoul")]
    # The size of a knowledge base does not change the similarity; other subjects have none.
    assert tj.similarity(a, b, idf) == pytest.approx(1.0) and tj.similarity(a, c, idf) == 0.0
    assert tj.weighted_jaccard({}, {}) == 0.0 and tj.cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    # Average linkage: a and b merge, c stays alone; a high threshold merges nothing.
    assert tj.cluster([a, b, c], idf, 0.25) == [[1, 2], [3]]
    assert tj.cluster([a, c], tj.idf_table([a, c]), 0.25) == [[1], [3]]


def test_same_subject_and_type_make_one_theme_and_the_numbers_stay(env) -> None:
    settings, manager = env
    korea_a = manager.define_kb("Korea A", account_id=1, knowledge_type="real").id
    korea_b = manager.define_kb("Korea B", account_id=2, knowledge_type="real").id
    space = manager.define_kb("Space", account_id=1, knowledge_type="real").id
    korea_fiction = manager.define_kb("Korea stories", account_id=2, knowledge_type="fictional").id
    small = manager.define_kb("Small", account_id=1, knowledge_type="real").id
    _fill(settings, korea_a, KOREA)
    _fill(settings, korea_b, KOREA[:5] + ["Gwangju"], documents=12)
    _fill(settings, space, SPACE)
    _fill(settings, korea_fiction, KOREA)
    _fill(settings, small, KOREA, documents=3)  # fewer than 5 documents: no signature

    report = _run(settings)
    themes = _themes(settings)
    by_members = {tuple(t["members"]): number for number, t in themes.items()}
    # The two knowledge bases about Korea with the type ``real`` are in one theme; the other subject and the other type are not.
    assert set(by_members) == {(korea_a, korea_b), (space,), (korea_fiction,)}
    assert (report.signatures, report.themes_new, report.themes_active) == (4, 3, 3)
    korea_theme = themes[by_members[(korea_a, korea_b)]]
    assert (korea_theme["type"], korea_theme["label"]) == ("real", "Seoul · Busan")
    assert themes[by_members[(korea_fiction,)]]["type"] == "fictional"
    # The label and the top entities come from the summed weights.
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        stored = themes_store.get_theme(conn, korea_theme["id"])
        assert json.loads(stored["top_entities"])[:3] == ["Seoul", "Busan", "Incheon"]
        assert ["Concept", "gwangju"] in json.loads(stored["signature"])
        assert {r["kb_id"] for r in themes_store.load_signatures(conn)} == {korea_a, korea_b, space, korea_fiction}
    finally:
        conn.close()

    # A second run changes nothing: the same numbers, the same members, no new theme.
    again = _run(settings)
    assert _themes(settings) == themes and again.themes_new == 0
    # A new knowledge base about the same subject joins the theme; the number of the theme stays.
    korea_c = manager.define_kb("Korea C", account_id=1, knowledge_type="real").id
    _fill(settings, korea_c, KOREA)
    assert _run(settings).themes_new == 0
    after = _themes(settings)
    assert after[by_members[(korea_a, korea_b)]]["members"] == [korea_a, korea_b, korea_c] and set(after) == set(themes)


def test_admin_adjustments_survive_a_new_run(env) -> None:
    settings, manager = env
    korea_a = manager.define_kb("Korea A", account_id=1, knowledge_type="real").id
    korea_b = manager.define_kb("Korea B", account_id=1, knowledge_type="real").id
    space = manager.define_kb("Space", account_id=1, knowledge_type="real").id
    for kb_id, names in ((korea_a, KOREA), (korea_b, KOREA), (space, SPACE)):
        _fill(settings, kb_id, names)
    _run(settings)
    themes = {tuple(t["members"]): t for t in _themes(settings).values()}
    korea_theme, space_theme = themes[(korea_a, korea_b)]["id"], themes[(space,)]["id"]

    conn = dbm.connect(settings.db_file)
    try:
        # Rename with a lock, pin Space to the theme of Korea, and exclude Korea B from it.
        themes_store.update_theme(conn, korea_theme, label="Korean geography", label_locked=1)
        themes_store.set_admin_member(conn, theme_id=korea_theme, kb_id=space, pinned=True, excluded=False)
        themes_store.set_admin_member(conn, theme_id=korea_theme, kb_id=korea_b, pinned=False, excluded=True)
        conn.commit()
    finally:
        conn.close()
    for _ in range(2):
        _run(settings)
        now = {t["id"]: t for t in _themes(settings).values()}
        # The label stays; the pinned knowledge base stays and is also in its computed theme; the excluded one is not added again.
        assert now[korea_theme]["label"] == "Korean geography"
        assert now[korea_theme]["members"] == [korea_a, space]
        assert now[space_theme]["members"] == [space]
        other = [t for t in now.values() if t["members"] == [korea_b]]
        assert len(other) == 1 and other[0]["id"] not in (korea_theme, space_theme)


def test_personal_knowledge_base_attaches_and_never_makes_a_theme(env) -> None:
    settings, manager = env
    korea = manager.define_kb("Korea", account_id=1, knowledge_type="real").id
    fiction = manager.define_kb("Korea stories", account_id=1, knowledge_type="fictional").id
    personal = manager.define_kb("Ann home", account_id=2, is_personal=True, is_public=True).id
    _fill(settings, korea, KOREA)
    _fill(settings, fiction, KOREA, prefix="f")
    _fill(settings, personal, KOREA)
    _fill(settings, 0, SPACE, prefix="admin")  # the personal knowledge base of the admin: another subject
    _run(settings)
    themes = {t["type"]: t for t in _themes(settings).values()}
    # A public personal knowledge base attaches to the ``real`` theme of its subject, and to no ``fictional`` theme. No theme has only personal knowledge bases.
    assert themes["real"]["members"] == [korea, personal] and themes["fictional"]["members"] == [fiction]
    assert len(_themes(settings)) == 2
    # A private personal knowledge base does not take part.
    manager.update_kb(personal, is_public=False)
    _run(settings)
    assert {t["type"]: t["members"] for t in _themes(settings).values()} == {"real": [korea], "fictional": [fiction]}


MYTHS = ["Zeus", "Hera", "Olympus", "Athena", "Ares"]


def test_personal_knowledge_base_with_real_and_fictional_units_is_in_a_theme_of_each_type(env) -> None:
    """KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10: the ``real`` signature of a personal knowledge base reads its units that are not ``fictional``, the ``fictional`` signature reads its ``fictional`` units, and the knowledge base can be a member of a theme of each type."""
    settings, manager = env
    korea = manager.define_kb("Korea", account_id=1, knowledge_type="real").id
    myths = manager.define_kb("Myths", account_id=1, knowledge_type="fictional").id
    personal = manager.define_kb("Ann home", account_id=2, is_personal=True, is_public=True).id
    _fill(settings, korea, KOREA)
    _fill(settings, myths, MYTHS)
    real_documents = _fill(settings, personal, KOREA, prefix="pr")  # entities that are not judged: units of the ``real`` judgement
    fiction_documents = _fill(settings, personal, MYTHS, prefix="pf")
    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("UPDATE entities SET worldview='fictional' WHERE kb_id=? AND id LIKE 'ent_pf_%'", (personal,))
        conn.execute("UPDATE entities SET worldview='real' WHERE kb_id=? AND id='ent_pr_0'", (personal,))
        # A fictional document has a fictional statement about the real entity Seoul ("Zeus visits Seoul"): Seoul is also a ``fictional`` unit of that document.
        conn.execute("UPDATE entities SET sources=? WHERE id='ent_pr_0'", (json.dumps([*real_documents, fiction_documents[0]]),))
        conn.execute("INSERT INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, origin, recorded_at, worldview) VALUES ('prop_visit', ?, 'ent_pf_0', 'related_to', 'ent_pr_0', 'asserted', 1, 'fictional')", (personal,))
        conn.execute("INSERT INTO proposition_evidence (proposition_id, kb_id, document_id, recorded_at, worldview) VALUES ('prop_visit', ?, ?, 1, 'fictional')", (personal, fiction_documents[0]))
        conn.commit()

        real = tj.compute_signature(conn, kb_id=personal, knowledge_type="real", is_shared=False)
        fictional = tj.compute_signature(conn, kb_id=personal, knowledge_type="fictional", is_shared=False)
        assert real is not None and fictional is not None
        assert set(real.weights) == {("Concept", normalize_name(name)) for name in KOREA}
        assert set(fictional.weights) == {("Concept", normalize_name(name)) for name in MYTHS} | {("Concept", "seoul")}
        # Seoul is a ``real`` entity, thus also a ``real`` unit of the fictional document; in the ``fictional`` signature only that document counts.
        assert (real.weights[("Concept", "seoul")], fictional.weights[("Concept", "seoul")]) == (7, 1)
        assert (real.visible_documents, fictional.visible_documents) == (7, 6)
        keys = tj.document_keys_by_type(conn, personal, fiction_documents[0])
        assert keys["fictional"] == {("Concept", normalize_name(name)) for name in MYTHS} | {("Concept", "seoul")} and keys["real"] == {("Concept", "seoul")}
    finally:
        conn.close()

    _run(settings)
    themes = {t["type"]: t for t in _themes(settings).values()}
    assert themes["real"]["members"] == [korea, personal] and themes["fictional"]["members"] == [myths, personal]
    conn = dbm.connect(settings.db_file)
    try:
        assert {(r["kb_id"], r["knowledge_type"]): r["visible_documents"] for r in themes_store.load_signatures(conn)} == {(korea, "real"): 6, (myths, "fictional"): 6, (personal, "real"): 7, (personal, "fictional"): 6}
        # A personal knowledge base can be a member of a theme of each type; a shared knowledge base only of a theme of its knowledge type.
        manual = {knowledge_type: themes_store.create_theme(conn, label=f"Manual {knowledge_type}", knowledge_type=knowledge_type)["id"] for knowledge_type in ("real", "fictional")}
        for theme_id in manual.values():
            themes_store.add_theme_member(conn, theme_id=theme_id, kb_id=personal, source="admin", pinned=True)
        with pytest.raises(ValueError, match="knowledge_type_mismatch"):
            themes_store.add_theme_member(conn, theme_id=manual["fictional"], kb_id=korea, source="admin", pinned=True)
        conn.commit()
    finally:
        conn.close()
    # The next run keeps the two pinned rows and the two computed rows (a theme with only personal members has the state ``empty``, design Section 8.2 rule 7).
    _run(settings)
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        pins = {}
        for theme_id in (themes["real"]["id"], themes["fictional"]["id"], *manual.values()):
            member = themes_store.get_member(conn, theme_id, personal)
            assert member is not None
            pins[theme_id] = member["pinned"]
        assert pins == {themes["real"]["id"]: 0, themes["fictional"]["id"]: 0, manual["real"]: 1, manual["fictional"]: 1}
    finally:
        conn.close()


def test_document_with_the_entities_of_a_theme_matches_it(env) -> None:
    settings, manager = env
    korea = manager.define_kb("Korea", account_id=1, knowledge_type="real").id
    space = manager.define_kb("Space", account_id=1, knowledge_type="real").id
    myths = manager.define_kb("Myths", account_id=1, knowledge_type="fictional").id
    _fill(settings, korea, KOREA)
    _fill(settings, space, SPACE)
    _fill(settings, myths, ["Zeus", "Hera", "Olympus", "Athena", "Apollo God"])
    personal = manager.define_kb("Ann home", account_id=2, is_personal=True, is_public=False).id
    conn = dbm.connect(settings.db_file)
    try:
        documents = {"korea": ["Seoul", "Busan", "Incheon"], "myth": ["Zeus", "Hera", "Olympus", "Cooking"], "mixed": ["Seoul", "Cooking", "Gardening", "Chess"], "short": ["Seoul", "Busan"]}
        for doc_id in documents:
            conn.execute("INSERT INTO documents (id, kb_id, title, raw_text, hidden) VALUES (?, ?, ?, 'text', 0)", (doc_id, personal, doc_id))
        names = sorted({n for ns in documents.values() for n in ns})
        fictional = {"Zeus", "Hera", "Olympus"}
        for i, name in enumerate(names):
            sources = [d for d, ns in documents.items() if name in ns]
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, worldview, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, ?, 1, 1)",
                (f"ent_p_{i}", personal, name, normalize_name(name), json.dumps(sources), "fictional" if name in fictional else None),
            )
        conn.commit()
        report = tj.run_judgement(conn)
        conn.commit()
        themes = {tuple(m["kb_id"] for m in themes_store.theme_members(conn, t["id"])): t for t in themes_store.list_themes(conn)}
        matches = {d: themes_store.get_document_match(conn, d) for d in documents}
        # The document with the entities of a theme matches that theme. A ``fictional`` theme reads the ``fictional`` units of a document: the document with three fictional entities matches it.
        assert (matches["korea"]["theme_id"], matches["korea"]["knowledge_type"], matches["korea"]["score"]) == (themes[(korea,)]["id"], "real", pytest.approx(1.0))
        myth = matches["myth"]
        assert myth is not None and (myth["theme_id"], myth["knowledge_type"], myth["score"]) == (themes[(myths,)]["id"], "fictional", pytest.approx(1.0))
        # Below the threshold, and with fewer than 3 keys: no match.
        assert matches["mixed"]["theme_id"] is None and matches["short"]["theme_id"] is None
        assert report.document_matches == 2

        # Units that are not judged are not ``fictional``: with the same entities not judged, the document has only ``real`` keys and no ``fictional`` theme reads them.
        conn.execute("UPDATE entities SET worldview=NULL WHERE kb_id=?", (personal,))
        assert tj.match_document(conn, kb_id=personal, document_id="myth").theme_id is None
        assert tj.document_keys_by_type(conn, personal, "myth") == {"real": {("Concept", "zeus"), ("Concept", "hera"), ("Concept", "olympus"), ("Concept", "cooking")}, "fictional": set()}
        conn.execute("UPDATE entities SET worldview='fictional' WHERE kb_id=? AND name IN ('Zeus', 'Hera', 'Olympus')", (personal,))

        # The match of one new document, as the ingest job computes it after the extraction.
        conn.execute("INSERT INTO documents (id, kb_id, title, raw_text, hidden) VALUES ('new', ?, 'new', 'text', 0)", (personal,))
        for i, name in enumerate(SPACE[:3]):
            conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', '[\"new\"]', 1, 1)", (f"ent_n_{i}", personal, name, normalize_name(name)))
        match = tj.match_document(conn, kb_id=personal, document_id="new")
        assert match.theme_id == themes[(space,)]["id"] and themes_store.get_document_match(conn, "new")["theme_id"] == match.theme_id

        # Seed entities (rule 5): the part of the seed names that the document has.
        matcher = tj.DocumentMatcher.load(conn)
        keys = tj.document_keys_by_type(conn, personal, "korea")["real"]
        assert matcher.seed_score(keys, ["Seoul", "Busan"]) == pytest.approx(1.0)
        assert 0.0 < matcher.seed_score(keys, ["Seoul", "Mars"]) < 1.0 and matcher.seed_score(keys, ["Mars"]) == 0.0 and matcher.seed_score(keys, []) == 0.0
    finally:
        conn.close()


def test_settings_and_schedule(env) -> None:
    settings, manager = env
    conn = dbm.connect(settings.db_file)
    try:
        assert tj.read_settings(conn) == tj.SETTINGS
        tj.write_setting(conn, "theme_match_threshold", 0.4, updated_by=1)
        assert tj.read_settings(conn)["theme_match_threshold"] == 0.4
        for key, value in (("unknown", 0.5), ("theme_match_threshold", 1.5), ("theme_match_threshold", True)):
            with pytest.raises(ValueError):
                tj.write_setting(conn, key, value, updated_by=1)
        # A run is due at first, not after a run, again after a day, and when a knowledge base has 20 new visible documents.
        assert tj.run_is_due(conn) is True
        tj.run_judgement(conn)
        conn.commit()
        assert tj.run_is_due(conn) is False and tj.run_is_due(conn, now=time.time() + tj.RUN_INTERVAL_SECONDS + 1) is True
    finally:
        conn.close()
    kb = manager.define_kb("Busy", account_id=1, knowledge_type="real").id
    _fill(settings, kb, KOREA, documents=tj.RUN_NEW_DOCUMENTS)
    conn = dbm.connect(settings.db_file)
    try:
        assert tj.run_is_due(conn) is True
    finally:
        conn.close()


# --- routes and pages (Sections 8.3 and 8.4) -------------------------------------------------------------------------


def test_e2e_theme_pages_and_admin_adjustments(env) -> None:
    from starlette.testclient import TestClient

    from claire.api.server import create_app
    from claire.store import accounts as accounts_store

    settings, manager = env
    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("UPDATE accounts SET username='admin', status='active', profile_public=1 WHERE id=1")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()
    korea_a = manager.define_kb("Korea A", account_id=1, knowledge_type="real")
    korea_b = manager.define_kb("Korea B", account_id=2, knowledge_type="real")
    space = manager.define_kb("Space", account_id=1, knowledge_type="real")
    myths = manager.define_kb("Myths", account_id=1, knowledge_type="fictional")
    for kb, names in ((korea_a, KOREA), (korea_b, KOREA), (space, SPACE), (myths, ["Zeus", "Hera", "Olympus", "Athena", "Ares"])):
        _fill(settings, kb.id, names)
    admin = bearer_headers(settings, account_id=1, scope="owner")
    member = bearer_headers(settings, account_id=2, scope="owner")
    with TestClient(create_app(settings=settings), base_url="http://127.0.0.1:8765", follow_redirects=False) as client:
        # Only the admin starts a run and sees the admin view.
        assert client.post("/api/admin/themes/judge", headers=member).status_code == 404
        report = client.post("/api/admin/themes/judge", headers=admin).json()["report"]
        assert (report["signatures"], report["themes_active"]) == (4, 3)
        overview = client.get("/api/admin/themes", headers=admin).json()
        assert overview["settings"] == {**tj.SETTINGS, **contributions.LIMITS} and overview["last_run_at"] is not None
        by_label = {t["label"]: t for t in overview["themes"]}
        korea, cosmos, legends = by_label["Seoul · Busan"], by_label["Mars · Jupiter"], by_label["Zeus · Hera"]

        # The collection and the page of a theme, for each reader.
        listed = client.get("/themes").json()["themes"]
        assert {t["number"] for t in listed} == {korea["number"], cosmos["number"], legends["number"]}
        assert [t["number"] for t in client.get("/themes?knowledge_type=fictional").json()["themes"]] == [legends["number"]]
        assert client.get(f"/themes/{korea['number']}").status_code == 308  # the path without the last slash
        page = client.get(f"/themes/{korea['number']}/").json()
        assert (page["label"], page["knowledge_type"], page["shared_knowledge_bases"], page["top_entities"][:2]) == ("Seoul · Busan", "real", 2, ["Seoul", "Busan"])
        assert sorted(kb["label"] for kb in page["knowledge_bases"]) == ["Korea A", "Korea B"] and "pinned" not in page["knowledge_bases"][0]
        assert page["knowledge_bases"][0]["url"].endswith(f"/kb/{ids_number(korea_a)}/")
        html_page = client.get(f"/themes/{korea['number']}/", headers={"Accept": "text/html"})
        # The HTML form is the page of the public views; its script shows the JSON form of the same path.
        assert html_page.status_code == 200 and "<title>Seoul · Busan" in html_page.text and 'data-public-view="theme_detail"' in html_page.text and f'"ref": "{korea["number"]}"' in html_page.text
        assert client.get("/themes/999999/", headers={"Accept": "text/html"}).status_code == 404
        # The root page of network mode shows the themes first.
        root = client.get("/", headers={"Accept": "text/html"})
        assert root.status_code == 200 and f'/themes/{korea["number"]}/' in root.text and "Mars · Jupiter" in root.text
        # An unknown number, and an inner path of a theme: 404.
        assert client.get("/themes/999999/").status_code == 404
        assert client.get(f"/themes/{korea['number']}/documents").status_code == 404

        # Adjustments (Section 8.3): rename with a lock, pin, exclude; each one stays after a new run.
        renamed = client.patch(f"/api/admin/themes/{korea['number']}", json={"label": "Korean geography"}, headers=admin).json()["theme"]
        assert (renamed["label"], renamed["label_locked"]) == ("Korean geography", True)
        member_url = f"/api/admin/themes/{korea['number']}/knowledge-bases"
        assert client.put(f"{member_url}/{ids_number(space)}", json={"membership": "pinned"}, headers=admin).status_code == 200
        assert client.put(f"{member_url}/{ids_number(korea_b)}", json={"membership": "excluded"}, headers=admin).status_code == 200
        # A theme has one knowledge type.
        assert client.put(f"{member_url}/{ids_number(myths)}", json={"membership": "pinned"}, headers=admin).json() == {"error": "knowledge_type_mismatch"}
        assert client.put(f"{member_url}/{ids_number(space)}", json={"membership": "maybe"}, headers=admin).json() == {"error": "membership_invalid"}
        client.post("/api/admin/themes/judge", headers=admin)
        page = client.get(f"/themes/{korea['number']}/").json()
        assert (page["label"], sorted(kb["label"] for kb in page["knowledge_bases"])) == ("Korean geography", ["Korea A", "Space"])
        admin_view = {t["number"]: t for t in client.get("/api/admin/themes", headers=admin).json()["themes"]}[korea["number"]]
        assert {kb["label"]: (kb["pinned"], kb["excluded"]) for kb in admin_view["knowledge_bases"]} == {"Korea A": (False, False), "Space": (True, False), "Korea B": (False, True)}

        # Split: the admin makes a theme and pins a knowledge base to it. Merge: the page of the merged theme gives 308.
        made = client.post("/api/admin/themes", json={"label": "Planets", "knowledge_type": "real"}, headers=admin)
        assert made.status_code == 201
        planets = made.json()["theme"]
        assert client.put(f"/api/admin/themes/{planets['number']}/knowledge-bases/{ids_number(space)}", json={"membership": "pinned"}, headers=admin).status_code == 200
        merged = client.post(f"/api/admin/themes/{cosmos['number']}/merge", json={"into": planets["number"]}, headers=admin)
        assert merged.status_code == 200, merged.text
        old = client.get(f"/themes/{cosmos['number']}/")
        assert (old.status_code, old.headers["location"]) == (308, f"/themes/{planets['number']}/")
        assert client.post(f"/api/admin/themes/{legends['number']}/merge", json={"into": planets["number"]}, headers=admin).json() == {"error": "knowledge_type_mismatch"}
        client.post("/api/admin/themes/judge", headers=admin)
        assert client.get(f"/themes/{cosmos['number']}/").status_code == 308
        assert [kb["label"] for kb in client.get(f"/themes/{planets['number']}/").json()["knowledge_bases"]] == ["Space"]

        # Thresholds are admin settings.
        changed = client.put("/api/admin/themes/settings", json={"theme_match_threshold": 0.9}, headers=admin)
        assert changed.json()["settings"]["theme_match_threshold"] == 0.9
        for body in ({}, {"other": 0.5}, {"theme_match_threshold": 2}):
            assert client.put("/api/admin/themes/settings", json=body, headers=admin).json() == {"error": "settings_invalid"}


def ids_number(kb) -> str:
    from claire.core import ids

    return ids.format_public_id(kb.number)


def test_delete_theme_store_cleans_fk_and_non_fk_references(env) -> None:
    from claire.store import layer_bridges

    settings, manager = env
    real_kb = manager.define_kb("Real Alpha", account_id=1, knowledge_type="real")
    fic_kb = manager.define_kb("Fic Alpha", account_id=1, knowledge_type="fictional")
    _fill(settings, real_kb.id, KOREA, documents=2, prefix="del_r")
    _fill(settings, fic_kb.id, ["Vesper", "Starspire"], documents=2, prefix="del_f")
    _fill(settings, 0, ["Seoul", "Vesper"], documents=2, prefix="del_p")

    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # 1. Empty manual theme deletion.
        t_empty = themes_store.create_theme(conn, label="Empty Manual", knowledge_type="real")
        deleted_empty = themes_store.delete_theme(conn, int(t_empty["id"]))
        conn.commit()
        assert deleted_empty["id"] == t_empty["id"]
        assert themes_store.get_theme(conn, int(t_empty["id"])) is None

        # 2. Active theme with memberships, document matches, auto-rule bindings, submission items, and cross-layer subscriptions/bridges.
        t_active = themes_store.create_theme(conn, label="Active Fic", knowledge_type="fictional")
        active_id = int(t_active["id"])
        themes_store.update_theme(conn, active_id, state="active")
        themes_store.add_theme_member(conn, theme_id=active_id, kb_id=fic_kb.id, source="admin", pinned=True)
        themes_store.save_document_match(conn, document_id="doc_del_p_0", kb_id=0, theme_id=active_id, knowledge_type="fictional", score=0.85, now=10.0)
        conn.execute("INSERT INTO kb_auto_rules (account_id, state, updated_at) VALUES (1, 'active', 10.0)")
        conn.execute("INSERT INTO kb_auto_rule_themes (account_id, theme_id) VALUES (1, ?)", (active_id,))
        conn.execute("INSERT INTO kb_submissions (public_id, account_id, created_at) VALUES (7001, 1, 10.0)")
        conn.execute("INSERT INTO kb_submission_items (submission_public_id, source_document_id, theme_id, routed_by) VALUES (7001, 'doc_del_p_0', ?, 'account')", (active_id,))
        layer_bridges.create_subscription(conn, kb_id=0, target_theme_id=active_id, auto_ground_ingest=True)
        # The source entity of a bridge from a personal knowledge base must be judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12).
        conn.execute("UPDATE entities SET worldview='real' WHERE id='ent_del_p_1'")
        layer_bridges.upsert_bridge(conn, source_kb_id=0, source_entity_id="ent_del_p_1", source_document_id="doc_del_p_1", target_theme_id=active_id, resolved_target_kb_id=fic_kb.id, resolved_target_entity_id="ent_del_f_0", target_norm_name="vesper", target_entity_type="Concept", bridge_kind="discusses_fictional", origin="manual")
        layer_bridges.upsert_suggestion(conn, source_kb_id=0, source_entity_id="ent_del_p_1", source_document_id="doc_del_p_1", target_theme_id=active_id, target_kb_id=fic_kb.id, target_entity_id="ent_del_f_0", target_norm_name="vesper", target_entity_type="Concept", proposed_bridge_kind="discusses_fictional", score=0.9)
        conn.commit()

        deleted_active = themes_store.delete_theme(conn, active_id)
        conn.commit()
        assert deleted_active["id"] == active_id
        assert themes_store.get_theme(conn, active_id) is None
        assert conn.execute("SELECT COUNT(*) FROM theme_knowledge_bases WHERE theme_id=?", (active_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM kb_document_matches WHERE theme_id=?", (active_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM kb_auto_rule_themes WHERE theme_id=?", (active_id,)).fetchone()[0] == 0
        sub_item = conn.execute("SELECT theme_id FROM kb_submission_items WHERE submission_public_id=7001").fetchone()
        assert sub_item is not None and sub_item["theme_id"] is None
        assert conn.execute("SELECT COUNT(*) FROM kb_layer_subscriptions WHERE target_theme_id=?", (active_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges WHERE target_theme_id=?", (active_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridge_suggestions WHERE target_theme_id=?", (active_id,)).fetchone()[0] == 0
        # Knowledge bases themselves remain intact.
        assert conn.execute("SELECT COUNT(*) FROM knowledge_bases WHERE id IN (?, ?)", (real_kb.id, fic_kb.id)).fetchone()[0] == 2

        # 3. Self-FK merged_into_theme_id chain: t_child -> t_mid -> t_root.
        t_root = themes_store.create_theme(conn, label="Root Theme", knowledge_type="real")
        t_mid = themes_store.create_theme(conn, label="Mid Theme", knowledge_type="real")
        t_child = themes_store.create_theme(conn, label="Child Theme", knowledge_type="real")
        themes_store.update_theme(conn, int(t_root["id"]), state="active")
        themes_store.update_theme(conn, int(t_mid["id"]), state="merged", merged_into_theme_id=int(t_root["id"]))
        themes_store.update_theme(conn, int(t_child["id"]), state="merged", merged_into_theme_id=int(t_mid["id"]))
        conn.commit()

        # Deleting t_mid repoints t_child to t_root without FK errors.
        themes_store.delete_theme(conn, int(t_mid["id"]))
        conn.commit()
        child_after_mid = themes_store.get_theme(conn, int(t_child["id"]))
        assert child_after_mid is not None and child_after_mid["merged_into_theme_id"] == int(t_root["id"]) and child_after_mid["state"] == "merged"

        # Deleting t_root (which has no parent) resets t_child to merged_into_theme_id=NULL and state='empty'.
        themes_store.delete_theme(conn, int(t_root["id"]))
        conn.commit()
        child_after_root = themes_store.get_theme(conn, int(t_child["id"]))
        assert child_after_root is not None and child_after_root["merged_into_theme_id"] is None and child_after_root["state"] == "empty"

        # Deleting a merged theme directly also succeeds cleanly.
        t_parent = themes_store.create_theme(conn, label="Parent Theme", knowledge_type="real")
        t_merged_leaf = themes_store.create_theme(conn, label="Merged Leaf", knowledge_type="real")
        themes_store.update_theme(conn, int(t_merged_leaf["id"]), state="merged", merged_into_theme_id=int(t_parent["id"]))
        conn.commit()
        deleted_leaf = themes_store.delete_theme(conn, int(t_merged_leaf["id"]))
        conn.commit()
        assert deleted_leaf["state"] == "merged"
        assert themes_store.get_theme(conn, int(t_merged_leaf["id"])) is None

        # Unknown theme_id raises KeyError.
        with pytest.raises(KeyError):
            themes_store.delete_theme(conn, 999999)
    finally:
        conn.close()


def test_admin_delete_theme_api_audit_and_stealth_404(env) -> None:
    from starlette.testclient import TestClient

    from claire.api.accounts_routes import prepare_auth_db
    from claire.api.server import create_app
    from claire.store import accounts as accounts_store
    from claire.store import auth_db

    settings, manager = env
    prepare_auth_db(settings.data_dir)
    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("UPDATE accounts SET username='admin', status='active', profile_public=1 WHERE id=1")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()

    korea_kb = manager.define_kb("Korea Delete Test", account_id=1, knowledge_type="real")
    space_kb = manager.define_kb("Space Delete Test", account_id=1, knowledge_type="real")
    _fill(settings, korea_kb.id, KOREA)
    _fill(settings, space_kb.id, SPACE)

    admin = bearer_headers(settings, account_id=1, scope="owner")
    member = bearer_headers(settings, account_id=2, scope="owner")
    with TestClient(create_app(settings=settings), base_url="http://127.0.0.1:8765", follow_redirects=False) as client:
        assert client.post("/api/admin/themes/judge", headers=admin).status_code == 200
        manual = client.post("/api/admin/themes", json={"label": "Empty To Delete", "knowledge_type": "real"}, headers=admin)
        assert manual.status_code == 201
        empty_theme = manual.json()["theme"]

        themes_by_label = {t["label"]: t for t in client.get("/api/admin/themes", headers=admin).json()["themes"]}
        korea_theme = themes_by_label["Seoul · Busan"]
        space_theme = themes_by_label["Mars · Jupiter"]
        assert client.post(f"/api/admin/themes/{space_theme['number']}/merge", json={"into": korea_theme["number"]}, headers=admin).status_code == 200

        # Non-admin gets stealth 404; non-existent theme gets 404.
        assert client.delete(f"/api/admin/themes/{empty_theme['number']}", headers=member).status_code == 404
        assert client.delete("/api/admin/themes/999999", headers=admin).status_code == 404

        # Admin deletes empty, merged, and active themes without requiring a JSON body.
        for target_theme, expected_state in ((empty_theme, "empty"), (space_theme, "merged"), (korea_theme, "active")):
            resp = client.delete(f"/api/admin/themes/{target_theme['number']}", headers=admin)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True
            assert body["deleted"] == {
                "number": target_theme["number"],
                "label": target_theme["label"],
                "knowledge_type": target_theme["knowledge_type"],
                "state": expected_state,
            }
            assert client.get(f"/themes/{target_theme['number']}/").status_code == 404

        assert client.get("/api/admin/themes", headers=admin).json()["themes"] == []
        # Underlying shared KBs remain intact after their themes are deleted.
        assert client.get(f"/kb/{ids_number(korea_kb)}/").status_code == 200
        assert client.get(f"/kb/{ids_number(space_kb)}/").status_code == 200

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        rows = auth_conn.execute("SELECT action, detail_json FROM admin_audit WHERE action='theme_delete' ORDER BY id ASC").fetchall()
        assert len(rows) == 3
        audited_numbers = [json.loads(r["detail_json"])["theme_number"] for r in rows]
        assert audited_numbers == [empty_theme["number"], space_theme["number"], korea_theme["number"]]
    finally:
        auth_conn.close()
