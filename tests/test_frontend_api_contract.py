"""Contract and unit tests for frontend API registry, fetch/DOM helpers, and template wiring."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Route, compile_path

from bible.web import pages
from claire.api import public_kb_routes, server
from claire.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
STATIC_JS = ROOT / "src" / "bible" / "static" / "js"
API_ENDPOINTS_JS = STATIC_JS / "api_endpoints.js"
SHARED_UI_JS = STATIC_JS / "shared_ui.js"

COLOR_SCHEME_TEMPLATES = (
    ROOT / "src" / "claire" / "api" / "templates" / "console_shell.html",
    ROOT / "src" / "bible" / "templates" / "index.html",
    ROOT / "src" / "bible" / "templates" / "syndication.html",
    ROOT / "src" / "bible" / "templates" / "share.html",
    ROOT / "src" / "claire" / "api" / "templates" / "public_home.html",
    ROOT / "src" / "claire" / "api" / "templates" / "public_kb.html",
    ROOT / "src" / "claire" / "api" / "templates" / "public_directory.html",
    ROOT / "src" / "claire" / "api" / "templates" / "public_about.html",
    ROOT / "src" / "claire" / "api" / "templates" / "login.html",
    ROOT / "src" / "claire" / "api" / "templates" / "setup.html",
)


def _resolve_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    nvm_node = Path(os.path.expanduser("~/.nvm/versions/node/v26.7.0/bin/node"))
    if nvm_node.is_file():
        return str(nvm_node)
    return None


def _run_node(script: str) -> dict:
    node_bin = _resolve_node()
    if not node_bin:
        pytest.skip("Node.js is not installed on the system")
    res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip())


def _sample_path(template: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "kb":
            return "1"
        if name == "doc_id":
            return "doc-1"
        return f"sample-{name}"

    return re.sub(r"\{([a-zA-Z0-9_]+)\}", _sub, template)


def test_api_endpoints_match_mounted_starlette_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)
    service = SimpleNamespace(provider=SimpleNamespace(name="stub"))
    settings = Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
    )
    app = server.create_app(settings, service)
    cur: object = app
    while cur is not None and not isinstance(cur, Starlette):
        cur = getattr(cur, "app", None)
    assert isinstance(cur, Starlette)

    compiled_routes = [(compile_path(route.path)[0], route.path) for route in cur.routes if isinstance(route, Route)]
    assert compiled_routes

    registry = _run_node(
        f"""
const fs = require('node:fs');
const vm = require('node:vm');
const sandbox = {{ window: {{}}, globalThis: null, URLSearchParams, AbortSignal, AbortController, DOMException, Error, Object }};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(str(API_ENDPOINTS_JS))}, 'utf8'), sandbox);
console.log(JSON.stringify({{
  endpoints: sandbox.window.ClaireApi.ENDPOINTS,
  kbPaths: sandbox.window.ClaireApi.KB_PATHS,
  priorities: sandbox.window.ClaireApi.ENDPOINT_PRIORITIES,
  endpointsFrozen: Object.isFrozen(sandbox.window.ClaireApi.ENDPOINTS),
  kbPathsFrozen: Object.isFrozen(sandbox.window.ClaireApi.KB_PATHS),
  prioritiesFrozen: Object.isFrozen(sandbox.window.ClaireApi.ENDPOINT_PRIORITIES)
}}));
"""
    )

    assert registry["endpointsFrozen"] is True
    assert registry["kbPathsFrozen"] is True
    assert registry["prioritiesFrozen"] is True

    endpoints = registry["endpoints"]
    kb_paths = registry["kbPaths"]
    priorities = registry["priorities"]

    expected_required = {
        "auth.reauth": "/api/auth/reauth",
        "system.locale": "/api/locale",
        "system.stats": "/stats",
        "federation.status": "/api/federation/status",
        "federation.publish": "/api/federation/publish",
        "syndication.dispatch": "/api/syndication/dispatch",
        "syndication.dispatches": "/api/syndication/dispatches",
        "ingest.create": "/ingest",
        "admin.mcpTelemetry": "/api/admin/mcp/telemetry",
        "v1.documentRenditions": "/api/v1/kbs/{kb}/documents/{doc_id}/renditions",
    }
    for key, expected_path in expected_required.items():
        assert endpoints.get(key) == expected_path

    expected_kb_paths = {
        "/document",
        "/document/seen",
        "/document/pin",
        "/document/title",
        "/document/presentation",
        "/document/presentation/generate",
        "/share",
        "/graph",
        "/documents",
        "/stats",
        "/reingest",
        "/regenerate",
    }
    assert expected_kb_paths <= set(kb_paths.values())

    assert priorities == {
        "kb.documentSeen": "low",
        "system.stats": "low",
        "kb.stats": "low",
        "admin.mcpTelemetry": "low",
    }
    assert set(priorities) <= set(endpoints)

    for key, template in list(endpoints.items()) + list(kb_paths.items()):
        sample = _sample_path(template)
        matched = [route_path for regex, route_path in compiled_routes if regex.match(sample)]
        assert matched, f"Endpoint {key!r} ({template!r} -> {sample!r}) did not match any mounted Starlette Route"


def test_claire_api_url_and_priority_unit_contracts() -> None:
    result = _run_node(
        f"""
