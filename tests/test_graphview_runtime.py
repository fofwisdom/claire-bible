"""Graphview runtime & JavaScript validation tests.

These tests verify:
1. Pure static JavaScript files (doc_content.js, reader.js, app.js) have valid syntax via `node --check`.
2. Standalone bundled HTML pages (WORKSPACE_HTML, _SHARED_HTML) have valid JavaScript syntax.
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

from claire_bible.web.pages import _SHARED_HTML, WORKSPACE_HTML, _shared_html_for, _workspace_html_for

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
        _STATIC_JS_DIR / "api_endpoints.js",
        _STATIC_JS_DIR / "local_graph.js",
        _STATIC_JS_DIR / "graph" / "core.js",
        _STATIC_JS_DIR / "graph" / "model.js",
        _STATIC_JS_DIR / "graph" / "intelligence.js",
        _STATIC_JS_DIR / "graph" / "viewmodel.js",
        _STATIC_JS_DIR / "graph" / "layout.js",
        _STATIC_JS_DIR / "graph" / "renderers.js",
        _STATIC_JS_DIR / "graph" / "overlay.js",
        _STATIC_JS_DIR / "graph" / "engine.js",
        _STATIC_JS_DIR / "graph" / "workspace_controller.js",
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
    """Verify that standalone WORKSPACE_HTML bundle contains valid JavaScript."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    # The translation slots of the page are resolved for one locale before the scripts run (claire_bible.web.pages.localize_page).
    scripts = extract_scripts(_workspace_html_for("en"))
    assert len(scripts) >= 1, "WORKSPACE_HTML should contain at least one <script> block"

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
            assert res.returncode == 0, f"JS Syntax error in WORKSPACE_HTML script #{i + 1}:\n{res.stderr}"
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
        ("WORKSPACE_HTML bundle", WORKSPACE_HTML),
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

    for name, html in [("WORKSPACE_HTML bundle", WORKSPACE_HTML), ("_SHARED_HTML bundle", _SHARED_HTML)]:
        assert "<style>" in html
        assert "</style>" in html
        assert html.count("<style>") == html.count("</style>"), f"{name}: unmatched <style> tags"
        assert "</style></head>" in html or ("</style>" in html and "</head>" in html), (
            f"{name}: missing </style> or </head>"
        )
        assert '<div class="wrap" id="wrap"></div>' in html or '<div id="wrap">' in html


def test_graph_engine_25d_runtime_behavior(node_available: bool) -> None:
    """Execute the 9-module declarative SceneSpec graph engine in Node.js to verify all invariants."""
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
    quadraticCurveTo() {{ calls.push('quadraticCurveTo'); }},
    closePath() {{}},
    arc() {{ calls.push('arc'); }},
    rect() {{}},
    roundRect() {{ calls.push('roundRect'); }},
    fill() {{ calls.push('fill'); }},
    stroke() {{ calls.push('stroke'); }},
    setLineDash(arr) {{ calls.push('dash:' + (arr || []).join(',')); }},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(t) {{ return {{ width: String(t || '').length * 6 }}; }},
    fillText() {{ calls.push('fillText'); }},
    strokeText() {{}},
    save() {{}},
    restore() {{}},
    fillStyle: '#000',
    strokeStyle: '#000',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'round',
    textBaseline: 'middle',
    textAlign: 'left',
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

