"""Unified Document View tests: bundle embedding, usercontent integration, and ClaireDocView module interface."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from bible.web.pages import WORKSPACE_HTML, SYNDICATION_HTML, _SHARED_HTML
from claire.store import db as dbm
from tests.test_usercontent_security import _call_asgi, _create_settings, _init_db

_ROOT = Path(__file__).resolve().parent.parent
_DOC_VIEW_JS = _ROOT / "src" / "bible" / "static" / "js" / "doc_view.js"
_DOC_VIEW_CSS = _ROOT / "src" / "bible" / "static" / "css" / "doc_view.css"


def _resolve_node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    nvm_node = Path(os.path.expanduser("~/.nvm/versions/node/v26.7.0/bin/node"))
    if nvm_node.is_file():
        return str(nvm_node)
    return None


def _run_node(script: str) -> dict:
    node = _resolve_node()
    if not node:
        pytest.skip("Node.js is not installed on the system")
    res = subprocess.run([node, "-e", script], cwd=str(_ROOT), capture_output=True, text=True)
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return json.loads(res.stdout.strip())


def test_doc_view_assets_are_embedded_in_all_three_bundles() -> None:
    """Verify pages.py bundles doc_view.css and doc_view.js into WORKSPACE_HTML, _SHARED_HTML, and SYNDICATION_HTML."""
    css_marker = ".doc-abstract-card{"
    js_marker = "window.ClaireDocView = ClaireDocView;"
    assert css_marker in _DOC_VIEW_CSS.read_text(encoding="utf-8")
    assert js_marker in _DOC_VIEW_JS.read_text(encoding="utf-8")

    for name, html in (("WORKSPACE_HTML", WORKSPACE_HTML), ("_SHARED_HTML", _SHARED_HTML), ("SYNDICATION_HTML", SYNDICATION_HTML)):
        assert css_marker in html, f"{name} missing doc_view.css rules"
        assert js_marker in html, f"{name} missing doc_view.js"
        assert "ClaireDocContent" in html, f"{name} missing doc_content.js dependency"


@pytest.mark.asyncio
async def test_usercontent_render_doc_includes_doc_view_css_and_doc_content_class(tmp_path: Path) -> None:
    """Verify /render/doc/{id} links doc_view.css alongside reader.css and wraps HTML in .doc-content."""
    from starlette.applications import Starlette

    from claire.api import security

    settings = _create_settings(tmp_path)
    _init_db(settings.db_file)
    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, account_id, visibility_epoch, is_public, created_at, updated_at) VALUES (1, 1, 'Public Theme', 1, 1, 1, 1000.0, 1000.0)")
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, detail_html, hidden) VALUES ('42', 1, 'https://example.com/uv', 'UV Doc', 'Text', '<p>Body <mark>highlighted</mark></p>', 0)")
        conn.commit()
    finally:
        conn.close()

    app = security.wrap_web_app(Starlette(), settings)
    status, _headers, body = await _call_asgi(app, "/render/doc/42")
    assert status == 200
    html_text = body.decode("utf-8")
    assert '<link rel="stylesheet" href="/static/css/theme.css">' in html_text
    assert '<link rel="stylesheet" href="/static/css/prose.css">' in html_text
    assert '<link rel="stylesheet" href="/static/css/doc_view.css">' in html_text
    assert '<link rel="stylesheet" href="/static/css/reader.css">' in html_text
    assert html_text.index("/static/css/prose.css") < html_text.index("/static/css/doc_view.css")
    assert html_text.index("/static/css/prose.css") < html_text.index("/static/css/reader.css")
    assert '<article class="cb-document-content doc-content cb-prose" lang="">' in html_text
    assert "<mark>highlighted</mark>" in html_text


def test_claire_doc_view_node_module_interface_prefs_sanitization_and_renderers() -> None:
    """Verify ClaireDocView CommonJS module interface, reading prefs, sanitization, and renderers in Node."""
    node_script = r"""
