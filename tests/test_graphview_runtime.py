"""Graphview runtime & JavaScript validation tests.

These tests verify:
1. Pure static JavaScript files (doc_content.js, reader.js, app.js) have valid syntax via `node --check`.
2. Standalone bundled HTML pages (GRAPH_HTML, _SHARED_HTML) have valid JavaScript syntax.
3. HTML templates and bundles maintain matching structural tags (<head>, <body>, <style>).

Legacy fake DOM simulation tests (MockElement) have been retired in favor of
real browser testing via Playwright E2E (e2e/workspace.spec.js).
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import pytest

from claire_bible.web.pages import _SHARED_HTML, GRAPH_HTML, _graph_html_for, _shared_html_for

_BIBLE_DIR = Path(__file__).resolve().parent.parent / "src" / "bible"
_STATIC_JS_DIR = _BIBLE_DIR / "static" / "js"
_TEMPLATES_DIR = _BIBLE_DIR / "templates"


@pytest.fixture(scope="module")
def node_available() -> bool:
    if shutil.which("node") is not None:
        return True
    import os
    nvm_node = Path(os.path.expanduser("~/.nvm/versions/node/v26.7.0/bin/node"))
    if nvm_node.is_file():
        os.environ["PATH"] = f"{nvm_node.parent}:{os.environ.get('PATH', '')}"
        return True
    return False


def extract_scripts(html: str) -> list[str]:
    # Extract only non-JSON scripts
    matches = re.findall(
        r"<script(?![^>]*type=['\"]application/json['\"])[^>]*>(.*?)</script>",
        html,
        re.DOTALL,
    )
    return [m.strip() for m in matches if m.strip()]


def test_static_js_files_syntax(node_available: bool) -> None:
    """Verify that all modular frontend JavaScript source files have valid syntax."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    js_files = [
        _STATIC_JS_DIR / "renderers" / "doc_content.js",
        _STATIC_JS_DIR / "reader.js",
        _STATIC_JS_DIR / "icons.js",
        _STATIC_JS_DIR / "graph" / "core.js",
        _STATIC_JS_DIR / "graph" / "simulation.js",
        _STATIC_JS_DIR / "graph" / "renderers.js",
        _STATIC_JS_DIR / "graph" / "network.js",
        _STATIC_JS_DIR / "app.js",
    ]

    for js_path in js_files:
        assert js_path.is_file(), f"Expected static JS file not found: {js_path}"
        res = subprocess.run(
            ["node", "--check", str(js_path)],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f"JS Syntax error in {js_path.name}:\n{res.stderr}"


def test_graphview_bundle_js_syntax(node_available: bool) -> None:
    """Verify that standalone GRAPH_HTML bundle contains valid JavaScript."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    # The translation slots of the page are resolved for one locale before the scripts run (claire_bible.web.pages.localize_page).
    scripts = extract_scripts(_graph_html_for("en"))
    assert len(scripts) >= 1, "GRAPH_HTML should contain at least one <script> block"

    for i, script in enumerate(scripts):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(script)
            tmp_path = f.name
        try:
            res = subprocess.run(
                ["node", "--check", tmp_path],
                capture_output=True,
                text=True,
            )
            assert res.returncode == 0, f"JS Syntax error in GRAPH_HTML script #{i + 1}:\n{res.stderr}"
        finally:
            Path(tmp_path).unlink(missing_ok=True)


def test_shared_html_bundle_js_syntax(node_available: bool) -> None:
    """Verify that standalone _SHARED_HTML bundle contains valid JavaScript."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    scripts = extract_scripts(_shared_html_for("en"))
    assert len(scripts) >= 1, "_SHARED_HTML should contain at least one <script> block"

    for i, script in enumerate(scripts):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(script)
            tmp_path = f.name
        try:
            res = subprocess.run(
                ["node", "--check", tmp_path],
                capture_output=True,
                text=True,
            )
            assert res.returncode == 0, f"JS Syntax error in _SHARED_HTML script #{i + 1}:\n{res.stderr}"
        finally:
            Path(tmp_path).unlink(missing_ok=True)


def test_html_tag_structure_integrity():
    """Verify that templates and standalone bundles have well-formed, matching structural tags."""
    index_tmpl = (_TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
    share_tmpl = (_TEMPLATES_DIR / "share.html").read_text(encoding="utf-8")

    targets = [
        ("index.html template", index_tmpl),
        ("share.html template", share_tmpl),
        ("GRAPH_HTML bundle", GRAPH_HTML),
        ("_SHARED_HTML bundle", _SHARED_HTML),
    ]

    for name, html in targets:
        assert "<head>" in html or "<head " in html or "<head>" in html.lower(), f"{name}: missing <head>"
        assert "</head>" in html, f"{name}: missing </head>"
        assert "<body" in html, f"{name}: missing <body>"
        assert "</body>" in html, f"{name}: missing </body>"

        assert len(re.findall(r"<head(?:\s+[^>]*)?>", html, re.IGNORECASE)) == html.count("</head>"), (
            f"{name}: unmatched <head> tags"
        )
        assert len(re.findall(r"<body(?:\s+[^>]*)?>", html, re.IGNORECASE)) == html.count("</body>"), (
            f"{name}: unmatched <body> tags"
        )

    for name, html in [("GRAPH_HTML bundle", GRAPH_HTML), ("_SHARED_HTML bundle", _SHARED_HTML)]:
        assert "<style>" in html
        assert "</style>" in html
        assert html.count("<style>") == html.count("</style>"), f"{name}: unmatched <style> tags"
        assert "</style></head>" in html or ("</style>" in html and "</head>" in html), (
            f"{name}: missing </style> or </head>"
        )
        assert '<div class="wrap" id="wrap"></div>' in html or '<div id="wrap">' in html


def test_graph_engine_25d_runtime_behavior(node_available: bool) -> None:
    """Execute ClaireGraph core/simulation/renderers/network in Node.js to verify 2.5D invariants."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    graph_dir = _STATIC_JS_DIR / "graph"
    harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function makeCanvas() {{
  const calls = [];
  const ctx = {{
    canvas: null,
    setTransform() {{}},
    clearRect() {{}},
    beginPath() {{}},
    moveTo() {{}},
    lineTo() {{}},
    quadraticCurveTo() {{}},
    closePath() {{}},
    arc() {{}},
    rect() {{}},
    roundRect() {{}},
    fill() {{ calls.push('fill'); }},
    stroke() {{ calls.push('stroke'); }},
    setLineDash() {{}},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(t) {{ return {{ width: String(t || '').length * 6 }}; }},
    fillText() {{}},
    strokeText() {{}},
    save() {{}},
    restore() {{}},
    fillStyle: '#000',
    strokeStyle: '#000',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'round',
    textBaseline: 'middle',
    font: '12px sans-serif',
    globalAlpha: 1,
  }};
  const el = {{
    className: '',
    style: {{}},
    width: 800,
    height: 600,
    setAttribute() {{}},
    addEventListener() {{}},
    removeEventListener() {{}},
    remove() {{}},
    getContext(kind) {{ return kind === '2d' ? ctx : null; }},
  }};
  ctx.canvas = el;
  el._calls = calls;
  return el;
}}

const container = {{
  style: {{ position: 'relative' }},
  children: [],
  appendChild(c) {{ this.children.push(c); }},
  replaceChild(n, o) {{ const idx = this.children.indexOf(o); if (idx >= 0) this.children[idx] = n; }},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }}; }},
  addEventListener() {{}},
  removeEventListener() {{}},
}};

let reducedMotion = false;
const sandbox = {{
  console,
  Math,
  Number,
  String,
  Array,
  Object,
  Map,
  Set,
  Int8Array,
  Int32Array,
  Uint8Array,
  Float32Array,
  Float64Array,
  Promise,
  Error,
  URLSearchParams,
  performance: {{ now: () => Date.now() }},
  requestAnimationFrame: () => 0,
  cancelAnimationFrame: () => {{}},
  setTimeout,
  clearTimeout,
  getComputedStyle: () => ({{ position: 'relative', backgroundColor: '#ffffff', getPropertyValue: () => '' }}),
  matchMedia: (q) => ({{ get matches() {{ return q.includes('reduced-motion') ? reducedMotion : false; }} }}),
  addEventListener() {{}},
  removeEventListener() {{}},
  document: {{
    hidden: false,
    documentElement: {{}},
    createElement: () => makeCanvas(),
    addEventListener() {{}},
    removeEventListener() {{}},
    querySelector: () => null,
  }},
  navigator: {{}},
  location: {{ search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

for (const file of ['core.js', 'simulation.js', 'renderers.js', 'network.js']) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}

const CG = sandbox.ClaireGraph;
assert.strictEqual(CG.NODE_STRIDE, 12);
assert.strictEqual(CG.EDGE_STRIDE, 16);

// 1. Primary z = 0 layout isolation check: with vs without remote layer nodes
function makePrimary() {{
  const nodes = [
    {{ id: 'p0', label: 'Primary Hub', group: 'Org', size: 6 }},
    {{ id: 'p1', label: 'Leaf 1', group: 'Concept', size: 4 }},
    {{ id: 'p2', label: 'Leaf 2', group: 'Concept', size: 4 }},
    {{ id: 'p3', label: 'Leaf 3', group: 'Work', size: 4 }},
  ];
  const edges = [
    {{ id: 'pe1', from: 'p0', to: 'p1' }},
    {{ id: 'pe2', from: 'p0', to: 'p2' }},
    {{ id: 'pe3', from: 'p0', to: 'p3' }},
  ];
  return {{ nodes, edges }};
}}

const base = makePrimary();
const net2d = new CG.Network(container, {{ nodes: new CG.DataSet(base.nodes), edges: new CG.DataSet(base.edges) }}, {{ renderer: {{ backend: 'canvas2d' }} }});
const pos2d = net2d.getPositions(['p0', 'p1', 'p2', 'p3']);

const withRemote = makePrimary();
withRemote.nodes.push({{ id: 'r_anchor', label: 'Vesper', group: 'Concept', layerZ: -1, layerKey: 'z:-1:f', worldview: 'fictional', isRemote: true, isRemoteAnchor: true, physics: false, size: 4 }});
for (let s = 0; s < 10; s++) {{
  withRemote.nodes.push({{ id: 'r_sat_' + s, label: 'Sat ' + s, group: 'Concept', layerZ: -1, layerKey: 'z:-1:f', worldview: 'fictional', isRemote: true, physics: false, size: 3 }});
  withRemote.edges.push({{ id: 're_' + s, from: 'r_anchor', to: 'r_sat_' + s, isRemoteEdge: true }});
}}
withRemote.edges.push({{ id: 'br_1', from: 'p3', to: 'r_anchor', isBridge: true, dashes: true, bridgeMeta: {{ sourceWorldview: 'real', targetWorldview: 'fictional' }} }});

const net25 = new CG.Network(container, {{ nodes: new CG.DataSet(withRemote.nodes), edges: new CG.DataSet(withRemote.edges) }}, {{ renderer: {{ backend: 'canvas2d' }} }});
assert.strictEqual(net25.options.renderer.elevationMode, false);
assert.strictEqual(net25.tilt, 0);
const pos25 = net25.getPositions(['p0', 'p1', 'p2', 'p3']);
for (const k of ['p0', 'p1', 'p2', 'p3']) {{
  assert(Math.abs(pos2d[k].x - pos25[k].x) < 1e-6 && Math.abs(pos2d[k].y - pos25[k].y) < 1e-6, 'Primary z=0 isolation broken for ' + k);
}}

// 2. Remote anchor aligned at primary counterpart and capped at <= 6 satellites at r = 46
const p3Pos = net25.getPosition('p3');
const rAncPos = net25.getPosition('r_anchor');
assert(Math.abs(rAncPos.x - p3Pos.x) < 1e-6 && Math.abs(rAncPos.y - p3Pos.y) < 1e-6, 'Remote anchor not aligned to primary counterpart');
let activeSats = 0;
for (let s = 0; s < 10; s++) {{
  const idx = net25._index.get('r_sat_' + s);
  if (net25.sim.mode[idx] === CG.MODE_REMOTE) {{
    activeSats++;
    const d = Math.hypot(net25.sim.x[idx] - rAncPos.x, net25.sim.y[idx] - rAncPos.y);
    assert(Math.abs(d - 46) < 1e-6, 'Satellite radius expected 46, got ' + d);
  }}
}}
assert.strictEqual(activeSats, 6, 'Satellites per anchor must be capped at 6');

// 3. Projection, DOMtoCanvas inversion on z = 0, and prefers-reduced-motion instant tilt
reducedMotion = true;
net25.setOptions({{ renderer: {{ elevationMode: true }} }});
assert(Math.abs(net25.tilt - 0.58) < 1e-6, 'Tilt should snap to 0.58 under reduced motion');
const proj = net25._project(125, -80, 0);
const inv = net25.DOMtoCanvas(proj);
assert(Math.abs(inv.x - 125) < 1e-4 && Math.abs(inv.y - (-80)) < 1e-4, 'DOMtoCanvas z=0 inverse mismatch');

// 4. 5-pass Painter draw and z-aware hit testing
net25._draw(0.5);
assert(net25.frame.passes.length >= 3, 'Expected Painter passes in 2.5D mode');
const scrP3 = net25.canvasToDOM({{ x: p3Pos.x, y: p3Pos.y, z: 0 }});
const scrRem = net25.canvasToDOM({{ x: rAncPos.x, y: rAncPos.y, z: -1 }});
assert.strictEqual(net25._ids[net25._hitNode(scrP3.x, scrP3.y, 4)], 'p3');
assert.strictEqual(net25._ids[net25._hitNode(scrRem.x, scrRem.y, 4)], 'r_anchor');

// Overlapping primary vs remote at same screen coordinates: primary z == 0 must win
const remIdx = net25._index.get('r_anchor');
net25._screen.sx[remIdx] = scrP3.x;
net25._screen.sy[remIdx] = scrP3.y;
assert.strictEqual(net25._ids[net25._hitNode(scrP3.x, scrP3.y, 4)], 'p3', 'z=0 node must win hit test over z!=0');

// 5. Budget cap max_remote_nodes = 48 per layer
const manyNodes = [{{ id: 'p_main', label: 'Main', group: 'Org', size: 5 }}];
const manyEdges = [];
for (let i = 0; i < 60; i++) {{
  manyNodes.push({{ id: 'ra_' + i, label: 'R' + i, group: 'Concept', layerZ: 1, layerKey: 'z:1:r', worldview: 'real', isRemote: true, physics: false, size: 3 }});
  manyEdges.push({{ id: 'b_' + i, from: 'p_main', to: 'ra_' + i, isBridge: true }});
}}
const netCap = new CG.Network(container, {{ nodes: new CG.DataSet(manyNodes), edges: new CG.DataSet(manyEdges) }}, {{ renderer: {{ backend: 'canvas2d', elevationMode: true }} }});
let activeRemote = 0;
for (let i = 0; i < 60; i++) {{
  if (netCap.sim.mode[netCap._index.get('ra_' + i)] === CG.MODE_REMOTE) activeRemote++;
}}
assert.strictEqual(activeRemote, 48, 'Remote nodes per layer must be capped at 48');

net2d.destroy();
net25.destroy();
netCap.destroy();
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"Node 2.5D runtime harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)