function makeContainer() {{
  return {{
    style: {{ position: 'relative' }},
    children: [],
    appendChild(c) {{ this.children.push(c); }},
    replaceChild(n, o) {{ const idx = this.children.indexOf(o); if (idx >= 0) this.children[idx] = n; }},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }}; }},
    addEventListener() {{}},
    removeEventListener() {{}},
  }};
}}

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
  Uint32Array,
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
    getElementById: () => null,
  }},
  navigator: {{}},
  location: {{ search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

const engineFiles = [
  'core.js',
  'model.js',
  'intelligence.js',
  'viewmodel.js',
  'layout.js',
  'renderers.js',
  'overlay.js',
  'engine.js',
];
for (const file of engineFiles) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}

const CG = sandbox.ClaireGraph;

// 0. Strides, shapes, WGSL structure, and retired legacy symbols absent
assert.strictEqual(CG.CONTOUR_STRIDE, 16);
assert.strictEqual(CG.EDGE_STRIDE, 20);
assert.strictEqual(CG.NODE_STRIDE, 12);
assert.strictEqual(CG.SHAPE_CIRCLE, 0);
assert.strictEqual(CG.SHAPE_RING, 1);
assert.strictEqual(CG.SHAPE_SQUARE, 2);
assert.strictEqual(CG.SHAPE_TENSION_RING, 3);
assert.strictEqual(CG.DataSet, undefined, 'Legacy vis-data DataSet must be removed');
assert.strictEqual(CG.Network, undefined, 'Legacy CG.Network must be removed');
assert.strictEqual(typeof CG.Engine, 'function');
assert(typeof CG.GRAPH_WGSL === 'string' && CG.GRAPH_WGSL.includes('fn contourFragment') && CG.GRAPH_WGSL.includes('fn edgeFragment') && CG.GRAPH_WGSL.includes('fn nodeFragment') && CG.GRAPH_WGSL.includes('sdBezier'));

// 1. Model + Intelligence + ViewModel + Layout across 2 communities + contradiction + isolated node
function makePrimary() {{
  const nodes = [
    // Unit A
    {{ id: 'a0', label: 'Cluster Alpha Hub', group: 'Concept', sources: ['d1', 'd2'] }},
    {{ id: 'a1', label: 'Alpha One', group: 'Tool', sources: ['d1'] }},
    {{ id: 'a2', label: 'Alpha Two', group: 'Tool', sources: ['d1', 'd2'] }},
    {{ id: 'a3', label: 'Alpha Three', group: 'Concept', sources: ['d2'] }},
    // Unit B
    {{ id: 'b0', label: 'Cluster Beta Hub', group: 'Org', sources: ['d3', 'd4'] }},
    {{ id: 'b1', label: 'Beta One', group: 'Concept', sources: ['d3'] }},
    {{ id: 'b2', label: 'Beta Two', group: 'Work', sources: ['d3', 'd4'] }},
    {{ id: 'b3', label: 'Beta Three', group: 'Person', sources: ['d4'] }},
    // Isolated & legacy synthetic cl_ node (must be stripped by Model)
    {{ id: 'iso0', label: 'Lone Concept', group: 'Concept', sources: ['d5'] }},
    {{ id: 'cl_anchor_0', label: 'Legacy Anchor', group: 'Concept', sources: ['d1'] }},
  ];
  const edges = [
    {{ id: 'ea1', from: 'a0', to: 'a1', label: 'uses', sources: ['d1'] }},
    {{ id: 'ea2', from: 'a0', to: 'a2', label: 'uses', sources: ['d1', 'd2'] }},
    {{ id: 'ea3', from: 'a0', to: 'a3', label: 'supports', sources: ['d2'] }},
    {{ id: 'ea4', from: 'a1', to: 'a2', label: 'extends', sources: ['d1'] }},
    {{ id: 'ea5', from: 'a2', to: 'a3', label: 'relates_to', sources: ['d2'] }},
    {{ id: 'eb1', from: 'b0', to: 'b1', label: 'authors', sources: ['d3'] }},
    {{ id: 'eb2', from: 'b0', to: 'b2', label: 'produces', sources: ['d3', 'd4'] }},
    {{ id: 'eb3', from: 'b0', to: 'b3', label: 'employs', sources: ['d4'] }},
    {{ id: 'eb4', from: 'b1', to: 'b2', label: 'cites', sources: ['d3'] }},
    {{ id: 'eb5', from: 'b2', to: 'b3', label: 'reviews', sources: ['d4'] }},
    // Cross-unit bridge + contradiction pair
    {{ id: 'ebr', from: 'a0', to: 'b0', label: 'bridges', sources: ['d2', 'd3'] }},
    {{ id: 'econ1', from: 'a1', to: 'b1', label: 'supports', contradiction_group_id: 'cg-1', sources: ['d1'] }},
    {{ id: 'econ2', from: 'a1', to: 'b1', label: 'contradicts', contradiction_group_id: 'cg-1', sources: ['d3'] }},
  ];
  return {{ nodes, edges }};
}}

const m2d = CG.Model.normalizeGraphPayload(makePrimary());
assert.strictEqual(m2d.byId.has('cl_anchor_0'), false, 'cl_ synthetic nodes must be stripped');
assert.strictEqual(m2d.primaryCount, 9);
assert.strictEqual(m2d.byId.get('iso0').orbitBand, 1, 'Isolated node must have HD11 orbitBand=1');

const intel1 = CG.Intelligence.analyze(m2d, null);
const intel2 = CG.Intelligence.analyze(m2d, null);
assert.deepStrictEqual(intel1.units.map(u => u.members), intel2.units.map(u => u.members), 'Client Louvain must be deterministic');
assert(intel1.units.length >= 2, 'Two dense clusters should yield >= 2 Thought Units');

// Initial view policy: tiny graph -> strengthTier 'all', deep-link exempt preserved
const policy = CG.Intelligence.resolveInitialViewPolicy('personal', m2d, intel1, {{ entityId: 'iso0' }});
assert.strictEqual(policy.strengthTier, 'all');
assert.strictEqual(policy.deeplinkExemptId, 'iso0');

// Two-hop candidates with read-only cosine similarity boost (EntitySimilarityResponse schema)
const cands = CG.Intelligence.computeTwoHopCandidates(m2d, intel1, 'a0', {{
  available: true,
  neighbor_ids: ['b2'],
  target_sims_milli: [910],
}});
assert(cands.some(c => c.targetId === 'b2' && c.cosine > 0.9 && c.hasCosineBonus), 'Cosine similarity should enrich 2-hop candidate');

// Multi-path bridge discovery
const paths = CG.Intelligence.computeMultiPaths(m2d, intel1, 'a1', 'b2', {{ maxPaths: 3, maxHops: 4 }});
assert(paths.paths.length >= 1, 'Expected at least 1 diverse path from a1 to b2');

// Layout: 0% unit hull overlap + frozen (homeX, homeY) across strength tiers + Focus 0-overlap
const layout2d = new CG.Layout.LayoutEngine();
layout2d.setModel(m2d, intel1);
const unitRects = [...layout2d.unitRects.values()];
for (let i = 0; i < unitRects.length; i++) {{
  for (let j = i + 1; j < unitRects.length; j++) {{
    const A = unitRects[i], B = unitRects[j];
    const ox = Math.min(A.x + A.w, B.x + B.w) - Math.max(A.x, B.x);
    const oy = Math.min(A.y + A.h, B.y + B.h) - Math.max(A.y, B.y);
    assert(!(ox > 0 && oy > 0), 'Unit hulls must have 0% overlap');
  }}
}}
const homeSnapX = Float64Array.from(layout2d.homeX);
const homeSnapY = Float64Array.from(layout2d.homeY);

for (const tier of ['all', 'balanced', 'core']) {{
  const sc = CG.ViewModel.computeScene(m2d, intel1, {{ lens: 'map', strengthTier: tier }});
  layout2d.applyScene(sc, {{ instant: true }});
  for (let i = 0; i < m2d.primaryCount; i++) {{
    assert.strictEqual(layout2d.homeX[i], homeSnapX[i], 'homeX must remain frozen on strengthTier=' + tier);
    assert.strictEqual(layout2d.homeY[i], homeSnapY[i], 'homeY must remain frozen on strengthTier=' + tier);
  }}
}}

// All 5 lenses + Search emphasis without cl_ + Thought Trail + SHAPE_TENSION_RING
const allLensSpecs = {{}};
const lensConfigs = {{
  map: {{ lens: 'map', strengthTier: 'all', searchQuery: 'alpha', searchMatches: ['a0', 'a1'], trail: [{{ id: 'a0' }}, {{ id: 'b0' }}] }},
  focus: {{ lens: 'focus', focusAnchorId: 'a0', selectedNodeId: 'a0' }},
  bridge: {{ lens: 'bridge', bridgeSourceId: 'a1', bridgeTargetId: 'b2' }},
  contradiction: {{ lens: 'contradiction' }},
  discovery: {{ lens: 'discovery', focusAnchorId: 'a0' }},
}};
for (const [lensName, st] of Object.entries(lensConfigs)) {{
  const sc = CG.ViewModel.computeScene(m2d, intel1, st);
  assert.strictEqual(sc.lens, lensName);
  assert(sc.nodes.every(n => !String(n.id).startsWith('cl_')), 'SceneSpec must never emit cl_ nodes');
  allLensSpecs[lensName] = sc;
}}
assert(allLensSpecs.contradiction.nodes.some(n => n.visible && n.ring && n.ring.isTensionDouble), 'Contradiction lens must emit ring.isTensionDouble');
assert(allLensSpecs.map.nodes.some(n => n.id === 'a0' && n.trailIndex === 1) && allLensSpecs.map.nodes.some(n => n.id === 'b0' && n.trailIndex === 2), 'Thought Trail must assign ordered 1-based trailIndex values');

// Verify Engine translates ring.isTensionDouble into SHAPE_TENSION_RING (3) in Frame buffer
const contTension = makeContainer();
const engTension = new CG.Engine(contTension, {{ renderer: {{ backend: 'canvas2d' }} }});
layout2d.applyScene(allLensSpecs.contradiction, {{ instant: true }});
engTension.setModel(m2d);
engTension.setScene(allLensSpecs.contradiction, {{ positions: {{ x: layout2d.targetX, y: layout2d.targetY }}, layout: layout2d, animate: false }});
engTension._draw(0.1);
let foundTensionShape = false;
for (let k = 0; k < engTension.frame.nodeCount; k++) {{
  if (engTension.frame.nodes[k * CG.NODE_STRIDE + 3] === CG.SHAPE_TENSION_RING) foundTensionShape = true;
}}
assert(foundTensionShape, 'Engine must push SHAPE_TENSION_RING into Frame node buffer for contradiction nodes');
engTension.destroy();

// Focus lens 0-overlap verification
layout2d.applyScene(allLensSpecs.focus, {{ instant: true }});
const focusVis = [];
for (let i = 0; i < m2d.primaryCount; i++) {{
  if (allLensSpecs.focus.nodes[i].visible) focusVis.push(i);
}}
for (let a = 0; a < focusVis.length; a++) {{
  for (let b = a + 1; b < focusVis.length; b++) {{
    const i = focusVis[a], j = focusVis[b];
    const dist = Math.hypot(layout2d.targetX[i] - layout2d.targetX[j], layout2d.targetY[i] - layout2d.targetY[j]);
    const minDist = (allLensSpecs.focus.nodes[i].radius || 6) + (allLensSpecs.focus.nodes[j].radius || 6);
    assert(dist >= minDist - 0.5, 'Focus lens nodes overlapped: ' + m2d.nodes[i].id + ' vs ' + m2d.nodes[j].id);
  }}
}}

// Overlay helpers
const wrapped = CG.Overlay.wrapLabel('Very Long Concept Title For Wrapping', 80, 2, s => s.length * 6);
assert(wrapped.lines.length === 2 && wrapped.truncated === true);
assert.strictEqual(CG.Overlay.resolveLodTier(0.2), 'allsky');
assert.strictEqual(CG.Overlay.resolveLodTier(0.8), 'constellation');
assert.strictEqual(CG.Overlay.resolveLodTier(2.0), 'starsystem');

// 2. Primary z = 0 layout isolation check: with vs without remote layer nodes
const cont2d = makeContainer();
const eng2d = new CG.Engine(cont2d, {{ renderer: {{ backend: 'canvas2d' }} }});
assert.strictEqual(cont2d.children.length, 2, 'Engine must mount exact 2-canvas stack');
assert.strictEqual(cont2d.children[0].className, 'claire-graph-marks');
assert.strictEqual(cont2d.children[1].className, 'claire-graph-labels');
const mapScene2d = CG.ViewModel.computeScene(m2d, intel1, {{ lens: 'map', strengthTier: 'all' }});
layout2d.applyScene(mapScene2d, {{ instant: true }});
eng2d.setModel(m2d);
eng2d.setScene(mapScene2d, {{ positions: {{ x: layout2d.targetX, y: layout2d.targetY }}, layout: layout2d, animate: false }});
const pos2d = eng2d.getPositions(['a0', 'a1', 'b0', 'b1']);

const withRemoteRaw = makePrimary();
const remoteLayerNodes = [{{ id: 'r_anchor', label: 'Vesper', group: 'Concept', is_anchor: true }}];
const remoteLayerEdges = [];
for (let s = 0; s < 10; s++) {{
  remoteLayerNodes.push({{ id: 'r_sat_' + s, label: 'Sat ' + s, group: 'Concept' }});
  remoteLayerEdges.push({{ id: 're_' + s, from: 'r_anchor', to: 'r_sat_' + s }});
}}
withRemoteRaw.layers = [
  {{ z: -1, layer_key: 'z:-1:f', worldview: 'fictional', theme_label: 'Remote Fiction', nodes: remoteLayerNodes, edges: remoteLayerEdges }},
];
withRemoteRaw.bridges = [
  {{ id: 'br_1', source_entity_id: 'b1', target_entity_id: 'r_anchor', layer_key: 'z:-1:f', bridge_kind: 'adaptation', source_worldview: 'real', target_worldview: 'fictional' }},
];

const m25 = CG.Model.normalizeGraphPayload(withRemoteRaw);
const intel25 = CG.Intelligence.analyze(m25, null);
const layout25 = new CG.Layout.LayoutEngine();
layout25.setModel(m25, intel25);

const cont25 = makeContainer();
const eng25 = new CG.Engine(cont25, {{ renderer: {{ backend: 'canvas2d' }} }});
assert.strictEqual(eng25.options.renderer.elevationMode, false);
assert.strictEqual(eng25.tilt, 0);
const mapScene25Off = CG.ViewModel.computeScene(m25, intel25, {{ lens: 'map', strengthTier: 'all', elevationMode: false }});
layout25.applyScene(mapScene25Off, {{ instant: true }});
eng25.setModel(m25);
eng25.setScene(mapScene25Off, {{ positions: {{ x: layout25.targetX, y: layout25.targetY }}, layout: layout25, animate: false }});
const pos25 = eng25.getPositions(['a0', 'a1', 'b0', 'b1']);
for (const k of ['a0', 'a1', 'b0', 'b1']) {{
  assert(Math.abs(pos2d[k].x - pos25[k].x) < 1e-6 && Math.abs(pos2d[k].y - pos25[k].y) < 1e-6, 'Primary z=0 isolation broken for ' + k);
}}

// 3. Remote anchor aligned at primary counterpart and capped at <= 6 satellites at r = 46
reducedMotion = true;
const mapScene25On = CG.ViewModel.computeScene(m25, intel25, {{ lens: 'map', strengthTier: 'all', elevationMode: true }});
assert.strictEqual(mapScene25On.elevationMode, true);
layout25.applyScene(mapScene25On, {{ instant: true }});
eng25.setOptions({{ renderer: {{ elevationMode: true }} }});
eng25.setScene(mapScene25On, {{ positions: {{ x: layout25.targetX, y: layout25.targetY }}, layout: layout25, animate: false }});
assert(Math.abs(eng25.tilt - 0.58) < 1e-6, 'Tilt should snap to 0.58 under reduced motion');

const b1Pos = eng25.getPosition('b1');
const rAncPos = eng25.getPosition('r_anchor');
assert(Math.abs(rAncPos.x - b1Pos.x) < 1e-6 && Math.abs(rAncPos.y - b1Pos.y) < 1e-6, 'Remote anchor not aligned to primary counterpart');
let activeSats = 0;
for (let s = 0; s < 10; s++) {{
  const idx = m25.indexOf.get('r_sat_' + s);
  if (layout25.portalActive[idx]) {{
    activeSats++;
    const d = Math.hypot(layout25.targetX[idx] - rAncPos.x, layout25.targetY[idx] - rAncPos.y);
    assert(Math.abs(d - 46) < 1e-6, 'Satellite radius expected 46, got ' + d);
  }}
}}
assert.strictEqual(activeSats, 6, 'Satellites per anchor must be capped at 6');

// 4. Projection, DOMtoCanvas inversion on z = 0, multi-pass Painter draw, Canvas2D parity, and z=0 hit-test priority
const proj = eng25._project(125, -80, 0);
const inv = eng25.DOMtoCanvas(proj);
assert(Math.abs(inv.x - 125) < 1e-4 && Math.abs(inv.y - (-80)) < 1e-4, 'DOMtoCanvas z=0 inverse mismatch');

eng25._draw(0.5);
assert(eng25.frame.passes.length >= 3, 'Expected Painter passes in 2.5D mode');
assert(cont25.children[0]._calls.includes('fill') && cont25.children[0]._calls.includes('stroke'), 'Canvas2DRenderer must draw frame');

const scrB1 = eng25.canvasToDOM({{ x: b1Pos.x, y: b1Pos.y, z: 0 }});
const scrRem = eng25.canvasToDOM({{ x: rAncPos.x, y: rAncPos.y, z: -1 }});
assert.strictEqual(eng25._nodes[eng25._hitNode(scrB1.x, scrB1.y, 4)].id, 'b1');
assert.strictEqual(eng25._nodes[eng25._hitNode(scrRem.x, scrRem.y, 4)].id, 'r_anchor');

const remIdx = m25.indexOf.get('r_anchor');
eng25._screen.sx[remIdx] = scrB1.x;
eng25._screen.sy[remIdx] = scrB1.y;
assert.strictEqual(eng25._nodes[eng25._hitNode(scrB1.x, scrB1.y, 4)].id, 'b1', 'z=0 node must win hit test over z!=0');

// Non-map lens must auto-flatten 2.5D elevation
const focusFrom25 = CG.ViewModel.computeScene(m25, intel25, {{ lens: 'focus', focusAnchorId: 'a0', elevationMode: true }});
assert.strictEqual(focusFrom25.elevationMode, false, 'Non-map lens must auto-flatten 2.5D elevation');

// 5. Budget cap max_remote_nodes = 48 per layer
const capRemoteNodes = [];
const capBridges = [];
for (let i = 0; i < 60; i++) {{
  capRemoteNodes.push({{ id: 'ra_' + i, label: 'R' + i, group: 'Concept', is_anchor: true }});
  capBridges.push({{ id: 'b_' + i, source_entity_id: 'p_main', target_entity_id: 'ra_' + i, layer_key: 'z:1:r', bridge_kind: 'related' }});
}}
const manyRaw = {{
  nodes: [{{ id: 'p_main', label: 'Main', group: 'Org' }}],
  edges: [],
  layers: [
    {{ z: 1, layer_key: 'z:1:r', worldview: 'real', theme_label: 'Real Layer', nodes: capRemoteNodes, edges: [] }},
  ],
  bridges: capBridges,
}};
const mCap = CG.Model.normalizeGraphPayload(manyRaw);
const intelCap = CG.Intelligence.analyze(mCap, null);
const layoutCap = new CG.Layout.LayoutEngine();
layoutCap.setModel(mCap, intelCap);
const scCap = CG.ViewModel.computeScene(mCap, intelCap, {{ lens: 'map', strengthTier: 'all', elevationMode: true }});
layoutCap.applyScene(scCap, {{ instant: true }});
let activeRemote = 0;
for (let i = mCap.primaryCount; i < mCap.nodes.length; i++) {{
  if (layoutCap.portalActive[i]) activeRemote++;
}}
assert.strictEqual(activeRemote, 48, 'Remote nodes per layer must be capped at 48');

eng2d.destroy();
eng25.destroy();
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"Node declarative graph runtime harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_graph_meta_mode_runtime_behavior(node_available: bool) -> None:
    """Verify Option 3 adaptive collapsed thought-unit meta-graph policy, contours, bridges, and local expansion."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    graph_dir = _STATIC_JS_DIR / "graph"
    harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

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
  Uint32Array,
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
  matchMedia: () => ({{ matches: false }}),
  addEventListener() {{}},
  removeEventListener() {{}},
  document: {{
    hidden: false,
    documentElement: {{}},
    createElement: () => ({{ style: {{}}, setAttribute() {{}}, addEventListener() {{}}, removeEventListener() {{}}, getContext: () => null }}),
    querySelector: () => null,
    getElementById: () => null,
  }},
  navigator: {{}},
  location: {{ search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

for (const file of ['core.js', 'model.js', 'intelligence.js', 'viewmodel.js', 'layout.js']) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}

const CG = sandbox.ClaireGraph;

function buildClusteredGraph(totalNodes, unitCount) {{
  const nodes = [];
  const edges = [];
  const types = ['Concept', 'Tool', 'Org', 'Person'];
  const perUnit = Math.floor(totalNodes / unitCount);
  const anchors = [];
  const membersByUnit = [];
  let created = 0;

  for (let u = 0; u < unitCount; u++) {{
    const count = u === unitCount - 1 ? totalNodes - created : perUnit;
    const docId = 'doc_u' + u;
    const docId2 = 'doc_u' + u + '_b';
    const members = [];
    for (let k = 0; k < count; k++) {{
      const id = 'u' + u + '_n' + k;
      members.push(id);
      nodes.push({{
        id,
        label: 'U' + u + ' Node ' + k,
        group: types[(u + k) % types.length],
        sources: k % 2 === 0 ? [docId, docId2] : [docId],
      }});
      created++;
    }}
    anchors.push(members[0]);
    membersByUnit.push(members);
    // Dense intra-unit star + ring + chord structure so Louvain isolates each unit cleanly.
    for (let k = 1; k < count; k++) {{
      edges.push({{ id: 'es_' + u + '_' + k, from: members[0], to: members[k], label: 'contains', sources: [docId, docId2] }});
      if (k >= 2) {{
        edges.push({{ id: 'er_' + u + '_' + k, from: members[k - 1], to: members[k], label: 'relates_to', sources: [docId] }});
      }}
    }}
    if (count > 3) {{
      edges.push({{ id: 'ec_' + u, from: members[count - 1], to: members[1], label: 'supports', sources: [docId] }});
    }}
  }}

  // Sparse cross-unit bridges connecting every pair of units.
  for (let a = 0; a < unitCount; a++) {{
    for (let b = a + 1; b < unitCount; b++) {{
      edges.push({{
        id: 'br_' + a + '_' + b,
        from: anchors[a],
        to: anchors[b],
        label: 'bridges',
        sources: ['doc_u' + a, 'doc_u' + b],
      }});
    }}
  }}

  return {{ payload: {{ nodes, edges }}, anchors, membersByUnit }};
}}

// 1. resolveInitialViewPolicy across size/surface/viewport thresholds
const g210 = buildClusteredGraph(210, 4);
const m210 = CG.Model.normalizeGraphPayload(g210.payload);
const intel210 = CG.Intelligence.analyze(m210, null);
assert(intel210.units.filter(u => u.isMacro).length >= 3, 'Expected >= 3 macro units for 210-node graph');
assert(Array.isArray(intel210.unitMetaBridges) && intel210.unitMetaBridges.length >= 3, 'Expected unitMetaBridges for 4-unit graph');
assert.strictEqual(typeof CG.Intelligence.computeUnitMetaBridges, 'function', 'computeUnitMetaBridges must be exported');

const g70 = buildClusteredGraph(70, 4);
const m70 = CG.Model.normalizeGraphPayload(g70.payload);
const intel70 = CG.Intelligence.analyze(m70, null);

const g40 = buildClusteredGraph(40, 4);
const m40 = CG.Model.normalizeGraphPayload(g40.payload);
const intel40 = CG.Intelligence.analyze(m40, null);

assert.strictEqual(
  CG.Intelligence.resolveInitialViewPolicy('personal', m210, intel210, {{ viewportWidth: 1400 }}).mapViewMode,
  'meta',
  'N=210 desktop should default to meta',
);
assert.strictEqual(
  CG.Intelligence.resolveInitialViewPolicy('personal', m70, intel70, {{ isMobile: true, viewportWidth: 390 }}).mapViewMode,
  'meta',
  'N=70 mobile should default to meta',
);
assert.strictEqual(
  CG.Intelligence.resolveInitialViewPolicy('theme', m70, intel70, {{ viewportWidth: 1400 }}).mapViewMode,
  'meta',
  'N=70 theme surface should default to meta',
);
assert.strictEqual(
  CG.Intelligence.resolveInitialViewPolicy('personal', m40, intel40, {{ viewportWidth: 1400 }}).mapViewMode,
  'atlas',
  'N=40 desktop should default to atlas',
);

// 2. Initialize client layout so unit.cx/cy/rx/ry are populated, then computeScene in 'meta' mode
const layoutMeta = new CG.Layout.LayoutEngine();
layoutMeta.setModel(m210, intel210);
const macroUnits = intel210.units.filter(u => u.isMacro && u.anchorIdx >= 0);
const collapsedScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
}});
const superContours = collapsedScene.contours.filter(c => c.kind === 'unit_supernode');
assert.strictEqual(superContours.length, macroUnits.length, 'Collapsed meta mode must emit one unit_supernode contour per macro unit');
assert(superContours.every(c => c.badge && Array.isArray(c.badge.previewDots)), 'unit_supernode contours must carry previewDots');
const uniqueCenters = new Set(superContours.map(c => Math.round(c.wx) + ',' + Math.round(c.wy)));
assert.strictEqual(uniqueCenters.size, superContours.length, 'Client-layout unit_supernode contours must have distinct centers (not stacked at 0,0)');

const umetaEdges = collapsedScene.edges.filter(e => e.visible && String(e.id || '').startsWith('umeta:'));
assert(umetaEdges.length >= 1, 'Collapsed meta mode must emit visible umeta: virtual bridges');

const visibleCollapsedNodes = collapsedScene.nodes.filter(n => n.visible);
assert.strictEqual(visibleCollapsedNodes.length, macroUnits.length, 'Collapsed meta mode must show only supernode anchors for macro units');
assert(visibleCollapsedNodes.every(n => n.isSupernodeAnchor === true), 'Visible collapsed macro nodes must be marked isSupernodeAnchor');
assert.strictEqual(collapsedScene.panelData.metaSummary.mapViewMode, 'meta');

// Layout snaps collapsed supernode anchors via params.collapsedAnchorPos
layoutMeta.applyScene(collapsedScene, {{ instant: true }});
for (const u of macroUnits) {{
  const aIdx = u.anchorIdx;
  const expected = collapsedScene.layoutSpec.params.collapsedAnchorPos[aIdx];
  assert(Array.isArray(expected), 'collapsedAnchorPos must include macro anchor index');
  assert(Math.abs(layoutMeta.targetX[aIdx] - expected[0]) < 1e-6, 'Anchor X must snap to unit center');
  assert(Math.abs(layoutMeta.targetY[aIdx] - expected[1]) < 1e-6, 'Anchor Y must snap to unit center');
}}

// 2b. Edge cases: 2.5D bridge auto-expand (sourceIdx/targetIdx), filtered anchor fallback for umeta:, hasRelFilter disables meta mode
const firstNonAnchor = macroUnits[0].members.find(idx => idx !== macroUnits[0].anchorIdx);
const br25Model = CG.Model.normalizeGraphPayload({{
  nodes: g210.payload.nodes,
  edges: g210.payload.edges,
  layers: [{{ z: -1, layer_key: 'z:-1:f', worldview: 'fictional', theme_label: 'Remote', nodes: [{{ id: 'rem_a', label: 'Rem', group: 'Concept', is_anchor: true }}], edges: [] }}],
  bridges: [{{ id: 'br_25', source_entity_id: m210.nodes[firstNonAnchor].id, target_entity_id: 'rem_a', layer_key: 'z:-1:f', bridge_kind: 'adaptation' }}],
}});
const br25Intel = CG.Intelligence.analyze(br25Model, null);
const br25Layout = new CG.Layout.LayoutEngine();
br25Layout.setModel(br25Model, br25Intel);
const br25Scene = CG.ViewModel.computeScene(br25Model, br25Intel, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
  elevationMode: true,
}});
assert(br25Scene.panelData.metaSummary.expandedUnitIds.includes(br25Intel.nodeToUnit[firstNonAnchor]), '2.5D bridge sourceIdx unit must auto-expand');

const relFilteredScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
  hasRelFilter: true,
}});
assert.strictEqual(relFilteredScene.panelData.metaSummary.mapViewMode, 'atlas', 'hasRelFilter must exit meta mode');

const anchorFilteredScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
  minDeg: 3,
}});
const anchorFilteredUmeta = anchorFilteredScene.edges.filter(e => e.visible && String(e.id || '').startsWith('umeta:'));
assert(anchorFilteredUmeta.length >= 1, 'umeta: bridges must still resolve via activeAnchorByUnit when original anchors are filtered');

// 3. Expanding a single unit reveals only that unit's members while keeping others collapsed
const expandTarget = macroUnits[0];
const expandedScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [expandTarget.id],
  strengthTier: 'all',
}});
const expandedSuperContours = expandedScene.contours.filter(c => c.kind === 'unit_supernode');
assert.strictEqual(expandedSuperContours.length, macroUnits.length - 1, 'Expanding one unit must collapse the remaining macro units');
assert(!expandedSuperContours.some(c => c.unitId === expandTarget.id), 'Expanded unit must not keep a unit_supernode contour');
for (const mIdx of expandTarget.members) {{
  assert.strictEqual(expandedScene.nodes[mIdx].visible, true, 'All members of expanded unit must be visible');
}}
for (let i = 1; i < macroUnits.length; i++) {{
  const other = macroUnits[i];
  const hiddenNonAnchor = other.members.filter(idx => idx !== other.anchorIdx && !expandedScene.nodes[idx].visible);
  assert.strictEqual(hiddenNonAnchor.length, other.members.length - 1, 'Non-expanded unit members must stay collapsed');
}}

// 4. Never hide searchMatchIds or trail nodes in meta mode
const nonAnchorA = macroUnits[0].members.find(idx => idx !== macroUnits[0].anchorIdx);
const nonAnchorB = macroUnits[1].members.find(idx => idx !== macroUnits[1].anchorIdx);
const idA = m210.nodes[nonAnchorA].id;
const idB = m210.nodes[nonAnchorB].id;

const searchScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
  searchQuery: 'Node',
  searchMatchIds: [idA, idB],
}});
assert.strictEqual(searchScene.nodes[nonAnchorA].visible, true, 'searchMatchIds node A must remain visible');
assert.strictEqual(searchScene.nodes[nonAnchorB].visible, true, 'searchMatchIds node B must remain visible');

const trailScene = CG.ViewModel.computeScene(m210, intel210, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [],
  strengthTier: 'all',
  trail: [{{ id: idA }}, {{ id: idB }}],
}});
assert.strictEqual(trailScene.nodes[nonAnchorA].visible, true, 'Trail node A must be auto-expanded and visible');
assert.strictEqual(trailScene.nodes[nonAnchorB].visible, true, 'Trail node B must be auto-expanded and visible');
assert(trailScene.panelData.metaSummary.expandedUnitIds.includes(macroUnits[0].id), 'Trail unit A should auto-expand');
assert(trailScene.panelData.metaSummary.expandedUnitIds.includes(macroUnits[1].id), 'Trail unit B should auto-expand');
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"Node meta-mode runtime harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_organic_hull_polygon_runtime_behavior(node_available: bool) -> None:
    """Verify hybrid Bubble-Sets organic hull generation, degenerate cases, non-self-intersection, ear-clipping, caching, and MST constellations."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    graph_dir = _STATIC_JS_DIR / "graph"
    harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function makeCanvas() {{
  const ctx = {{
    canvas: null,
    setTransform() {{}}, clearRect() {{}}, beginPath() {{}}, moveTo() {{}}, lineTo() {{}},
    quadraticCurveTo() {{}}, closePath() {{}}, arc() {{}}, rect() {{}}, roundRect() {{}},
    fill() {{}}, stroke() {{}}, setLineDash() {{}},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(t) {{ return {{ width: String(t || '').length * 6 }}; }},
    fillText() {{}}, strokeText() {{}}, save() {{}}, restore() {{}},
    fillStyle: '#000', strokeStyle: '#000', lineWidth: 1, lineCap: 'round', lineJoin: 'round',
    textBaseline: 'middle', textAlign: 'left', font: '12px sans-serif', globalAlpha: 1,
  }};
  const el = {{
    className: '', style: {{}}, width: 800, height: 600,
    setAttribute() {{}}, addEventListener() {{}}, removeEventListener() {{}}, remove() {{}},
    getContext(kind) {{ return kind === '2d' ? ctx : null; }},
  }};
  ctx.canvas = el;
  return el;
}}

const sandbox = {{
  console, Math, Number, String, Array, Object, Map, Set,
  Int8Array, Int32Array, Uint8Array, Uint16Array, Uint32Array, Float32Array, Float64Array,
  Promise, Error, URLSearchParams,
  performance: {{ now: () => Date.now() }},
  requestAnimationFrame: () => 0, cancelAnimationFrame: () => {{}},
  setTimeout, clearTimeout,
  getComputedStyle: () => ({{ position: 'relative', backgroundColor: '#ffffff', getPropertyValue: () => '' }}),
  matchMedia: () => ({{ matches: false }}),
  addEventListener() {{}}, removeEventListener() {{}},
  document: {{
    hidden: false, documentElement: {{}},
    createElement: () => makeCanvas(),
    addEventListener() {{}}, removeEventListener() {{}},
    querySelector: () => null, getElementById: () => null,
  }},
  navigator: {{}}, location: {{ search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

for (const file of ['core.js', 'model.js', 'intelligence.js', 'viewmodel.js', 'layout.js', 'renderers.js', 'overlay.js', 'engine.js']) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}

const CG = sandbox.ClaireGraph;
assert.strictEqual(typeof CG.buildOrganicHull, 'function');
assert.strictEqual(typeof CG.pointInPolygon, 'function');
assert.strictEqual(typeof CG.triangulateEarClip, 'function');
assert.strictEqual(typeof CG.computeSeamlessDash, 'function');
assert(CG.GRAPH_WGSL.includes('fn hullFillFragment') && CG.GRAPH_WGSL.includes('fn hullStrokeFragment'));

function segsIntersectProper(ax, ay, bx, by, cx, cy, dx, dy) {{
  const ccw = (px, py, qx, qy, rx, ry) => (rx - px) * (qy - py) - (ry - py) * (qx - px);
  const d1 = ccw(ax, ay, bx, by, cx, cy);
  const d2 = ccw(ax, ay, bx, by, dx, dy);
  const d3 = ccw(cx, cy, dx, dy, ax, ay);
  const d4 = ccw(cx, cy, dx, dy, bx, by);
  return ((d1 > 1e-5 && d2 < -1e-5) || (d1 < -1e-5 && d2 > 1e-5)) &&
         ((d3 > 1e-5 && d4 < -1e-5) || (d3 < -1e-5 && d4 > 1e-5));
}}

function assertSimpleHull(hull, members, label) {{
  assert(hull && hull.pts && hull.count >= 8, label + ': expected >= 8 vertices, got ' + (hull && hull.count));
  assert(hull.area > 0, label + ': expected positive CCW area');
  assert(hull.area < hull.aabbArea, label + ': hull area must be strictly smaller than AABB area');
  assert(hull.triIndices && hull.triIndices.length >= (hull.count - 2) * 3 - 6, label + ': missing ear-clip triangles');
  assert(Number.isFinite(hull.crestX) && Number.isFinite(hull.crestY), label + ': missing rim crest');
  assert(Array.isArray(hull.crestCandidates) && hull.crestCandidates.length >= 1, label + ': missing crest candidates');
  for (const m of members) {{
    assert(CG.pointInPolygon(m.x, m.y, hull.pts, hull.count), label + ': member (' + m.x + ',' + m.y + ') escaped hull');
  }}
  // Check non-self-intersection across non-adjacent edges.
  const n = hull.count;
  for (let i = 0; i < n; i++) {{
    const i2 = (i + 1) % n;
    for (let j = i + 2; j < n; j++) {{
      if (i === 0 && j === n - 1) continue;
      const j2 = (j + 1) % n;
      assert(
        !segsIntersectProper(
          hull.pts[i * 2], hull.pts[i * 2 + 1], hull.pts[i2 * 2], hull.pts[i2 * 2 + 1],
          hull.pts[j * 2], hull.pts[j * 2 + 1], hull.pts[j2 * 2], hull.pts[j2 * 2 + 1]
        ),
        label + ': self-intersection between edge ' + i + ' and ' + j
      );
    }}
  }}
}}

// 1. Degenerate 0 / 1 / 2 / collinear-3
assert.strictEqual(CG.buildOrganicHull([], [], [], {{}}), null);
const one = [{{ x: 10, y: 20, r: 8, id: 'n0' }}];
const h1 = CG.buildOrganicHull(one, [], [], {{ padWorld: 24 }});
assert.strictEqual(h1.method, 'circle');
assertSimpleHull(h1, one, '1-node');

const two = [{{ x: 0, y: 0, r: 8, id: 'n0' }}, {{ x: 120, y: 0, r: 8, id: 'n1' }}];
const h2 = CG.buildOrganicHull(two, [], [[0, 1]], {{ padWorld: 24 }});
assert.strictEqual(h2.method, 'capsule');
assertSimpleHull(h2, two, '2-node');

const col3 = [{{ x: 0, y: 0, r: 8, id: 'c0' }}, {{ x: 70, y: 2, r: 8, id: 'c1' }}, {{ x: 140, y: 0, r: 8, id: 'c2' }}];
const h3col = CG.buildOrganicHull(col3, [], [[0, 1], [1, 2]], {{ padWorld: 24 }});
assert.strictEqual(h3col.method, 'capsule');
assertSimpleHull(h3col, col3, '3-node collinear');

// 2. Non-collinear 3-node triad
const tri3 = [{{ x: 0, y: 0, r: 8, id: 't0' }}, {{ x: 120, y: 0, r: 8, id: 't1' }}, {{ x: 60, y: 104, r: 8, id: 't2' }}];
const h3 = CG.buildOrganicHull(tri3, [], [[0, 1], [1, 2], [0, 2]], {{ padWorld: 24 }});
assertSimpleHull(h3, tri3, '3-node triad');

// 3. Convex 5-node pentagon
const pent = [];
for (let i = 0; i < 5; i++) {{
  const a = (i / 5) * Math.PI * 2;
  pent.push({{ x: Math.cos(a) * 90, y: Math.sin(a) * 90, r: 8, id: 'p' + i }});
}}
const hPent = CG.buildOrganicHull(pent, [], [[0, 1], [1, 2], [2, 3], [3, 4], [4, 0]], {{ padWorld: 24 }});
assertSimpleHull(hPent, pent, 'convex 5-node');

// 4. Concave L-shaped 7-node cluster with non-member obstacle sitting in the empty bay
const lShape = [
  {{ x: 0, y: 0, r: 8, id: 'l0' }},
  {{ x: 0, y: 70, r: 8, id: 'l1' }},
  {{ x: 0, y: 140, r: 8, id: 'l2' }},
  {{ x: 0, y: 210, r: 8, id: 'l3' }},
  {{ x: 70, y: 210, r: 8, id: 'l4' }},
  {{ x: 140, y: 210, r: 8, id: 'l5' }},
  {{ x: 210, y: 210, r: 8, id: 'l6' }},
];
const lEdges = [[0, 1], [1, 2], [2, 3], [3, 4], [4, 5], [5, 6]];
const bayObstacle = [{{ x: 140, y: 40, r: 8 }}];
const hL = CG.buildOrganicHull(lShape, bayObstacle, lEdges, {{ padWorld: 24 }});
assertSimpleHull(hL, lShape, 'concave L-shaped');
assert(hL.area < hL.aabbArea * 0.85, 'L-shaped hull area should hug concavity (< 85% AABB), got ' + (hL.area / hL.aabbArea).toFixed(3));
assert.strictEqual(CG.pointInPolygon(bayObstacle[0].x, bayObstacle[0].y, hL.pts, hL.count), false, 'Obstacle inside L bay must stay outside organic hull');
assert.strictEqual(CG.pointInPolygon(190, 20, hL.pts, hL.count), false, 'Outer empty corner of L AABB must miss pointInPolygon');

// 5. Multi-component guard: two widely spaced pairs connected by intra-edge stay in a single enclosing hull
const split = [
  {{ x: 0, y: 0, r: 8, id: 's0' }},
  {{ x: 40, y: 0, r: 8, id: 's1' }},
  {{ x: 320, y: 0, r: 8, id: 's2' }},
  {{ x: 360, y: 0, r: 8, id: 's3' }},
];
const hSplit = CG.buildOrganicHull(split, [], [[0, 1], [1, 2], [2, 3]], {{ padWorld: 22 }});
assertSimpleHull(hSplit, split, 'multi-component guard');

// 6. Seamless loop dashing snaps exact cycle count
const perim = 400;
const eff = CG.computeSeamlessDash(perim, 6);
assert(eff > 0);
const ratio = perim / (2 * eff);
assert(Math.abs(ratio - Math.round(ratio)) < 1e-6, 'Seamless dash must divide perimeter evenly');

// 7. World-space cache reuse across zoom changes in Engine + MST constellation previewEdges
const nodes = [];
const edges = [];
for (let u = 0; u < 2; u++) {{
  for (let k = 0; k < 10; k++) {{
    nodes.push({{ id: 'u' + u + '_n' + k, label: 'N' + u + '_' + k, group: k % 2 ? 'Tool' : 'Concept', sources: ['d' + u] }});
    if (k > 0) edges.push({{ id: 'e_' + u + '_' + k, from: 'u' + u + '_n0', to: 'u' + u + '_n' + k, label: 'uses', sources: ['d' + u] }});
  }}
}}
edges.push({{ id: 'ebr', from: 'u0_n0', to: 'u1_n0', label: 'bridges', sources: ['d0', 'd1'] }});
const model = CG.Model.normalizeGraphPayload({{ nodes, edges }});
const intel = CG.Intelligence.analyze(model, null);
const layout = new CG.Layout.LayoutEngine();
layout.setModel(model, intel);

const cont = {{
  style: {{ position: 'relative' }}, children: [],
  appendChild(c) {{ this.children.push(c); }},
  replaceChild(n, o) {{ const idx = this.children.indexOf(o); if (idx >= 0) this.children[idx] = n; }},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }}; }},
  addEventListener() {{}}, removeEventListener() {{}},
}};
const eng = new CG.Engine(cont, {{ renderer: {{ backend: 'canvas2d' }} }});
eng.setModel(model);
// Option C default: showUnitContours is false on idle star-constellation map.
const defaultAtlasScene = CG.ViewModel.computeScene(model, intel, {{ lens: 'map', mapViewMode: 'atlas', strengthTier: 'all' }});
assert.strictEqual(defaultAtlasScene.contours.length, 0, 'Idle star-constellation map must default to showUnitContours=false');
const atlasScene = CG.ViewModel.computeScene(model, intel, {{ lens: 'map', mapViewMode: 'atlas', strengthTier: 'all', showUnitContours: true }});
layout.applyScene(atlasScene, {{ instant: true }});
assert.strictEqual(layout.starPhysicsActive, true, 'Star physics must be active in atlas map view');
const stepRes = layout.step(1 / 60, {{ ambient: true, reducedMotion: false, hovered: -1, dragging: -1, selected: false, scale: 1 }});
assert.strictEqual(stepRes.starPhysics, true, 'layout.step() must run star physics in atlas map view');
const xBefore = layout.x[0];
layout.step(1 / 60, {{ ambient: true, reducedMotion: true, hovered: -1, dragging: -1, selected: false, scale: 1 }});
assert(Number.isFinite(layout.x[0]) && Number.isFinite(xBefore));
// Witness subgraph focus mode with SHAPE_TENSION_RING accents (no opaque black contradiction lines)
const wScene = CG.ViewModel.computeScene(model, intel, {{ lens: 'contradiction', witnessNodeIds: ['u0_n0', 'u0_n1'], witnessEdgeIds: ['e_0_1'] }});
assert(wScene.nodes.filter(n => n.visible && n.ring && n.ring.isTensionDouble).length === 2, 'Witness nodes must carry tension double ring');
eng.setScene(atlasScene, {{ positions: {{ x: layout.targetX, y: layout.targetY }}, layout, animate: false }});
eng.cam.scale = 0.6;
eng._draw(0.1);
const organicResolved = eng._resolvedContours.filter(c => c.isOrganic);
assert(organicResolved.length >= 2, 'Expected organic unit_hull contours from Engine');
assert(organicResolved.every(c => c.count >= 8 && c.pts.length === c.count * 2));
const firstHullRef = eng._hullCache.get(organicResolved[0].id).hull;
// Pan & zoom must reuse cached world-space hull object (O(1) fast path, P7 stability).
eng.cam.scale = 1.4;
eng.cam.x = 50;
eng._draw(0.2);
const secondHullRef = eng._hullCache.get(organicResolved[0].id).hull;
assert.strictEqual(firstHullRef, secondHullRef, 'World-space organic hull cache must be reused across pan/zoom');