const fs = require('node:fs');
const vm = require('node:vm');
const sandbox = {{ window: {{}}, globalThis: null, URLSearchParams, AbortSignal, AbortController, DOMException, Error, Object, Array, String, Number }};
sandbox.globalThis = sandbox;
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(str(API_ENDPOINTS_JS))}, 'utf8'), sandbox);
const api = sandbox.window.ClaireApi;
let missingParamErr = '';
try {{ api.url('v1.documentRenditions', {{ kb: '1' }}); }} catch (e) {{ missingParamErr = e.message; }}
let unknownKeyErr = '';
try {{ api.url('nope.route'); }} catch (e) {{ unknownKeyErr = e.message; }}
console.log(JSON.stringify({{
  reauth: api.url('auth.reauth'),
  renditions: api.url('v1.documentRenditions', {{ kb: 'kb/1', doc_id: 'd 2' }}, {{ a: '1', b: null, c: undefined, d: 0 }}),
  kbDoc: api.url('kb.document', null, {{ id: 'doc1', empty: undefined }}, {{ kbBase: '/kb/42/' }}),
  kbRootDoc: api.url('kb.document', null, {{ id: 'doc1' }}, {{ kbBase: '/' }}),
  nonKbIgnoreBase: api.url('auth.reauth', null, null, {{ kbBase: '/kb/42' }}),
  prioLow: api.priorityOf('kb.documentSeen'),
  prioStats: api.priorityOf('system.stats'),
  prioKbStats: api.priorityOf('kb.stats'),
  prioTelemetry: api.priorityOf('admin.mcpTelemetry'),
  prioNormal: api.priorityOf('auth.reauth') === undefined,
  missingParamErr,
  unknownKeyErr
}}));
"""
    )

    assert result["reauth"] == "/api/auth/reauth"
    assert result["renditions"] == "/api/v1/kbs/kb%2F1/documents/d%202/renditions?a=1&d=0"
    assert result["kbDoc"] == "/kb/42/document?id=doc1"
    assert result["kbRootDoc"] == "/document?id=doc1"
    assert result["nonKbIgnoreBase"] == "/api/auth/reauth"
    assert result["prioLow"] == "low"
    assert result["prioStats"] == "low"
    assert result["prioKbStats"] == "low"
    assert result["prioTelemetry"] == "low"
    assert result["prioNormal"] is True
    assert "doc_id" in result["missingParamErr"]
    assert "Unknown API endpoint key" in result["unknownKeyErr"]


def test_claire_api_and_claire_ui_request_timeout_abort_and_priority() -> None:
    result = _run_node(
        f"""
const fs = require('node:fs');
const vm = require('node:vm');

