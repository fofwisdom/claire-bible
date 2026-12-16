from __future__ import annotations

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core.config import Settings
from claire.store import db as dbm
from tests.auth_helpers import bearer_headers


@pytest.fixture
def syndication_e2e_env(tmp_path: Path):
    db_file = tmp_path / "claire_syndication_e2e.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    settings = Settings(
        _env_file=None,
        db_path=str(db_file),
        environment="development",
        fqdn="127.0.0.1:8765",
        robots_policy="public",
        block_ai_crawlers=True,
        sitemap_enabled=True,
        sitemap_cache_ttl=900,
        site_name="Claire Bible Syndication E2E",
    )
    service = SimpleNamespace(provider=SimpleNamespace(name="stub"))
    app = server.create_app(settings, service)
    return settings, app, db_file


def test_syndication_e2e_workflow(syndication_e2e_env) -> None:
    _, app, db_file = syndication_e2e_env

    now = time.time()
    conn = dbm.connect(db_file)
    conn.execute("INSERT INTO documents (id, url, canonical_url, title, author, published_at, fetched_at, raw_text, source_type, content_hash, detail, detail_html, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ("doc_synd_e2e_01", "https://arxiv.org/abs/2610.09102", "https://arxiv.org/abs/2610.09102", "Deterministic Ontology Resolution in Distributed Knowledge Graphs", "Claire Research Lab", "2026-10-28T06:30:00Z", now, "Full paper text on deterministic ontology resolution.", "rss", "hash_synd_e2e_01", "# Deterministic Ontology Resolution\n\nVerified knowledge graph ingestion.", "<p>Verified knowledge graph ingestion.</p>", 0))
    conn.execute("INSERT INTO entities (id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ("ent_synd_e2e_01", "Concept", "Entity Resolution", "entity resolution", '["Deterministic Resolution"]', "{}", "[]", '["doc_synd_e2e_01"]', 0, now, now))
    conn.commit()
    conn.close()

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/syndication").status_code == 404
        owner = bearer_headers(db_file, account_id=1, scope="owner")
        r_pub = client.get("/syndication", headers=owner)
        assert r_pub.status_code == 200
        assert "Claire Bible — Syndication" in r_pub.text
        assert 'data-layout="three-panel"' in r_pub.text
        assert 'data-list-style="list"' in r_pub.text
        assert 'id="btn-toggle-list-style"' in r_pub.text
        assert 'id="btn-toggle-layout"' in r_pub.text
        # The text of the reader comes from the catalogs (static/locales/{en,ko}.json) via the bundled syndication JS.
        bundle_match = re.search(r'<script[^>]+src="(/static/bundle/syndication\.[^"]+\.js)"', r_pub.text)
        assert bundle_match, "missing syndication JS bundle script in HTML"
        r_bundle = client.get(bundle_match.group(1), headers=owner)
        assert r_bundle.status_code == 200
        for key in ("synd.kb.reader.entities_label", "synd.kb.publish.published_badge", "synd.kb.dispatch.action"):
            assert f'"{key}"' in r_pub.text, key
            assert f'tr("{key}")' in r_bundle.text, key
        assert "/prototype/syndication" not in r_pub.text
        assert "CLAIRE_SYND_SEEDS" not in r_pub.text

        # RD20: the prototype moved to its own host role; the app path is gone.
        assert client.get("/prototype/syndication").status_code == 404

        # Entry links go straight to the root-mounted /settings/* console (P4).
        assert 'data-settings-path="/settings/reader"' in r_pub.text
        assert "/syndication/preferences" not in r_pub.text
        # Retired /syndication/preferences returns 404 for anonymous and owner callers.
        assert client.get("/syndication/preferences", follow_redirects=False).status_code == 404
        assert client.get("/syndication/preferences?tab=feeds", headers=owner, follow_redirects=False).status_code == 404
        assert client.get("/syndication/preferences?tab=accounts", headers=owner, follow_redirects=False).status_code == 404
        r_console = client.get("/settings/feeds", headers=owner)
        assert r_console.status_code == 200
        assert 'id="pref-feeds-tbody"' in r_console.text

        r_robots = client.get("/robots.txt")
        assert r_robots.status_code == 200
        assert "Disallow: /syndication" in r_robots.text

        r_docs = client.get("/documents")
        assert r_docs.status_code == 200
        assert any(d["id"] == "doc_synd_e2e_01" for d in r_docs.json()["documents"])

        r_doc_detail = client.get("/document?id=doc_synd_e2e_01")
        assert r_doc_detail.status_code == 200
        assert "Verified knowledge graph ingestion." in r_doc_detail.json()["detail_html"]