const assert = require('node:assert');
const storage = new Map();
global.localStorage = {
  getItem: (k) => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => { storage.set(k, String(v)); },
  removeItem: (k) => { storage.delete(k); },
};

const DocContent = require('./src/bible/static/js/renderers/doc_content.js');
global.ClaireDocContent = DocContent;
const DocView = require('./src/bible/static/js/doc_view.js');

const expectedExports = [
  'getReadFS', 'setReadFS', 'adjustReadFS', 'getReadFont', 'setReadFont', 'toggleReadFont',
  'applyReadingPrefs', 'renderReadingControlsHtml', 'bindReadingControls',
  'renderDocMetaHtml', 'getDocMetaMessages', 'docMetaMessageHtml', 'extraSourcesHtml',
  'renderAbstractHtml', 'renditionLabel', 'renditionDate', 'renditionVersion',
  'renderRenditionInfoText', 'renderRenditionSectionHtml', 'bindRenditionBar',
  'sanitizeHtml', 'renderBodyHtml', 'deferLongBody', 'setupAccessibleBlocks',
  'enhanceDocumentBody', 'attachHeadingRail', 'createEntityMarksController',
  'createSttModalController', 'ensureSttModalElement',
];
for (const name of expectedExports) {
  assert.strictEqual(typeof DocView[name], 'function', 'missing export: ' + name);
}

// Reading preferences interface (claireReadFS 12..28 default 16, claireReadFont sans|serif)
assert.strictEqual(DocView.getReadFS(), 16);
assert.strictEqual(DocView.setReadFS(40), 28);
assert.strictEqual(DocView.setReadFS(5), 12);
assert.strictEqual(DocView.adjustReadFS(3), 15);
assert.strictEqual(storage.get('claireReadFS'), '15');

assert.strictEqual(DocView.getReadFont(), 'sans');
assert.strictEqual(DocView.toggleReadFont(), 'serif');
assert.strictEqual(storage.get('claireReadFont'), 'serif');
assert.strictEqual(DocView.setReadFont('invalid'), 'sans');

const styles = {};
const classes = new Set();
const fakeStage = {
  style: { setProperty: (k, v) => { styles[k] = v; } },
  classList: { toggle: (c, on) => { if (on) classes.add(c); else classes.delete(c); } },
};
const fsLabelEl = { textContent: '' };
const fontBtnEl = { textContent: '', attrs: {}, setAttribute: (k, v) => { fontBtnEl.attrs[k] = v; } };
DocView.setReadFS(18);
DocView.setReadFont('serif');
const applied = DocView.applyReadingPrefs(fakeStage, {
  t: (k) => ({ 'reader.font.serif': '명조', 'reader.font.sans': '고딕' }[k] || k),
  fsLabelEl,
  fontBtnEl,
});
assert.deepStrictEqual(applied, { fontSize: 18, fontFamily: 'serif' });
assert.strictEqual(styles['--doc-fs'], '18px');
assert.strictEqual(styles['--read-fs'], '18px');
assert.strictEqual(classes.has('font-serif'), true);
assert.strictEqual(fsLabelEl.textContent, '18');
assert.strictEqual(fontBtnEl.textContent, '명조');
assert.strictEqual(fontBtnEl.attrs['aria-pressed'], 'true');