(async () => {{
  const keepAlive = setInterval(() => {{}}, 1000);
  const calls = [];
  function mockFetch(url, init) {{
    calls.push({{ url, init: {{ method: init.method, priority: init.priority, hasImportance: 'importance' in init, hasSignal: Boolean(init.signal), body: init.body }} }});
    if (url.includes('mode=timeout')) {{
      return new Promise((_, reject) => {{
        const onAbort = () => reject(init.signal.reason || new DOMException('Timed out', 'TimeoutError'));
        if (init.signal && init.signal.aborted) return onAbort();
        if (init.signal) init.signal.addEventListener('abort', onAbort, {{ once: true }});
      }});
    }}
    if (url.includes('mode=abort')) {{
      return new Promise((_, reject) => {{
        const onAbort = () => reject(init.signal.reason || new DOMException('Aborted', 'AbortError'));
        if (init.signal && init.signal.aborted) return onAbort();
        if (init.signal) init.signal.addEventListener('abort', onAbort, {{ once: true }});
      }});
    }}
    return Promise.resolve({{
      ok: true,
      status: 200,
      json: () => Promise.resolve({{ ok: true, url }})
    }});
  }}

  const docStub = {{
    readyState: 'complete',
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }};
  const sandbox = {{
    window: null,
    document: docStub,
    HTMLInputElement: function () {{}},
    HTMLDialogElement: function () {{}},
    HTMLButtonElement: function () {{}},
    HTMLElement: function () {{}},
    URLSearchParams,
    AbortSignal,
    AbortController,
    DOMException,
    Error,
    Object,
    Array,
    String,
    Number,
    Promise,
    setTimeout,
    clearTimeout,
    fetch: mockFetch
  }};
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(fs.readFileSync({json.dumps(str(API_ENDPOINTS_JS))}, 'utf8'), sandbox);
  vm.runInNewContext(fs.readFileSync({json.dumps(str(SHARED_UI_JS))}, 'utf8'), sandbox);

  const seenRes = await sandbox.window.ClaireApi.request('kb.documentSeen', {{
    method: 'POST',
    kbBase: '/kb/9',
    body: {{ id: 'd1' }},
    importance: 'low'
  }});
  const overrideRes = await sandbox.window.ClaireApi.request('kb.stats', {{ priority: 'high' }});
  const timeoutRes = await sandbox.window.ClaireApi.request('kb.document', {{ query: {{ mode: 'timeout' }}, timeoutMs: 20 }});
  const ac = new AbortController();
  const abortPromise = sandbox.window.ClaireApi.request('kb.document', {{ query: {{ mode: 'abort' }}, signal: ac.signal, timeoutMs: 5000 }});
  setTimeout(() => ac.abort(new DOMException('User cancelled', 'AbortError')), 10);
  const abortRes = await abortPromise;

  const savedUi = sandbox.window.ClaireUi;
  sandbox.window.ClaireUi = null;
  const fallbackRes = await sandbox.window.ClaireApi.request('kb.documentSeen', {{ method: 'POST', body: {{ id: 'd2' }} }});
  const fallbackTimeout = await sandbox.window.ClaireApi.request('/raw-url?mode=timeout', {{ timeoutMs: 20 }});
  sandbox.window.ClaireUi = savedUi;
  const uiTimeout = await savedUi.request('/ui-url?mode=timeout', {{ timeoutMs: 20, priority: 'low' }});

  clearInterval(keepAlive);
  console.log(JSON.stringify({{
    calls,
    seenRes,
    overrideRes,
    timeoutRes,
    abortRes,
    fallbackRes,
    fallbackTimeout,
    uiTimeout
  }}));
}})();
"""
    )

    assert result["seenRes"]["ok"] is True
    assert result["calls"][0]["url"] == "/kb/9/document/seen"
    assert result["calls"][0]["init"]["priority"] == "low"
    assert result["calls"][0]["init"]["hasImportance"] is False
    assert result["calls"][1]["init"]["priority"] == "high"
    assert result["timeoutRes"] == {"ok": False, "status": 0, "data": None, "error": "timeout"}
    assert result["abortRes"] == {"ok": False, "status": 0, "data": None, "error": "aborted"}
    assert result["fallbackRes"]["ok"] is True
    assert result["calls"][4]["init"]["priority"] == "low"
    assert result["fallbackTimeout"] == {"ok": False, "status": 0, "data": None, "error": "timeout"}
    assert result["uiTimeout"] == {"ok": False, "status": 0, "data": None, "error": "timeout"}


def test_claire_ui_yield_to_main_and_enhance_switches() -> None:
    result = _run_node(
        f"""
const fs = require('node:fs');
const vm = require('node:vm');

