// Unified Document View cross-host consistency tests (docs/design/UNIFIED_DOCUMENT_VIEW_DESIGN.md; DQ1=A, DQ2=A, DQ3=A, DQ4=B, DQ5=A).
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const OWNER_COOKIE_TOKEN = 'e2e-owner-token-0123456789abcdef';

const SCREENSHOT_DIR = path.join('test-results', 'unified-doc-view');
const PUBLIC_DOC_TOKEN = '23456789abcdefgh';
const PUBLIC_DOC_PATH = `/silvercord/${PUBLIC_DOC_TOKEN}`;
const PUBLIC_DOC_GRAPH_PATH = `${PUBLIC_DOC_PATH}/graph`;

const UNIFIED_SUMMARY = '통합 문서 뷰의 초록은 모든 화면에서 동일한 서식으로 렌더링됩니다.';
const UNIFIED_DETAIL_HTML = [
  '<p>도입 문단에는 <mark>핵심 하이라이트</mark>와 엔티티 A 및 엔티티 B가 포함됩니다.</p>',
  '<h2>섹션 1: 배경</h2>',
  '<p>첫 번째 본문 문단은 양쪽 정렬과 첫 줄 들여쓰기(1em)를 유지하며 <mark>강조 표시</mark>를 보존합니다. ' + '긴 한국어 본문 텍스트가 줄바꿈 없이 일관된 행간으로 이어집니다. '.repeat(6) + '</p>',
  '<h2>섹션 2: 구조</h2>',
  '<p>두 번째 본문 문단에서도 엔티티 A의 설명이 이어지며 동일한 타이포그래피 기준을 따릅니다. ' + '아키텍처 일관성을 검증하기 위한 충분한 길이의 문장입니다. '.repeat(6) + '</p>',
  '<h2>섹션 3: 검증</h2>',
  '<p>세 번째 본문 문단은 지연 렌더링 구획 내부에서도 들여쓰기와 정렬이 깨지지 않는지 확인합니다. ' + '여기에 충분히 긴 텍스트를 채워 스크롤과 레일 동작을 보장합니다. '.repeat(6) + '</p>',
  '<h2>섹션 4: 결론</h2>',
  '<p>네 번째 본문 문단에는 엔티티 B가 다시 등장하며 문서 하단까지 스크롤할 수 있도록 충분한 높이를 확보합니다. ' + '모든 호스트에서 동일한 780px 읽기 폭과 레일을 제공합니다. '.repeat(6) + '</p>',
].join('');

const CONCISE_DETAIL_HTML = '<h2>간결 요약</h2><p>간결 정리본으로 전환된 본문이며 <mark>간결 강조</mark>를 포함합니다.</p>';
const ACADEMIC_DETAIL_HTML = '<h2>학술 분석</h2><p>새로 생성된 학술 정리본 본문입니다.</p>';

function buildRenditions(includeAcademic) {
  const list = [
    { template: 'standard', version: 'standard-v3', is_primary: true, primary: true, updated_at: 1700000000, url: PUBLIC_DOC_PATH, detail_format: 'adoc', language: 'ko', detail_html: UNIFIED_DETAIL_HTML },
    { template: 'concise', version: 'concise-v3', is_primary: false, primary: false, updated_at: 1700000100, url: `${PUBLIC_DOC_PATH}/renditions/concise`, detail_format: 'adoc', language: 'ko', detail_html: CONCISE_DETAIL_HTML },
  ];
  if (includeAcademic) {
    list.push({ template: 'academic', version: 'academic-v3', is_primary: false, primary: false, updated_at: 1700000200, url: `${PUBLIC_DOC_PATH}/renditions/academic`, detail_format: 'adoc', language: 'ko', detail_html: ACADEMIC_DETAIL_HTML });
  }
  return list;
}

function escapeDocDataJson(obj) {
  return JSON.stringify(obj).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/&/g, '\\u0026');
}

function patchDocDataInHtml(html, mutator) {
  const match = html.match(/<script id="docdata" type="application\/json">([\s\S]*?)<\/script>/);
  if (!match) throw new Error('Missing #docdata script in Silvercord HTML');
  const doc = JSON.parse(match[1]);
  mutator(doc);
  return html.replace(match[0], `<script id="docdata" type="application/json">${escapeDocDataJson(doc)}</script>`);
}