// Push to Frame must populate frame.hulls (not rigid frame.contours for unit_hull)
assert(eng.frame.hulls.length >= organicResolved.length, 'Organic hulls must be pushed into frame.hulls');

// Collapsed meta unit_supernode must emit MST constellation previewEdges (K-1 edges, normalized nx/ny)
const metaScene = CG.ViewModel.computeScene(model, intel, {{ lens: 'map', mapViewMode: 'meta', expandedUnitIds: [], strengthTier: 'all' }});
const superC = metaScene.contours.filter(c => c.kind === 'unit_supernode');
assert(superC.length >= 2);
for (const sc of superC) {{
  const dots = sc.badge.previewDots;
  const pEdges = sc.badge.previewEdges;
  assert(Array.isArray(dots) && dots.length >= 4 && dots.length <= 9);
  assert(dots.every(d => Number.isFinite(d.nx) && Number.isFinite(d.ny) && Math.hypot(d.nx, d.ny) <= 0.725));
  assert(Array.isArray(pEdges) && pEdges.length === dots.length - 1, 'MST constellation must have K-1 edges');
}}

eng.destroy();
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"Node organic hull runtime harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_graph_polish_fixes_runtime_behavior(node_available: bool) -> None:
    """Verify Overview KPI contradiction sync (with stale KB response guard), compact fit zoom/setSize flush, and compact meta-graph badge collision avoidance."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    graph_dir = _STATIC_JS_DIR / "graph"
    harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function makeCanvas() {{
  const placedBadges = [];
  const ctx = {{
    canvas: null,
    setTransform() {{}}, clearRect() {{}}, beginPath() {{}}, moveTo() {{}}, lineTo() {{}},
    quadraticCurveTo() {{}}, closePath() {{}}, arc() {{}}, rect() {{}},
    roundRect(x, y, w, h) {{ placedBadges.push([x, y, w, h]); }},
    fill() {{}}, stroke() {{}}, setLineDash() {{}},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(t) {{ return {{ width: String(t || '').length * 7 }}; }},
    fillText() {{}}, strokeText() {{}}, save() {{}}, restore() {{}},
    fillStyle: '#000', strokeStyle: '#000', lineWidth: 1, lineCap: 'round', lineJoin: 'round',
    textBaseline: 'middle', textAlign: 'left', font: '12px sans-serif', globalAlpha: 1,
  }};
  const el = {{
    className: '', style: {{}}, width: 547, height: 650,
    setAttribute() {{}}, addEventListener() {{}}, removeEventListener() {{}}, remove() {{}},
    getContext(kind) {{ return kind === '2d' ? ctx : null; }},
    _placedBadges: placedBadges,
  }};
  ctx.canvas = el;
  return el;
}}

function makeEl(tag) {{
  const node = {{
    tagName: String(tag || 'div').toUpperCase(),
    className: '',
    textContent: '',
    hidden: false,
    style: {{}},
    dataset: {{}},
    attrs: {{}},
    children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k]; }},
    addEventListener() {{}},
    removeEventListener() {{}},
    appendChild(c) {{
      if (c && c.isFragment) {{
        this.children.push(...c.children);
        c.children = [];
      }} else {{
        this.children.push(c);
      }}
      return c;
    }},
    replaceChildren(...items) {{
      this.children = [];
      for (const it of items) this.appendChild(it);
    }},
  }};
  return node;
}}

function findTextNodes(node, out) {{
  if (!node) return out;
  if (node.textContent) out.push(node.textContent);
  if (Array.isArray(node.children)) {{
    for (const c of node.children) findTextNodes(c, out);
  }}
  return out;
}}

let activeKb = '1';
const deferredFetches = [];
const elements = new Map();
const hostEl = makeEl('div');
const badgeEl = makeEl('span');
elements.set('entws-body', hostEl);
elements.set('entws-audit-badge', badgeEl);

const sandbox = {{
  console, Math, Number, String, Array, Object, Map, Set,
  Int8Array, Int32Array, Uint8Array, Uint16Array, Uint32Array, Float32Array, Float64Array,
  Promise, Error, URLSearchParams, Date,
  performance: {{ now: () => Date.now() }},
  requestAnimationFrame: () => 0, cancelAnimationFrame: () => {{}},
  setTimeout, clearTimeout,
  getComputedStyle: () => ({{ position: 'relative', backgroundColor: '#ffffff', getPropertyValue: () => '' }}),
  matchMedia: () => ({{ matches: false }}),
  addEventListener() {{}}, removeEventListener() {{}},
  currentKbNumber: () => activeKb,
  rootUrl: (p) => '/' + String(p || '').replace(/^\\/+/, ''),
  fetch: (url) => new Promise((resolve) => {{ deferredFetches.push({{ url: String(url), resolve }}); }}),
  document: {{
    hidden: false,
    body: {{ classList: {{ contains: () => true }} }},
    documentElement: {{}},
    createElement: (tag) => makeEl(tag),
    createTextNode: (t) => ({{ textContent: String(t), children: [] }}),
    createDocumentFragment: () => ({{ isFragment: true, children: [], appendChild(c) {{ if (c && c.isFragment) {{ this.children.push(...c.children); c.children = []; }} else this.children.push(c); }} }}),
    addEventListener() {{}}, removeEventListener() {{}},
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => elements.get(id) || null,
  }},
  navigator: {{}}, location: {{ pathname: '/kb/1/graph', search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

for (const file of ['core.js', 'model.js', 'intelligence.js', 'viewmodel.js', 'layout.js', 'renderers.js', 'overlay.js', 'engine.js', 'workspace_controller.js']) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}
sandbox.document.createElement = (tag) => (tag === 'canvas' ? makeCanvas() : makeEl(tag));

const CG = sandbox.ClaireGraph;

function makeGraph(n, clusters, isolates) {{
  const nodes = [], edges = [];
  const types = ['Concept', 'Tool', 'Org', 'Person'];
  const mainN = n - isolates;
  const perC = Math.max(2, Math.floor(mainN / clusters));
  for (let i = 0; i < mainN; i++) {{
    const c = Math.min(clusters - 1, Math.floor(i / perC));
    const hub = c * perC;
    nodes.push({{ id: 'n' + i, label: 'Unit' + c + ' Item ' + i, group: types[i % 4], sources: ['d' + c] }});
    if (i !== hub) edges.push({{ id: 'e' + i, from: 'n' + hub, to: 'n' + i, label: 'uses', sources: ['d' + c] }});
    if (i > hub + 1 && i % 3 === 0) edges.push({{ id: 'ec' + i, from: 'n' + (i - 1), to: 'n' + i, label: 'links', sources: ['d' + c] }});
  }}
  for (let c = 1; c < clusters; c++) {{
    edges.push({{ id: 'br' + c, from: 'n0', to: 'n' + (c * perC), label: 'rel', sources: ['d0', 'd' + c] }});
  }}
  for (let i = 0; i < isolates; i++) {{
    nodes.push({{ id: 'iso' + i, label: 'Iso ' + i, group: 'Concept', sources: ['di' + i] }});
  }}
  return {{ nodes, edges }};
}}

// 1. Small-graph fit zoom + Engine.setSize flush + 500n/3600n zero clipping
for (const [label, n, c, iso, W, H, minScale] of [
  ['25n-1c-dock', 25, 1, 0, 547, 650, 1.8],
  ['25n-3c-dock', 25, 3, 0, 547, 650, 1.2],
  ['500n-12c-dock', 500, 12, 20, 547, 650, 0.1],
  ['3600n-30c-wide', 3600, 30, 100, 1200, 760, 0.1],
]) {{
  const m = CG.Model.normalizeGraphPayload(makeGraph(n, c, iso));
  const intel = CG.Intelligence.analyze(m, null);
  const lay = new CG.Layout.LayoutEngine();
  lay.setModel(m, intel);
  const st = {{ lens: 'map', mapViewMode: 'atlas', strengthTier: n < 30 ? 'all' : 'balanced', allowMacroInitialFit: true, viewportWidth: W, viewportHeight: H }};
  const sc = CG.ViewModel.computeScene(m, intel, st);
  lay.applyScene(sc, {{ instant: true }});
  const cont = {{
    style: {{ position: 'relative' }}, children: [],
    appendChild(ch) {{ this.children.push(ch); }},
    replaceChild(nw, od) {{ const i = this.children.indexOf(od); if (i >= 0) this.children[i] = nw; }},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }}; }},
    addEventListener() {{}}, removeEventListener() {{}},
  }};
  const eng = new CG.Engine(cont, {{ renderer: {{ backend: 'canvas2d' }} }});
  eng.setModel(m);
  const autoInitialFit = !sc.cameraHint || sc.cameraHint.action === 'none';
  eng.setScene(sc, {{ positions: {{ x: lay.targetX, y: lay.targetY }}, layout: lay, animate: false, fit: autoInitialFit }});
  eng.setSize(W, H);
  assert.strictEqual(eng._pendingFit, null, label + ': setSize must flush _pendingFit');
  assert(eng.cam.scale >= minScale, label + ': scale too small: ' + eng.cam.scale);
  const targetIds = (sc.cameraHint && sc.cameraHint.targetIds && sc.cameraHint.targetIds.length) ? new Set(sc.cameraHint.targetIds) : null;
  for (let i = 0; i < eng._nodes.length; i++) {{
    const nd = eng._nodes[i];
    if (!nd.visible || (targetIds && !targetIds.has(nd.id))) continue;
    const p = eng._project(eng._posX[i], eng._posY[i], 0);
    assert(p.x >= -1 && p.x <= W + 1 && p.y >= -1 && p.y <= H + 1, label + ': node clipped');
  }}
  eng.destroy();
}}

// 2. Compact meta-graph (<= 6 supernodes) separation & overlay badge collision avoidance
const m3 = CG.Model.normalizeGraphPayload(makeGraph(27, 3, 0));
const intel3 = CG.Intelligence.analyze(m3, null);
const lay3 = new CG.Layout.LayoutEngine();
lay3.setModel(m3, intel3);
const sc3 = CG.ViewModel.computeScene(m3, intel3, {{
  lens: 'map', mapViewMode: 'meta', expandedUnitIds: [], strengthTier: 'all',
  allowMetaFit: true, viewportWidth: 547, viewportHeight: 650,
  unitSubtextFn: c => c + ' entities',
}});
sc3.cameraHint.animation = false;
lay3.applyScene(sc3, {{ instant: true }});
const superC = sc3.contours.filter(c => c.kind === 'unit_supernode');
assert.strictEqual(superC.length, 3);
for (let i = 0; i < superC.length; i++) {{
  for (let j = i + 1; j < superC.length; j++) {{
    const d = Math.hypot(superC[i].wx - superC[j].wx, superC[i].wy - superC[j].wy);
    assert(d >= superC[i].halfW + superC[j].halfW + 90, 'Compact supernodes must stay separated');
  }}
}}
const cont3 = {{
  style: {{ position: 'relative' }}, children: [],
  appendChild(ch) {{ this.children.push(ch); }},
  replaceChild(nw, od) {{ const i = this.children.indexOf(od); if (i >= 0) this.children[i] = nw; }},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, right: 547, bottom: 650, width: 547, height: 650 }}; }},
  addEventListener() {{}}, removeEventListener() {{}},
}};
const eng3 = new CG.Engine(cont3, {{ renderer: {{ backend: 'canvas2d' }} }});
eng3.setModel(m3);
eng3.setScene(sc3, {{ positions: {{ x: lay3.targetX, y: lay3.targetY }}, layout: lay3, animate: false }});
eng3._draw(0.1);
const badges = eng3.labelCanvas._placedBadges;
assert.strictEqual(badges.length, 3, 'All 3 compact supernode badges should render');
const orbs = eng3._resolvedContours.filter(c => c.kind === 'unit_supernode');
for (let i = 0; i < badges.length; i++) {{
  const b = badges[i];
  for (let j = i + 1; j < badges.length; j++) {{
    const b2 = badges[j];
    const ov = b[0] < b2[0] + b2[2] && b[0] + b[2] > b2[0] && b[1] < b2[1] + b2[3] && b[1] + b[3] > b2[1];
    assert(!ov, 'Supernode badges must not overlap');
  }}
  for (let k = 0; k < orbs.length; k++) {{
    const o = orbs[k];
    const nx = Math.max(b[0], Math.min(o.cx, b[0] + b[2]));
    const ny = Math.max(b[1], Math.min(o.cy, b[1] + b[3]));
    assert(Math.hypot(o.cx - nx, o.cy - ny) >= o.halfW - 0.5, 'Badge must not hit any supernode orb');
  }}
}}
eng3.destroy();

// 3. Overview KPI sync + stale KB response guard
(async () => {{
  const wg = sandbox.ClaireWorkspaceGraph.create();
  wg.configure({{ currentKbNumber: () => activeKb, rootUrl: sandbox.rootUrl }});
  wg.renderEntityWorkspace(null);
  assert.strictEqual(deferredFetches.length, 1, 'Overview must trigger contradiction summary fetch');
  assert(deferredFetches[0].url.includes('/api/v1/kbs/1/contradictions'));

  // Simulate KB switch before KB 1 response arrives
  activeKb = '2';
  wg.renderEntityWorkspace(null);
  assert.strictEqual(deferredFetches.length, 2, 'KB switch must fetch new KB contradictions');
  assert(deferredFetches[1].url.includes('/api/v1/kbs/2/contradictions'));

  // Resolve KB 2 first with schema mismatches 1 · 12 and conflicts 2
  deferredFetches[1].resolve({{
    ok: true,
    json: async () => ({{ conflicts_count: 2, schema_mismatches_count: 1, schema_mismatch_rows_count: 12, groups: [] }}),
  }});
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  // Resolve stale KB 1 response afterward — must be ignored!
  deferredFetches[0].resolve({{
    ok: true,
    json: async () => ({{ conflicts_count: 99, schema_mismatches_count: 9, schema_mismatch_rows_count: 999, groups: [] }}),
  }});
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const overviewTexts = findTextNodes(hostEl, []);
  assert(overviewTexts.includes('2'), 'Overview conflicts KPI must show KB 2 count (2)');
  assert(overviewTexts.includes('1 \\u00B7 12'), 'Overview schema mismatch KPI must show KB 2 count (1 · 12)');
  assert(!overviewTexts.includes('99'), 'Stale KB 1 conflicts count must be ignored');
  assert(!overviewTexts.includes('9 \\u00B7 999'), 'Stale KB 1 mismatch count must be ignored');

  // Switch to Audit tab and verify exact matching counts
  wg.setWorkspaceTab('audit');
  const auditTexts = findTextNodes(hostEl, []);
  assert(auditTexts.some(t => t.includes('(2)')), 'Audit conflicts tab must match Overview (2)');
  assert(auditTexts.some(t => t.includes('(1 · 12)')), 'Audit mismatch tab must match Overview (1 · 12)');
}})().catch(err => {{ console.error(err); process.exit(1); }});
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"Node graph polish runtime harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_constellation_hydrated_star_layout_and_meta_hover_contours(node_available: bool) -> None:
    """Verify hydrated star-constellation layout, 3,600-node full fit, uncapped meta expansion, remainder reveal, and hoverOnly expanded hull interaction."""
    if not node_available:
        pytest.skip("Node.js is not installed on the system")

    graph_dir = _STATIC_JS_DIR / "graph"
    harness = f"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

function makeCanvas() {{
  const ctx = {{
    canvas: null,
    setTransform() {{}}, clearRect() {{}}, beginPath() {{}}, moveTo() {{}}, lineTo() {{}},
    quadraticCurveTo() {{}}, closePath() {{}}, arc() {{}}, rect() {{}}, roundRect() {{}},
    fill() {{}}, stroke() {{}}, setLineDash() {{}},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(t) {{ return {{ width: String(t || '').length * 6 }}; }},
    fillText() {{}}, strokeText() {{}}, save() {{}}, restore() {{}},
    fillStyle: '#000', strokeStyle: '#000', lineWidth: 1, lineCap: 'round', lineJoin: 'round',
    textBaseline: 'middle', textAlign: 'left', font: '12px sans-serif', globalAlpha: 1,
  }};
  const el = {{
    className: '', style: {{}}, width: 1200, height: 760,
    setAttribute() {{}}, addEventListener() {{}}, removeEventListener() {{}}, remove() {{}},
    getContext(kind) {{ return kind === '2d' ? ctx : null; }},
  }};
  ctx.canvas = el;
  return el;
}}

function makeContainer(W, H) {{
  const listeners = new Map();
  return {{
    style: {{ position: 'relative' }},
    children: [],
    appendChild(c) {{ this.children.push(c); }},
    replaceChild(n, o) {{ const idx = this.children.indexOf(o); if (idx >= 0) this.children[idx] = n; }},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, right: W, bottom: H, width: W, height: H }}; }},
    addEventListener(type, fn) {{ listeners.set(type, fn); }},
    removeEventListener(type) {{ listeners.delete(type); }},
    clientWidth: W,
    clientHeight: H,
    _listeners: listeners,
  }};
}}

function makeEl(tag) {{
  return {{
    tagName: String(tag || 'div').toUpperCase(),
    className: '', textContent: '', hidden: false, style: {{}}, dataset: {{}}, attrs: {{}}, children: [],
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k]; }},
    addEventListener() {{}}, removeEventListener() {{}},
    appendChild(c) {{ this.children.push(c); return c; }},
    replaceChildren(...items) {{ this.children = items.slice(); }},
  }};
}}

const elements = new Map();
const sandbox = {{
  console, Math, Number, String, Array, Object, Map, Set,
  Int8Array, Int32Array, Uint8Array, Uint16Array, Uint32Array, Float32Array, Float64Array,
  Promise, Error, URLSearchParams, Date,
  performance: {{ now: () => Date.now() }},
  requestAnimationFrame: () => 0, cancelAnimationFrame: () => {{}},
  setTimeout, clearTimeout,
  getComputedStyle: () => ({{ position: 'relative', backgroundColor: '#ffffff', getPropertyValue: () => '' }}),
  matchMedia: () => ({{ matches: false }}),
  addEventListener() {{}}, removeEventListener() {{}},
  document: {{
    hidden: false,
    body: {{ classList: {{ contains: () => false }} }},
    documentElement: {{ getAttribute: () => null }},
    createElement: (tag) => (tag === 'canvas' ? makeCanvas() : makeEl(tag)),
    createTextNode: (t) => ({{ textContent: String(t), children: [] }}),
    addEventListener() {{}}, removeEventListener() {{}},
    querySelector: () => null,
    querySelectorAll: () => [],
    getElementById: (id) => elements.get(id) || null,
  }},
  navigator: {{}},
  location: {{ pathname: '/graph', search: '' }},
}};
sandbox.window = sandbox;
sandbox.global = sandbox;
vm.createContext(sandbox);

for (const file of ['core.js', 'model.js', 'intelligence.js', 'viewmodel.js', 'layout.js', 'renderers.js', 'overlay.js', 'engine.js', 'workspace_controller.js']) {{
  const code = fs.readFileSync({str(graph_dir)!r} + '/' + file, 'utf8');
  vm.runInContext(code, sandbox, {{ filename: file }});
}}
const CG = sandbox.ClaireGraph;

function buildClusteredWithRemainder(unitCount, perUnit, remainderCount) {{
  const nodes = [];
  const edges = [];
  const types = ['Concept', 'Tool', 'Org', 'Person'];
  const anchors = [];
  for (let u = 0; u < unitCount; u++) {{
    const base = u * perUnit;
    const hubId = 'u' + u + '_n0';
    anchors.push(hubId);
    for (let k = 0; k < perUnit; k++) {{
      const id = 'u' + u + '_n' + k;
      nodes.push({{ id, label: 'U' + u + ' N' + k, group: types[(u + k) % types.length], sources: ['d' + u] }});
      if (k > 0) edges.push({{ id: 'e_' + u + '_' + k, from: hubId, to: id, label: 'uses', sources: ['d' + u] }});
      if (k > 1 && k % 3 === 0) edges.push({{ id: 'ec_' + u + '_' + k, from: 'u' + u + '_n' + (k - 1), to: id, label: 'links', sources: ['d' + u] }});
    }}
    if (u > 0) {{
      edges.push({{ id: 'br_' + u, from: anchors[0], to: hubId, label: 'bridges', sources: ['d0', 'd' + u] }});
    }}
  }}
  for (let r = 0; r < remainderCount; r++) {{
    nodes.push({{ id: 'rem_' + r, label: 'Remainder ' + r, group: 'Concept', sources: ['d_rem_' + r] }});
  }}
  return {{ nodes, edges }};
}}

function makeScatteredServerIntel(model, unitCount, perUnit, spread) {{
  const units = [];
  const entity_metrics = {{}};
  for (let u = 0; u < unitCount; u++) {{
    const hubId = 'u' + u + '_n0';
    for (let k = 0; k < perUnit; k++) {{
      const id = 'u' + u + '_n' + k;
      const ang = ((u * perUnit + k) * 2.399963) % (Math.PI * 2);
      const rad = spread * (0.25 + 0.75 * ((k % 7) / 6));
      entity_metrics[id] = {{
        unit_id: u,
        importance: k === 0 ? 0.9 : 0.2,
        pagerank_rank: k === 0 ? 0.9 : 0.1,
        betweenness_rank: k === 0 ? 0.8 : 0.05,
        participation: k === 0 ? 0.5 : 0.0,
        orbit: 'unit',
        x: Math.cos(ang) * rad,
        y: Math.sin(ang) * rad,
      }};
    }}
    units.push({{
      id: u,
      size: perUnit,
      anchor_entity_id: hubId,
      cx: 0,
      cy: 0,
      rx: 100,
      ry: 100,
      modularity_share: 1 / unitCount,
    }});
  }}
  return {{
    status: 'ready',
    units,
    entity_metrics,
  }};
}}

// 1. Hydrated server intelligence still builds star constellations (never short-circuits to scattered serverLayoutCoords)
const raw4 = buildClusteredWithRemainder(4, 14, 5);
const m4 = CG.Model.normalizeGraphPayload(raw4);
const srv4 = makeScatteredServerIntel(m4, 4, 14, 40000);
const intel4 = CG.Intelligence.analyze(m4, srv4);
assert.strictEqual(intel4.hydratedFromServer, true, 'Intelligence must stay marked hydratedFromServer');
assert(intel4.pagerankRank && intel4.betweennessRank && intel4.crossUnitEdges.length >= 1, 'Server intelligence metrics must remain intact');

const tAtlas0 = Date.now();
const atlas4 = CG.Layout.computeAtlasHomeLayout(m4, intel4);
const tAtlas = Date.now() - tAtlas0;
assert.strictEqual(atlas4.hydratedFromServer, false, 'computeAtlasHomeLayout must always build star constellations');
assert(atlas4.star && atlas4.star.h && atlas4.star.h.roots.length >= 1, 'atlas.star and hub roots must be formed');
assert(atlas4.unitRects.size >= 4, 'unitRects must be computed from star coordinates');
for (let i = 0; i < m4.primaryCount; i++) {{
  assert(Math.hypot(atlas4.homeX[i], atlas4.homeY[i]) < 5000, 'Scattered 40k serverLayoutCoords must not override star constellation coords');
}}

// 2. Uncapped cumulative expansion + expanding all macro units reveals remainder entities
const normState = CG.ViewModel.normalizeState({{ expandedUnitIds: [0, 1, 2, 3] }});
assert.strictEqual(JSON.stringify(normState.expandedUnitIds), '[0,1,2,3]', 'expandedUnitIds must not be capped at 2');

const lay4 = new CG.Layout.LayoutEngine();
lay4.setModel(m4, intel4);
const allExpScene = CG.ViewModel.computeScene(m4, intel4, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [0, 1, 2, 3],
  strengthTier: 'all',
  showUnitContours: false,
}});
assert.strictEqual(allExpScene.panelData.metaSummary.expandedUnitIds.length, 4, 'All 4 macro units must stay expanded simultaneously');
assert.strictEqual(allExpScene.panelData.metaSummary.collapsedRemainderCount, 0, 'Expanding all macro units must set collapsedRemainderCount=0');
for (let r = 0; r < 5; r++) {{
  const rIdx = m4.indexOf.get('rem_' + r);
  assert.strictEqual(allExpScene.nodes[rIdx].visible, true, 'Remainder entity rem_' + r + ' must be revealed when all macro units are expanded');
}}

// 3. hoverOnly expanded contours resolve geometry, reveal on hover, yield to node hits, and route click to unit_hull zoom
const partialScene = CG.ViewModel.computeScene(m4, intel4, {{
  lens: 'map',
  mapViewMode: 'meta',
  expandedUnitIds: [0],
  strengthTier: 'all',
  showUnitContours: false,
}});
const hull0Spec = partialScene.contours.find(c => c.kind === 'unit_hull' && c.unitId === 0);
assert(hull0Spec && hull0Spec.hoverOnly === true, 'Expanded unit must emit hoverOnly unit_hull when showUnitContours=false');
const super1Spec = partialScene.contours.find(c => c.kind === 'unit_supernode' && c.unitId === 1);
assert(super1Spec, 'Collapsed unit 1 must emit unit_supernode');

const cont = makeContainer(1200, 760);
const eng = new CG.Engine(cont, {{ renderer: {{ backend: 'canvas2d' }} }});
lay4.applyScene(partialScene, {{ instant: true }});
eng.setModel(m4);
eng.setScene(partialScene, {{ positions: {{ x: lay4.targetX, y: lay4.targetY }}, layout: lay4, animate: false, fit: true }});
eng._draw(0.1);

const resolvedHull0 = eng._resolvedContours.find(c => c.id === hull0Spec.id);
assert(resolvedHull0 && resolvedHull0.isOrganic && resolvedHull0.count >= 8, 'hoverOnly hull geometry must be resolved');
assert.strictEqual(eng.frame.hulls.length, 0, 'hoverOnly hull must NOT draw when unhovered');
assert(!eng.overlay._unitBadgeRects.some(b => b.contourId === hull0Spec.id), 'hoverOnly hull badge must NOT draw when unhovered');

// Cache stability check: pick a hull interior point that misses all nodes
const hullCacheRef0 = eng._hullCache.get(hull0Spec.id).hull;
let probeX = resolvedHull0.cx;
let probeY = resolvedHull0.cy;
let foundOpenPoint = false;
for (let dy = -60; dy <= 60 && !foundOpenPoint; dy += 8) {{
  for (let dx = -60; dx <= 60 && !foundOpenPoint; dx += 8) {{
    const tx = resolvedHull0.cx + dx;
    const ty = resolvedHull0.cy + dy;
    if (eng._hitNode(tx, ty, 4) < 0 && eng._hitEdge(tx, ty) == null) {{
      const hc = eng._hitContour(tx, ty);
      if (hc && hc.id === hull0Spec.id) {{
        probeX = tx;
        probeY = ty;
        foundOpenPoint = true;
      }}
    }}
  }}
}}
assert(foundOpenPoint, 'Expected an open point inside expanded unit 0 hull polygon');

eng._onMove({{ pointerId: 1, pointerType: 'mouse', clientX: probeX, clientY: probeY }});
assert.strictEqual(eng._hoverUnitId, 0, 'Hovering inside expanded hull must set _hoverUnitId=0');
assert.strictEqual(cont.style.cursor, 'zoom-in', 'Hovering expanded unit_hull must show zoom-in cursor');
eng._draw(0.2);
assert(eng.frame.hulls.length >= 1, 'Hovered hoverOnly hull must render in frame.hulls');
assert(eng.overlay._unitBadgeRects.some(b => b.contourId === hull0Spec.id), 'Hovered hoverOnly hull rim badge must render');
assert.strictEqual(eng._hullCache.get(hull0Spec.id).hull, hullCacheRef0, 'Hovering must reuse cached hull without rebuilding Marching Squares');

const emitted = [];
eng.on('unitClick', p => emitted.push({{ type: 'unitClick', ...p }}));
eng.on('nodeClick', p => emitted.push({{ type: 'nodeClick', ...p }}));
eng._click({{ pointerType: 'mouse', clientX: probeX, clientY: probeY, shiftKey: false, ctrlKey: false, metaKey: false }});
assert.strictEqual(emitted.length, 1);
assert.strictEqual(emitted[0].type, 'unitClick');
assert.strictEqual(emitted[0].unitId, 0);
assert.strictEqual(emitted[0].contourKind, 'unit_hull');

// Strict node hit priority over expanded unit_hull contour
const hubLocalIdx = eng._nodeIndex.get('u0_n0');
const hubScr = eng._project(eng._posX[hubLocalIdx], eng._posY[hubLocalIdx], 0);
eng._onMove({{ pointerId: 1, pointerType: 'mouse', clientX: hubScr.x, clientY: hubScr.y }});
assert.strictEqual(eng.hoverId, 'u0_n0', 'Node hit must take priority over contour hit');
assert.strictEqual(eng._hoverUnitId, 0, 'Hovering member node must reveal its expanded unit hull');
assert.strictEqual(cont.style.cursor, 'pointer', 'Node hover cursor must remain pointer');
emitted.length = 0;
eng._click({{ pointerType: 'mouse', clientX: hubScr.x, clientY: hubScr.y, shiftKey: false, ctrlKey: false, metaKey: false }});
assert.strictEqual(emitted[0].type, 'nodeClick', 'Clicking member node must emit nodeClick, not unitClick');
assert.strictEqual(emitted[0].entityId, 'u0_n0');

// Clicking collapsed unit_supernode emits contourKind='unit_supernode'
const resSuper1 = eng._resolvedContours.find(c => c.id === super1Spec.id);
const superEdgePtX = resSuper1.cx + resSuper1.halfW * 0.55;
const superEdgePtY = resSuper1.cy;
emitted.length = 0;
eng._click({{ pointerType: 'mouse', clientX: superEdgePtX, clientY: superEdgePtY, shiftKey: false, ctrlKey: false, metaKey: false }});
assert.strictEqual(emitted[0].type, 'unitClick');
assert.strictEqual(emitted[0].unitId, 1);
assert.strictEqual(emitted[0].contourKind, 'unit_supernode');
eng.destroy();

// 4. Headless controller check: expandUnitLocal has NO cap of 2 and preserves camera; setMapViewMode('atlas') clears _userCameraOverride and fits all nodes
(async () => {{
  const netEl = makeContainer(1200, 760);
  elements.set('net', netEl);
  sandbox.fetch = async (url) => {{
    if (String(url).includes('/intelligence')) return {{ ok: true, json: async () => srv4 }};
    return {{ ok: true, json: async () => raw4 }};
  }};
  const wg = sandbox.ClaireWorkspaceGraph.create();
  wg.configure({{ currentKbNumber: () => '1', apiUrl: (p) => '/' + p, rootUrl: (p) => '/' + p }});
  await wg.init({{ force: true }});
  wg.setMapViewMode('meta');
  const engCtrl = wg.getEngine();
  assert(engCtrl, 'Controller must mount engine');
  const camBeforeExpand = Object.assign({{}}, engCtrl.cam);
  wg.expandUnitLocal(0);
  wg.expandUnitLocal(1);
  wg.expandUnitLocal(2);
  assert.strictEqual(JSON.stringify(wg.getExpandedUnitIds()), '[0,1,2]', 'expandUnitLocal must keep all expanded units without evicting');
  assert.strictEqual(wg.getState().fitExpandedUnitId, null, 'expandUnitLocal must not set fitExpandedUnitId');
  assert.strictEqual(wg.getSceneSpec().cameraHint.action, 'none', 'expandUnitLocal must not emit fit cameraHint');
  assert(Math.abs(engCtrl.cam.scale - camBeforeExpand.scale) < 1e-6, 'expandUnitLocal must preserve camera scale');
  assert(Math.abs(engCtrl.cam.x - camBeforeExpand.x) < 1e-6 && Math.abs(engCtrl.cam.y - camBeforeExpand.y) < 1e-6, 'expandUnitLocal must preserve camera position');

  // Clicking expanded unit_hull routes to focusUnit (changes camera); clicking collapsed unit_supernode routes to expandUnitLocal (preserves camera)
  const camBeforeSuper = Object.assign({{}}, engCtrl.cam);
  engCtrl.emit('unitClick', {{ unitId: 3, contourId: 'unit_super_3', contourKind: 'unit_supernode' }});
  assert.strictEqual(JSON.stringify(wg.getExpandedUnitIds()), '[0,1,2,3]', 'Clicking collapsed supernode must expand unit 3');
  assert.strictEqual(wg.getSceneSpec().panelData.metaSummary.collapsedRemainderCount, 0, 'Expanding all 4 macro units must reveal all remainders');
  assert(Math.abs(engCtrl.cam.scale - camBeforeSuper.scale) < 1e-6, 'Expanding via supernode click must preserve camera');

  let focusCalls = 0;
  const origFit = engCtrl.fit.bind(engCtrl);
  engCtrl.fit = (opts) => {{ focusCalls++; return origFit(opts); }};
  engCtrl.emit('unitClick', {{ unitId: 0, contourId: 'unit_hull_0', contourKind: 'unit_hull' }});
  assert.strictEqual(focusCalls, 1, 'Clicking expanded unit_hull must route to focusUnit');

  // Switching to 별자리 전체 clears _userCameraOverride and fits 100% of visible nodes
  engCtrl._userCameraOverride = true;
  wg.setMapViewMode('atlas');
  assert.strictEqual(wg.getSceneSpec().panelData.metaSummary.mapViewMode, 'atlas');
  assert.strictEqual(engCtrl._userCameraOverride, false, 'setMapViewMode(atlas) must clear _userCameraOverride');
  for (let i = 0; i < engCtrl._nodes.length; i++) {{
    if (!engCtrl._nodes[i].visible) continue;
    const p = engCtrl._project(engCtrl._posX[i], engCtrl._posY[i], 0);
    assert(p.x >= -1 && p.x <= 1201 && p.y >= -1 && p.y <= 761, 'Atlas node ' + i + ' clipped after switching from meta');
  }}
  wg.destroy();
}})().catch(err => {{ console.error(err); process.exit(1); }});

// 5. 3,600-node hydrated-server constellation fit & timing check
const raw3600 = buildClusteredWithRemainder(30, 115, 150);
const m3600 = CG.Model.normalizeGraphPayload(raw3600);
const srv3600 = makeScatteredServerIntel(m3600, 30, 115, 50000);
const intel3600 = CG.Intelligence.analyze(m3600, srv3600);
const lay3600 = new CG.Layout.LayoutEngine();
const t0 = Date.now();
lay3600.setModel(m3600, intel3600);
const layoutMs = Date.now() - t0;
const sc3600 = CG.ViewModel.computeScene(m3600, intel3600, {{ lens: 'map', mapViewMode: 'atlas', strengthTier: 'balanced' }});
lay3600.applyScene(sc3600, {{ instant: true }});
const c3600 = makeContainer(1200, 760);
const e3600 = new CG.Engine(c3600, {{ renderer: {{ backend: 'canvas2d' }} }});
e3600.setModel(m3600);
e3600.setScene(sc3600, {{ positions: {{ x: lay3600.targetX, y: lay3600.targetY }}, layout: lay3600, animate: false, fit: true }});
assert(e3600.cam.scale >= 0.02, '3600n fit scale must stay >= minZoom 0.02, got ' + e3600.cam.scale);
for (let i = 0; i < e3600._nodes.length; i++) {{
  const p = e3600._project(e3600._posX[i], e3600._posY[i], 0);
  assert(p.x >= -1 && p.x <= 1201 && p.y >= -1 && p.y <= 761, '3600n node ' + i + ' clipped: ' + p.x + ',' + p.y);
}}
console.log('TIMING_3600 layoutMs=' + layoutMs + ' atlas4Ms=' + tAtlas + ' fitScale=' + e3600.cam.scale.toFixed(4) + ' nodes=' + m3600.primaryCount);
e3600.destroy();
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(harness)
        tmp_path = f.name
    try:
        res = subprocess.run(["node", tmp_path], capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"Node constellation/hover harness failed:\n{res.stdout}\n{res.stderr}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)