(async () => {{
  function makeSwitchEl(initialRole) {{
    const attrs = {{}};
    if (initialRole) attrs.role = initialRole;
    return {{
      hasAttribute: (name) => Object.prototype.hasOwnProperty.call(attrs, name),
      getAttribute: (name) => (Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null),
      setAttribute: (name, val) => {{ attrs[name] = String(val); }}
    }};
  }}

  const sw1 = makeSwitchEl(null);
  const sw2 = makeSwitchEl('checkbox');
  const scopeStub = {{
    querySelectorAll: (sel) => (sel === 'input[type="checkbox"][switch]' ? [sw1, sw2] : [])
  }};
  const docStub = {{
    readyState: 'complete',
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}}
  }};

  let schedulerCalls = 0;
  function MockHtmlInput() {{}}
  const sandbox = {{
    window: null,
    document: docStub,
    HTMLInputElement: MockHtmlInput,
    HTMLDialogElement: function () {{}},
    HTMLButtonElement: function () {{}},
    HTMLElement: function () {{}},
    scheduler: {{
      yield: () => {{ schedulerCalls += 1; return Promise.resolve('native-yield'); }}
    }},
    Object,
    Array,
    String,
    Promise,
    setTimeout,
    clearTimeout
  }};
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(fs.readFileSync({json.dumps(str(SHARED_UI_JS))}, 'utf8'), sandbox);

  const yieldWithScheduler = await sandbox.window.ClaireUi.yieldToMain();
  delete sandbox.scheduler;
  const yieldFallback = await sandbox.window.ClaireUi.yieldToMain();

  sandbox.window.ClaireUi.enhance(scopeStub);
  const sw1Role = sw1.getAttribute('role');
  const sw2Role = sw2.getAttribute('role');

  MockHtmlInput.prototype.switch = true;
  const sw3 = makeSwitchEl(null);
  sandbox.window.ClaireUi.enhance({{
    querySelectorAll: (sel) => (sel === 'input[type="checkbox"][switch]' ? [sw3] : [])
  }});
  const sw3Role = sw3.getAttribute('role');

  console.log(JSON.stringify({{
    schedulerCalls,
    yieldWithScheduler,
    yieldFallbackNull: yieldFallback === undefined,
    sw1Role,
    sw2Role,
    sw3Role
  }}));
}})();
"""
    )

    assert result["schedulerCalls"] == 1
    assert result["yieldWithScheduler"] == "native-yield"
    assert result["yieldFallbackNull"] is True
    assert result["sw1Role"] == "switch"
    assert result["sw2Role"] == "checkbox"
    assert result["sw3Role"] is None


def test_templates_and_bundles_wire_color_scheme_and_api_endpoints() -> None:
    node_bin = _resolve_node()
    if node_bin:
        for js_name in ("api_endpoints.js", "shared_ui.js", "i18n.js", "reader.js", "syndication_live.js"):
            res = subprocess.run([node_bin, "--check", str(STATIC_JS / js_name)], capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"node --check failed on {js_name}:\n{res.stderr}"

    color_scheme_tag = '<meta name="color-scheme" content="light dark"/>'
    for tmpl in COLOR_SCHEME_TEMPLATES:
        html = tmpl.read_text(encoding="utf-8")
        assert html.count(color_scheme_tag) == 1, f"{tmpl.relative_to(ROOT)} must have exactly one {color_scheme_tag}"

    ordered_script_templates = (
        (ROOT / "src" / "claire" / "api" / "templates" / "console_shell.html", "$i18n_bootstrap_html", "/static/js/shared_ui.js"),
        (ROOT / "src" / "bible" / "templates" / "index.html", "/static/js/i18n.js", "/static/js/shared_ui.js"),
        (ROOT / "src" / "bible" / "templates" / "syndication.html", "/static/js/i18n.js", "/static/js/syndication_live.js"),
        (ROOT / "src" / "claire" / "api" / "templates" / "public_home.html", "$i18n_bootstrap_html", "/static/js/shared_ui.js"),
        (ROOT / "src" / "claire" / "api" / "templates" / "public_kb.html", "$i18n_bootstrap_html", "/static/js/shared_ui.js"),
    )
    for tmpl, before_marker, after_marker in ordered_script_templates:
        html = tmpl.read_text(encoding="utf-8")
        api_pos = html.index("/static/js/api_endpoints.js")
        assert html.index(before_marker) < api_pos < html.index(after_marker), f"Bad api_endpoints.js order in {tmpl.relative_to(ROOT)}"

    share_html = (ROOT / "src" / "bible" / "templates" / "share.html").read_text(encoding="utf-8")
    assert share_html.index("/static/js/api_endpoints.js") < share_html.index("/static/js/local_graph.js")

    fake_req = Request({"type": "http", "method": "GET", "path": "/directory", "headers": []})
    dir_head = public_kb_routes.directory_head_markup(fake_req)
    assert dir_head.index("/static/js/i18n.js") < dir_head.index("/static/js/api_endpoints.js") < dir_head.index("/static/js/shared_ui.js")

    for bundle_name, bundle in (("WORKSPACE_HTML", pages.WORKSPACE_HTML), ("SYNDICATION_HTML", pages.SYNDICATION_HTML)):
        assert bundle.index("ClaireI18n") < bundle.index("ClaireApi") < bundle.index("ClaireUi"), f"Bad inline bundle order in {bundle_name}"
    assert "ClaireApi" in pages._SHARED_HTML