// Sanitization interface with DOMPurify mock (preserving <mark> and <math>, stripping unsafe)
let capturedPurifyArgs = null;
const fakePurifier = {
  sanitize: (html, opts) => {
    capturedPurifyArgs = { html, opts };
    return html.replace(/<script[\s\S]*?<\/script>/gi, '');
  },
};
const bodyHtml = DocView.renderBodyHtml(
  { id: 'd1', detail_html: '<p>Hello <mark>mark</mark><math><mi>x</mi></math><script>alert(1)</script></p>' },
  { purifier: fakePurifier },
);
assert.ok(capturedPurifyArgs, 'DOMPurify.sanitize must be invoked');
assert.ok(capturedPurifyArgs.opts.ADD_TAGS.includes('mark'));
assert.ok(capturedPurifyArgs.opts.ADD_TAGS.includes('math'));
assert.ok(bodyHtml.includes('<div class="doc-content cb-prose" lang="">'));
assert.ok(bodyHtml.includes('<mark>mark</mark>'));
assert.ok(bodyHtml.includes('<math><mi>x</mi></math>'));
assert.ok(!bodyHtml.includes('<script>'));

for (const langTag of ['ko', 'en', 'zh']) {
  const langBody = DocView.renderBodyHtml(
    { id: 'd-' + langTag, content_language: langTag, detail_html: '<p>Text</p>' },
    { purifier: fakePurifier },
  );
  assert.ok(langBody.includes(`<div class="doc-content cb-prose" lang="${langTag}">`), 'expected body lang=' + langTag);
}

// Fallback banner when detail_html is absent
const missingDetail = DocView.renderBodyHtml({ id: 'd2', summary: 'Has summary' }, { t: (k) => k });
assert.ok(missingDetail.includes('stt-trunc-banner'));
assert.ok(missingDetail.includes('reader.banner.no_detail'));

// renderDocMetaHtml interface: badges, truncation counts, agent_client hiding, showOrigin=false
const trMap = {
  'reader.open_source': '원문 열기',
  'reader.open_raw': '원본 파일',
  'reader.open_transcript': '전사 보기',
  'reader.open_transcript_title': '전사 열기',
  'reader.source_kept': '원문 보존',
  'reader.source_kept_partial': '원문 일부 보존',
  'reader.chars_part': '{raw} / {orig}자',
  'reader.chars_cut': '{orig}자 중 {raw}자',
  'reader.trunc.references': '참고문헌 일부 생략',
  'reader.model_tip': '추출 모델',
  'reader.section.summary': '초록',
  'reader.section.rendition': '정리본',
  'reader.rendition.group_document': '이 문서의 정리본',
  'reader.rendition.group_other_servers': '같은 출처 · 다른 서버',
  'reader.rendition.primary': '대표 정리본',
  'reader.rendition.add': '정리본 추가',
  'reader.rendition.add_cost': '추가 비용 안내',
  'rendition.template.standard.label': '기본',
  'rendition.template.concise.label': '간결',
  'rendition.template.concise.desc': '핵심만',
};
const t = (k, p) => {
  let s = trMap[k] || k;
  if (p) for (const [pk, pv] of Object.entries(p)) s = s.replace('{' + pk + '}', String(pv));
  return s;
};
const metaFull = DocView.renderDocMetaHtml({
  id: 'doc-1',
  url: 'https://example.com/a',
  address: { raw_path: '/silvercord/testtok/raw' },
  has_raw_file: true,
  can_access_raw: true,
  raw_truncated: true,
  references_truncated: true,
  orig_chars: 12000,
  raw_chars: 4800,
  extraction_provider: 'agent_client',
  extraction_model: 'gemini-test-1',
}, { t, showOrigin: true, canAccessRaw: true });
assert.ok(metaFull.includes('원문 열기'));
assert.ok(metaFull.includes('원본 파일'));
assert.ok(metaFull.includes('href="/silvercord/testtok/raw"'));
assert.ok(metaFull.includes('data-source-badge="partial"'));
assert.ok(metaFull.includes('4,800 / 12,000'));
assert.ok(metaFull.includes('gemini-test-1'));

const metaNoAddress = DocView.renderDocMetaHtml({
  id: 'doc-1b',
  url: 'https://example.com/a',
  has_raw_file: true,
  can_access_raw: true,
}, { t, showOrigin: true, canAccessRaw: true });
assert.ok(!metaNoAddress.includes('원본 파일'));