async function setThemeMode(page, mode) {
  await page.evaluate((m) => {
    localStorage.setItem('claireColorScheme', m);
    document.documentElement.setAttribute('data-color-scheme', m);
  }, mode);
}

async function measureDocMetrics(page, scopeSelector) {
  return page.evaluate((sel) => {
    const scope = document.querySelector(sel);
    if (!scope) return null;
    const stage = scope.querySelector('.doc-stage');
    const shell = scope.querySelector('.doc-shell');
    const abstractCard = scope.querySelector('.doc-abstract-card');
    const abstractContent = abstractCard ? abstractCard.querySelector('.doc-content') : null;
    const renditionWrap = scope.querySelector('.doc-rendition-wrap');
    const bodyContainer = scope.querySelector('.doc-rendition-body > .doc-content, #synd-reader-body .doc-rendition-body > .doc-content, .doc-shell > .doc-content');
    const bodyContent = bodyContainer || scope.querySelectorAll('.doc-content')[scope.querySelectorAll('.doc-content').length - 1];
    const partP = bodyContent ? (bodyContent.querySelector(':scope > .sc-body-part > p') || bodyContent.querySelector(':scope > p')) : null;
    const markEl = bodyContent ? bodyContent.querySelector('mark') : null;
    const pStyle = partP ? getComputedStyle(partP) : null;
    const markStyle = markEl ? getComputedStyle(markEl) : null;
    const rootStyle = getComputedStyle(document.documentElement);
    const absStyle = abstractCard ? getComputedStyle(abstractCard) : null;
    const shellRect = shell ? shell.getBoundingClientRect() : null;
    const stageRect = stage ? stage.getBoundingClientRect() : null;
    const legacyDetailHeadings = Array.from(scope.querySelectorAll('.doc-sec-label, .rsection, .sec')).filter((el) => el.textContent.trim() === '상세').length;
    const absTop = abstractCard ? abstractCard.getBoundingClientRect().top : -1;
    const rendTop = renditionWrap ? renditionWrap.getBoundingClientRect().top : -1;
    const bodyTop = bodyContent ? bodyContent.getBoundingClientRect().top : -1;
    return {
      hasStage: Boolean(stage),
      hasShell: Boolean(shell),
      shellWidth: shellRect ? Math.round(shellRect.width) : 0,
      stageWidth: stageRect ? Math.round(stageRect.width) : 0,
      shellCenteredDelta: (shellRect && stageRect) ? Math.abs((shellRect.left - stageRect.left) - (stageRect.right - shellRect.right)) : 999,
      hasAbstractCard: Boolean(abstractCard),
      abstractBorderLeftWidth: absStyle ? parseFloat(absStyle.borderLeftWidth) : 0,
      abstractHasDocContent: Boolean(abstractContent),
      abstractText: abstractCard ? abstractCard.textContent : '',
      orderOk: absTop >= 0 && rendTop > absTop && bodyTop > rendTop,
      legacyDetailHeadings,
      hasPartWrapper: Boolean(bodyContent && bodyContent.querySelector(':scope > .sc-body-part > p')),
      fontSize: pStyle ? pStyle.fontSize : '',
      lineHeight: pStyle ? pStyle.lineHeight : '',
      textIndent: pStyle ? pStyle.textIndent : '',
      textAlign: pStyle ? pStyle.textAlign : '',
      fontFamily: pStyle ? pStyle.fontFamily : '',
      markBg: markStyle ? markStyle.backgroundColor : '',
      markFg: markStyle ? markStyle.color : '',
      expectedMarkBg: rootStyle.getPropertyValue('--mark-bg').trim(),
      expectedMarkFg: rootStyle.getPropertyValue('--mark-fg').trim(),
      footerEntityBarCount: document.querySelectorAll('.doc-footer-entities').length,
    };
  }, scopeSelector);
}

