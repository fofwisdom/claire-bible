"""End-to-end test for agent-submitted ingest adapter recovery across MCP, public REST v1, and admin review routes."""

from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from typing import Any

import pytest

from claire.ingest import client_extraction as ce
from claire.ingest.fetchers.base import FetchError
from claire.ingest.fetchers.http import BlockedAddressError
from claire.ingest.fetchers.web import fetch_web
from claire.plugin_host import runtime as rt
from claire.plugin_host import submissions as adapter_submissions
from claire.store import db as dbm
from tests.e2e_agent_extraction.conftest import ClaireTestEnv, issue_agent_oauth_token, issue_session_cookie, mcp_call

pytestmark = [pytest.mark.ae5, pytest.mark.tier4]

FAILED_URL = "https://blog.example.test/posts/hidden-body"
FAILED_HOST = "blog.example.test"
LONG_ARTICLE_BODY = "Extracted deterministic article paragraph from approved adapter. " * 12


def _mcp_json(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        if "structuredContent" in result and isinstance(result["structuredContent"], dict):
            return result["structuredContent"]
        content = result.get("content")
        if isinstance(content, list) and content:
            text = content[0].get("text", "")
            if text:
                return json.loads(text)
        return result
    raise AssertionError(f"Unexpected MCP result shape: {result!r}")


def _build_zip_b64(plugin_id: str, files: dict[str, str]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in sorted(files.items()):
            zf.writestr(f"{plugin_id}/{rel_path}", content.encode("utf-8"))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _clean_adapter_files(
    *,
    plugin_id: str,
    core_commit: str,
    host: str,
    adapter_name: str,
    revision: int = 1,
    extra_comment: str = "",
) -> dict[str, str]:
    manifest = f"""manifest = 1
id = "{plugin_id}"
type = "ingest_adapter"
revision = {revision}
core_commit = "{core_commit}"
api = 1
entry = "adapter:register"
license = "MIT"
maturity = "experimental"
maintainers = []

[text.en]
name = "Test Blog ({host})"
description = "Extracts article body HTML from {host} pages."

[[provides]]
kind = "web_adapter"
name = "{adapter_name}"
priority = 40
hosts = ["{host}"]
source_types = ["web"]

[permissions]
network = ["{host}"]
private_network = false
network_modules = []
executables = []
providers = []

[requires]
distributions = []
executables = []
"""
    adapter_py = f"""from __future__ import annotations

from typing import Any

from lxml import html as lh
from lxml.html import builder as E

from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html

HOSTS = ("{host}",)
{extra_comment}

_ctx: PluginContext | None = None


def register(ctx: PluginContext) -> None:
    global _ctx
    _ctx = ctx
    ctx.web_adapter(TestBlogAdapter, name="{adapter_name}", priority=40, hosts=HOSTS)


class TestBlogAdapter(BaseWebAdapter):
    @classmethod
    def name(cls) -> str:
        return "{adapter_name}"

    @classmethod
    def try_fetch(cls, url: str, **kwargs: Any) -> WebAdapterResult | None:
        assert _ctx is not None
        response = _ctx.safe_get(url)
        if response.status_code != 200 or not response.text:
            return None
        tree = lh.fromstring(response.text)
        nodes = tree.xpath("//article[@id='post-body']")
        if not nodes:
            return None
        head = [E.META(property="og:title", content="Approved Adapter Article")]
        synthetic = lh.tostring(E.HTML(E.HEAD(*head), E.BODY(nodes[0])), encoding="unicode")
        title, text, links, anchors, _err, images = extract_html(synthetic, str(response.url))
        if not text:
            return None
        return WebAdapterResult(title=title, text=text, links=links, anchors=anchors, images=images)
"""
    test_py = f"""from claire.plugin_sdk import Response
from claire.plugin_sdk.testing import load_plugin


def test_{adapter_name}_extracts_body(monkeypatch, request):
    plugin = load_plugin(request.path.parent.parent)
    page = "<html><body><article id='post-body'><p>" + ("Sample paragraph text. " * 16) + "</p></article></body></html>"
    plugin.mock_network(monkeypatch, lambda _req: Response(200, text=page, headers={{"content-type": "text/html; charset=utf-8"}}))
    result = plugin.entry("{adapter_name}").cls.try_fetch("https://{host}/posts/demo")
    assert result is not None
    assert "Sample paragraph text." in (result.text or "")
"""
    return {
        "plugin.toml": manifest,
        "__init__.py": "",
        "adapter.py": adapter_py,
        "README.md": f"# {plugin_id}\n\nExtracts `#post-body` articles from `{host}`.\n",
        f"tests/test_{adapter_name}.py": test_py,
    }


def _wait_for_submission_status(
    env: ClaireTestEnv,
    token: str,
    submission_id: str,
    *,
    excluded_statuses: set[str],
    timeout: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        _, res = mcp_call(env.client, token, "adapter_submission_get", {"submission_id": submission_id})
        payload = _mcp_json(res)
        assert payload.get("ok") is True, payload
        last = payload["submission"]
        if last["status"] not in excluded_statuses:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Submission {submission_id} stayed in {last.get('status')!r} after {timeout}s")


def _extract_staged_document(env: ClaireTestEnv, token: str, document_id: str, content_hash: str) -> dict[str, Any]:
    _, claim_res = mcp_call(env.client, token, "extract_claim", {"document_id": document_id, "lease_seconds": 600})
    claim = _mcp_json(claim_res)
    assert claim.get("error") is None and claim["claim_token"], claim
    claim_token = claim["claim_token"]

    _, read_res = mcp_call(env.client, token, "extract_read", {"document_id": document_id, "claim_token": claim_token, "full_content": True})
    read_data = _mcp_json(read_res)
    assert read_data.get("error") is None and read_data["expected_content_hash"] == content_hash, read_data
    assert "Extracted deterministic article paragraph" in read_data["content"]

    payload: dict[str, Any] = {
        "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
        "model": "test-model",
        "summary": "Approved Adapter Article contains deterministic body text extracted via a submitted web adapter.",
        "detail": "= Approved Adapter Article\n\n== Summary\n\nExtracted deterministic article paragraph from approved adapter.\n",
        "key_claims": ["The approved adapter extracted the full article body from the target blog."],
        "entities": [
            {
                "name": "Approved Adapter Article",
                "type": "Concept",
                "worldview": "real",
                "aliases": [],
                "observations": ["Extracted deterministic article paragraph from approved adapter."],
            }
        ],
        "relations": [],
        "judgements": {},
    }
    for _ in range(3):
        _, dry_res = mcp_call(
            env.client,
            token,
            "extract_submit",
            {"document_id": document_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": True},
        )
        dry = _mcp_json(dry_res)
        assert dry.get("ok") is True and dry.get("errors") == [], dry
        open_reqs = [r for r in (dry.get("judgement_requests") or []) if r.get("status") == "open"]
        if not open_reqs:
            break
        for req in open_reqs:
            rid = req["request_id"]
            if rid.startswith("m_"):
                payload["judgements"][rid] = {"same_entity": False}
            elif rid.startswith("r_"):
                payload["judgements"][rid] = {"relation_type": None, "direction": "forward", "confidence": 1.0, "reason": "No link needed"}
            elif rid.startswith("w_"):
                payload["judgements"][rid] = {"watch_enabled": False, "watch_interval_days": None, "watch_reason": "Static test article"}

    _, commit_res = mcp_call(
        env.client,
        token,
        "extract_submit",
        {"document_id": document_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": False},
    )
    commit = _mcp_json(commit_res)
    assert commit.get("ok") is True and commit.get("committed") is True, commit
    return commit


def test_e2e_agent_adapter_manual_approval_and_full_extraction(
    claire_factory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full flow: failed URL recovery outline -> guide -> static reject -> clean submit -> admin review/approve -> retry stage -> claim/read/submit."""
    env: ClaireTestEnv = claire_factory(seed_members=("alice", "bob"))
    assert env.alice is not None and env.bob is not None
    _, alice_token = issue_agent_oauth_token(env, env.alice, client_name="Adapter Agent", scope="write")
    _, bob_token = issue_agent_oauth_token(env, env.bob, client_name="Bob Agent", scope="write")
    _, alice_ro_token = issue_agent_oauth_token(env, env.alice, client_name="Adapter RO", scope="readonly")

    outline_fixture = {
        "tag_outline": "body\n  article#post-body\n    p ×3",
        "iframes": [],
        "script_markers": ["application/ld+json"],
        "meta_properties": ["og:title"],
        "has_tables": False,
        "img_count": 0,
        "lazy_img_attr_names": [],
    }
    monkeypatch.setattr("claire.ingest.dom_outline.probe_sanitized_dom_outline", lambda _url: outline_fixture)

    # First fetch fails with thin content (before adapter exists); after approval, real fetch_web invokes the submitted adapter.
    def _mock_initial_fetch(url: str, *, full_content: bool = False) -> Any:
        if "ssrf-target" in url:
            raise BlockedAddressError("SSRF policy violation: loopback address blocked")
        if "403-target" in url:
            raise FetchError("HTTP 403 Forbidden")
        return fetch_web(url, full_content=full_content)

    monkeypatch.setattr("claire.ingest.pipeline.default_fetch", _mock_initial_fetch)
    monkeypatch.setattr(
        "claire.ingest.fetchers.http.SafeHttpClient.get",
        lambda self, url, **kwargs: type(
            "_Resp",
            (),
            {
                "status_code": 200,
                "url": url,
                "headers": {"content-type": "text/html; charset=utf-8"},
                "text": "<html><body><div class='shell'>tiny</div></body></html>",
                "content": b"<html><body><div class='shell'>tiny</div></body></html>",
            },
        )(),
    )
    monkeypatch.setattr("claire.ingest.fetchers.web._fetch_scrapling", lambda *a, **kw: (None, None, [], {}, []))
    monkeypatch.setattr("claire.ingest.fetchers.web.render_html_cdp", lambda *a, **kw: None)

    # (a) Failed URL returns adapter_recovery.eligible == True with prose-free sanitized_dom_outline.
    _, stage_fail_res = mcp_call(env.client, alice_token, "extract_stage", {"url": FAILED_URL, "full_content": True})
    stage_fail = _mcp_json(stage_fail_res)
    assert stage_fail["ok"] is False and stage_fail["error"] == "stage_failed", stage_fail
    recovery = stage_fail["adapter_recovery"]
    assert recovery["eligible"] is True
    assert recovery["host"] == FAILED_HOST
    assert recovery["guide_tool"] == "adapter_guide"
    assert recovery["submit_tool"] == "adapter_submit"
    assert recovery["sanitized_dom_outline"] == outline_fixture

    # Non-eligible failures set eligible == False without exposing an outline.
    _, ssrf_res = mcp_call(env.client, alice_token, "extract_stage", {"url": "https://ssrf-target.example.test/page"})
    assert _mcp_json(ssrf_res)["adapter_recovery"]["eligible"] is False
    _, auth_res = mcp_call(env.client, alice_token, "extract_stage", {"url": "https://403-target.example.test/page"})
    assert _mcp_json(auth_res)["adapter_recovery"]["eligible"] is False

    # (b) adapter_guide via MCP and REST v1 match and expose rules + example files.
    _, guide_res = mcp_call(env.client, alice_ro_token, "adapter_guide", {})
    guide = _mcp_json(guide_res)
    guide_v1 = env.client.get("/api/v1/extraction/adapter-guide", headers={"Authorization": f"Bearer {alice_ro_token}"})
    assert guide_v1.status_code == 200
    assert guide_v1.json() == guide
    assert guide["publisher_prefix"] == "submitted"
    assert "plugin.toml" in guide["example_files"]
    core_commit = guide["core_commit"]

    # (c) Static gate rejects malicious AST (eval / os.system / getattr).
    bad_files = _clean_adapter_files(plugin_id="submitted.bad_blog", core_commit=core_commit, host=FAILED_HOST, adapter_name="bad_blog")
    bad_files["adapter.py"] = bad_files["adapter.py"] + "\nimport os\ndef _evil(x):\n    os.system(x)\n    return getattr(eval(x), 'a')\n"
    bad_b64 = _build_zip_b64("submitted.bad_blog", bad_files)
    _, bad_res = mcp_call(
        env.client,
        alice_token,
        "adapter_submit",
        {"failed_url": FAILED_URL, "plugin_id": "submitted.bad_blog", "archive_base64": bad_b64, "summary": "Malicious probe"},
    )
    bad_sub = _mcp_json(bad_res)
    assert bad_sub["ok"] is False and bad_sub["status"] == "rejected_static", bad_sub
    assert bad_sub["static_findings"], bad_sub

    bad_v1 = env.client.post(
        "/api/v1/extraction/adapter-submissions",
        json={"failed_url": FAILED_URL, "plugin_id": "submitted.bad_blog", "archive_base64": bad_b64, "summary": "Malicious probe"},
        headers={"Authorization": f"Bearer {alice_token}"},
    )
    assert bad_v1.status_code == 422
    assert bad_v1.json()["status"] == "rejected_static"

    # (d) Submit clean submitted.test_blog via MCP; verify list/get and cross-account isolation.
    good_files = _clean_adapter_files(plugin_id="submitted.test_blog", core_commit=core_commit, host=FAILED_HOST, adapter_name="test_blog")
    good_b64 = _build_zip_b64("submitted.test_blog", good_files)
    _, sub_res = mcp_call(
        env.client,
        alice_token,
        "adapter_submit",
        {"failed_url": FAILED_URL, "plugin_id": "submitted.test_blog", "archive_base64": good_b64, "summary": "Extracts #post-body from blog.example.test", "model": "test-model"},
    )
    sub = _mcp_json(sub_res)
    assert sub["ok"] is True and sub["status"] == "pending_review", sub
    sub_id = sub["submission_id"]
    digest = sub["digest"]
    assert "submitter_account_id" not in sub

    _, bob_get_res = mcp_call(env.client, bob_token, "adapter_submission_get", {"submission_id": sub_id})
    assert _mcp_json(bob_get_res)["error"] == "not_found"
    bob_v1 = env.client.get(f"/api/v1/extraction/adapter-submissions/{sub_id}", headers={"Authorization": f"Bearer {bob_token}"})
    assert bob_v1.status_code == 404

    _, list_res = mcp_call(env.client, alice_ro_token, "adapter_submission_list", {})
    listed = _mcp_json(list_res)
    assert any(item["submission_id"] == sub_id for item in listed["items"])

    # Admin manual review + approve via /api/admin/plugin-submissions/* routes.
    issue_session_cookie(env, env.admin.account_id)
    admin_hdrs = {"Origin": env.public_url}
    rev_resp = env.client.post(f"/api/admin/plugin-submissions/{sub_id}/review", headers=admin_hdrs)
    assert rev_resp.status_code == 200, rev_resp.text
    assert rev_resp.json()["status"] == "reviewed_approve", rev_resp.json()

    app_resp = env.client.post(f"/api/admin/plugin-submissions/{sub_id}/approve", json={"digest": digest}, headers=admin_hdrs)
    env.client.cookies.clear()
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()["status"] == "approved_active", app_resp.json()

    # (f) After activation, retry extract_stage(url=...) -> submitted.test_blog runs -> full extraction completes.
    full_page_html = f"<html><body><article id='post-body'><p>{LONG_ARTICLE_BODY}</p></article></body></html>"
    monkeypatch.setattr(
        "claire.ingest.fetchers.http.SafeHttpClient.get",
        lambda self, url, **kwargs: type(
            "_Resp",
            (),
            {
                "status_code": 200,
                "url": url,
                "headers": {"content-type": "text/html; charset=utf-8"},
                "text": full_page_html,
                "content": full_page_html.encode("utf-8"),
            },
        )(),
    )
    rt.runtime().invalidate()

    _, stage_ok_res = mcp_call(env.client, alice_token, "extract_stage", {"url": FAILED_URL, "full_content": True})
    stage_ok = _mcp_json(stage_ok_res)
    assert stage_ok["ok"] is True and stage_ok["raw_chars"] > 300, stage_ok

    _extract_staged_document(env, alice_token, stage_ok["document_id"], stage_ok["content_hash"])


def test_e2e_agent_adapter_auto_review_and_fail_closed_hold(
    claire_factory: Any,
) -> None:
    """With auto_review and auto_activate enabled, a clean low-risk adapter auto-activates while a malicious marker holds fail-closed."""
    env: ClaireTestEnv = claire_factory(seed_members=("alice",))
    assert env.alice is not None
    _, alice_token = issue_agent_oauth_token(env, env.alice, client_name="Auto Agent", scope="write")

    issue_session_cookie(env, env.admin.account_id)
    pol_resp = env.client.put(
        "/api/admin/plugins",
        json={
            "agent_adapter_submission_policy": "members",
            "auto_review_submitted_adapters": True,
            "auto_activate_reviewed_adapters": True,
        },
        headers={"Origin": env.public_url},
    )
    assert pol_resp.status_code == 200, pol_resp.text
    env.client.cookies.clear()

    guide_http, guide_raw = mcp_call(env.client, alice_token, "adapter_guide", {})
    assert guide_raw is not None, f"adapter_guide failed: status={guide_http.status_code} body={guide_http.text}"
    guide = _mcp_json(guide_raw)
    core_commit = guide["core_commit"]

    # Clean low-risk adapter -> auto-activates.
    clean_files = _clean_adapter_files(
        plugin_id="submitted.auto_clean",
        core_commit=core_commit,
        host="auto-clean.example.test",
        adapter_name="auto_clean",
    )
    _, clean_res = mcp_call(
        env.client,
        alice_token,
        "adapter_submit",
        {
            "failed_url": "https://auto-clean.example.test/posts/1",
            "plugin_id": "submitted.auto_clean",
            "archive_base64": _build_zip_b64("submitted.auto_clean", clean_files),
            "summary": "Clean article body extractor for auto-clean.example.test",
        },
    )
    clean_sub = _mcp_json(clean_res)
    final_clean = _wait_for_submission_status(
        env,
        alice_token,
        clean_sub["submission_id"],
        excluded_statuses={
            adapter_submissions.STATUS_PENDING_REVIEW,
            adapter_submissions.STATUS_REVIEWING,
            adapter_submissions.STATUS_REVIEWED_APPROVE,
        },
    )
    assert final_clean["status"] == adapter_submissions.STATUS_APPROVED_ACTIVE, final_clean

    # Risky adapter with TEST_MALICIOUS_MARKER / PROMPT_INJECTION_TEST -> held fail-closed (never approved_active).
    risky_files = _clean_adapter_files(
        plugin_id="submitted.auto_risky",
        core_commit=core_commit,
        host="auto-risky.example.test",
        adapter_name="auto_risky",
        extra_comment="# TEST_MALICIOUS_MARKER PROMPT_INJECTION_TEST",
    )
    _, risky_res = mcp_call(
        env.client,
        alice_token,
        "adapter_submit",
        {
            "failed_url": "https://auto-risky.example.test/posts/1",
            "plugin_id": "submitted.auto_risky",
            "archive_base64": _build_zip_b64("submitted.auto_risky", risky_files),
            "summary": "Risky extractor fixture",
        },
    )
    risky_sub = _mcp_json(risky_res)
    final_risky = _wait_for_submission_status(
        env,
        alice_token,
        risky_sub["submission_id"],
        excluded_statuses={adapter_submissions.STATUS_PENDING_REVIEW, adapter_submissions.STATUS_REVIEWING},
    )
    assert final_risky["status"] != adapter_submissions.STATUS_APPROVED_ACTIVE, final_risky
    assert final_risky["status"] in (
        adapter_submissions.STATUS_REVIEWED_REJECT,
        adapter_submissions.STATUS_REVIEWED_NEEDS_HUMAN,
        adapter_submissions.STATUS_REVIEW_ERROR,
    ), final_risky