const metaAgentNoModel = DocView.renderDocMetaHtml({
  id: 'doc-2',
  raw_text: 'hello',
  extraction_provider: 'agent_client',
  extraction_model: '',
}, { t, showOrigin: false });
assert.ok(!metaAgentNoModel.includes('agent_client'));
assert.ok(!metaAgentNoModel.includes('model-badge'));
assert.ok(metaAgentNoModel.includes('data-source-badge="full"'));

// Abstract callout (DQ1=A)
const abstractHtml = DocView.renderAbstractHtml({ id: 'doc-1', summary: '요약 문장' }, { t, metaText: '엔티티 2' });
assert.ok(abstractHtml.includes('class="doc-abstract-card"'));
assert.ok(abstractHtml.includes('<div class="doc-content cb-prose" lang=""><p>요약 문장</p></div>'));
assert.ok(!abstractHtml.includes('doc-1'));

for (const langTag of ['ko', 'en', 'zh']) {
  const langAbs = DocView.renderAbstractHtml(
    { id: 'doc-' + langTag, summary_language: langTag, summary: '요약 문장' },
    { t, metaText: '엔티티 2' },
  );
  assert.ok(langAbs.includes(`<div class="doc-content cb-prose" lang="${langTag}"><p>요약 문장</p></div>`), 'expected abstract lang=' + langTag);
}

// Rendition bar (DQ2=A, DQ5=A)
const rendHtml = DocView.renderRenditionSectionHtml({
  t,
  idPrefix: 'synd-',
  renditions: [{ template: 'standard', version: 'standard-v3', is_primary: true, updated_at: 1700000000 }],
  missingRenditions: ['concise'],
  hasAddHandler: true,
  canAdd: true,
  renditionAccount: 'Alice',
  bodyHtml: '<p>Body</p>',
});
assert.ok(rendHtml.includes('id="synd-rendition-select"'));
assert.ok(rendHtml.includes('id="synd-rendition-add-btn"'));
assert.ok(rendHtml.includes('data-add-rendition="concise"'));
assert.ok(rendHtml.includes('기본 · standard-v3 · Alice'));

// Disabled states when no API provider is configured (button remains visible and disabled)
const rendDisabledHtml = DocView.renderRenditionSectionHtml({
  t,
  idPrefix: 'synd-',
  renditions: [{ template: 'standard', version: 'standard-v3', is_primary: true, updated_at: 1700000000 }],
  missingRenditions: ['concise'],
  hasAddHandler: true,
  canAdd: true,
  addDisabled: true,
  addDisabledReason: 'API provider required',
  bodyHtml: '<p>Body</p>',
});
assert.ok(rendDisabledHtml.includes('id="synd-rendition-add-btn"'));
assert.ok(rendDisabledHtml.includes(' disabled aria-disabled="true" data-api-disabled="1"'));

const regenDisabledAbstract = DocView.renderAbstractHtml({ id: 'doc-1', detail_html: '<p>x</p>' }, { t, canRegen: true, regenDisabled: true, regenDisabledReason: 'API provider required' });
assert.ok(regenDisabledAbstract.includes('class="sec doc-regen-btn"'));
assert.ok(regenDisabledAbstract.includes(' disabled aria-disabled="true" data-api-disabled="1"'));

const regenDisabledBody = DocView.renderBodyHtml({ id: 'doc-1', summary: 'only summary' }, { t, canRegen: true, regenDisabled: true, regenDisabledReason: 'API provider required' });
assert.ok(regenDisabledBody.includes('class="sec doc-regen-btn"'));
assert.ok(regenDisabledBody.includes(' disabled aria-disabled="true" data-api-disabled="1"'));

console.log(JSON.stringify({ ok: true, exports: Object.keys(DocView).length }));
"""
    out = _run_node(node_script)
    assert out["ok"] is True
    assert out["exports"] == 29