test('Unified Document View: typography, marks, prefs sync, DQ1-DQ5, heading rail, SD2 privacy, and screenshots', async ({ page }) => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const errors = watchErrors(page);

  let academicAdded = false;
  let silvercordGraphCalls = 0;

  await page.route((u) => u.pathname.endsWith('/document') || /^\/kb\/[^/]+\/document$/.test(u.pathname), async (route) => {
    const url = new URL(route.request().url());
    const id = url.searchParams.get('id');
    const res = await route.fetch();
    const payload = await res.json();
    if (id === 'doc-1') {
      payload.lang = 'ko';
      payload.summary_language = 'ko';
      payload.content_language = 'ko';
      payload.summary = UNIFIED_SUMMARY;
      payload.detail_html = UNIFIED_DETAIL_HTML;
      payload.raw_text = '원문 전체 텍스트입니다.';
      payload.orig_chars = 3200;
      payload.raw_chars = 3200;
      payload.extraction_provider = 'gemini';
      payload.extraction_model = 'gemini-4-hydrogen-high';
      payload.renditions = buildRenditions(academicAdded);
      payload.missing_renditions = academicAdded ? [] : ['academic'];
      payload.can_add_renditions = true;
      payload.nodes = [
        { id: 'ent-1', label: '엔티티 A', group: 'Concept', aliases: [] },
        { id: 'ent-2', label: '엔티티 B', group: 'Tool', aliases: [] },
      ];
    }
    return route.fulfill({ status: res.status(), contentType: 'application/json', body: JSON.stringify(payload) });
  });

  await page.route((u) => /\/api\/v1\/kbs\/[^/]+\/documents\/doc-1\/renditions$/.test(u.pathname), async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    const body = route.request().postDataJSON();
    if (body && body.template === 'academic') {
      academicAdded = true;
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ document_id: 'doc-1', rendition: { template: 'academic', state: 'made', error: '' } }) });
    }
    return route.fallback();
  });

  await page.route((u) => u.pathname === PUBLIC_DOC_PATH, async (route) => {
    const req = route.request();
    if (req.resourceType() !== 'document') return route.fallback();
    const res = await route.fetch();
    const html = patchDocDataInHtml(await res.text(), (doc) => {
      delete doc.nodes;
      doc.lang = 'ko';
      doc.summary_language = 'ko';
      doc.content_language = 'ko';
      doc.summary = UNIFIED_SUMMARY;
      doc.detail_html = UNIFIED_DETAIL_HTML;
      doc.raw_text = '원문 전체 텍스트입니다.';
      doc.extraction_provider = 'gemini';
      doc.extraction_model = 'gemini-4-hydrogen-high';
      doc.silvercord.renditions = buildRenditions(false);
      doc.silvercord.rendition = 'standard';
      doc.silvercord.missing_renditions = ['academic'];
      doc.silvercord.add_rendition_url = null;
    });
    return route.fulfill({ status: res.status(), contentType: 'text/html; charset=utf-8', body: html });
  });

  await page.route((u) => u.pathname === PUBLIC_DOC_GRAPH_PATH, async (route) => {
    silvercordGraphCalls += 1;
    return route.fallback();
  });

  // 1. Workspace (/): authenticate, open doc-1, collapse Context panel to verify DQ3=A 780px measure
  await page.setViewportSize({ width: 1440, height: 900 });
  await authenticateWithCookie(page, OWNER_COOKIE_TOKEN, '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await page.evaluate(() => {
    localStorage.removeItem('claireReadFS');
    localStorage.removeItem('claireReadFont');
    localStorage.setItem('claireColorScheme', 'light');
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
  // 홈 has no list pane, so the test enters 문서 first.
  await page.locator('#centertab-documents').click();
  await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
  await expect(page.locator('#rbody .doc-content').last()).toBeVisible();
  await expect(page.locator('#reader')).toHaveAttribute('aria-busy', 'false');
  await page.locator('#detailclose').click();
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  await expect.poll(async () => {
    const box = await page.locator('#detailpane').boundingBox();
    return box ? box.width : 999;
  }).toBeLessThanOrEqual(1);
  await setThemeMode(page, 'light');

  const wsMetricsLight = await measureDocMetrics(page, '#rbody');
  expect(wsMetricsLight.hasStage).toBe(true);
  expect(wsMetricsLight.hasShell).toBe(true);
  expect(wsMetricsLight.shellWidth).toBeLessThanOrEqual(780);
  expect(wsMetricsLight.stageWidth).toBeGreaterThan(800);
  expect(wsMetricsLight.shellCenteredDelta).toBeLessThanOrEqual(12);
  expect(wsMetricsLight.hasAbstractCard).toBe(true);
  expect(wsMetricsLight.abstractBorderLeftWidth).toBeGreaterThanOrEqual(3);
  expect(wsMetricsLight.abstractHasDocContent).toBe(true);
  expect(wsMetricsLight.abstractText).toContain(UNIFIED_SUMMARY);
  expect(wsMetricsLight.abstractText).not.toContain('doc-1');
  expect(wsMetricsLight.orderOk).toBe(true);
  expect(wsMetricsLight.legacyDetailHeadings).toBe(0);
  expect(wsMetricsLight.fontSize).toBe('16px');
  expect(parseFloat(wsMetricsLight.textIndent)).toBeGreaterThanOrEqual(15);
  expect(wsMetricsLight.textAlign).toBe('justify');
  expect(wsMetricsLight.markBg).toBe('rgb(255, 248, 197)');
  expect(wsMetricsLight.markFg).toBe('rgb(99, 60, 1)');
  expect(wsMetricsLight.footerEntityBarCount).toBe(0);

  // Verify explicit lang="" isolation under <html lang="ko"> yields textIndent === '0px'.
  const emptyLangCheck = await page.evaluate(() => {
    const htmlLang = document.documentElement.getAttribute('lang');
    const html = window.ClaireDocView.renderBodyHtml({ id: 'doc-empty-lang', content_language: '', detail_html: '<p>Unlabelled text should not inherit Korean indent.</p>' });
    const host = document.createElement('div');
    host.style.position = 'fixed';
    host.style.left = '-9999px';
    host.innerHTML = html;
    document.body.appendChild(host);
    const container = host.querySelector('.doc-content.cb-prose');
    const p = container ? container.querySelector('p') : null;
    const result = {
      htmlLang,
      langAttr: container ? container.getAttribute('lang') : null,
      textIndent: p ? getComputedStyle(p).textIndent : null,
      hyphens: p ? getComputedStyle(p).hyphens : null,
    };
    host.remove();
    return result;
  });
  expect(emptyLangCheck).toEqual({ htmlLang: 'ko', langAttr: '', textIndent: '0px', hyphens: 'none' });

  // Heading rail on Workspace
  await expect(page.locator('#rrail')).toHaveClass(/visible/);
  expect(await page.locator('#rrail .cb-diamond-marker').count()).toBeGreaterThanOrEqual(4);
  await page.locator('#rrail .cb-diamond-marker').last().click();
  await expect.poll(() => page.evaluate(() => document.getElementById('rbody').scrollTop)).toBeGreaterThan(50);
  await page.evaluate(() => { document.getElementById('rbody').scrollTop = 0; });

  // Capture Workspace light & dark screenshots
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'workspace_light.png'), fullPage: false });
  await setThemeMode(page, 'dark');
  const wsMetricsDark = await measureDocMetrics(page, '#rbody');
  expect(wsMetricsDark.markBg).toBe('rgb(77, 56, 0)');
  expect(wsMetricsDark.markFg).toBe('rgb(255, 223, 93)');
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'workspace_dark.png'), fullPage: false });
  await setThemeMode(page, 'light');

  // Bump A+ once in Workspace (16 -> 18) and toggle 고딕 -> 명조 (serif)
  await page.locator('#reader .rzoom button').nth(1).click();
  await page.locator('#rfontbtn').click();
  await expect(page.locator('#rfontbtn')).toHaveAttribute('aria-pressed', 'true');
  const wsSynced = await page.evaluate(() => ({
    fs: localStorage.getItem('claireReadFS'),
    font: localStorage.getItem('claireReadFont'),
    hasSerif: document.querySelector('#rbody .doc-stage').classList.contains('font-serif'),
  }));
  expect(wsSynced).toEqual({ fs: '18', font: 'serif', hasSerif: true });

  // 2. Silvercord (/silvercord/23456789abcdefgh): SD2 privacy, synced prefs, .sc-body-part typography, heading rail
  await page.goto(PUBLIC_DOC_PATH, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#wrap .doc-stage')).toBeVisible();
  expect(silvercordGraphCalls).toBe(0);
  const scInitial = await page.evaluate(() => ({
    hasNodesInDocData: Object.prototype.hasOwnProperty.call(JSON.parse(document.getElementById('docdata').textContent || '{}'), 'nodes'),
    entityHighlights: (typeof CSS !== 'undefined' && CSS.highlights && CSS.highlights.get('claire-entity')) ? CSS.highlights.get('claire-entity').size : 0,
    isSerif: document.getElementById('sc-doc-stage').classList.contains('font-serif'),
    docFsVar: document.getElementById('sc-doc-stage').style.getPropertyValue('--doc-fs'),
  }));
  expect(scInitial).toEqual({ hasNodesInDocData: false, entityHighlights: 0, isSerif: true, docFsVar: '18px' });

  // Reset back to 16px + sans using Silvercord's own A- / font controls
  await page.locator('#wrap [data-doc-font-delta="-1"]').click();
  await page.locator('#wrap [data-doc-font-delta="-1"]').click();
  await page.locator('#wrap [data-doc-font-toggle="1"]').click();
  expect(await page.evaluate(() => ({ fs: localStorage.getItem('claireReadFS'), font: localStorage.getItem('claireReadFont') }))).toEqual({ fs: '16', font: 'sans' });

  await setThemeMode(page, 'light');
  const scMetricsLight = await measureDocMetrics(page, '#wrap');
  expect(scMetricsLight.hasPartWrapper).toBe(true);
  expect(scMetricsLight.shellWidth).toBeLessThanOrEqual(780);
  expect(scMetricsLight.shellCenteredDelta).toBeLessThanOrEqual(12);
  expect(scMetricsLight.hasAbstractCard).toBe(true);
  expect(scMetricsLight.abstractBorderLeftWidth).toBeGreaterThanOrEqual(3);
  expect(scMetricsLight.orderOk).toBe(true);
  expect(scMetricsLight.legacyDetailHeadings).toBe(0);
  expect(scMetricsLight.footerEntityBarCount).toBe(0);
  expect(scMetricsLight.fontSize).toBe(wsMetricsLight.fontSize);
  expect(scMetricsLight.lineHeight).toBe(wsMetricsLight.lineHeight);
  expect(scMetricsLight.textIndent).toBe(wsMetricsLight.textIndent);
  expect(scMetricsLight.textAlign).toBe(wsMetricsLight.textAlign);
  expect(scMetricsLight.markBg).toBe(wsMetricsLight.markBg);
  expect(scMetricsLight.markFg).toBe(wsMetricsLight.markFg);

  // Heading rail on Silvercord (window scrollMode)
  await expect(page.locator('#srail')).toHaveClass(/visible/);
  expect(await page.locator('#srail .cb-diamond-marker').count()).toBeGreaterThanOrEqual(4);

  // Capture Silvercord light & dark screenshots
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'silvercord_light.png'), fullPage: false });
  await setThemeMode(page, 'dark');
  const scMetricsDark = await measureDocMetrics(page, '#wrap');
  expect(scMetricsDark.markBg).toBe('rgb(77, 56, 0)');
  expect(scMetricsDark.markFg).toBe('rgb(255, 223, 93)');
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'silvercord_dark.png'), fullPage: false });
  await setThemeMode(page, 'light');

  // Opening graph panel on Silvercord triggers lazy /graph fetch and attaches entity marks
  await page.locator('#sc-graph-toggle-top').click();
  await expect.poll(() => silvercordGraphCalls).toBe(1);
  await expect.poll(() => page.evaluate(() => (CSS.highlights && CSS.highlights.get('claire-entity') ? CSS.highlights.get('claire-entity').size : 0))).toBeGreaterThan(0);

  // 3. Syndication (/syndication?stage=ingest): 3-pane & 2-pane, DQ1-DQ5, chip bar, heading rail, prefs sync
  await page.setViewportSize({ width: 1500, height: 900 });
  await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#headlines-container [data-row-id="doc-1"]')).toBeVisible();
  await page.locator('#headlines-container [data-row-id="doc-1"] [data-click-row]').click();
  await expect(page.locator('#reader-content [data-reader-for="doc-1"] .doc-rendition-body .doc-content')).toBeVisible();
  await setThemeMode(page, 'light');

  const synd3MetricsLight = await measureDocMetrics(page, '#reader-content');
  expect(synd3MetricsLight.hasStage).toBe(true);
  expect(synd3MetricsLight.hasShell).toBe(true);
  expect(synd3MetricsLight.shellWidth).toBeLessThanOrEqual(780);
  expect(synd3MetricsLight.hasAbstractCard).toBe(true);
  expect(synd3MetricsLight.abstractBorderLeftWidth).toBeGreaterThanOrEqual(3);
  expect(synd3MetricsLight.abstractText).toContain(UNIFIED_SUMMARY);
  expect(synd3MetricsLight.abstractText).not.toContain('Claire 적재 초록');
  expect(synd3MetricsLight.abstractText).not.toContain('doc-1');
  expect(synd3MetricsLight.orderOk).toBe(true);
  expect(synd3MetricsLight.legacyDetailHeadings).toBe(0);
  expect(synd3MetricsLight.fontSize).toBe(wsMetricsLight.fontSize);
  expect(synd3MetricsLight.lineHeight).toBe(wsMetricsLight.lineHeight);
  expect(synd3MetricsLight.textIndent).toBe(wsMetricsLight.textIndent);
  expect(synd3MetricsLight.textAlign).toBe(wsMetricsLight.textAlign);
  expect(synd3MetricsLight.markBg).toBe(wsMetricsLight.markBg);
  expect(synd3MetricsLight.markFg).toBe(wsMetricsLight.markFg);
  // DQ4=B: entity chip bar shown in Syndication only
  expect(synd3MetricsLight.footerEntityBarCount).toBe(1);
  expect(await page.locator('#reader-content .doc-footer-entities .doc-ent-chip').count()).toBeGreaterThanOrEqual(1);

  // Heading rail on Syndication
  await expect(page.locator('#synd-rail')).toHaveClass(/visible/);
  expect(await page.locator('#synd-rail .cb-diamond-marker').count()).toBeGreaterThanOrEqual(4);

  // Capture Syndication 3-pane light & dark screenshots
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'syndication_light.png'), fullPage: false });
  await setThemeMode(page, 'dark');
  const synd3MetricsDark = await measureDocMetrics(page, '#reader-content');
  expect(synd3MetricsDark.markBg).toBe('rgb(77, 56, 0)');
  expect(synd3MetricsDark.markFg).toBe('rgb(255, 223, 93)');
  await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'syndication_dark.png'), fullPage: false });
  await setThemeMode(page, 'light');

  // Toggle 2-pane mode and verify DQ3=A centered <=780px measure
  await page.locator('#btn-toggle-layout').click();
  await expect(page.locator('body')).toHaveAttribute('data-layout', 'two-panel');
  const synd2Metrics = await measureDocMetrics(page, '#reader-content');
  expect(synd2Metrics.shellWidth).toBeLessThanOrEqual(780);
  expect(synd2Metrics.stageWidth).toBeGreaterThan(880);
  expect(synd2Metrics.shellCenteredDelta).toBeLessThanOrEqual(12);
  await page.locator('#btn-toggle-layout').click();

  // DQ5=A: Syndication rendition switch and add (+ 정리본 추가)
  await page.locator('#synd-rendition-select').selectOption(`${PUBLIC_DOC_PATH}/renditions/concise`);
  await expect(page.locator('#synd-rendition-body')).toContainText('간결 강조');
  await page.locator('#synd-rendition-add-btn').click();
  await expect(page.locator('#synd-rendition-add')).toBeVisible();
  await page.locator('#synd-rendition-add [data-add-rendition="academic"]').click();
  await expect(page.locator('#synd-rendition-body')).toContainText('새로 생성된 학술 정리본 본문입니다.');
  await expect(page.locator('#synd-rendition-select option')).toHaveCount(3);

  // A+/고딕->명조 in Syndication syncs both ClaireDocView and claire_synd_prefs_v2:*
  await page.locator('#reader-content [data-doc-font-delta="1"]').click();
  await page.locator('#reader-content [data-doc-font-toggle="1"]').click();
  const syndPrefsSynced = await page.evaluate(() => {
    const slotKey = Object.keys(localStorage).find((k) => k.startsWith('claire_synd_prefs_v2:'));
    const syndSlot = slotKey ? JSON.parse(localStorage.getItem(slotKey) || '{}') : null;
    const syndPrefs = syndSlot && syndSlot.prefs ? syndSlot.prefs : null;
    return {
      globalFs: localStorage.getItem('claireReadFS'),
      globalFont: localStorage.getItem('claireReadFont'),
      syndFs: syndPrefs ? syndPrefs.readerFontSize : null,
      syndFont: syndPrefs ? syndPrefs.readerFont : null,
    };
  });
  expect(syndPrefsSynced).toEqual({ globalFs: '17', globalFont: 'serif', syndFs: 17, syndFont: 'serif' });

  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});
