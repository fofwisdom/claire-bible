"""Group 2–3 ``/settings/*`` 섹션(설계 P3-b) 테스트.

모듈 인터페이스(``console_syndication_panels.build_syndication_section``)와 HTTP I/O(``/settings/<slug>`` 응답 본문)를 검증한다.
모든 상태는 tmp_path에만 기록하고 CLAIRE_* 환경변수를 격리한다.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import console_syndication_panels as panels
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.secrets import reset_secret_service
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager
from tests.auth_helpers import bearer_headers, issue_oauth_token

PUBLIC_URL = "http://127.0.0.1:8765"
SECRET_ADMIN_USERNAME = "hidden_operator_p3b"
MEMBER_USERNAME = "alice_member"
OTHER_USERNAME = "bob_member"
JS_BUNDLE = Path(__file__).resolve().parent.parent / "src" / "bible" / "static" / "js" / "console_syndication.js"

# The mcp and webmcp panels are pages of the account area; the other panels are pages of /settings.
def _section_path(slug: str) -> str:
    return f"/account/{slug}" if slug in ("mcp", "webmcp") else f"/settings/{slug}"


SECTION_PANEL_IDS: dict[str, str] = {
    "reader": "panel-reader",
    "feeds": "panel-feeds",
    "tags": "panel-tags",
    "rules": "panel-rules",
    "opml": "panel-opml",
    "mcp": "panel-mcp",
    "webmcp": "panel-webmcp",
}

OPERATOR_ONLY_MARKERS: tuple[str, ...] = (
    "mcp_telemetry",
    "pref-mcp-audit-tbody",
    "MCP_TELEMETRY_SEED",
    "panel-idp",
    "panel-userdb",
    'id="pref-idp-',
    'id="pref-userdb-',
    "data-idp-",
    "data-user-act",
    "IDP_SEED",
    "USERS_SEED",
    "console_admin.js",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _upsert_account(conn, account_id: int, public_id: int, username: str, role: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, 1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET public_id=excluded.public_id, username=excluded.username, role=excluded.role, status='active', profile_public=1, updated_at=excluded.updated_at",
        (account_id, public_id, username, role, username.capitalize(), now, now, now),
    )
    conn.commit()


def _insert_theme(tm: KnowledgeBaseManager, settings: Settings, *, kb_id: int, number: int, label: str, account_id: int, is_personal: bool, is_public: bool = True) -> KnowledgeBaseInfo:
    conn = dbm.connect(settings.db_file)
    now = time.time()
    try:
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, db_path, default_focus, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '📁', ?, ?, ?, ?, '', ?, ?)",
            (kb_id, kb_id, number, label, f"Desc {label}", 1 if is_personal else 0, 1 if is_public else 0, account_id, str(settings.db_file), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    tm.reload()
    tm.reload()
    return tm.get_kb(kb_id)


@pytest.fixture
def env(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        _upsert_account(conn, 1, (1 << 57) + 101, SECRET_ADMIN_USERNAME, "admin")
        _upsert_account(conn, 2, (1 << 57) + 202, MEMBER_USERNAME, "member")
        _upsert_account(conn, 3, (1 << 57) + 303, OTHER_USERNAME, "member")
    finally:
        conn.close()
    settings = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )
    tm = KnowledgeBaseManager(settings)
    admin_theme = _insert_theme(tm, settings, kb_id=11, number=(1 << 56) | 11, label="Admin Research", account_id=1, is_personal=False)
    alice_def = _insert_theme(tm, settings, kb_id=20, number=(2 << 56) | 20, label="Alice Default", account_id=2, is_personal=True)
    alice_private = _insert_theme(tm, settings, kb_id=21, number=(2 << 56) | 21, label="Alice <Private>", account_id=2, is_personal=False, is_public=False)
    bob_def = _insert_theme(tm, settings, kb_id=30, number=(3 << 56) | 30, label="Bob Default", account_id=3, is_personal=True)

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    return SimpleNamespace(
        db_file=db_file,
        client=TestClient(app, base_url=PUBLIC_URL),
        admin_theme=admin_theme,
        alice_def=alice_def,
        alice_private=alice_private,
        bob_def=bob_def,
        admin_owner=bearer_headers(db_file, account_id=1, scope="owner"),
        alice_owner=bearer_headers(db_file, account_id=2, scope="owner"),
    )


def _set_mode(db_file: Path, mode: str) -> None:
    conn = dbm.connect(db_file)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", mode, updated_by=1)
    finally:
        conn.close()


def _bootstrap(html: str) -> dict:
    match = re.search(r'<script id="console-bootstrap" type="application/json">(.*?)</script>', html, re.S)
    assert match is not None
    return json.loads(match.group(1))


def test_every_group_2_3_section_renders_its_panel_and_script(env):
    _set_mode(env.db_file, "network")
    for slug, panel_id in SECTION_PANEL_IDS.items():
        resp = env.client.get(_section_path(slug), headers=env.alice_owner)
        assert resp.status_code == 200, slug
        body = resp.text
        assert f'id="{panel_id}"' in body, slug
        assert f'data-settings-panel="{slug}"' in body, slug
        assert 'id="settings-syndication-root"' in body, slug
        assert 'id="pref-toast"' in body, slug
        assert '<script src="/static/js/console_syndication.js" defer></script>' in body, slug
        assert 'id="console-theme-select"' in body, slug
        assert "/admin/" not in body, slug
        for marker in OPERATOR_ONLY_MARKERS:
            assert marker not in body, (slug, marker)
        boot = _bootstrap(body)
        assert boot["syndication"]["section"] == slug
        assert boot["syndication"]["theme_ref"] == str(env.alice_def.number)


def test_ported_panels_preserve_control_ids_and_capability_metadata(env):
    _set_mode(env.db_file, "network")
    get = lambda slug: env.client.get(_section_path(slug), headers=env.alice_owner).text  # noqa: E731
    reader = get("reader")
    for control in ("pref-app-tab", "pref-list-style", "pref-layout-mode", "pref-show-excerpt", "pref-reader-font", "pref-reader-fontsize", "pref-auto-read"):
        assert f'id="{control}"' in reader, control
    # The reader has no "collected source text" view (owner decision 2026-12-01), thus no setting for its first tab.
    assert 'id="pref-default-content-tab"' not in reader
    assert '<option value="list">List — one line for each row</option>' in reader

    # The sections of the retired connected-account model are gone (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.9).
    for retired in ("connections", "outbound"):
        assert env.client.get(f"/settings/{retired}", headers=env.alice_owner, follow_redirects=False).status_code == 404, retired

    feeds = get("feeds")
    for control in ("pref-feeds-tbody", "pref-add-feed-form", "new-feed-proto", "new-feed-via", "new-feed-interval"):
        assert f'id="{control}"' in feeds, control

    mcp = get("mcp")
    for control in ("pref-mcp-endpoint", "pref-mcp-theme-example", "pref-mcp-snippet-cli", "pref-mcp-snippet-json", "pref-mcp-tools-tbody", "pref-mcp-proposed-tbody", "pref-mcp-write", "pref-mcp-toolslist"):
        assert f'id="{control}"' in mcp, control
    assert "/.well-known/oauth-protected-resource" in mcp
    assert "syndication:draft" in mcp
    assert 'id="pref-mcp-tokens-link"' not in mcp
    assert "/account/tokens" not in mcp
    assert "/tokens/revoke" not in mcp
    for removed in ("pref-mcp-apitokens-tbody", "pref-mcp-clients-tbody", "pref-mcp-rbac-tbody", "pref-mcp-gaps"):
        assert removed not in mcp, removed

    webmcp = get("webmcp")
    for control in ("pref-webmcp-enabled", "pref-webmcp-exposed", "pref-webmcp-mode", "pref-webmcp-confirm", "pref-webmcp-activity", "pref-webmcp-tools-tbody", "pref-webmcp-sim-tool", "btn-webmcp-sim-run", "pref-webmcp-sim-input"):
        assert f'id="{control}"' in webmcp, control
    assert "document.modelContext" in webmcp
    assert "consequentialHint" in webmcp
    assert "requestUserInteraction" not in webmcp


def test_admin_viewer_mcp_section_links_to_admin_tokens(env):
    _set_mode(env.db_file, "network")
    resp = env.client.get("/account/mcp", headers=env.admin_owner)
    assert resp.status_code == 200
    assert 'id="pref-mcp-tokens-link"' not in resp.text
    assert "/admin/tokens" not in resp.text
    assert "/account/tokens" not in resp.text


def test_kb_query_scopes_section_to_the_personal_knowledge_base(env):
    """The settings of ``/settings/*`` are of the account: ``?kb=`` takes only the personal knowledge base of the caller (CT1). A shared knowledge base and a knowledge base of another account give 404."""
    _set_mode(env.db_file, "network")
    ref = str(env.alice_def.number)
    resp = env.client.get(f"/account/webmcp?kb={ref}", headers=env.alice_owner)
    assert resp.status_code == 200
    body = resp.text
    assert f'data-theme-ref="{ref}"' in body
    assert 'data-theme-label="Default knowledge base"' in body
    boot = _bootstrap(body)
    assert boot["syndication"]["theme_ref"] == ref
    assert boot["syndication"]["owned_theme_refs"] == [ref]
    assert str(env.bob_def.number) not in body
    assert str(env.admin_theme.number) not in body
    # ``Alice <Private>`` had an owner before version 28; now it is a shared knowledge base and not of the account.
    assert env.client.get(f"/account/webmcp?kb={env.alice_private.number}", headers=env.alice_owner).status_code == 404
    assert env.client.get(f"/account/webmcp?kb={env.bob_def.number}", headers=env.alice_owner).status_code == 404


def test_single_mode_never_emits_admin_username_on_group_2_3_sections(env):
    _set_mode(env.db_file, "single")
    for slug in SECTION_PANEL_IDS:
        resp = env.client.get(_section_path(slug), headers=env.admin_owner, follow_redirects=False)
        assert resp.status_code == 200, slug
        assert SECRET_ADMIN_USERNAME not in resp.text, slug
        assert "/@" not in resp.text, slug
        assert all(SECRET_ADMIN_USERNAME not in v for v in resp.headers.values()), slug
    feeds = env.client.get("/settings/feeds", headers=env.admin_owner).text
    assert _bootstrap(feeds)["syndication"]["theme_ref"]


def test_build_syndication_section_interface(env, tmp_path: Path):
    ctx = SimpleNamespace(db_file=env.db_file, data_dir=tmp_path)
    member = accounts_store.Account(
        id=2, public_id=(1 << 57) + 202, username=MEMBER_USERNAME, role="member", status="active",
        display_name="Alice", profile_public=True, created_at=0.0, activated_at=0.0, delete_after=None, updated_at=0.0,
    )
    with pytest.raises(KeyError):
        panels.build_syndication_section(ctx, slug="idp", path="/settings/idp", mode="single", account=member, selected_theme=None, owned_themes=[], theme_query=None)

    # C1: 소유 테마가 없으면 다른 테마로 대체하지 않고 안내만 그린다. 스크립트도 싣지 않는다.
    empty = panels.build_syndication_section(ctx, slug="reader", path="/settings/reader", mode="single", account=member, selected_theme=None, owned_themes=[], theme_query=None)
    assert 'id="settings-syndication-no-theme"' in empty.body_html
    assert 'href="/settings/kb"' in empty.body_html
    assert empty.extra_scripts_html == ""
    assert empty.extra_bootstrap == {"syndication": {"section": "reader", "theme_ref": None}}

    with pytest.raises(ValueError):
        panels.build_syndication_section(ctx, slug="reader", path="/settings/reader", mode="single", account=member, selected_theme=env.bob_def, owned_themes=[env.alice_def], theme_query=None)

    rendered = panels.build_syndication_section(ctx, slug="opml", path="/settings/opml", mode="single", account=member, selected_theme=env.alice_def, owned_themes=[env.alice_def], theme_query=None)
    assert isinstance(rendered, panels.SettingsSectionRender)
    assert 'id="panel-opml"' in rendered.body_html
    assert rendered.extra_scripts_html == panels.CONSOLE_SYNDICATION_SCRIPT_HTML
    assert MEMBER_USERNAME not in rendered.body_html


def test_js_bundle_scopes_storage_and_excludes_operator_data():
    src = JS_BUNDLE.read_text(encoding="utf-8")
    assert '"claire_synd_prefs_v2:" + storageKey + ":t" + THEME_REF' in src
    assert 'meta[name="claire-storage-key"]' in src
    assert 'byId("console-theme-select")' in src
    assert "a[data-nav-section]" in src
    assert "document.modelContext" in src
    assert "consequentialHint" in src
    assert "requestUserInteraction" not in src
    for marker in (*OPERATOR_ONLY_MARKERS, "admin-idp-host", "pref-userdb-"):
        assert marker not in src, marker
    # 패널 슬러그마다 초기화 함수가 있어야 한다.
    for slug in SECTION_PANEL_IDS:
        assert re.search(rf"\b{slug}: init\w+", src), slug


def test_settings_mcp_client_bundles_panel_is_localized(env, monkeypatch: pytest.MonkeyPatch):
    en_resp = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "en"})
    assert en_resp.status_code == 200
    assert "Official Agent Marketplace (GitHub)" in en_resp.text
    assert 'id="pref-mcp-antigravity-prompt"' in en_resp.text
    assert 'id="pref-mcp-copy-antigravity-prompt"' in en_resp.text
    assert 'id="pref-mcp-antigravity-guide"' in en_resp.text
    assert 'id="pref-mcp-download-mcp-config"' in en_resp.text
    assert "MCP Servers -&gt; claire" in en_resp.text
    assert "Allow using this MCP tool?" in en_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/blob/main/docs/antigravity.en.md"' in en_resp.text
    assert 'id="pref-mcp-marketplace-repo" class="pref-mono">fofwisdom/claire-agents<' in en_resp.text
    assert 'id="pref-mcp-marketplace-git" class="pref-mono">https://github.com/fofwisdom/claire-agents.git<' in en_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/releases"' in en_resp.text
    en_boot = _bootstrap(en_resp.text)
    assert len(en_boot["syndication"]["mcp_tools"]) == 19
    assert en_boot["syndication"]["agent_marketplace"] == {
        "repo": "fofwisdom/claire-agents",
        "git_url": "https://github.com/fofwisdom/claire-agents.git",
        "releases_url": "https://github.com/fofwisdom/claire-agents/releases",
        "antigravity_guide_url": "https://github.com/fofwisdom/claire-agents/blob/main/docs/antigravity.en.md",
        "claude_guide_url": "https://github.com/fofwisdom/claire-agents/blob/main/docs/claude.en.md",
        "chatgpt_guide_url": "https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.en.md",
    }
    for claude_id in ("pref-mcp-claude-prompt", "pref-mcp-copy-claude-prompt", "pref-mcp-claude-guide", "pref-mcp-claude-setup", "pref-mcp-copy-claude-setup"):
        assert f'id="{claude_id}"' in en_resp.text, claude_id
    for chatgpt_id in ("pref-mcp-chatgpt-url", "pref-mcp-copy-chatgpt-url", "pref-mcp-chatgpt-guide", "pref-mcp-chatgpt-setup", "pref-mcp-copy-chatgpt-setup"):
        assert f'id="{chatgpt_id}"' in en_resp.text, chatgpt_id
    assert 'href="https://github.com/fofwisdom/claire-agents/blob/main/docs/claude.en.md"' in en_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.en.md"' in en_resp.text
    assert "claude plugin install claire --marketplace fofwisdom/claire-agents" in en_resp.text
    assert "claude mcp add --transport http --scope user claire" in en_resp.text
    assert "codex mcp add claire --url" in en_resp.text
    assert "codex mcp login claire" in en_resp.text
    assert "Settings -&gt; MCP servers -&gt; Add server" in en_resp.text
    for retired_codex in ("claire-codex-v*.zip", "~/.codex/agents/", "~/.agents/skills/"):
        assert retired_codex not in en_resp.text, retired_codex
    assert "Marketplace management" not in en_resp.text
    assert "Remote connectors such as Gemini custom connected apps" in en_resp.text
    en_bundles_section = en_resp.text.split('id="pref-mcp-client-bundles"', 1)[1].split('id="pref-mcp-tools-tbody"', 1)[0]
    en_without_prompt = re.sub(r'<code id="pref-mcp-antigravity-prompt"[^>]*>.*?</code>', "", en_bundles_section, flags=re.S)
    for jargon in ("~/.gemini/config/plugins/", "SHA256SUMS", "mcp_config.json"):
        assert jargon not in en_without_prompt, jargon
    for retired in ("Claude Desktop", "Claude Code", "ClaudeDesktop", "server-everything"):
        assert retired not in en_resp.text, retired

    ko_resp = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "ko"})
    assert ko_resp.status_code == 200
    assert "공식 에이전트 마켓플레이스 (GitHub)" in ko_resp.text
    assert 'id="pref-mcp-antigravity-prompt"' in ko_resp.text
    assert 'id="pref-mcp-copy-antigravity-prompt"' in ko_resp.text
    assert 'id="pref-mcp-download-mcp-config"' in ko_resp.text
    assert "MCP Servers -&gt; claire" in ko_resp.text
    assert "Allow using this MCP tool?" in ko_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/blob/main/docs/antigravity.ko.md"' in ko_resp.text
    assert 'id="pref-mcp-marketplace-repo" class="pref-mono">fofwisdom/claire-agents<' in ko_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/releases"' in ko_resp.text
    ko_boot = _bootstrap(ko_resp.text)
    assert ko_boot["syndication"]["agent_marketplace"]["antigravity_guide_url"] == "https://github.com/fofwisdom/claire-agents/blob/main/docs/antigravity.ko.md"
    assert ko_boot["syndication"]["agent_marketplace"]["claude_guide_url"] == "https://github.com/fofwisdom/claire-agents/blob/main/docs/claude.ko.md"
    assert ko_boot["syndication"]["agent_marketplace"]["chatgpt_guide_url"] == "https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.ko.md"
    assert 'id="pref-mcp-claude-prompt"' in ko_resp.text
    assert "Claude 빠른 설정 문구" in ko_resp.text
    assert 'id="pref-mcp-chatgpt-url"' in ko_resp.text
    assert "ChatGPT (Codex) 서버 연결 주소" in ko_resp.text
    assert "빠른 설정 문구'를 Codex에" not in ko_resp.text
    assert 'href="https://github.com/fofwisdom/claire-agents/blob/main/docs/chatgpt.ko.md"' in ko_resp.text
    ko_bundles_section = ko_resp.text.split('id="pref-mcp-client-bundles"', 1)[1].split('id="pref-mcp-tools-tbody"', 1)[0]
    ko_without_prompt = re.sub(r'<code id="pref-mcp-antigravity-prompt"[^>]*>.*?</code>', "", ko_bundles_section, flags=re.S)
    for jargon in ("~/.gemini/config/plugins/", "SHA256SUMS", "mcp_config.json"):
        assert jargon not in ko_without_prompt, jargon
    for retired in ("Claude Desktop", "Claude Code", "ClaudeDesktop", "server-everything"):
        assert retired not in ko_resp.text, retired

    # CLAIRE_AGENT_MARKETPLACE_REPO overrides the displayed repository safely, while invalid values fall back to default.
    monkeypatch.setenv("CLAIRE_AGENT_MARKETPLACE_REPO", "fork-owner/fork-claire-agents")
    override_settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(env.db_file))
    assert override_settings.agent_marketplace_repo == "fork-owner/fork-claire-agents"
    ctx = SimpleNamespace(db_file=env.db_file, data_dir=env.db_file.parent, config=override_settings)
    alice_acc = accounts_store.Account(
        id=2, public_id=(1 << 57) + 202, username=MEMBER_USERNAME, role="member", status="active",
        display_name="Alice", profile_public=True, created_at=0.0, activated_at=0.0, delete_after=None, updated_at=0.0,
    )
    rendered_override = panels.build_syndication_section(ctx, slug="mcp", path="/account/mcp", mode="single", account=alice_acc, selected_theme=env.alice_def, owned_themes=[env.alice_def], theme_query=None, settings=override_settings)
    assert "fork-owner/fork-claire-agents" in rendered_override.body_html
    assert rendered_override.extra_bootstrap["syndication"]["agent_marketplace"]["repo"] == "fork-owner/fork-claire-agents"
    assert "claude plugin install claire --marketplace fork-owner/fork-claire-agents" in rendered_override.body_html
    assert rendered_override.extra_bootstrap["syndication"]["agent_marketplace"]["antigravity_guide_url"] == "https://github.com/fork-owner/fork-claire-agents/blob/main/docs/antigravity.en.md"
    assert rendered_override.extra_bootstrap["syndication"]["agent_marketplace"]["chatgpt_guide_url"] == "https://github.com/fork-owner/fork-claire-agents/blob/main/docs/chatgpt.en.md"

    invalid_override = panels.build_syndication_section(ctx, slug="mcp", path="/account/mcp", mode="single", account=alice_acc, selected_theme=env.alice_def, owned_themes=[env.alice_def], theme_query=None, settings=SimpleNamespace(agent_marketplace_repo="javascript:alert(1)"))
    assert invalid_override.extra_bootstrap["syndication"]["agent_marketplace"]["repo"] == "fofwisdom/claire-agents"


def test_settings_mcp_agent_guide_and_bundle_prominence_localized(env):
    for lang, expected_title, expected_steps_heading, expected_step in (
        ("en", "Agent-Driven Extraction Quick Start", "Setup Progress Steps", "In the web UI ingest dialog, select &quot;Wait for the agent client&quot;"),
        ("ko", "에이전트 주도 추출 빠른 시작 가이드", "설정 진행 절차", "Web UI 적재 창에서 &#x27;에이전트 클라이언트 대기&#x27;를 고르거나"),
    ):
        resp = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": lang})
        assert resp.status_code == 200
        html = resp.text
        assert 'id="pref-mcp-agent-guide"' in html
        assert expected_title in html
        assert expected_steps_heading in html
        assert expected_step in html
        assert '<ol class="pref-flow"' in html
        # Each ingest selects its extraction mode (AED4-rev): the guide has no account mode and no link to it.
        assert "settings-extraction-mode" not in html
        assert "pref-mcp-extraction-mode" not in html
        assert 'href="#pref-mcp-client-bundles"' in html
        assert html.index('id="pref-mcp-agent-guide"') < html.index('id="pref-mcp-endpoint"')
        assert html.index('id="pref-mcp-client-bundles"') < html.index('id="pref-mcp-tools-tbody"')


def test_settings_mcp_agent_onboarding_step_states_green_and_red(env):
    # Initially: the 2 steps are pending (red: data-ok="false"). The account has no extraction mode (AED4-rev), thus no step for it.
    initial_html = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "en"}).text
    assert "0 / 2 completed" in initial_html
    for step_idx in range(1, 3):
        assert f'data-step="{step_idx}" data-ok="false"' in initial_html
    assert 'data-step="3"' not in initial_html

    # Step 1: The account grants an MCP OAuth client write scope -> marks Step 1 green!
    now = time.time()
    issue_oauth_token(env.db_file, account_id=2, scope="write", client_id="https://agent.example/cimd.json", client_name="Test Step 1 Client")
    s1_html = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "en"}).text
    assert "1 / 2 completed" in s1_html
    assert 'data-step="1" data-ok="true"' in s1_html
    assert 'data-step="2" data-ok="false"' in s1_html

    # Step 2: Record an agent_client extraction in the user's personal KB -> the 2 steps green!
    conn = dbm.connect_existing(env.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, title, extraction_status, fetched_at) VALUES (?, ?, ?, ?, 'extracted', ?)",
            ("doc-step3", int(env.alice_def.id), "https://example.test/1", "Doc Step 3", now),
        )
        conn.execute(
            "INSERT INTO extractions (document_id, kb_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'agent_client', 'antigravity', 'agent-extract-v1', '{}', ?)",
            ("doc-step3", int(env.alice_def.id), now),
        )
        conn.commit()
    finally:
        conn.close()
    s3_html = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "ko"}).text
    assert "2 / 2 완료" in s3_html
    for step_idx in range(1, 3):
        assert f'data-step="{step_idx}" data-ok="true"' in s3_html


def test_settings_mcp_onboarding_step1_combined_write_scope(env):
    issue_oauth_token(env.db_file, account_id=2, scope="readonly", client_id="https://chat.example/cimd.json", client_name="Readonly Connector")
    ro_html = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "en"}).text
    assert 'data-step="1" data-ok="false"' in ro_html

    conn = dbm.connect_existing(env.db_file)
    try:
        dbm.create_oauth_token(conn, "https://agent.example/combined.json", scope="readonly write", client_name="Combined Scope Client", resource=f"{PUBLIC_URL}/mcp", account_id=2)
    finally:
        conn.close()
    rw_html = env.client.get("/account/mcp", headers={**env.alice_owner, "Accept-Language": "en"}).text
    assert 'data-step="1" data-ok="true"' in rw_html
