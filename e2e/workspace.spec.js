const { test, expect } = require('@playwright/test');
const { authenticateWithCookie } = require('./support/console_pages');

// The PWA service worker (/sw.js) sends each request of the page again from its own context. page.route() does not see those requests, so a mocked answer is lost after the worker starts. The other specs block the worker in the same way.
test.use({ serviceWorkers: 'block' });

async function waitForClaire(page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.authScope),
  ).toBe('anonymous');
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.scale),
  ).not.toBeNull();
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.stabilized),
  ).toBe(true);
}

async function expectNoHorizontalOverflow(page) {
  const size = await page.evaluate(() => ({
    client: document.documentElement.clientWidth,
    scroll: document.documentElement.scrollWidth,
  }));
  expect(size.scroll).toBeLessThanOrEqual(size.client);
}

test('mobile primary view displays the bottom view bar and the graph, and the header bar has no context button', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. The bottom view bar shows. A launch on a narrow screen starts in the reader, thus the graph button opens the graph.
  await expect(page.locator('#botnav')).toBeVisible();
  await expect(page.locator('#botnav-list')).toBeVisible();
  await expect(page.locator('#botnav-entities')).toBeVisible();
  await expect(page.locator('#botnav-documents')).toBeVisible();
  await page.locator('#botnav-entities').click();
  await expect(page.locator('#netwrap')).toBeVisible();

  // 2. 바텀 바 및 단추 제거 확인
  await expect(page.locator('#worktabs')).toBeHidden();

  // 3. The header bar has the hamburger menu (with the theme switch inside), and no context button: the context panel has its one close button in its own head.
  const hamburgerBtn = page.locator('#hamburger-btn');
  await expect(hamburgerBtn).toBeVisible();
  await expect(page.locator('#bar .appbar-end > #color-scheme-btn')).toHaveCount(0);
  await expect(page.locator('#bar #ctxbtn, #bar #morebtn')).toHaveCount(0);
  await hamburgerBtn.click();
  const themebtn = page.locator('#pop-hamburger-menu #color-scheme-btn');
  await expect(themebtn).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#pop-hamburger-menu')).toBeHidden();

  // 4. In Entity mode, the graph lives inside #entity-dock (separate from #detailpane). Toggle it via #toggle-entity-dock-btn / #entity-dock-close.
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await expect(dock).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#netwrap')).toBeVisible();
  await page.locator('#entity-dock-close').click();
  await expect(dock).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('#toggle-entity-dock-btn')).toBeVisible();
  await expect(page.locator('#botnav')).toBeVisible();

  // 5. 센터탭에서 본문 읽기(reader) 본문 영역 표시 (팝업 모달이 아닌 중앙 작업 영역)
  const tabReader = page.locator('#botnav-documents');
  await tabReader.click();

  const reader = page.locator('#reader');
  await expect(reader).toBeVisible();
  await expect(page.locator('#botnav')).toBeVisible();

  // 6. The document head bar has no close button. Its context button only opens the context sheet and hides while the sheet is open.
  await expect(page.locator('#reader .rclose')).toHaveCount(0);
  await page.locator('#rctxbtn').click();
  await expect(page.locator('#detailpane')).toBeVisible();
  await expect(page.locator('#rctxbtn')).toBeHidden();
  // The Context item of the bottom bar shows the open sheet; it does not close it.
  await expect(page.locator('#botnav-context')).toHaveAttribute('aria-expanded', 'true');
  await page.locator('#botnav-context').click();
  await expect(page.locator('#detailpane')).toBeVisible();
  await page.locator('#detailclose').click();
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#rctxbtn')).toBeVisible();

  // 7. 센터탭에서 프레젠테이션 및 그래프 전환
  await page.locator('#botnav-entities').click();
  await expect(page.locator('#netwrap')).toBeVisible();
  await expect(reader).toBeHidden();

  expect(pageErrors).toEqual([]);
});

test('tablet and desktop layouts do not squeeze the graph into three fixed columns', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);
  await expect(page.locator('#worktabs')).toBeHidden();
  await expect(page.locator('#bar #ctxbtn, #bar #morebtn')).toHaveCount(0);
  await expect(page.locator('#graphdocnav')).toBeHidden();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  // 홈 has no side panes: #docs, #detailpane, and #entity-dock are hidden.
  await expect(page.locator('#docs')).toBeHidden();
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#entity-dock')).toBeHidden();
  await expect(page.locator('#homewrap')).toBeVisible();
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  await expect(page.locator('#detailpane')).toBeHidden();
  const dock = page.locator('#entity-dock');
  await expect(dock).toHaveAttribute('aria-hidden', 'true');
  await page.locator('#toggle-entity-dock-btn').click();
  await expect(dock).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#netwrap')).toBeVisible();
  await expect.poll(async () => {
    const box = await page.locator('#netwrap').boundingBox();
    return box ? box.width : 0;
  }).toBeGreaterThan(360);
  await page.locator('#entity-dock-close').click();
  await expect(dock).toHaveAttribute('aria-hidden', 'true');

  await expect(page.locator('#authstate')).toHaveCount(0);
  await expect(page.locator('#addbtn')).toBeHidden();
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu')).toBeVisible();
  await expect(page.locator('#reportbtn')).toBeHidden();
  await expect(page.locator('#dedupbtn')).toHaveCount(0);
  await expect(page.locator('#purgebtn')).toHaveCount(1);
  await expect(page.locator('#purgebtn')).toBeHidden();
  await expect(page.locator('#menu-logout-form')).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(page.locator('#pop-hamburger-menu')).toBeHidden();

  await page.setViewportSize({ width: 1600, height: 900 });
  await expectNoHorizontalOverflow(page);
  await expect(page.locator('#worktabs')).toBeHidden();
  await expect(page.locator('#docs')).toBeVisible();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  await expect(page.locator('#detailpane')).toBeHidden();
  await page.locator('#toggle-entity-dock-btn').click();
  await expect(dock).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#netwrap')).toBeVisible();
});


test('context panel stays closed without selection, opens on demand, and has one close button on desktop', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. Without a selection, #detailpane is collapsed (ctx-closed). The header bar has no context button.
  const detailPane = page.locator('#detailpane');
  const closeBtn = page.locator('#detailclose');
  const readerCtxBtn = page.locator('#rctxbtn');
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  await expect(detailPane).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('#bar #ctxbtn, #bar #morebtn')).toHaveCount(0);

  // 2. Open a document in reader -> #detailpane opens on demand (>= 300px). While it is open, its own close button is the only visible control for it. 홈 hides #docs, so the test enters 문서 first.
  await page.locator('#centertab-documents').click();
  await page.locator('.docitem').first().click();
  await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);
  await expect(detailPane).toBeVisible();
  await expect(detailPane).toHaveAttribute('aria-hidden', 'false');
  await expect.poll(async () => {
    const box = await detailPane.boundingBox();
    return box ? box.width : 0;
  }).toBeGreaterThanOrEqual(300);
  await expect(closeBtn).toBeVisible();
  await expect(readerCtxBtn).toBeHidden();

  // 3. The close button collapses #detailpane to zero width. The focus goes to the open button of the document head bar.
  await closeBtn.click();
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  await expect.poll(async () => {
    const box = await detailPane.boundingBox();
    return box ? box.width : 999;
  }).toBeLessThanOrEqual(1);
  await expect(readerCtxBtn).toBeVisible();
  await expect(readerCtxBtn).toBeFocused();

  // 4. The open button restores the full width, hides, and moves the focus to the close button.
  await readerCtxBtn.press('Enter');
  await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);
  await expect.poll(async () => {
    const box = await detailPane.boundingBox();
    return box ? box.width : 0;
  }).toBeGreaterThanOrEqual(300);
  await expect(readerCtxBtn).toBeHidden();
  await expect(closeBtn).toBeFocused();

  // 5. Entity mode keeps #detailpane closed and separates #entity-workspace and #entity-dock.
  await closeBtn.click();
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#entity-workspace')).toBeVisible();
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await expect(dock).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#entws-body')).toBeVisible();
  await expect(page.locator('#entws-body h1.entws-hero-title')).toBeVisible();
  await page.locator('#entity-dock-close').click();
  await expect(dock).toHaveAttribute('aria-hidden', 'true');

  expect(pageErrors).toEqual([]);
});

test('inspecting node on desktop displays details without backdrop dimming or click blocking', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. Context panel starts closed without selection
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);

  // 2. Select document, collapse panel, and switch to graph
  // The graph view shows the entity list. The document list is in the reader view.
  await page.locator('#centertab-documents').click();
  await page.locator('.docitem').first().evaluate(element => element.click());
  await page.locator('#detailclose').click();
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  await page.evaluate(() => setCenterView('entities'));
  await expect.poll(
    () => page.evaluate(() => window.claireDebug.centerView),
  ).toBe('entities');

  // 3. Ensure #entity-dock is open and inspect a visible node on #net
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await expect(dock).toHaveAttribute('aria-hidden', 'false');
  await page.waitForTimeout(600);
  const point = await page.evaluate(() => {
    const box = document.getElementById('net').getBoundingClientRect();
    return window.claireDebug.visibleNodePoints().find(
      item => item.x > 40 && item.y > 40 && item.x < box.width - 40 && item.y < box.height - 40,
    ) || window.claireDebug.visibleNodePoints()[0] || null;
  });
  expect(point).not.toBeNull();
  await page.locator('#net').click({ position: { x: Math.round(point.x), y: Math.round(point.y) }, force: true });

  // 4. Entity mode displays the selected entity inside #entws-body while keeping #detailpane hidden.
  await expect.poll(() => page.evaluate(() => window.claireDebug.selected)).not.toBeNull();
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#entity-workspace')).toBeVisible();

  // 5. Drawer backdrop must NOT be visible on desktop
  const backdrop = page.locator('#drawerbackdrop');
  await expect(backdrop).toBeHidden();

  // 6. Center ontology inspector has content and is visible
  const entwsBody = page.locator('#entws-body');
  await expect(entwsBody).toBeVisible();
  await expect(entwsBody.locator('h1.entws-hero-title')).not.toBeEmpty();

  expect(pageErrors).toEqual([]);
});

test('graph engine paints marks and labels through WebGPU or the forced Canvas2D fallback', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  const paintedPixels = selector => page.evaluate(sel => {
    const canvas = document.querySelector(sel);
    const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
    let count = 0;
    for (let i = 3; i < data.length; i += 4) if (data[i] > 0) count++;
    return count;
  }, selector);

  // 1. 기본(auto): WebGPU 가 없거나 실패하면 Canvas2D 로 내려가며, 어느 쪽이든 라벨 오버레이를 그린다.
  await waitForClaire(page);
  await page.locator('#centertab-entities').click();
  const info = await page.evaluate(() => window.claireDebug.graphRenderer);
  expect(['webgpu', 'canvas2d']).toContain(info.backend);
  await expect(page.locator('#net canvas.claire-graph-marks')).toHaveCount(1);
  await expect(page.locator('#net canvas.claire-graph-labels')).toHaveCount(1);
  await expect.poll(() => paintedPixels('#net canvas.claire-graph-labels')).toBeGreaterThan(20);

  // 2. ?graphBackend=canvas2d 로 강제하면 같은 프레임을 2D 경로로 그린다.
  await page.goto('/?graphBackend=canvas2d', { waitUntil: 'domcontentloaded' });
  await page.locator('#centertab-entities').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug?.graphRenderer?.backend)).toBe('canvas2d');
  await expect.poll(() => paintedPixels('#net canvas.claire-graph-marks')).toBeGreaterThan(20);

  expect(pageErrors).toEqual([]);
});

test('declarative SceneSpec graph engine computes 0-overlap Atlas units and Focus lens morph cleanly', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => window.ClaireGraph && window.ClaireGraph.Engine && window.ClaireGraph.Model && window.ClaireGraph.Layout);
  const result = await page.evaluate(async () => {
    const G = window.ClaireGraph;
    const host = document.createElement('div');
    host.style.cssText = 'position:fixed;left:0;top:0;width:600px;height:400px;z-index:9999;background:#fff';
    document.body.appendChild(host);
    const nodes = [], edges = [];
    for (let h = 0; h < 3; h++) {
      nodes.push({ id: 'h' + h, label: 'Hub ' + h, group: 'Tool', sources: ['d' + h] });
      for (let k = 0; k < 6; k++) {
        const id = 'h' + h + 'c' + k;
        nodes.push({ id, label: id, group: 'Concept', sources: ['d' + h] });
        edges.push({ id: 'e' + id, from: 'h' + h, to: id, label: 'uses', sources: ['d' + h] });
        if (k > 0) edges.push({ id: 'c' + id, from: 'h' + h + 'c' + (k - 1), to: id, label: 'relates_to', sources: ['d' + h] });
      }
    }
    edges.push({ id: 'br01', from: 'h0', to: 'h1', label: 'connects', sources: ['d0', 'd1'] });
    edges.push({ id: 'br12', from: 'h1', to: 'h2', label: 'connects', sources: ['d1', 'd2'] });

    const model = G.Model.normalizeGraphPayload({ nodes, edges });
    const intel = G.Intelligence.analyze(model, null);
    const layout = new G.Layout.LayoutEngine();
    layout.setModel(model, intel);

    // Verify 0% overlap among Unit-First Atlas hulls
    const rects = [...layout.unitRects.values()];
    let hullOverlap = false;
    for (let i = 0; i < rects.length; i++) {
      for (let j = i + 1; j < rects.length; j++) {
        const A = rects[i], B = rects[j];
        const ox = Math.min(A.x + A.w, B.x + B.w) - Math.max(A.x, B.x);
        const oy = Math.min(A.y + A.h, B.y + B.h) - Math.max(A.y, B.y);
        if (ox > 0 && oy > 0) hullOverlap = true;
      }
    }

    const eng = new G.Engine(host, { renderer: { backend: 'canvas2d' } });
    eng.setModel(model);
    const mapSpec = G.ViewModel.computeScene(model, intel, { lens: 'map', strengthTier: 'all', showUnitContours: true });
    layout.applyScene(mapSpec, { instant: true });
    eng.setScene(mapSpec, { positions: { x: layout.targetX, y: layout.targetY }, layout, animate: false, fit: true });
    eng._draw(0.05);

    const organicHulls = eng._resolvedContours.filter(c => c.isOrganic && c.pts && c.count >= 8);
    const allMultiVertex = organicHulls.length >= 3 && organicHulls.every(c => c.pts.length >= 16 && c.count >= 8);
    let hitInsideOk = false;
    let hitOutsideMissed = false;
    if (organicHulls.length > 0) {
      const h0 = organicHulls[0];
      const hitIn = eng._hitContour(h0.cx, h0.cy);
      hitInsideOk = Boolean(hitIn && hitIn.id === h0.id);
      const hitOut = eng._hitContour(h0.minX - 18, h0.minY - 18);
      hitOutsideMissed = !hitOut || hitOut.id !== h0.id;
    }

    const focusSpec = G.ViewModel.computeScene(model, intel, { lens: 'focus', focusAnchorId: 'h0', selectedNodeId: 'h0' });
    layout.applyScene(focusSpec, { instant: true });
    let focusOverlap = false;
    const focusVis = [];
    for (let i = 0; i < model.primaryCount; i++) {
      if (focusSpec.nodes[i].visible) focusVis.push(i);
    }
    for (let a = 0; a < focusVis.length; a++) {
      for (let b = a + 1; b < focusVis.length; b++) {
        const i = focusVis[a], j = focusVis[b];
        const dist = Math.hypot(layout.targetX[i] - layout.targetX[j], layout.targetY[i] - layout.targetY[j]);
        const minDist = (focusSpec.nodes[i].radius || 6) + (focusSpec.nodes[j].radius || 6);
        if (dist < minDist - 0.5) focusOverlap = true;
      }
    }
    eng.setScene(focusSpec, { positions: { x: layout.targetX, y: layout.targetY }, layout, animate: true, fit: true });
    await new Promise(resolve => setTimeout(resolve, 420));

    const out = {
      backend: eng.rendererInfo.backend,
      unitCount: intel.units.length,
      hullOverlap,
      focusOverlap,
      organicHullCount: organicHulls.length,
      allMultiVertex,
      hitInsideOk,
      hitOutsideMissed,
      canvasCount: host.querySelectorAll('canvas').length,
      noDataSet: G.DataSet === undefined && G.Network === undefined,
    };
    eng.destroy();
    host.remove();
    return out;
  });
  expect(result.backend).toBe('canvas2d');
  expect(result.unitCount).toBeGreaterThanOrEqual(3);
  expect(result.hullOverlap).toBe(false);
  expect(result.focusOverlap).toBe(false);
  expect(result.organicHullCount).toBeGreaterThanOrEqual(3);
  expect(result.allMultiVertex).toBe(true);
  expect(result.hitInsideOk).toBe(true);
  expect(result.hitOutsideMissed).toBe(true);
  expect(result.canvasCount).toBe(2);
  expect(result.noDataSet).toBe(true);
});

test('mobile history back navigation closes modal and returns to previous view without exiting', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. A launch on a narrow screen starts in the reader. The test starts from the graph view with no modal.
  await expect(page.locator('#botnav')).toBeVisible();
  await page.locator('#botnav-entities').click();
  const reader = page.locator('#reader');
  await expect(reader).toBeHidden();

  // 2. 왼쪽 드로어(#botnav-list) 열기
  await page.locator('#botnav-list').click();
  const docsDrawer = page.locator('#docs');
  await expect(docsDrawer).toBeVisible();
  expect(await page.locator('body').evaluate(body => body.classList.contains('docdrawer-open'))).toBe(true);

  // 3. 브라우저 뒤로가기 실행 -> 드로어 닫히고 센터 뷰 유지
  await page.goBack();
  expect(await page.locator('body').evaluate(body => body.classList.contains('docdrawer-open'))).toBe(false);
  await expect(page.locator('#botnav')).toBeVisible();

  // 4. Open the context sheet in reader mode with the Context item of the bottom bar, then go back.
  await page.locator('#botnav-documents').click();
  await expect(reader).toBeVisible();
  await page.locator('#botnav-context').click();
  const detailPane = page.locator('#detailpane');
  await expect(detailPane).toBeVisible();

  // 5. 브라우저 뒤로가기 실행 -> 드로어 닫히고 센터 뷰 유지
  await page.goBack();
  await expect(detailPane).toBeHidden();
  await expect(page.locator('#botnav')).toBeVisible();

  // 6. Switch back to graph view with the bottom bar.
  await page.locator('#botnav-entities').click();
  await expect(reader).toBeHidden();
  await expect(page.locator('#botnav')).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test('mobile reader can be opened and closed, and drawer menu opens above document list', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. 센터탭에서 본문 클릭하여 본문 영역 표시
  await page.locator('#botnav-documents').click();
  const reader = page.locator('#reader');
  await expect(reader).toBeVisible();
  await expect(page.locator('#botnav')).toBeVisible();

  // 2. Leave the reader with the graph button of the bottom bar (the reader has no close button).
  await page.locator('#botnav-entities').click();
  await expect(reader).toBeHidden();
  await expect(page.locator('#botnav')).toBeVisible();

  // 3. Open the context sheet in reader mode via #rctxbtn to verify #detailpane + backdrop.
  await page.locator('#botnav-documents').click();
  await expect(reader).toBeVisible();
  const rctxBtn = page.locator('#rctxbtn');
  await expect(rctxBtn).toBeVisible();
  await rctxBtn.click();

  // 4. Detailpane과 backdrop이 표시되는지 확인
  const detailPane = page.locator('#detailpane');
  const backdrop = page.locator('#drawerbackdrop');
  await expect(detailPane).toBeVisible();
  await expect(backdrop).toBeVisible();

  // 5. 닫기 단추(✕)로 드로어 닫기
  await page.locator('#detailclose').click();
  await expect(detailPane).toBeHidden();
  await expect(backdrop).toBeHidden();

  // 6. Switch to graph mode and confirm #entity-dock opens via #toggle-entity-dock-btn.
  await page.locator('#botnav-entities').click();
  await expect(reader).toBeHidden();
  await page.locator('#toggle-entity-dock-btn').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await page.locator('#entity-dock-close').click();
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');
  await expect(page.locator('#botnav')).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test('mobile reader extends to bottom and displays text to the end without obstruction', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. 리더 모달 열기
  await page.locator('#botnav-documents').click();
  const reader = page.locator('#reader');
  await expect(reader).toBeVisible();

  // 2. The reader box goes down to the bottom view bar (52px), with no horizontal scroll.
  const readerBox = await reader.boundingBox();
  expect(readerBox).not.toBeNull();
  expect(readerBox.y + readerBox.height).toBeGreaterThanOrEqual(790);

  const rbodyMetrics = await page.evaluate(() => {
    const b = document.getElementById('rbody');
    return {
      clientWidth: b.clientWidth,
      scrollWidth: b.scrollWidth,
      scrollbarWidth: window.getComputedStyle(b).scrollbarWidth,
    };
  });
  expect(rbodyMetrics.scrollWidth).toBeLessThanOrEqual(rbodyMetrics.clientWidth);
  expect(rbodyMetrics.scrollbarWidth).toBe('none');

  // 3. rbody 스크롤 끝까지 내렸을 때 마지막 자식 요소가 화면 내에 표시됨
  await page.evaluate(() => {
    const b = document.getElementById('rbody');
    if (b) b.scrollTop = b.scrollHeight;
  });
  await page.waitForTimeout(200);

  const lastChildState = await page.evaluate(() => {
    const b = document.getElementById('rbody');
    const lastChild = b.lastElementChild || b;
    const rect = lastChild.getBoundingClientRect();
    return {
      lastChildBottom: rect.bottom,
      viewportHeight: window.innerHeight,
      isCompletelyVisible: rect.bottom <= window.innerHeight,
    };
  });

  expect(lastChildState.isCompletelyVisible).toBe(true);

  expect(pageErrors).toEqual([]);
});

test('shared document page allows scrolling and maintains visible fixed rail track when scrolling', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));

  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto('/silvercord/23456789abcdefgh', { waitUntil: 'domcontentloaded' });

  // 1. Verify title and heading rendered
  await expect(page.locator('h1')).toContainText('테스트 문서 1');

  // 2. Verify page scrollability styles and hidden scrollbars
  const scrollStyles = await page.evaluate(() => {
    const htmlStyle = window.getComputedStyle(document.documentElement);
    const bodyStyle = window.getComputedStyle(document.body);
    return {
      htmlOverflowY: htmlStyle.overflowY,
      bodyOverflowY: bodyStyle.overflowY,
      htmlScrollbarWidth: htmlStyle.scrollbarWidth,
      bodyScrollbarWidth: bodyStyle.scrollbarWidth,
      bodyHeight: bodyStyle.height,
      scrollHeight: document.documentElement.scrollHeight,
      innerHeight: window.innerHeight,
    };
  });

  expect(scrollStyles.bodyOverflowY).not.toBe('hidden');
  expect(scrollStyles.scrollHeight).toBeGreaterThan(scrollStyles.innerHeight);
  expect(scrollStyles.htmlScrollbarWidth).toBe('none');
  expect(scrollStyles.bodyScrollbarWidth).toBe('none');

  // 3. Verify #srail has position: fixed and is visible
  const rail = page.locator('#srail');
  await expect(rail).toBeVisible();

  const railPosition = await rail.evaluate(el => window.getComputedStyle(el).position);
  expect(railPosition).toBe('fixed');

  const initialRailBox = await rail.boundingBox();
  expect(initialRailBox).not.toBeNull();
  expect(initialRailBox.y).toBeGreaterThanOrEqual(10);
  expect(initialRailBox.y + initialRailBox.height).toBeLessThanOrEqual(768);

  // 4. Verify diamond markers rendered
  const markers = page.locator('.cb-diamond-marker');
  const markerCount = await markers.count();
  expect(markerCount).toBeGreaterThanOrEqual(5);

  // 5. Scroll page down using window.scrollTo and verify rail stays in exact same viewport position
  await page.evaluate(() => window.scrollTo({ top: 600, behavior: 'instant' }));
  await page.waitForTimeout(200);

  const scrolledY = await page.evaluate(() => window.scrollY);
  expect(scrolledY).toBeGreaterThanOrEqual(500);

  // The rail MUST still be visible and at the exact same screen coordinates!
  await expect(rail).toBeVisible();
  const scrolledRailBox = await rail.boundingBox();
  expect(scrolledRailBox).not.toBeNull();
  expect(Math.abs(scrolledRailBox.y - initialRailBox.y)).toBeLessThanOrEqual(2);
  expect(Math.abs(scrolledRailBox.height - initialRailBox.height)).toBeLessThanOrEqual(2);

  // 6. Click a diamond marker to navigate and verify smooth navigation and rail persistence
  const targetMarker = markers.nth(3);
  await targetMarker.click();
  await page.waitForTimeout(400);

  // Rail MUST still be visible after marker navigation
  await expect(rail).toBeVisible();
  const afterNavRailBox = await rail.boundingBox();
  expect(afterNavRailBox).not.toBeNull();
  expect(Math.abs(afterNavRailBox.y - initialRailBox.y)).toBeLessThanOrEqual(2);

  // 7. Verify wheel scroll works without impediment
  await page.mouse.wheel(0, -300);
  await page.waitForTimeout(200);
  await expect(rail).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test('the entity address opens the graph with the entity selected, and the old node link redirects to it', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto('/entity/45678923abcdefgh', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  // The entity workspace shows the entity of the address while keeping #detailpane hidden.
  await expect(page.locator('#detailpane')).toBeHidden();
  await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('허브 엔티티');
  await expect(page).toHaveURL(/\/entity\/45678923abcdefgh$/);
  // The entity hero has the action "copy link" with the address of the entity. The knowledge base is public, thus it has no link access switch.
  const copyLinkBtn = page.locator('#entws-body [data-entity-path="/entity/45678923abcdefgh"]');
  await expect(copyLinkBtn).toBeVisible();
  await expect(copyLinkBtn).toContainText('링크 복사');
  await expect(page.locator('#node-link-access-btn')).toHaveCount(0);
  // The retired /?node= query parameter no longer redirects; retired /graph/{id} returns 404 (use /entity/{token}).
  const old = await page.request.get('/?node=ent-hub', { maxRedirects: 0 });
  const oldLoc = old.headers()['location'] || '';
  expect(oldLoc).not.toContain('/entity/');
  expect(oldLoc).not.toContain('/graph/');
  const retiredEntity = await page.request.get('/graph/ent-hub', { headers: { Accept: 'text/html' }, maxRedirects: 0 });
  expect(retiredEntity.status()).toBe(404);
  expect(pageErrors).toEqual([]);
});

test('anonymous users can generate and open share link in public mode', async ({ page, context }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. Verify anonymous readonly scope
  const whoami = await page.evaluate(async () => {
    const res = await fetch('/whoami');
    return res.json();
  });
  expect(whoami.scope).toBe('anonymous');

  // 2. Select document from left panel to open reader
  // The graph view shows the entity list. The document list is in the reader view.
  await page.locator('#centertab-documents').click();
  const firstDocItem = page.locator('#doclist .docitem').first();
  await expect(firstDocItem).toBeVisible();
  await firstDocItem.click();

  // 3. Verify original reader share button (#reader .head .rshare) is visible
  const readerShareBtn = page.locator('#reader .head .rshare');
  await expect(readerShareBtn).toBeVisible();
  await expect(readerShareBtn).toHaveAttribute('title', '공유 링크 만들기');

  // 4. Click original share button in reader header and verify share link generation
  const [shareResponse] = await Promise.all([
    page.waitForResponse(res => res.url().includes('/share') && res.request().method() === 'POST'),
    readerShareBtn.click(),
  ]);
  expect(shareResponse.status()).toBe(200);
  const shareData = await shareResponse.json();
  expect(shareData.path).toMatch(/^\/silvercord\/[2-9a-z]{16}$/);

  // 5. Verify reader sharebox displays the generated URL
  const shareBox = page.locator('#reader #sharebox');
  await expect(shareBox).toBeVisible();
  const shareInput = shareBox.locator('#shareurl');
  await expect(shareInput).toHaveValue(new RegExp(shareData.path + '$'));

  // 6. Open the generated share link in a new page and verify content loads
  const sharedPage = await context.newPage();
  const sharedResponse = await sharedPage.goto(shareData.path);
  expect(sharedResponse.status()).toBe(200);
  await expect(sharedPage.locator('h1')).toBeVisible();
  const titleText = await sharedPage.locator('h1').textContent();
  expect(titleText.length).toBeGreaterThan(0);
  await expect(sharedPage.locator('.doc-content').first()).toBeVisible();
  const bodyText = await sharedPage.locator('.doc-content').first().textContent();
  expect(bodyText.length).toBeGreaterThan(10);
  await sharedPage.close();

  expect(pageErrors).toEqual([]);
});

test('pdf parser fallback, encoding flaw, and scanned tags render in reader and public share', async ({ page, context }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. Find and click doc-3 in the document list
  // The graph view shows the entity list. The document list is in the reader view.
  await page.locator('#centertab-documents').click();
  const doc3Item = page.locator('#doclist .docitem').filter({ hasText: 'PDF 결함/폴백 테스트' });
  await expect(doc3Item).toBeVisible();
  await doc3Item.click();

  // 2. Verify reader opens and contains parser fallback, encoding flaw, and scanned tags
  const reader = page.locator('#reader');
  await expect(reader).toBeVisible();

  const fallbackTag = reader.locator('.parser-fallback-tag');
  await expect(fallbackTag).toBeVisible();
  await expect(fallbackTag).toContainText('PyPDFium2 폴백 (PyPDF)');
  await expect(fallbackTag).toHaveAttribute('title', /Encoding flaws detected: unmapped_cid_fonts/);

  const flawTag = reader.locator('.encoding-flaw-tag');
  await expect(flawTag).toBeVisible();
  await expect(flawTag).toContainText('PDF 인코딩 결함');
  await expect(flawTag).toHaveAttribute('title', /unmapped_cid_fonts/);

  const scannedTag = reader.locator('.scanned-tag');
  await expect(scannedTag).toBeVisible();
  await expect(scannedTag).toContainText('스캔본 PDF');

  // 3. Verify the item view of the permalink (/silvercord/34567892abcdefgh) also renders these tags
  const sharedPage = await context.newPage();
  const sharedResponse = await sharedPage.goto('/silvercord/34567892abcdefgh');
  expect(sharedResponse.status()).toBe(200);

  const shareFallbackTag = sharedPage.locator('.parser-fallback-tag');
  await expect(shareFallbackTag).toBeVisible();
  await expect(shareFallbackTag).toContainText('PyPDFium2 폴백 (PyPDF)');

  const shareFlawTag = sharedPage.locator('.encoding-flaw-tag');
  await expect(shareFlawTag).toBeVisible();
  await expect(shareFlawTag).toContainText('PDF 인코딩 결함');

  const shareScannedTag = sharedPage.locator('.scanned-tag');
  await expect(shareScannedTag).toBeVisible();
  await expect(shareScannedTag).toContainText('스캔본 PDF');

  await sharedPage.close();
  expect(pageErrors).toEqual([]);
});

test('node aliases render and can be promoted to primary representative label in owner session', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });

  // 1. Authenticate as owner
  await authenticateWithCookie(page, 'e2e-aliases-token-0123456789abcdef0', '/');
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.authScope),
  ).toBe('owner');
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.stabilized),
  ).toBe(true);

  // 2. Select document 1 in reader mode (#panel owns #node-manage-btn alias promotion in the redesigned workspace).
  await page.locator('#centertab-documents').click();
  await page.locator('.docitem').first().evaluate(element => element.click());
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');

  // 3. Inspect ent-1 in #panel
  await page.evaluate(() => loadNode('ent-1'));

  // 4. Verify panel renders ent-1 with aliases section
  const panel = page.locator('#panel');
  await expect(panel.locator('h2')).toContainText('엔티티 A');
  const aliasesSection = panel.locator('.node-aliases-section');
  await expect(aliasesSection).toBeVisible();
  await expect(aliasesSection.locator('.al-label')).toContainText('별칭 (2)');

  const chips = aliasesSection.locator('.node-alias-chip');
  await expect(chips).toHaveCount(2);
  await expect(chips.first()).toContainText('별칭 A1');

  // 5. Check '엔티티 관리' button exists next to '종합에 추가' and open dropdown
  const manageBtn = panel.locator('#node-manage-btn');
  await expect(manageBtn).toBeVisible();
  await expect(manageBtn).toContainText('엔티티 관리');
  await manageBtn.click();

  // 6. Click '대표 별칭' from dropdown menu to enter selection mode
  const aliasMenuBtn = panel.locator('#node-manage-alias-btn');
  await expect(aliasMenuBtn).toBeVisible();
  await expect(aliasMenuBtn).toContainText('대표 별칭');
  await aliasMenuBtn.click();

  // 7. Verify chips become selectable, and click the first selectable chip
  const selectableChips = aliasesSection.locator('button.node-alias-chip.selectable');
  await expect(selectableChips).toHaveCount(2);
  const targetChip = selectableChips.first();
  await expect(targetChip).toContainText('별칭 A1');

  // 8. Handle confirm dialog and click promote
  page.once('dialog', dialog => dialog.accept());
  await targetChip.click();

  // 9. Verify representative label changed to '별칭 A1'
  await expect(panel.locator('h2')).toContainText('별칭 A1');

  // 8. Verify old name '엔티티 A' is now in alias chips, and '별칭 A1' is not
  await expect(aliasesSection.locator('.node-alias-chip')).toHaveCount(2);
  await expect(aliasesSection).toContainText('엔티티 A');
  await expect(aliasesSection).not.toContainText('별칭 A1');

  // 9. Verify graph model label updated for ent-1 and reflected in #entws-body
  const graphLabel = await page.evaluate(() => {
    const node = window.claireDebug?.model?.byId?.get('ent-1');
    return node ? node.label : null;
  });
  expect(graphLabel).toBe('별칭 A1');
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('별칭 A1');

  expect(pageErrors).toEqual([]);
});

test('provider management lives in the admin console and the root topbar shows only the console icon', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });

  // 1. Anonymous users see no console icon, and the detail menu has no manage panel at all
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.authScope),
  ).toBe('anonymous');
  await expect(page.locator('#consolelinkbtn')).toBeHidden();
  await expect(page.locator('#manage-section')).toHaveCount(0);
  await expect(page.locator('#providermanagebtn')).toHaveCount(0);

  // 2. Authenticate as owner
  await authenticateWithCookie(page, 'e2e-provider-token-0123456789abcdef', '/');
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.authScope),
  ).toBe('owner');
  await expect.poll(
    () => page.evaluate(() => window.claireDebug?.stabilized),
  ).toBe(true);

  // 3. The admin owner sees #centertab-syndication, the appbar-end icons left to right (#addbtn -> #queuebtn -> #hamburger-btn) without #homelinkbtn/#syndlink, and finds the console icon inside the hamburger menu
  await expect(page.locator('#homelinkbtn')).toHaveCount(0);
  await expect(page.locator('#syndlink')).toHaveCount(0);
  await expect(page.locator('#centertab-syndication')).toBeVisible();
  await expect(page.locator('#addbtn')).toBeVisible();
  await expect(page.locator('#queuebtn')).toBeVisible();
  const endOrder = await page.evaluate(() => ['#addbtn', '#queuebtn', '#hamburger-btn'].map((s) => document.querySelector(s).getBoundingClientRect().left));
  for (let i = 1; i < endOrder.length; i += 1) {
    expect(endOrder[i]).toBeGreaterThan(endOrder[i - 1]);
  }
  await page.locator('#hamburger-btn').click();
  const consoleBtn = page.locator('#consolelinkbtn');
  await expect(consoleBtn).toBeVisible();
  await expect(consoleBtn).toHaveAttribute('href', '/admin');
  await expect(consoleBtn.locator('[data-icon]')).toHaveAttribute('data-icon', 'wrench');
  await expect(consoleBtn.locator('svg.lineicon')).toHaveCount(1);
  await expect(consoleBtn).toHaveAttribute('aria-label', '관리자 콘솔');

  // 4. Follow the icon from the hamburger menu into the console, then open the provider section
  await consoleBtn.click();
  await expect(page).toHaveURL(/\/admin\/server$/);
  await page.goto('/admin/providers', { waitUntil: 'domcontentloaded' });
  const detailPane = page.locator('#admin-providers-host');
  await expect(detailPane).toBeVisible();

  // 5. The provider page (PROVIDER_SETTINGS_SIMPLIFICATION_DESIGN.md): what applies now first, then one form for each part. e2e/provider_settings.spec.js checks the forms and their results.
  await expect(detailPane.getByRole('heading', { level: 2, name: /지금 적용 중인 설정/ })).toBeVisible();
  // The status tab comes first; the key and the models are in the second tab.
  await expect(page.locator('#prov-tabs [role="tab"]').first()).toHaveAttribute('data-tab', 'status');
  await page.locator('#prov-tabs [role="tab"][data-tab="model"]').click();
  await expect(page.locator('#prov-gemini-model')).toBeVisible();
  expect(await page.locator('#prov-gemini-model').evaluate(el => el.tagName)).toBe('SELECT');
  await expect(page.locator('#prov-active-select')).toHaveCount(0);
  await expect(page.locator('#prov-agy-bin')).toHaveCount(0);
  await expect(page.locator('#prov-cdx-bin')).toHaveCount(0);

  // 6. The connection check of the key: the result shows next to the button.
  const checkBtn = page.locator('#prov-key-form button[value="check"]');
  await checkBtn.click();
  await expect(page.locator('#prov-key-form [data-prov-status]')).toContainText(/키|API|확인|key/i);

  expect(pageErrors).toEqual([]);
});

test('retired decision stream UI and heatmap matrix artifacts are absent on completed documents', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);

  await expect(page.locator('#centertab-stream')).toHaveCount(0);
  await expect(page.locator('#streamtabs')).toHaveCount(0);
  await expect(page.locator('#streamwrap')).toHaveCount(0);
  await expect(page.locator('#matrix-confirm-btn')).toHaveCount(0);
  await expect(page.locator('#matrix-table')).toHaveCount(0);
  await expect(page.locator('#matrix-legend')).toHaveCount(0);
  await expect(page.locator('#matrix-cell-inspect-bar')).toHaveCount(0);

  // 홈 hides #docs, so the test enters 문서 to reach the document list.
  await page.locator('#centertab-documents').click();
  const doc2Item = page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' });
  await expect(doc2Item).toBeVisible();
  await doc2Item.click();
  await expect(page.locator('#reader')).toBeVisible();
  await expect(page.locator('#doc-matrix-banner-doc-2')).toHaveCount(0);

  const matrixStorageKeys = await page.evaluate(() => {
    const keys = [];
    for (let i = 0; i < localStorage.length; i++) keys.push(localStorage.key(i));
    for (let i = 0; i < sessionStorage.length; i++) keys.push(sessionStorage.key(i));
    return keys.filter(k => k && k.startsWith('doc_matrix_'));
  });
  expect(matrixStorageKeys).toEqual([]);

  expect(pageErrors).toEqual([]);
});

test('active background ingest does not hijack Home, Graph, or completed documents', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });

  await page.route('**/stats', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        documents: 5,
        entities: 42,
        relations: 68,
        kb_id: 0,
        theme_label: '기본 지식베이스',
        ingesting: true,
        active_jobs: [{
          job_id: 'j_bg_1',
          doc_id: 'doc-pending-99',
          active: true,
          kind: 'ingest',
          kb_id: 0,
          theme_label: '기본 지식베이스',
          title: '백그라운드 적재 문서',
          stage: 'extract',
          stages: ['fetch', 'extract', 'resolve', 'detail', 'done'],
          msg: '엔티티 추출 중…',
          events: [{ ts: Date.now() / 1000, stage: 'extract', msg: '엔티티 추출 중…' }],
          counts: { entities_created: 1, entities_linked: 0, relations_added: 0 }
        }],
        active_ingest: {
          job_id: 'j_bg_1',
          doc_id: 'doc-pending-99',
          active: true,
          kind: 'ingest',
          kb_id: 0,
          theme_label: '기본 지식베이스',
          title: '백그라운드 적재 문서',
          stage: 'extract',
          msg: '엔티티 추출 중…',
          events: [{ ts: Date.now() / 1000, stage: 'extract', msg: '엔티티 추출 중…' }],
          counts: { entities_created: 1, entities_linked: 0, relations_added: 0 }
        }
      })
    });
  });

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('#matrixwrap')).toBeHidden();
  expect(await page.evaluate(() => window.claireDebug?.graphSuspended)).toBe(false);

  // Switching to Graph stays on Graph even when pollForUpdates runs with active background job.
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#netwrap')).toBeVisible();
  await page.evaluate(() => window.claireDebug?.pollForUpdates());
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  await expect(page.locator('#matrixwrap')).toBeHidden();

  // Opening a completed document stays in Reader (switch via #centertabs; #listswitch is retired).
  await page.locator('#centertab-documents').click();
  const doc2Item = page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' });
  await expect(doc2Item).toBeVisible();
  await doc2Item.click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#reader')).toBeVisible();
  await expect(page.locator('#matrixwrap')).toBeHidden();

  expect(pageErrors).toEqual([]);
});

test('volatile cockpit renders factual events and decisions and auto-disposes into reader on completion', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  await page.evaluate(() => {
    window.suspendGraphForIngest();
    window.setCenterView('matrix');
    window.initIngestCockpitView('https://example.com/live-article', '기본 지식베이스', 'ingest');
    window.appendCockpitEvent('fetch', '원문 수집 완료', Date.now() / 1000);
    window.appendCockpitEvent('extract', '엔티티 2건 추출', Date.now() / 1000);
    window.appendCockpitDecision({
      stage: 'decision',
      entity: 'Kubernetes',
      decision: 'MERGE',
      candidate: 'K8s',
      score: 0.96,
      reason: 'auto_merge'
    });
    window.appendCockpitDecision({
      stage: 'decision',
      entity: 'Gateway API',
      decision: 'CREATE_NEW',
      candidate: null,
      score: null,
      reason: 'no_match'
    });
  });

  const matrixWrap = page.locator('#matrixwrap');
  await expect(matrixWrap).toBeVisible();
  await expect(page.locator('#matrix-confirm-btn')).toHaveCount(0);
  await expect(page.locator('#matrix-table')).toHaveCount(0);
  await expect(page.locator('#cockpit-stage-counter')).toHaveText('3 / 5');
  await expect(page.locator('#cockpit-activity-log .cockpit-activity-item')).toHaveCount(2);
  await expect(page.locator('#cockpit-resolution-panel')).toBeVisible();
  await expect(page.locator('#cockpit-resolution-list .cockpit-resolution-row')).toHaveCount(2);
  await expect(page.locator('#cockpit-resolution-list')).toContainText('병합');
  await expect(page.locator('#cockpit-resolution-list')).toContainText('Kubernetes → K8s');
  await expect(page.locator('#cockpit-resolution-list')).toContainText('0.96');
  await expect(page.locator('#cockpit-resolution-list')).toContainText('신규');
  await expect(page.locator('#cockpit-resolution-list')).toContainText('Gateway API');
  await expect(page.locator('#cockpit-autoclose-hint')).toBeVisible();

  // Completing ingest auto-disposes cockpit without confirmation and opens completed document in reader.
  await page.evaluate(() => window.autoCompleteCockpitToDoc('doc-2'));
  await expect(matrixWrap).toBeHidden();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#reader')).toBeVisible();
  expect(await page.evaluate(() => window.claireDebug?.cockpitState)).toBeNull();
  expect(await page.evaluate(() => window.claireDebug?.graphSuspended)).toBe(false);

  const matrixStorageKeys = await page.evaluate(() => {
    const keys = [];
    for (let i = 0; i < localStorage.length; i++) keys.push(localStorage.key(i));
    for (let i = 0; i < sessionStorage.length; i++) keys.push(sessionStorage.key(i));
    return keys.filter(k => k && k.startsWith('doc_matrix_'));
  });
  expect(matrixStorageKeys).toEqual([]);

  expect(pageErrors).toEqual([]);
});

test('mobile view features: bottom view bar, left doc drawer, and inline reader without popup', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  // 1. Verify center tabs are single-row nowrap
  const centerTabs = page.locator('#botnav');
  await expect(centerTabs).toBeVisible();

  // 2. Verify leftmost button in center tabs is the mobile document list button
  const mobileDocBtn = page.locator('#botnav-list');
  await expect(mobileDocBtn).toBeVisible();
  const readerTabBtn = page.locator('#botnav-documents');
  const mobileDocBox = await mobileDocBtn.boundingBox();
  const readerTabBox = await readerTabBtn.boundingBox();
  expect(mobileDocBox).not.toBeNull();
  expect(readerTabBox).not.toBeNull();
  expect(mobileDocBox.x).toBeLessThan(readerTabBox.x);

  // 3. Verify graph menu does not have prev/next buttons
  await expect(page.locator('#graphdocprev')).toHaveCount(0);
  await expect(page.locator('#graphdocnext')).toHaveCount(0);

  // 4. Click mobile doc list button to open left popup drawer
  await mobileDocBtn.click();
  const docsDrawer = page.locator('#docs');
  await expect(docsDrawer).toBeVisible();
  expect(await page.locator('body').evaluate(body => body.classList.contains('docdrawer-open'))).toBe(true);

  // 5. Select a document from the drawer list
  const firstDoc = page.locator('#doclist .docitem').first();
  await expect(firstDoc).toBeVisible();
  await firstDoc.click();

  // 6. Verify doc drawer closes and reader is displayed directly inline in center pane (not popup modal)
  expect(await page.locator('body').evaluate(body => body.classList.contains('docdrawer-open'))).toBe(false);
  const reader = page.locator('#reader');
  await expect(reader).toBeVisible();
  await expect(centerTabs).toBeVisible();
  await expect(page.locator('#centerhead')).toBeVisible();

  // Verify reader positioning is relative (inline within workspace), not fixed modal
  const readerPosition = await reader.evaluate(el => window.getComputedStyle(el).position);
  expect(readerPosition).toBe('relative');

  // 7. Switching to graph via center tab works cleanly
  await page.locator('#botnav-entities').click();
  await expect(reader).toBeHidden();
  await expect(page.locator('#netwrap')).toBeVisible();

  expect(pageErrors).toEqual([]);
});

test('hidden documents list in document sidebar is scrollable when opened in owner session', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });
  await authenticateWithCookie(page, 'e2e-hidden-token-0123456789abcdef01', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  // The graph view shows the entity list. The document list is in the reader view.
  await page.locator('#centertab-documents').click();
  const showHiddenBtn = page.locator('#showhidden');
  await expect(showHiddenBtn).toBeVisible();
  await expect(showHiddenBtn).toContainText('숨김');
  const hiddenList = page.locator('#hiddenlist');
  await expect(hiddenList).toBeHidden();
  await showHiddenBtn.click();
  await expect(hiddenList).toBeVisible();
  await expect(showHiddenBtn).toHaveAttribute('aria-expanded', 'true');
  const overflowY = await hiddenList.evaluate(el => window.getComputedStyle(el).overflowY);
  expect(overflowY).toBe('auto');
  const { scrollHeight, clientHeight } = await hiddenList.evaluate(el => ({ scrollHeight: el.scrollHeight, clientHeight: el.clientHeight }));
  expect(scrollHeight).toBeGreaterThan(clientHeight);
  await hiddenList.evaluate(el => { el.scrollTop = 150; });
  const scrolledTop = await hiddenList.evaluate(el => el.scrollTop);
  expect(scrolledTop).toBeGreaterThanOrEqual(100);
  await showHiddenBtn.click();
  await expect(hiddenList).toBeHidden();
  await expect(showHiddenBtn).toHaveAttribute('aria-expanded', 'false');
  expect(pageErrors).toEqual([]);
});

test('WebUI regenerate button opens form and executes without client script errors', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });

  // 1. Authenticate as owner
  await authenticateWithCookie(page, 'e2e-regen-token-0123456789abcdef01', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  // 2. Open Ingest dropdown (#addbtn) and click #ingest-opt-regen
  await page.locator('#addbtn').click();
  const regenOpt = page.locator('#ingest-opt-regen');
  await expect(regenOpt).toBeVisible();
  await regenOpt.click();

  // 3. Verify regeneration modal dialog rendered
  const modal = page.locator('dialog#modal-regen');
  await expect(modal).toBeVisible();
  await expect(modal.locator('h2')).toContainText('문서 컴포넌트 재생성');
  await expect(page.locator('#regentarget')).toBeVisible();

  // 4. Fill target and click Dry-Run
  // The target is a seed document with no entity. The pattern doc_1 also matches doc-1, and a real regeneration of doc-1 removes the entities that other tests use.
  await page.locator('#regentarget').fill('doc-regen-1');
  const dryRunBtn = modal.locator('#btn-regen-dryrun');
  await expect(dryRunBtn).toBeVisible();
  await dryRunBtn.click();

  // 5. Verify dry run results or result area appears
  await expect(page.locator('#regenresult')).toBeVisible();
  // The dialog has one run button (the footer): the dry run result has no second run button.
  await expect(page.locator('#regenresult h3')).toBeVisible();
  await expect(page.locator('#regenresult button')).toHaveCount(0);

  // 6. Click '재생성 시작' and verify no uncaught reference errors occurred
  const startBtn = modal.locator('button.readbtn:has-text("재생성 시작")');
  await expect(startBtn).toBeVisible();
  await startBtn.click();

  // 7. Verify no script errors (such as pauseGraphForIngest is not defined) were thrown
  expect(pageErrors).toEqual([]);
});

test('WebUI regenerate shows a failure, not a completion, when the target result has an error', async ({ page }) => {
  // Support bundle sb_20261119_132433: the LLM call failed, but the result screen said "complete".
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  const errText = "가독 상세(detail) 생성 실패 (Error code: 400 - Unknown parameter 'thinking_config')";
  await page.route('**/regenerate-stream', async (route) => {
    const result = { dry_run: false, count: 1, targets: [{ document_id: 'doc-regen-1', title: 'Regen Failure Doc', actions: ['regenerate_detail'], error: errText }] };
    await route.fulfill({ status: 200, contentType: 'application/x-ndjson', body: JSON.stringify({ stage: 'work', msg: 'detail' }) + '\n' + JSON.stringify({ done: true, result }) + '\n' });
  });

  await authenticateWithCookie(page, 'e2e-regenfail-token-0123456789abcd', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await page.locator('#addbtn').click();
  await page.locator('#ingest-opt-regen').click();
  const modal = page.locator('dialog#modal-regen');
  await expect(modal).toBeVisible();
  await page.locator('#regentarget').fill('doc-regen-1');
  await modal.locator('#regencomp-detail').check();
  await modal.locator('button.readbtn:has-text("재생성 시작")').click();

  const panel = page.locator('#panel');
  await expect(panel.locator('h2')).toContainText('재생성 실패');
  await expect(panel).toContainText('thinking_config');
  await expect(panel).not.toContainText('컴포넌트 재생성 완료');
  expect(pageErrors).toEqual([]);
});

test('WebUI regenerate selects the renditions to make again', async ({ page }) => {
  // DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3: the request names the rendition templates; the full extraction always makes the standard rendition again, and a refetch removes the additional renditions.
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  const bodies = [];
  await page.route('**/regenerate', async (route) => {
    bodies.push(route.request().postDataJSON());
    const result = { dry_run: true, count: 1, targets: [{ document_id: 'doc-regen-1', title: 'Regen Rendition Doc', actions: ['regenerate_rendition:concise'], rendition_plan: [{ template: 'concise', state: 'planned' }, { template: 'academic', state: 'missing' }] }] };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(result) });
  });

  await authenticateWithCookie(page, 'e2e-regenfail-token-0123456789abcd', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await page.locator('#addbtn').click();
  await page.locator('#ingest-opt-regen').click();
  const modal = page.locator('dialog#modal-regen');
  await expect(modal).toBeVisible();

  const box = modal.locator('#regen-renditions');
  const standard = modal.locator('#regenrendition-standard');
  const concise = modal.locator('#regenrendition-concise');
  const academic = modal.locator('#regenrendition-academic');
  // All (the default component) always makes the standard rendition again.
  await expect(box).toBeVisible();
  await expect(standard).toBeChecked();
  await expect(standard).toBeDisabled();
  await expect(modal.locator('#regen-renditions-rule')).toBeVisible();

  await modal.locator('#regencomp-summary').check();
  await expect(box).toBeHidden();

  await modal.locator('#regencomp-detail').check();
  await expect(box).toBeVisible();
  await expect(standard).toBeEnabled();
  await expect(modal.locator('#regen-renditions-rule')).toBeHidden();
  await concise.check();
  await modal.locator('#regenrefetch').check();
  await expect(concise).toBeDisabled();
  await expect(concise).not.toBeChecked();
  await expect(academic).toBeDisabled();
  await expect(standard).toBeDisabled();
  await modal.locator('#regenrefetch').uncheck();
  await expect(concise).toBeEnabled();

  await page.locator('#regentarget').fill('doc-regen-1');
  await standard.uncheck();
  await modal.locator('#btn-regen-dryrun').click();
  await expect(page.locator('#regen-modal-msg')).toContainText('정리본을 하나 이상');
  expect(bodies).toHaveLength(0);

  await concise.check();
  await academic.check();
  await modal.locator('#btn-regen-dryrun').click();
  await expect(page.locator('#regenresult')).toContainText('학술 없음');
  expect(bodies).toHaveLength(1);
  expect(bodies[0].component).toBe('detail');
  expect(bodies[0].renditions).toEqual(['concise', 'academic']);
  expect(pageErrors).toEqual([]);
});

test('brand logo click restores default home state (degree, center view, title, URL) identical to boot', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });

  await page.route('**/stats', async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    json.ingesting = false;
    json.active_jobs = [];
    json.active_ingest = null;
    await route.fulfill({ response: res, json });
  });

  // 1. Boot
  await waitForClaire(page);
  await expect(page).toHaveTitle('Claire Bible — 홈');
  const initialCenterView = await page.locator('body').getAttribute('data-center-view');
  expect(initialCenterView).toBe('home');
  const initialDeg = await page.evaluate(() => window.claireDebug?.curMinDeg);
  const initialUrl = page.url();

  // 2. Modify state: open graph, search query, change degree preset, switch center view
  await page.locator('#centertab-entities').click();
  await page.locator('#q').fill('Anthropic');
  await page.locator('.deg-preset-btn[data-deg="5"]').click();
  await page.locator('#centertab-documents').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');

  // 3. Click brand logo anchor (navigates to "/", which in single mode redirects to workspace root and resets boot state)
  const brand = page.locator('a.brand');
  await expect(brand).toBeVisible();
  await Promise.all([page.waitForNavigation({ waitUntil: 'domcontentloaded' }), brand.click()]);
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  // 4. Verify restored state identical to boot
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page).toHaveTitle('Claire Bible — 홈');
  await expect(page.locator('#homewrap')).toBeVisible();
  const restoredDeg = await page.evaluate(() => window.claireDebug?.curMinDeg);
  expect(restoredDeg).toBe(initialDeg);
  await expect(page.locator('#q')).toHaveValue('');
  expect(page.url()).toBe(initialUrl);
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  expect(pageErrors).toEqual([]);
});

test('opening a pending document enters the factual cockpit and auto-opens reader when extraction finishes', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });

  let isPending = true;
  await page.route('**/document?*', async (route) => {
    const url = new URL(route.request().url());
    if (url.searchParams.get('id') === 'doc-2') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'doc-2',
          title: '테스트 문서 2',
          extraction_status: isPending ? 'pending' : 'extracted',
          summary: isPending ? '' : '추출 완료된 요약입니다.',
          detail_html: isPending ? '' : '<p>추출 완료된 본문입니다.</p>',
          entities: [],
          relations: []
        })
      });
      return;
    }
    await route.continue();
  });

  await waitForClaire(page);
  await page.locator('#centertab-documents').click();
  const doc2Item = page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' });
  await expect(doc2Item).toBeVisible();
  await doc2Item.click();

  // Pending document opens the factual cockpit in staged state (no heatmap table, no confirm button).
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'matrix');
  await expect(page.locator('#cockpit-status-text')).toHaveText('추출 대기');
  await expect(page.locator('#cockpit-staged-notice')).toBeVisible();
  await expect(page.locator('#cockpit-desktop-stepper')).toBeVisible();
  await expect(page.locator('#cockpit-mobile-stepper')).toBeHidden();
  await expect(page.locator('#matrix-confirm-btn')).toHaveCount(0);
  await expect(page.locator('#matrix-table')).toHaveCount(0);

  // Mobile viewport switches to compact single-line stepper without horizontal overflow.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('#cockpit-desktop-stepper')).toBeHidden();
  await expect(page.locator('#cockpit-mobile-stepper')).toBeVisible();
  await expectNoHorizontalOverflow(page);

  // Once backend marks extraction_status='extracted', polling auto-disposes cockpit and opens reader.
  isPending = false;
  await page.evaluate(() => window.claireDebug?.pollForUpdates());
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#matrixwrap')).toBeHidden();
  await expect(page.locator('#reader')).toBeVisible();
  await expect(page.locator('#rbody')).toContainText('추출 완료된 본문입니다.');
  expect(await page.evaluate(() => window.claireDebug?.cockpitState)).toBeNull();

  expect(pageErrors).toEqual([]);
});

test('brand click from active cockpit disposes volatile state and returns to Home', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });

  await waitForClaire(page);
  await page.evaluate(() => {
    window.suspendGraphForIngest();
    window.setCenterView('matrix');
    window.openCockpitForDoc('doc-active-1', { title: '진행 중 문서' }, {
      job_id: 'j_active_1',
      doc_id: 'doc-active-1',
      active: true,
      kind: 'reingest',
      kb_id: 0,
      theme_label: '기본 지식베이스',
      title: '진행 중 문서',
      stage: 'resolve',
      stages: ['fetch', 'extract', 'resolve', 'detail', 'done'],
      msg: '엔티티 해소 진행 중',
      started_at: Date.now() / 1000 - 30,
      events: [{ ts: Date.now() / 1000, stage: 'resolve', msg: '엔티티 해소 진행 중' }],
      counts: { entities_created: 2, entities_linked: 1, relations_added: 3 }
    });
  });

  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'matrix');
  await expect(page.locator('#cockpit-kind-badge')).toHaveText('재적재 파이프라인');
  await expect(page.locator('#cockpit-stage-counter')).toHaveText('3 / 5');
  await expect(page.locator('#matrix-progress-msg')).toHaveText('엔티티 해소 진행 중');

  const brand = page.locator('a.brand');
  await brand.click();

  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page).toHaveTitle('Claire Bible — 홈');
  await expect(page.locator('#homewrap')).toBeVisible();
  expect(await page.evaluate(() => window.claireDebug?.cockpitState)).toBeNull();

  expect(pageErrors).toEqual([]);
});


test.describe('document list with server pages', () => {
  // The service worker must not answer GET /documents, because the tests count, delay, and abort these requests.
  test.use({ serviceWorkers: 'block' });

  const docRequests = page => {
    const urls = [];
    page.on('request', request => { const u = new URL(request.url()); if (u.pathname.endsWith('/documents')) urls.push(u); });
    return urls;
  };

  test('list pane is named 목록, shows 31 documents first, and gets the next pages from the server on scroll', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const requests = docRequests(page);
    await page.setViewportSize({ width: 1400, height: 500 });
    await waitForClaire(page);

    await expect(page.locator('#mobile-doclist-btn')).toHaveAttribute('aria-label', '목록');
    // The home view defaults to the document list, and the graph view defaults to the entity list (unit LP-3).
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    await page.locator('#centertab-entities').click();
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'entities');
    await page.locator('#centertab-documents').click();
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    await expect(page.locator('#entlist')).toBeHidden();

    // The first page has 31 documents. The title shows the total of the server (68 visible documents in the seed).
    const items = page.locator('#doclist .docitem');
    await expect(items).toHaveCount(31);
    await expect(page.locator('#doclist .docskel')).toHaveCount(0);
    await expect(page.locator('#listtitle')).toHaveText('문서 31 / 68');
    await expect(page.locator('#listtopbtn')).toBeHidden();
    const pageRequests = () => requests.filter(u => u.searchParams.get('pinned') === '0');
    expect(pageRequests().length).toBe(1);
    expect(pageRequests()[0].searchParams.get('limit')).toBe('31');
    expect(pageRequests()[0].searchParams.get('hidden')).toBe('0');
    expect(pageRequests()[0].searchParams.has('before')).toBe(false);
    await expect(items.nth(0)).toContainText('테스트 문서 2');
    await expect(items.nth(30)).toContainText('페이징 자료 28');

    // Scroll to the end: the list requests the second page from the server (before=<fetched_at>:<id> of the last row).
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(items).toHaveCount(62);
    await expect(page.locator('#listtitle')).toHaveText('문서 62 / 68');
    expect(pageRequests().length).toBe(2);
    expect(pageRequests()[1].search).toContain('before=');
    expect(pageRequests()[1].searchParams.get('before')).toMatch(/^\d+(\.\d+)?:doc-page-28$/);
    expect(pageRequests()[1].searchParams.get('limit')).toBe('31');
    await expect(page.locator('#doclist .list-end')).toHaveCount(0);
    await expect(items.nth(31)).toContainText('페이징 자료 29');

    // Scroll again: the third page is the last one, and the end mark shows.
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(items).toHaveCount(68);
    await expect(page.locator('#doclist .list-end')).toHaveText('— 끝 (68) —');
    await expect(page.locator('#listtitle')).toHaveText('문서 68 / 68');
    expect(pageRequests().length).toBe(3);
    expect(pageRequests()[2].searchParams.get('before')).toMatch(/:doc-old-19$/);
    await expect(items.nth(67)).toContainText('오래된 자료 25');
    // No document shows two times, and each date header shows one time across the pages.
    const titles = await page.locator('#doclist .docitem b').allTextContents();
    expect(new Set(titles).size).toBe(68);
    const days = await page.locator('#doclist .dday').allTextContents();
    expect(days.length).toBeGreaterThanOrEqual(3);
    expect(new Set(days).size).toBe(days.length);

    // A render with the same filter keeps the rendered count.
    await page.evaluate(() => renderDocs(''));
    await expect(items).toHaveCount(68);

    // A background refresh gets only the first page again (no before parameter). The loaded pages, the rendered count, and the scroll position stay.
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    const topBefore = await page.locator('#doclist').evaluate(el => el.scrollTop);
    expect(topBefore).toBeGreaterThan(500);
    const before = requests.length;
    await page.evaluate(() => refreshDocs());
    expect(requests.length).toBe(before + 3);
    expect(requests.slice(before).filter(u => u.searchParams.has('before')).length).toBe(0);
    expect(requests.slice(before).map(u => u.searchParams.get('pinned') + '/' + u.searchParams.get('hidden')).sort()).toEqual(['0/0', '1/null', 'null/1']);
    await expect(items).toHaveCount(68);
    await expect(page.locator('#listtitle')).toHaveText('문서 68 / 68');
    expect(await page.locator('#doclist').evaluate(el => el.scrollTop)).toBe(topBefore);
    expect(await page.locator('#doclist .docitem b').allTextContents()).toEqual(titles);

    await expect(page.locator('#listtopbtn')).toBeVisible();
    await page.locator('#listtopbtn').click();
    await expect.poll(() => page.locator('#doclist').evaluate(el => el.scrollTop)).toBe(0);
    await expect(page.locator('#listtopbtn')).toBeHidden();

    // Switching back to home keeps the document list and its rendered rows in the DOM, but 홈 hides #docs.
    await page.evaluate(() => setCenterView('home'));
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    await expect(page.locator('#docs')).toBeHidden();
    await expect(page.locator('#doclist')).toBeHidden();
    await expect(items).toHaveCount(68);
    expect(pageErrors).toEqual([]);
  });

  test('a background refresh after a partial scroll keeps the second page and adds no request for it', async ({ page }) => {
    const requests = docRequests(page);
    await page.setViewportSize({ width: 1400, height: 500 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();
    const items = page.locator('#doclist .docitem');
    await expect(items).toHaveCount(31);
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(items).toHaveCount(62);
    const before = requests.length;
    await page.evaluate(() => refreshDocs());
    await expect(items).toHaveCount(62);
    await expect(page.locator('#listtitle')).toHaveText('문서 62 / 68');
    expect(requests.slice(before).filter(u => u.searchParams.has('before')).length).toBe(0);
    // The list continues from the cursor of the second page.
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(items).toHaveCount(68);
    expect(requests[requests.length - 1].searchParams.get('before')).toMatch(/:doc-old-19$/);
    expect(new Set(await page.locator('#doclist .docitem b').allTextContents()).size).toBe(68);
  });

  test('a deep link to a document after the first page loads the pages up to it and shows its row', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const requests = docRequests(page);
    await page.setViewportSize({ width: 1400, height: 500 });
    // Retired /read/{id} returns 404; resolve the canonical /silvercord/{token}/workspace permalink and verify it loads paging up to the document.
    await authenticateWithCookie(page, 'e2e-deeplink-token-0123456789abcdef', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    const retiredDoc = await page.request.get('/read/doc-page-35', { headers: { Accept: 'text/html' }, maxRedirects: 0 });
    expect(retiredDoc.status()).toBe(404);
    const docMeta = await (await page.request.get('/document?id=doc-page-35', { headers: { Accept: 'application/json' } })).json();
    const docPermalink = docMeta.address.path;
    expect(docPermalink).toMatch(/^\/silvercord\/[^/]+$/);
    requests.length = 0;
    await page.goto(`${docPermalink}/workspace`, { waitUntil: 'domcontentloaded' });
    await expect(page).toHaveURL(new RegExp(`${docPermalink.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&')}$`));
    await expect(page.locator('#reader')).toContainText('페이징 자료 35');
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    // The document is row 38 of the list (3 + 35), thus the rendered window has two pages.
    const active = page.locator('#doclist .docitem.active');
    await expect(active).toHaveCount(1);
    await expect(active).toContainText('페이징 자료 35');
    await expect(active).toBeInViewport();
    await expect(page.locator('#doclist .docitem')).toHaveCount(62);
    await expect(page.locator('#listtitle')).toHaveText('문서 62 / 68');
    expect(requests.filter(u => u.searchParams.get('id') === 'doc-page-35').length).toBe(1);
    expect(requests.filter(u => u.searchParams.has('before')).length).toBe(1);
    // The graph view picker shows the title of the open document.
    await expect(page.locator('#graphdoclabel')).toHaveText('페이징 자료 35');
    expect(pageErrors).toEqual([]);
  });

  test('a failed page request shows a retry control and does not repeat, and the retry loads the page', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1400, height: 500 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();
    const items = page.locator('#doclist .docitem');
    await expect(items).toHaveCount(31);
    let fail = true, pageCalls = 0;
    await page.route(url => url.pathname.endsWith('/documents') && url.searchParams.has('before'), async route => {
      pageCalls += 1;
      if (fail) { await route.abort(); return; }
      await route.continue();
    });
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(page.locator('#doclist .list-more-error')).toContainText('다음 문서를 불러오지 못했습니다.');
    await expect(page.locator('#doclist .list-sentinel')).toHaveCount(0);
    await page.waitForTimeout(800);
    expect(pageCalls).toBe(1);
    await expect(items).toHaveCount(31);
    await expect(page.locator('#listtitle')).toHaveText('문서 31 / 68');
    fail = false;
    await page.locator('#doclist .list-retry').click();
    await expect(items).toHaveCount(62);
    await expect(page.locator('#doclist .list-more-error')).toHaveCount(0);
    expect(pageCalls).toBe(2);
    expect(pageErrors).toEqual([]);
  });

  test('filter text gets its pages from the server, a late response for an old filter is ignored, and the picker finds a document after the loaded pages', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const requests = docRequests(page);
    await page.setViewportSize({ width: 1400, height: 500 });
    await waitForClaire(page);
    // A pinned document that is older than the loaded pages shows in the pinned list (the seed has no pinned document, thus the response of the pinned request is made here).
    const old25 = (await (await page.request.get('/documents?id=doc-old-25')).json()).documents[0];
    expect(old25.title).toBe('오래된 자료 25');
    await page.route(url => url.pathname.endsWith('/documents') && url.searchParams.get('pinned') === '1', route => route.fulfill({ json: { documents: [{ ...old25, pinned: 1 }], next_before: null, total: 1 } }));
    await page.route(url => url.pathname.endsWith('/documents') && url.searchParams.get('q') === '페이징', async route => { await new Promise(resolve => setTimeout(resolve, 900)); await route.continue(); });
    await page.locator('#centertab-documents').click();
    const items = page.locator('#doclist .docitem');
    await expect(items).toHaveCount(31);
    await page.evaluate(() => refreshDocs());
    await expect(page.locator('#pinnedhead')).toHaveText('즐겨찾기 (1)');
    await expect(page.locator('#pinnedlist .docitem')).toContainText(['오래된 자료 25']);

    // Two filter texts with no pause between them: the request goes when the typing stops, thus only the second filter text is sent. The list shows the second one only.
    await page.evaluate(() => { onCenterSearchInput('페이징'); onCenterSearchInput('오래된 자료 0'); });
    await expect(items).toHaveCount(9);
    await expect(page.locator('#listtitle')).toHaveText('문서 9 / 9');
    await expect(page.locator('#stat')).toHaveText('9개 발견');
    await page.waitForTimeout(1300);
    await expect(items).toHaveCount(9);
    expect(await items.locator('b').allTextContents()).toEqual(['오래된 자료 01', '오래된 자료 02', '오래된 자료 03', '오래된 자료 04', '오래된 자료 05', '오래된 자료 06', '오래된 자료 07', '오래된 자료 08', '오래된 자료 09']);
    expect(requests.some(u => u.searchParams.get('q') === '오래된 자료 0' && u.searchParams.get('limit') === '31')).toBe(true);
    expect(requests.some(u => u.searchParams.get('q') === '페이징')).toBe(false);

    // A filter with more than one page: 40 documents match, and the second page comes from the server with the same filter.
    await page.evaluate(() => onCenterSearchInput('페이징'));
    await expect(items).toHaveCount(31);
    await expect(page.locator('#listtitle')).toHaveText('문서 31 / 40');
    await page.locator('#doclist').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(items).toHaveCount(40);
    await expect(page.locator('#doclist .list-end')).toHaveText('— 끝 (40) —');
    expect(requests.some(u => u.searchParams.get('q') === '페이징' && u.searchParams.has('before'))).toBe(true);

    // The search is closed: the list goes back to the loaded pages with no new page request.
    const count = requests.filter(u => u.searchParams.get('pinned') === '0').length;
    await page.evaluate(() => clearServerSearch());
    await expect(items).toHaveCount(31);
    await expect(page.locator('#listtitle')).toHaveText('문서 31 / 68');
    expect(requests.filter(u => u.searchParams.get('pinned') === '0').length).toBe(count);

    // The graph view picker: a document after the loaded pages is found by its title.
    await page.locator('#centertab-entities').click();
    // The picker button shows only on a small screen, thus the test opens the picker and selects the option with script calls.
    await page.evaluate(() => openGraphDocPicker());
    await expect(page.locator('#graphdocmore')).toHaveCount(1);
    await expect(page.locator('#graphdoclist .graphdocoption', { hasText: '오래된 자료 17' })).toHaveCount(0);
    await page.evaluate(() => { const input = document.getElementById('graphdocq'); input.value = '오래된 자료 17'; input.dispatchEvent(new Event('input', { bubbles: true })); });
    await expect(page.locator('#graphdoclist .graphdocoption', { hasText: '오래된 자료 17' })).toHaveCount(1);
    expect(requests.some(u => u.searchParams.get('q') === '오래된 자료 17' && !u.searchParams.has('pinned'))).toBe(true);
    await page.locator('#graphdoclist .graphdocoption', { hasText: '오래된 자료 17' }).evaluate(el => el.click());
    await expect(page.locator('#graphdoclabel')).toHaveText('오래된 자료 17');
    expect(await page.evaluate(() => activeDoc)).toBe('doc-old-17');
    expect(pageErrors).toEqual([]);
  });
});


test('graph view shows the entity list in degree order with paging, one open row, filters, and keyboard control', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  const nodeRequests = [];
  page.on('request', request => { if (new URL(request.url()).pathname.endsWith('/node')) nodeRequests.push(request.url()); });
  await page.setViewportSize({ width: 1400, height: 500 });
  await waitForClaire(page);
  await page.locator('#centertab-entities').click();

  // The graph view shows the entity list. The document list is hidden.
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'entities');
  await expect(page.locator('#docs')).toHaveAttribute('aria-label', '엔티티 목록');
  await expect(page.locator('#entlist')).toBeVisible();
  await expect(page.locator('#doclist')).toBeHidden();
  // The graph status shows in the entity list only. The document list hides it, also when the graph writes it again.
  await expect(page.locator('#stat .graphstat')).toBeVisible();
  await page.locator('#centertab-documents').click();
  await page.evaluate(() => window.ClaireWorkspaceGraph && window.ClaireWorkspaceGraph.projectAndCommit({ animate: false, preserveCamera: true }));
  await expect(page.locator('#stat .graphstat')).toHaveCount(1);
  await expect(page.locator('#stat .graphstat')).toBeHidden();
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#stat .graphstat')).toBeVisible();

  // 31 rows first, in degree order (then doc count and label order).
  const rows = page.locator('#entlist .entitem');
  await expect(rows).toHaveCount(31);
  await expect(page.locator('#listtitle')).toHaveText('엔티티 31 / 44');
  await expect(rows.nth(0).locator('.entname')).toHaveText('허브 엔티티');
  await expect(rows.nth(0).locator('.entdeg')).toContainText('연결 40 · 문서 ');
  await expect(rows.nth(0).locator('.entdeg')).toHaveAttribute('title', /직접 \d+ · 추론 \d+ · 연결 엔티티 \d+/);
  await expect(rows.nth(0).locator('.entbar i')).toHaveAttribute('style', 'width:100%');
  await expect(rows.nth(1).locator('.entname')).toHaveText('목록 엔티티 01');
  await expect(rows.nth(1).locator('.entdeg')).toContainText('연결 8 · 문서 ');
  await expect(rows.nth(1).locator('.entbar i')).toHaveAttribute('style', 'width:20%');
  await expect(rows.nth(2).locator('.entname')).toHaveText('목록 엔티티 02');
  const degreePills = await page.locator('#entlist .entdeg').allTextContents();
  const degreeNums = degreePills.map(t => Number((t.match(/연결 (\d+)/) || [0, 0])[1]));
  expect(degreeNums).toEqual([...degreeNums].sort((a, b) => b - a));
  const dotColor = await rows.nth(0).locator('.entdot').evaluate(el => el.style.background);
  expect(dotColor).toBe(await page.evaluate(() => { const i = document.createElement('i'); i.style.background = TYPE_COLORS.Framework; return i.style.background; }));

  // A scroll to the end adds the remaining rows.
  await page.locator('#entlist').evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect(rows).toHaveCount(44);
  await expect(page.locator('#entlist .list-end')).toHaveText('— 끝 (44) —');
  await expect(page.locator('#listtitle')).toHaveText('엔티티 44 / 44');
  await page.locator('#entlist').evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect(page.locator('#listtopbtn')).toBeVisible();
  await page.locator('#listtopbtn').click();
  await expect.poll(() => page.locator('#entlist').evaluate(el => el.scrollTop)).toBe(0);

  // Pointer on a row: the graph shows the hover state of the node and the camera does not move.
  const viewBefore = await page.evaluate(() => ({ ...window.claireDebug.viewpos, scale: window.claireDebug.scale }));
  await rows.nth(1).locator('.entrow').hover();
  await expect.poll(() => page.evaluate(() => window.claireDebug.hoverId)).toBe('ent-list-01');
  // The idle graph has a small camera drift. A camera move to a node is much larger and changes the scale.
  const viewAfter = await page.evaluate(() => ({ ...window.claireDebug.viewpos, scale: window.claireDebug.scale }));
  expect(Math.hypot(viewAfter.x - viewBefore.x, viewAfter.y - viewBefore.y)).toBeLessThan(2);
  expect(viewAfter.scale).toBeCloseTo(viewBefore.scale, 2);
  expect(await page.evaluate(() => window.claireDebug.selected)).toBeNull();

  // A click sends one GET /node request, activates the row (aria-pressed), selects the node, and renders details in #entws-body (#entbody accordion and #detailpane are retired in Entity mode).
  const hub = rows.nth(0);
  await hub.locator('.entrow').click();
  await expect(hub.locator('.entrow')).toHaveAttribute('aria-pressed', 'true');
  await expect(hub).toHaveClass(/active/);
  await expect(page.locator('#entbody')).toHaveCount(0);
  await expect(page.locator('#detailpane')).toBeHidden();
  const entws = page.locator('#entws-body');
  await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');
  await expect(entws.locator('h2.entws-sec-title').nth(0)).toHaveText('통합 관찰');
  await expect(entws.locator('h2.entws-sec-title').nth(1)).toHaveText('통합 관계 · 주장');
  expect(nodeRequests.length).toBe(1);
  expect(await page.evaluate(() => window.claireDebug.selected)).toBe('ent-hub');
  expect(await page.evaluate(() => window.claireDebug.sel)).toEqual(['ent-hub']);

  // Click a neighbor link in #entws-body beyond the initial 31-row window: the list grows and marks that row active.
  await entws.locator('.entws-link-btn', { hasText: '목록 엔티티 40' }).first().click();
  const activeRow = page.locator('#entlist .entitem.active');
  await expect(activeRow).toHaveCount(1);
  await expect(activeRow.locator('.entname')).toHaveText('목록 엔티티 40');
  await expect(entws.locator('h1.entws-hero-title')).toContainText('목록 엔티티 40');
  await expect(hub.locator('.entrow')).toHaveAttribute('aria-pressed', 'false');
  expect(nodeRequests.length).toBe(2);
  expect(await page.evaluate(() => window.claireDebug.selected)).toBe('ent-list-40');

  // Pressing Escape deselects the entity and restores the ontology overview in #entws-body.
  await page.keyboard.press('Escape');
  await expect(page.locator('#entlist .entitem.active')).toHaveCount(0);
  await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
  expect(nodeRequests.length).toBe(2);

  // Re-select 목록 엔티티 40 so the degree filter pins it with 필터 밖.
  await page.evaluate(() => selectEntity('ent-list-40'));
  await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-40');

  // The degree threshold filters the list the same as the graph. The selected entity keeps a row with the mark 필터 밖.
  await expect(page.locator('#entchips')).toBeHidden();
  await page.evaluate(() => setDeg(2));
  await expect(rows).toHaveCount(10);
  await expect(rows.nth(0)).toContainText('목록 엔티티 40');
  await expect(rows.nth(0).locator('.entout')).toHaveText('필터 밖');
  await expect(rows.nth(1).locator('.entname')).toHaveText('허브 엔티티');
  await expect(page.locator('#entchips .entchip')).toHaveText(['관계 ≥ 2']);
  // The title counts the matching entities only, not the row with the mark 필터 밖.
  await expect(page.locator('#listtitle')).toHaveText('엔티티 9 / 9');
  const listed = await page.evaluate(() => {
    const m = window.claireDebug?.model;
    if (!m) return [];
    const ids = [];
    for (let i = 0; i < m.primaryCount; i++) {
      if (isNodeListed(m.nodes[i])) ids.push(m.nodes[i].id);
    }
    return ids.sort();
  });
  const selectedId = await page.evaluate(() => window.claireDebug.selected);
  const shown = await page.evaluate(() => window.claireDebug.visibleNodePoints().map(item => item.id).sort());
  const expectedShown = Array.from(new Set([...listed, ...(selectedId ? [selectedId] : [])])).sort();
  expect(shown).toEqual(expectedShown);
  expect(listed.length).toBe(9);
  await page.locator('#entchips .entchip-reset').click();
  await expect(page.locator('#entchips')).toBeHidden();
  // Because ent-list-40 (past row 31) remained selected, the windowed list keeps all 44 rows rendered so it stays visible.
  await expect(rows).toHaveCount(44);
  expect(await page.evaluate(() => window.claireDebug.curMinDeg)).toBe(0);
  // The reset button is removed. The focus goes to the sort control.
  await expect(page.locator('.entsort-btn[data-sort="degree"]')).toBeFocused();

  // Search text filters the list.
  // The alias test, which runs before this test, changes the name of 엔티티 A. Thus the search uses 엔티티 C.
  await page.evaluate(() => hl('엔티티 C'));
  await expect(rows.locator('.entname')).toHaveText(['목록 엔티티 40', '엔티티 C']);
  await expect(rows.nth(0).locator('.entout')).toHaveText('필터 밖');
  await expect(page.locator('#entchips .entchip')).toHaveText(['검색 1개']);
  await page.locator('#entchips .entchip-reset').click();
  await expect(rows).toHaveCount(44);

  // 3-way sort: name, docs, and degree.
  await page.locator('.entsort-btn[data-sort="name"]').click();
  await expect(page.locator('.entsort-btn[data-sort="name"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(rows.nth(0).locator('.entname')).toHaveText('목록 엔티티 01');
  await page.locator('.entsort-btn[data-sort="docs"]').click();
  await expect(page.locator('.entsort-btn[data-sort="docs"]')).toHaveAttribute('aria-pressed', 'true');
  const docPills = await page.locator('#entlist .entdeg').allTextContents();
  const docNums = docPills.map(t => Number((t.match(/문서 (\d+)/) || [0, 0])[1]));
  expect(docNums).toEqual([...docNums].sort((a, b) => b - a));
  await page.locator('.entsort-btn[data-sort="degree"]').click();
  await expect(rows.nth(0).locator('.entname')).toHaveText('허브 엔티티');

  // Keyboard: ArrowDown/ArrowUp move focus, Enter selects into #entws-body, and Escape deselects.
  await rows.nth(0).locator('.entrow').focus();
  await page.keyboard.press('ArrowDown');
  await expect(rows.nth(1).locator('.entrow')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(rows.nth(1).locator('.entrow')).toHaveAttribute('aria-pressed', 'true');
  await expect(entws.locator('h1.entws-hero-title')).toContainText('목록 엔티티 01');
  await expect(rows.nth(1).locator('.entrow')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.locator('#entlist .entitem.active')).toHaveCount(0);
  await expect(rows.nth(1).locator('.entrow')).toBeFocused();
  await page.keyboard.press('ArrowUp');
  await expect(rows.nth(0).locator('.entrow')).toBeFocused();

  // Selection on the canvas activates the row of that node in #entlist.
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await page.evaluate(() => { clearSelections(); resetGraphCamera(); });
  await page.waitForTimeout(900);
  const point = await page.evaluate(() => {
    const box = document.getElementById('net').getBoundingClientRect();
    return window.claireDebug.visibleNodePoints().find(item => item.x > 40 && item.y > 40 && item.x < box.width - 40 && item.y < box.height - 40) || null;
  });
  expect(point).not.toBeNull();
  await page.locator('#net').click({ position: { x: Math.round(point.x), y: Math.round(point.y) }, force: true });
  await expect.poll(() => page.evaluate(() => window.claireDebug.selected)).not.toBeNull();
  const canvasId = await page.evaluate(() => window.claireDebug.selected);
  await expect(page.locator('#entlist .entitem.active')).toHaveCount(1);
  await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', canvasId);
  await expect(page.locator('#entlist .entitem.active .entrow')).toBeInViewport();

  // The reader view shows the document list.
  await page.locator('#centertab-documents').click();
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
  await expect(page.locator('#doclist')).toBeVisible();
  await expect(page.locator('#entlist')).toBeHidden();
  await expect(page.locator('#enttools')).toBeHidden();
  await expect(page.locator('#listtitle')).toContainText('문서');
  expect(pageErrors).toEqual([]);
});

test('mobile entity row keeps the list drawer open and its button shows the node in the graph', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 800 });
  await waitForClaire(page);
  // The graph is stable on the desktop size. Then the page changes to the mobile size (close the desktop-opened #entity-dock sheet so #docs list drawer sits unblocked).
  await page.setViewportSize({ width: 390, height: 800 });
  await page.evaluate(() => { closeEntityDock(); setCenterView('entities'); openDocDrawer(); });
  await expect(page.locator('body')).toHaveClass(/docdrawer-open/);
  await expect(page.locator('#entlist')).toBeVisible();

  // Wait for the mobile drawer slide transition to finish before clicking the entity row.
  await expect.poll(() => page.locator('#docs').evaluate(el => Math.round(el.getBoundingClientRect().left))).toBeGreaterThanOrEqual(0);
  // In the redesigned workspace, clicking a mobile entity row closes the list drawer, selects the entity, and shows it in #entws-body.
  const hub = page.locator('#entlist .entitem').first();
  await hub.locator('.entrow').click();
  await expect(page.locator('body')).not.toHaveClass(/docdrawer-open/);
  await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('허브 엔티티');
  expect(await page.evaluate(() => window.claireDebug.selected)).toBe('ent-hub');
  expect(pageErrors).toEqual([]);
});


test.describe('node detail panel and node request order', () => {
  // The service worker must not answer GET /node, because the tests delay and abort these requests with page.route().
  test.use({ serviceWorkers: 'block' });

  test('a late GET /node response does not replace the newer node, a failed request shows an error, and the open row keeps its state', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1400, height: 500 });
    await waitForClaire(page);
    await page.locator('#centertab-entities').click();
    let mode = 'delay-hub';
    await page.route(url => url.pathname.endsWith('/node'), async route => {
      const id = new URL(route.request().url()).searchParams.get('id');
      if (mode === 'delay-hub' && id === 'ent-hub') await new Promise(resolve => setTimeout(resolve, 900));
      if (mode === 'fail' && id === 'ent-list-02') { await route.abort(); return; }
      await route.continue();
    });

    // Click the hub (slow response), then the next row (fast response). The late response for the hub is ignored.
    const rows = page.locator('#entlist .entitem');
    const entws = page.locator('#entws-body');
    await rows.nth(0).locator('.entrow').click();
    await rows.nth(1).locator('.entrow').click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('목록 엔티티 01');
    await page.waitForTimeout(1300);
    await expect(entws.locator('h1.entws-hero-title')).toContainText('목록 엔티티 01');
    expect(await page.evaluate(() => currentNodeData.id)).toBe('ent-list-01');
    await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-01');

    // A failed request clears currentNodeData and displays ws.node.load_failed in #entws-body (Entity mode) and #panel (Reader mode).
    mode = 'fail';
    await rows.nth(2).locator('.entrow').click();
    await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-02');
    await expect.poll(() => page.evaluate(() => currentNodeData)).toBeNull();
    await expect(entws).toContainText('엔티티 정보를 불러오지 못했습니다.');
    await page.locator('#centertab-documents').click();
    await page.evaluate(() => loadNode('ent-list-02'));
    await expect(page.locator('#panel')).toContainText('엔티티 정보를 불러오지 못했습니다.');

    // Retry succeeds and restores the entity in #entws-body after switching back to Entity mode.
    mode = 'pass';
    await page.locator('#centertab-entities').click();
    await rows.nth(2).locator('.entrow').click();
    await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-02');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('목록 엔티티 02');

    // Disclosure state stays across re-render when the same entity reloads.
    await rows.nth(0).locator('.entrow').click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');
    const firstDisclosure = entws.locator('.entws-disclosure-btn').first();
    if ((await firstDisclosure.count()) > 0) {
      await firstDisclosure.click();
      await expect(firstDisclosure).toHaveAttribute('aria-expanded', 'true');
      await page.evaluate(() => loadNode('ent-hub'));
      await page.waitForTimeout(400);
      await expect(entws.locator('.entws-disclosure-btn').first()).toHaveAttribute('aria-expanded', 'true');
    }

    // After a sort change, the selected row beyond the first 31 rows stays visible in the list without scrolling.
    await page.evaluate(() => selectEntity('ent-list-40'));
    await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-40');
    await page.locator('.entsort-btn[data-sort="name"]').click();
    await expect(rows.nth(0).locator('.entname')).toHaveText('목록 엔티티 01');
    await expect(page.locator('#entlist .entitem.active')).toHaveAttribute('data-ent-id', 'ent-list-40');
    expect(await rows.count()).toBeGreaterThan(31);
    expect(await page.locator('#entlist').evaluate(el => el.scrollTop)).toBe(0);
    expect(pageErrors).toEqual([]);
  });

  test('node detail panel shows closed source document rows, sends docs=brief, and its button opens the entity list row', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const nodeRequests = [];
    page.on('request', request => { if (new URL(request.url()).pathname.endsWith('/node')) nodeRequests.push(request.url()); });
    await page.setViewportSize({ width: 1400, height: 700 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();
    await page.evaluate(() => selectEntity('ent-list-01'));
    const panel = page.locator('#panel');
    await expect(panel.locator('h2')).toContainText('목록 엔티티 01');
    expect(nodeRequests.length).toBe(1);
    expect(nodeRequests[0]).toContain('docs=brief');

    // The panel has only the source document section (anonymous session). 관찰/주장 and 연결 are in the list row.
    await expect(panel.locator('h3')).toHaveText(['출처 문서 (40)']);
    await expect(panel.locator('#node-listrow-btn')).toHaveText('관찰/주장 · 관계 보기 (8)');

    // 31 rows first, the newest document first, all closed. The filter field shows because there are more than 31 documents.
    const srcRows = panel.locator('.srcrow');
    await expect(srcRows).toHaveCount(31);
    await expect(panel.locator('#srcfilter')).toBeVisible();
    await expect(srcRows.nth(0).locator('.srcname')).toHaveText('페이징 자료 01');
    await expect(srcRows.nth(0).locator('.srcdate')).toHaveText(/^\d{4}-\d{2}-\d{2}$/);
    await expect(srcRows.nth(0).locator('.srctype')).toHaveText('web');
    await expect(panel.locator('.srcbody:visible')).toHaveCount(0);
    await expect(panel.locator('.srctitle[aria-expanded="true"]')).toHaveCount(0);

    // A click on the title shows the summary (justified text) and the link to the original page.
    const first = srcRows.nth(0);
    await expect(first.locator('.srcsum')).toBeHidden();
    await first.locator('.srctitle').click();
    await expect(first.locator('.srctitle')).toHaveAttribute('aria-expanded', 'true');
    const bodyId = await first.locator('.srctitle').getAttribute('aria-controls');
    await expect(first.locator('.srcbody')).toHaveAttribute('id', bodyId);
    await expect(first.locator('.srcsum')).toBeVisible();
    await expect(first.locator('.srcsum')).toContainText('출처 문서 요약 문단입니다.');
    expect(await first.locator('.srcsum').evaluate(el => getComputedStyle(el).textAlign)).toBe('justify');
    // CJK justify: a line can break between syllables, thus the extra space does not collect between eojeol.
    expect(await first.locator('.srcsum').evaluate(el => getComputedStyle(el).wordBreak)).toBe('normal');
    await expect(first.locator('.srcbody .srcopen')).toHaveCount(0);
    await expect(first.locator('.srcbody a')).toHaveCount(0);
    await expect(first.locator('.srcread')).toHaveAttribute('aria-label', '본문 보기');
    await expect(first.locator('.srchead .srcurl')).toHaveAttribute('aria-label', '원문 열기');
    await expect(first.locator('.srchead .srcurl')).toHaveAttribute('target', '_blank');
    await expect(first.locator('.srchead .srcurl')).toHaveAttribute('href', 'https://example.com/page/1');
    await expect(first.locator('.srchead .srcurl svg.lineicon')).toHaveCount(1);

    // More than one row can be open. A document with no summary and no detail shows 초록 없음 and has no reader button.
    const second = srcRows.nth(1);
    await second.locator('.srctitle').click();
    await expect(second.locator('.srcsum')).toHaveText('초록 없음');
    await expect(second.locator('.srcread')).toHaveCount(0);
    await expect(second.locator('.srcbody .srcopen')).toHaveCount(0);
    await expect(second.locator('.srchead .srcurl')).toHaveAttribute('aria-label', '원문 열기');
    await expect(second.locator('.srchead .srcurl')).toHaveAttribute('href', 'https://example.com/page/2');
    await expect(panel.locator('.srcbody:visible')).toHaveCount(2);
    await first.locator('.srctitle').click();
    await expect(first.locator('.srcsum')).toBeHidden();

    // A scroll to the end of the panel adds the remaining rows. The node header stays in view.
    await page.locator('#drawerscroll').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(srcRows).toHaveCount(40);
    await expect(panel.locator('.nodehead h2')).toBeInViewport();
    await expect(second.locator('.srcsum')).toBeVisible();

    // The filter field selects rows by title.
    await panel.locator('#srcfilter').fill('자료 4');
    await expect(srcRows.locator('.srcname')).toHaveText(['페이징 자료 40']);
    await panel.locator('#srcfilter').fill('');
    await expect(srcRows).toHaveCount(31);

    // Clicking #node-listrow-btn switches from Reader mode to Entity mode and selects the row with no new request.
    await panel.locator('#node-listrow-btn').click();
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'entities');
    const activeRow = page.locator('#entlist .entitem.active');
    await expect(activeRow).toHaveAttribute('data-ent-id', 'ent-list-01');
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('목록 엔티티 01');
    await expect(activeRow.locator('.entrow')).toBeInViewport();
    expect(nodeRequests.length).toBe(1);

    // The hover popup also sends docs=brief.
    await page.evaluate(() => showNodePop('ent-list-01', 300, 300));
    await expect.poll(() => nodeRequests.length).toBe(2);
    expect(nodeRequests[1]).toContain('docs=brief');
    await page.evaluate(() => hideNodePop());

    // The reader button of a source document row opens the document in the reader view.
    await page.locator('#centertab-documents').click();
    await srcRows.nth(0).locator('.srcread').click();
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    await expect(page.locator('#reader')).toContainText('페이징 자료 01의 본문입니다.');
    expect(pageErrors).toEqual([]);
  });

  test('owner scope shows 더 알아보기 before 출처 문서 in the node detail panel', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1400, height: 800 });
    // A login token of the seed database is for one login. This test has its own token.
    await authenticateWithCookie(page, 'e2e-panel-token-0123456789abcdef01', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
    expect(await page.evaluate(() => canWrite())).toBe(true);

    await page.locator('#centertab-documents').click();
    await page.evaluate(() => selectEntity('ent-list-01'));
    const panel = page.locator('#panel');
    await expect(panel.locator('h2')).toContainText('목록 엔티티 01');
    await expect(panel.locator('h3')).toHaveText(['맥락 조사 (AI)', '출처 문서 (40)']);
    await expect(panel.locator('#rq')).toBeVisible();
    await expect(panel.locator('.srcbody:visible')).toHaveCount(0);
    await page.locator('#centertab-entities').click();
    await expect(page.locator('#entws-rq')).toBeVisible();
    expect(pageErrors).toEqual([]);
  });
});

test('mobile node detail button opens the list drawer at the entity row', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 800 });
  await waitForClaire(page);
  await page.setViewportSize({ width: 390, height: 800 });
  await page.evaluate(() => { setCenterView('documents'); selectedNodeId = 'ent-hub'; loadNode('ent-hub'); openDetailPane(); });
  await expect(page.locator('#panel h2')).toContainText('허브 엔티티');
  await expect(page.locator('body')).not.toHaveClass(/docdrawer-open/);
  await page.locator('#node-listrow-btn').click();
  await expect(page.locator('body')).toHaveClass(/docdrawer-open/);
  await expect(page.locator('body')).not.toHaveClass(/detail-open/);
  const activeRow = page.locator('#entlist .entitem.active');
  await expect(activeRow).toHaveAttribute('data-ent-id', 'ent-hub');
  await expect(activeRow.locator('.entrow')).toBeInViewport();

  // The sticky node header covers the full width and the top padding of the scroll container at the mobile size (padding 14px 16px).
  await page.evaluate(() => closeDocDrawer(false));
  await expect(page.locator('body')).not.toHaveClass(/docdrawer-open/);
  await page.evaluate(() => { setCenterView('documents', { pushHistory: false }); selectedNodeId = 'ent-list-01'; loadNode('ent-list-01', true, true, false); openDetailPane(); });
  await expect(page.locator('#panel h2')).toContainText('목록 엔티티 01');
  await expect(page.locator('#panel .srcrow')).toHaveCount(31);
  await page.locator('#drawerscroll').evaluate(el => { el.scrollTop = 400; });
  const box = await page.evaluate(() => {
    const sc = document.getElementById('drawerscroll'), s = sc.getBoundingClientRect(), h = document.querySelector('#panel .nodehead').getBoundingClientRect();
    return { scrollTop: sc.scrollTop, padTop: getComputedStyle(sc).paddingTop, padLeft: getComputedStyle(sc).paddingLeft, left: Math.round(h.left - s.left - sc.clientLeft), top: Math.round(h.top - s.top - sc.clientTop), width: Math.round(h.width), clientWidth: sc.clientWidth };
  });
  expect(box.scrollTop).toBeGreaterThan(300);
  expect(box.padTop).toBe('14px');
  expect(box.padLeft).toBe('16px');
  expect(box.left).toBe(0);
  expect(box.top).toBe(0);
  expect(box.width).toBe(box.clientWidth);
  expect(pageErrors).toEqual([]);
});

test('home view opens by default with facts, recent ingestion, list switch, and on-demand context panel', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('#homewrap')).toBeVisible();
  await expect(page.locator('#home-facts')).not.toBeEmpty();
  await expect(page.locator('#home-recent')).toBeVisible();
  await expect(page.locator('#home-recent-list .home-row').first()).toBeVisible();
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  await expect(page.locator('#bar #ctxbtn')).toHaveCount(0);

  // The left list mode tracks #centertabs (#listswitch is retired): Home/Reader show documents, Entity mode shows entities.
  await expect(page.locator('#listswitch')).toHaveCount(0);
  await page.locator('#centertab-entities').click();
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'entities');
  await page.locator('#centertab-home').click();
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');

  // Opening a recent ingestion item moves to the reader and opens the context panel on demand.
  await page.locator('#home-recent-list .home-row').first().click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#reader')).toBeVisible();
  await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);
  await expect(page.locator('#detailclose')).toBeVisible();
  await expect(page.locator('#rctxbtn')).toBeHidden();

  // Returning via brand link restores the home view and closes the context panel.
  await page.locator('a.brand').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page).toHaveTitle('Claire Bible — 홈');
  await expect(page.locator('body')).toHaveClass(/ctx-closed/);
  expect(pageErrors).toEqual([]);
});

test('narrow screen botnav switches views and opens list drawer and context bottom sheet as dialogs', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await waitForClaire(page);
  await expectNoHorizontalOverflow(page);

  const botnav = page.locator('#botnav');
  await expect(botnav).toBeVisible();
  // The view buttons are in the bottom bar. The button of the command palette stays in the header.
  await expect(page.locator('#centertab-group')).toBeHidden();
  await expect(page.locator('#palettetrigger')).toBeVisible();
  await expect(page.locator('#botnav-home')).toBeVisible();
  await expect(page.locator('#botnav-documents')).toBeVisible();
  await expect(page.locator('#botnav-entities')).toBeVisible();

  await page.locator('#botnav-home').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('#homewrap')).toBeVisible();
  await expect(page.locator('#botnav-home')).toHaveAttribute('aria-current', 'page');
  // 홈 has no list pane and no context panel, so the list and context buttons are hidden.
  await expect(page.locator('#botnav-list')).toBeHidden();
  await expect(page.locator('#botnav-context')).toBeHidden();
  await expect(page.locator('#docs')).toBeHidden();

  // Open list drawer in 문서, check modal dialog semantics and inert center, then close via Escape.
  await page.locator('#botnav-documents').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await expect(page.locator('#botnav-list')).toBeVisible();
  await expect(page.locator('#botnav-context')).toBeVisible();
  const listBtn = page.locator('#botnav-list');
  await listBtn.click();
  const docs = page.locator('#docs');
  await expect(docs).toBeVisible();
  await expect(docs).toHaveAttribute('role', 'dialog');
  await expect(docs).toHaveAttribute('aria-modal', 'true');
  await expect(listBtn).toHaveAttribute('aria-expanded', 'true');
  expect(await page.locator('#centerwrap').evaluate(el => el.inert)).toBe(true);
  await page.keyboard.press('Escape');
  await expect(docs).toBeHidden();
  await expect(listBtn).toHaveAttribute('aria-expanded', 'false');
  expect(await docs.getAttribute('role')).toBeNull();
  expect(await page.locator('#centerwrap').evaluate(el => el.inert)).toBe(false);
  await expect(listBtn).toBeFocused();

  // Open context bottom sheet above #botnav, check sheet geometry and dialog role, then close via Escape.
  const ctxNavBtn = page.locator('#botnav-context');
  await ctxNavBtn.click();
  const detailPane = page.locator('#detailpane');
  await expect(detailPane).toBeVisible();
  await expect(detailPane).toHaveAttribute('role', 'dialog');
  await expect(detailPane).toHaveAttribute('aria-modal', 'true');
  await expect(ctxNavBtn).toHaveAttribute('aria-expanded', 'true');
  expect(await page.locator('#centerwrap').evaluate(el => el.inert)).toBe(true);
  const navBox = await botnav.boundingBox();
  expect(navBox).not.toBeNull();
  await expect.poll(async () => {
    const b = await detailPane.boundingBox();
    return b ? Math.round(b.y + b.height) : 9999;
  }).toBeLessThanOrEqual(Math.round(navBox.y + 2));
  const sheetBox = await detailPane.boundingBox();
  expect(sheetBox).not.toBeNull();
  expect(sheetBox.height).toBeGreaterThan(844 * 0.55);
  await page.keyboard.press('Escape');
  await expect(detailPane).toBeHidden();
  await expect(ctxNavBtn).toHaveAttribute('aria-expanded', 'false');
  expect(await detailPane.getAttribute('role')).toBeNull();
  expect(await page.locator('#centerwrap').evaluate(el => el.inert)).toBe(false);
  await expect(ctxNavBtn).toBeFocused();
  expect(pageErrors).toEqual([]);
});

// User Home (data-user-home="1") shows two tabs when the home container is narrower than 820 px, and the timeline tab is first. The knowledge map lists are in the knowledge base tab.
async function openHomeKnowledgeTab(page) {
  await expect(page.locator('.home-b-scope')).toHaveAttribute('data-user-home', '1');
  await page.locator('#home-tab-kb').click();
  await expect(page.locator('#home-tab-kb')).toHaveAttribute('aria-selected', 'true');
}

test('home overview knowledge map lists, entity context selection, mini map, and owner maintenance card', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });
  await waitForClaire(page);

  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('.home-b-scope')).toHaveAttribute('data-user-home', '1');
  await expect(page.locator('#home-map')).toBeVisible();
  await expect(page.locator('#home-decisions')).toHaveCount(0);
  await expect(page.locator('#home-maint')).toBeHidden();
  await expect(page.locator('#format-warn-banner')).toBeHidden();

  const hubRows = page.locator('#home-map-hubs-rows .home-map-row');
  await expect(hubRows).toHaveCount(5);
  await expect(hubRows.nth(0)).toContainText('허브 엔티티');
  await expect(hubRows.nth(0)).toContainText('40');
  await expect(hubRows.nth(1)).toContainText('목록 엔티티 01');
  await expect(hubRows.nth(1)).toContainText('8');

  const bridgeRows = page.locator('#home-map-bridges-rows .home-map-row');
  await expect(bridgeRows).toHaveCount(4);
  await expect(bridgeRows.nth(0)).toContainText('목록 엔티티 01');
  await expect(bridgeRows.nth(0)).toContainText('40');

  await expect(page.locator('#home-map-col-recent')).toBeVisible();
  await expect(page.locator('#home-map-recent-rows .home-map-row')).toHaveCount(5);

  const miniBox = await page.locator('#home-minimap-canvas').boundingBox();
  expect(miniBox).not.toBeNull();
  expect(miniBox.width).toBeGreaterThan(50);
  expect(miniBox.height).toBeGreaterThan(50);

  // Clicking an entity row opens 엔티티 with the graph dock and the entity detail: 홈 has no context panel.
  await hubRows.nth(0).click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('허브 엔티티');

  // Back on 홈, clicking the mini map opens the interactive graph view.
  await page.locator('#centertab-home').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('#home-minimap')).toBeVisible();
  await page.locator('#home-minimap').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
  await expect(page.locator('#netwrap')).toBeVisible();

  // Authenticate as owner and check the maintenance card while the format banner stays hidden.
  // A login token of the seed database is for one login. This test has its own token.
  await authenticateWithCookie(page, 'e2e-home-token-0123456789abcdef012', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await expect(page.locator('#home-maint')).toBeVisible();
  await expect(page.locator('#format-warn-banner')).toBeHidden();

  const fs = await page.evaluate(() => window.currentFormatStatus);
  expect(fs).not.toBeNull();
  expect(fs.missing_detail_docs).toBeGreaterThan(0);
  const mismatched = fs.mismatched != null ? fs.mismatched : fs.mismatched_docs;
  const expectedMaintCount = (fs.missing_detail_docs > 0 ? 1 : 0) + (mismatched > 0 ? 1 : 0);

  const maintRows = page.locator('#home-maint-list .home-maint-row');
  await expect(maintRows).toHaveCount(expectedMaintCount);
  await expect(maintRows.nth(0)).toContainText(String(fs.missing_detail_docs));
  await expect(maintRows.nth(0)).toContainText('./cb-manuscript app format-migrate --apply');
  if (mismatched > 0) {
    await expect(maintRows.nth(1)).toContainText(String(mismatched));
    await expect(maintRows.nth(1)).toContainText('./cb-manuscript app format-migrate --apply');
  }
  expect(pageErrors).toEqual([]);
});

test.describe('document context panel (HW-3)', () => {
  test.use({ serviceWorkers: 'block' });

  test('document context panel renders Links, Entities, and Source tabs with keyboard navigation (HW-3)', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();

    // 1. Open doc-page-1 from the document list (has summary, detail, and shared entity across 40 docs)
    const docPage1 = page.locator('#doclist .docitem').filter({ hasText: '페이징 자료 01' });
    await expect(docPage1).toBeVisible();
    await docPage1.click();

    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);
    const tablist = page.locator('#panel [role="tablist"]');
    await expect(tablist).toBeVisible();
    const tabs = tablist.locator('[role="tab"]');
    await expect(tabs).toHaveCount(3);

    const tabLinks = page.locator('#ctx-tab-links');
    const tabEntities = page.locator('#ctx-tab-entities');
    const tabSource = page.locator('#ctx-tab-source');
    const tabPanel = page.locator('#ctx-tabpanel-doc');

    await expect(tabLinks).toHaveAttribute('aria-selected', 'true');
    await expect(tabLinks).toHaveAttribute('tabindex', '0');
    await expect(tabEntities).toHaveAttribute('aria-selected', 'false');
    await expect(tabEntities).toHaveAttribute('tabindex', '-1');
    await expect(tabPanel).toHaveAttribute('role', 'tabpanel');
    await expect(tabPanel).toHaveAttribute('aria-labelledby', 'ctx-tab-links');

    // Verify active tab has a visible bottom border highlight
    const borderWidth = await tabLinks.evaluate(el => getComputedStyle(el).borderBottomWidth);
    const borderColor = await tabLinks.evaluate(el => getComputedStyle(el).borderBottomColor);
    expect(borderWidth).toBe('2px');
    expect(borderColor).not.toBe('rgba(0, 0, 0, 0)');

    // Links tab shows top 5 documents sharing entities with shared count badges
    const sharedRows = tabPanel.locator('.ctx-shared-row');
    await expect(sharedRows).toHaveCount(5);
    await expect(sharedRows.first().locator('.prov.det')).toContainText('공유 1');

    // 2. Keyboard navigation: ArrowRight -> Entities, ArrowRight -> Source, Home -> Links, End -> Source, ArrowLeft -> Entities
    await tabLinks.focus();
    await page.keyboard.press('ArrowRight');
    await expect(tabEntities).toHaveAttribute('aria-selected', 'true');
    await expect(tabEntities).toBeFocused();
    await expect(tabPanel).toHaveAttribute('aria-labelledby', 'ctx-tab-entities');
    await expect(tabPanel.locator('.ctx-entity-row')).toHaveCount(1);
    await expect(tabPanel.locator('.ctx-entity-row').first()).toContainText('목록 엔티티 01');

    await page.keyboard.press('ArrowRight');
    await expect(tabSource).toHaveAttribute('aria-selected', 'true');
    await expect(tabSource).toBeFocused();
    await expect(tabPanel).toHaveAttribute('aria-labelledby', 'ctx-tab-source');
    await expect(tabPanel).toContainText('원문');
    await expect(tabPanel).toContainText('모델 생성물');
    await expect(tabPanel).toContainText('초록');
    await expect(tabPanel).toContainText('있음');

    await page.keyboard.press('Home');
    await expect(tabLinks).toHaveAttribute('aria-selected', 'true');
    await expect(tabLinks).toBeFocused();
    await page.keyboard.press('End');
    await expect(tabSource).toHaveAttribute('aria-selected', 'true');
    await expect(tabSource).toBeFocused();
    await page.keyboard.press('ArrowLeft');
    await expect(tabEntities).toHaveAttribute('aria-selected', 'true');
    await expect(tabEntities).toBeFocused();

    // 3. Open doc-1 -> verify Entities tab lists degree + clicking an entity opens entity detail with backlink to document
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await expect(tabEntities).toHaveAttribute('aria-selected', 'true');
    const entRows = tabPanel.locator('.ctx-entity-row');
    await expect(entRows).toHaveCount(2);
    await entRows.first().click();

    await expect(page.locator('#panel .backlink')).toBeVisible();
    await expect(page.locator('#panel .backlink')).toContainText('문서로 돌아가기');
    await page.locator('#panel .backlink').click();
    await expect(tablist).toBeVisible();

    // 4. Verify Source badge (full and partial) and resolution stage classes on doc-2 (retired decision stream link is absent)
    let doc2Mode = 'full';
    let doc2Provider = 'gemini';
    let doc2Model = 'gemini-test-1';
    let doc2Client = null;
    await page.route(url => url.pathname.endsWith('/document'), async (route) => {
      const id = new URL(route.request().url()).searchParams.get('id');
      const response = await route.fetch();
      const json = await response.json();
      if (id === 'doc-2') {
        // The provider and the model of the latest extraction.
        json.extraction_provider = doc2Provider;
        json.extraction_model = doc2Model;
        json.extraction_client = doc2Client;
        json.has_transcript = true;
        if (doc2Mode === 'full') {
          json.orig_chars = 1200;
          json.raw_chars = 1200;
          json.raw_truncated = false;
        } else {
          json.orig_chars = 12000;
          json.raw_chars = 4800;
          json.raw_truncated = true;
          json.references_truncated = true;
        }
      }
      await route.fulfill({ status: response.status(), contentType: 'application/json', body: JSON.stringify(json) });
    });

    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).click();
    await expect(page.locator('#reader .docmeta .source-badge[data-source-badge="full"].prov.det')).toHaveText('원문 보존');
    await tabSource.click();
    await expect(tabPanel.locator('.source-badge[data-source-badge="full"].prov.det')).toHaveText('원문 보존');
    await expect(tabPanel.locator('.prov.det', { hasText: '규칙 일치' })).toBeVisible();
    // The model of the latest extraction shows in the Source tab and in the reader meta line, to the right of the source badge. The summary and the detail have no "model output" label.
    await expect(page.locator('#ctx-src-model')).toHaveText('gemini · gemini-test-1');
    const modelBadge = page.locator('#reader .docmeta .model-badge.prov.det');
    await expect(modelBadge).toHaveText('gemini-test-1');
    await expect(modelBadge).toHaveAttribute('title', /모델/);
    const ccBadgeBox = await page.locator('#reader .docmeta .cc-tag').boundingBox();
    const fullBadgeBox = await page.locator('#reader .docmeta .source-badge').boundingBox();
    const modelBadgeBox = await modelBadge.boundingBox();
    expect(modelBadgeBox.x).toBeGreaterThan(fullBadgeBox.x);
    expect(Math.abs(ccBadgeBox.height - fullBadgeBox.height)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(fullBadgeBox.height - modelBadgeBox.height)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(fullBadgeBox.height - 22)).toBeLessThanOrEqual(0.5);
    await expect(page.locator('#rbody .prov.model')).toHaveCount(0);
    // Unknown stage 'semantic_high' must render as plain text without .prov class
    await expect(tabPanel.locator('dt span:not(.prov)', { hasText: 'semantic_high' })).toBeVisible();

    // Agent-client extraction without a recorded model must never fall back to displaying raw 'agent_client'
    doc2Provider = 'agent_client';
    doc2Model = null;
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).click();
    await expect(page.locator('#reader .docmeta .model-badge')).toHaveCount(0);
    await expect(page.locator('#ctx-src-model')).toHaveCount(0);
    await expect(page.locator('#ctx-src-client')).toHaveCount(0);

    // An agent client that sent no model name: the badge and the Source tab show the name of the client
    doc2Client = 'Codex';
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).click();
    const clientBadge = page.locator('#reader .docmeta .model-badge[data-model-badge="client"]');
    await expect(clientBadge).toHaveText('Codex');
    await expect(clientBadge).toHaveAttribute('title', /클라이언트/);
    await expect(page.locator('#ctx-src-model')).toHaveCount(0);
    await expect(page.locator('#ctx-src-client')).toHaveText('Codex');

    // Agent-client extraction with a recorded model renders the model name without 'agent_client'; the Source tab keeps the name of the client
    doc2Provider = 'agent_client';
    doc2Model = 'gemini-3.8-flash';
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).click();
    await expect(page.locator('#reader .docmeta .model-badge[data-model-badge="model"]')).toHaveText('gemini-3.8-flash');
    await expect(page.locator('#ctx-src-model')).toHaveText('gemini-3.8-flash');
    await expect(page.locator('#ctx-src-client')).toHaveText('Codex');

    // Check partial source badge with character counts on reload of doc-2
    doc2Mode = 'partial';
    doc2Provider = 'gemini';
    doc2Model = 'gemini-test-1';
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).click();
    await expect(page.locator('#reader .docmeta .source-badge[data-source-badge="partial"].prov.det')).toContainText('원문 일부 보존');
    await expect(page.locator('#reader .docmeta .source-badge[data-source-badge="partial"].prov.det')).toContainText('4,800 / 12,000');
    await expect(tabPanel.locator('.source-badge[data-source-badge="partial"].prov.det')).toContainText('원문 일부 보존 (4,800 / 12,000)');
    // One notice for a cut source text: the source badge has the counts and its hover text has the reason. The old truncation tag does not show.
    const partialBadge = page.locator('#reader .docmeta .source-badge[data-source-badge="partial"]');
    await expect(partialBadge).toHaveAttribute('data-trunc', 'references');
    await expect(partialBadge).toHaveAttribute('title', /참고문헌/);
    await expect(page.locator('#reader .docmeta .trunc-references')).toHaveCount(0);
    await expect(page.locator('#reader .docmeta').getByText('4,800 / 12,000')).toHaveCount(1);

    // Retired decision stream link in Source tab is absent
    await expect(tabPanel.locator('.ctx-stream-link')).toHaveCount(0);

    expect(pageErrors).toEqual([]);
  });

  test('HW-4: local graph renders Ring 1 and Ring 2, line grammar, limits, accessible buttons, selection, and cross-view hover synchronization', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();

    // 1. Select document 1 in document list and verify local graph in Links tab
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    const tabLinks = page.locator('#ctx-tab-links');
    await tabLinks.click();
    const localGraphSvg = page.locator('#ctx-local-graph-slot svg.ctx-local-graph');
    await expect(localGraphSvg).toBeVisible();
    await expect(localGraphSvg).toHaveAttribute('role', 'region');

    // Document center node at (0, 0)
    const centerNode = localGraphSvg.locator('.ctx-lg-center');
    await expect(centerNode).toBeVisible();

    // Ring 1 entities (ent-1 and ent-2)
    const ring1Nodes = localGraphSvg.locator('.ctx-lg-node.ring-1');
    await expect(ring1Nodes).toHaveCount(2);

    // Accessibility tree: verify role="button", tabindex="0", and aria-label
    const ent1Btn = localGraphSvg.locator('.ctx-lg-node[data-entity-id="ent-1"]');
    await expect(ent1Btn).toHaveAttribute('role', 'button');
    await expect(ent1Btn).toHaveAttribute('tabindex', '0');
    await expect(ent1Btn).toHaveAttribute('aria-label', /엔티티 A|별칭 A1/);

    // Thin line from document center to Ring 1 node
    const docLines = localGraphSvg.locator('.ctx-lg-doc-edge');
    await expect(docLines).toHaveCount(2);

    // 2. Entity selection via click triggers GET /node and opens entity details without mutation
    const [nodeReq] = await Promise.all([
      page.waitForRequest(req => req.url().includes('/node?id=ent-1') && req.method() === 'GET'),
      ent1Btn.click(),
    ]);
    expect(nodeReq.method()).toBe('GET');
    await expect(page.locator('#panel .backlink')).toBeVisible();
    await page.locator('#panel .backlink').click();

    // 3. Keyboard navigation: Tab / Enter selection
    await tabLinks.click();
    await ent1Btn.focus();
    await page.keyboard.press('Enter');
    await expect(page.locator('#panel .backlink')).toBeVisible();
    await page.locator('#panel .backlink').click();

    // 4. Cross-view hover synchronization: local graph, Entities tab, and reader marks
    await tabLinks.click();
    await ent1Btn.hover();
    await expect(localGraphSvg).toHaveClass(/has-hover/);
    await expect(ent1Btn).toHaveClass(/hover-active/);

    // Mouse leave clears hover state on local graph
    await page.locator('#ctx-tabpanel-doc').hover({ position: { x: 5, y: 5 } });
    await expect(localGraphSvg).not.toHaveClass(/has-hover/);
    await expect(ent1Btn).not.toHaveClass(/hover-active/);

    // Switch to Entities tab and hover an entity row
    const tabEntities = page.locator('#ctx-tab-entities');
    await tabEntities.click();
    const entRow = page.locator('.ctx-entity-row[data-entity-id="ent-1"]');
    await entRow.hover();
    await expect(entRow).toHaveClass(/entity-hover-active/);

    // Mouse leave clears hover state on entity row
    await page.locator('#ctx-tabpanel-doc').hover({ position: { x: 5, y: 5 } });
    await expect(entRow).not.toHaveClass(/entity-hover-active/);

    await tabLinks.click();

    // 5. Mock larger document and graph to verify Ring 1 (max 24), Ring 2 (max 12), line grammar, and unshown count text
    const mockNodes = [];
    for (let i = 1; i <= 26; i++) {
      mockNodes.push({ id: `mock-ent-${i}`, label: `Mock Ent ${i}`, group: 'Concept', degree: 30 - i, observations: [] });
    }
    const mockEdges = [];
    for (let j = 1; j <= 15; j++) {
      mockEdges.push({
        id: `e-ext-${j}`,
        from: 'mock-ent-1',
        to: `ext-ent-${j}`,
        label: 'relates_to',
        dashes: j % 2 === 1,
      });
    }

    await page.evaluate(({ nodes, edges }) => {
      const mockDoc = {
        id: 'doc-mock-rings',
        title: 'Mock Document Rings',
        source_type: 'web',
        nodes: nodes,
      };
      const wg = window.ClaireWorkspaceGraph;
      const extMap = new Map();
      for (let j = 1; j <= 15; j++) {
        extMap.set(`ext-ent-${j}`, { id: `ext-ent-${j}`, label: `External Ent ${j}`, degree: 20 - j, group: 'Tool' });
      }
      const origGetPrimaryEdges = wg.getPrimaryEdges;
      const origGetNodeById = wg.getNodeById;
      try {
        wg.getPrimaryEdges = () => [...origGetPrimaryEdges(), ...edges];
        wg.getNodeById = (id) => extMap.get(id) || origGetNodeById(id);
        renderDocPanel(mockDoc);
      } finally {
        wg.getPrimaryEdges = origGetPrimaryEdges;
        wg.getNodeById = origGetNodeById;
      }
    }, { nodes: mockNodes, edges: mockEdges });

    // Ring 1 shows max 24 entities
    const mockedRing1Nodes = page.locator('#ctx-local-graph-slot svg.ctx-local-graph .ctx-lg-node.ring-1');
    await expect(mockedRing1Nodes).toHaveCount(24);

    // Ring 2 shows max 12 entities
    const mockedRing2Nodes = page.locator('#ctx-local-graph-slot svg.ctx-local-graph .ctx-lg-node.ring-2');
    await expect(mockedRing2Nodes).toHaveCount(12);

    // Total unshown entities text: 2 unshown in Ring 1 (26 - 24) + 3 unshown in Ring 2 (15 - 12) = 5
    const unshownText = page.locator('.ctx-local-graph-unshown');
    await expect(unshownText).toBeVisible();
    await expect(unshownText).toContainText('5');

    // Visual line grammar: solid lines for standard relations, dashed lines for provisional relations
    const provisionalEdge = page.locator('#ctx-local-graph-slot svg.ctx-local-graph .ctx-lg-edge.provisional').first();
    await expect(provisionalEdge).toBeAttached();
    await expect(provisionalEdge).toHaveAttribute('stroke-dasharray', '3 3');

    const solidEdge = page.locator('#ctx-local-graph-slot svg.ctx-local-graph .ctx-lg-edge:not(.provisional)').first();
    await expect(solidEdge).toBeAttached();
    await expect(solidEdge).not.toHaveAttribute('stroke-dasharray');

    expect(pageErrors).toEqual([]);
  });

  test('HW-5: reader text entity marks verify zero DOM mutation (T1), selection without mutation (T2), share page exclusion (T3), and rule validation (T4)', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);
    await page.locator('#centertab-documents').click();

    // 1. Open test document 1 in reader
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    const rbody = page.locator('#rbody');
    await expect(rbody).toBeVisible();
    // The reader empties #rbody while the document loads. The baseline is the rendered text, not the empty state.
    await expect(page.locator('#rbody .doc-content').first()).toBeVisible();
    await expect(page.locator('#reader')).toHaveAttribute('aria-busy', 'false');

    // T1: Strict zero DOM mutation verification on #rbody
    const baselineInnerHTML = await page.evaluate(() => document.getElementById('rbody').innerHTML);
    const baselineTextContent = await page.evaluate(() => document.getElementById('rbody').textContent);

    // Turn marks off via localStorage
    await page.evaluate(() => {
      localStorage.setItem('claireEntityMarks', '0');
      applyEntityMarks(curReaderDocData);
    });
    const offInnerHTML = await page.evaluate(() => document.getElementById('rbody').innerHTML);
    const offTextContent = await page.evaluate(() => document.getElementById('rbody').textContent);
    expect(offInnerHTML).toBe(baselineInnerHTML);
    expect(offTextContent).toBe(baselineTextContent);

    // Turn marks on via localStorage
    await page.evaluate(() => {
      localStorage.setItem('claireEntityMarks', '1');
      applyEntityMarks(curReaderDocData);
    });
    const onInnerHTML = await page.evaluate(() => document.getElementById('rbody').innerHTML);
    const onTextContent = await page.evaluate(() => document.getElementById('rbody').textContent);
    expect(onInnerHTML).toBe(baselineInnerHTML);
    expect(onTextContent).toBe(baselineTextContent);

    // Legend #rlegend is located outside #rbody
    const isLegendOutsideRbody = await page.evaluate(() => {
      const leg = document.getElementById('rlegend');
      const b = document.getElementById('rbody');
      return leg !== null && !b.contains(leg);
    });
    expect(isLegendOutsideRbody).toBe(true);

    // T2: Click marked entity text triggers GET /node with zero POST requests
    const postRequests = [];
    page.on('request', req => {
      // The interaction timing recorder sends its records with a POST (static/js/interaction_timing.js). That request is not a request of the control under test.
      if (req.method() === 'POST' && new URL(req.url()).pathname !== '/api/interaction-timing') postRequests.push(req.url());
    });

    // Set sample text with candidate match to verify pointer selection
    await page.evaluate(() => {
      const testDoc = {
        id: 'doc-t2',
        title: 'T2 Test Doc',
        nodes: [{ id: 'ent-1', label: '엔티티 A', group: 'Concept', aliases: [] }],
      };
      const b = document.getElementById('rbody');
      b.innerHTML = '<div class="doc-content"><p id="test-p">여기에서 엔티티 A 대상 문장이 있습니다.</p></div>';
      applyEntityMarks(testDoc);
    });

    const [nodeGetReq] = await Promise.all([
      page.waitForRequest(req => req.url().includes('/node?id=ent-1') && req.method() === 'GET'),
      page.evaluate(() => {
        const p = document.getElementById('test-p');
        const textNode = p.firstChild;
        const range = document.createRange();
        const start = textNode.nodeValue.indexOf('엔티티 A');
        range.setStart(textNode, start);
        range.setEnd(textNode, start + 5);
        const rect = range.getBoundingClientRect();
        document.getElementById('rbody').dispatchEvent(new MouseEvent('click', {
          clientX: rect.left + 5,
          clientY: rect.top + 5,
          bubbles: true
        }));
      }),
    ]);
    expect(nodeGetReq.method()).toBe('GET');
    expect(postRequests).toEqual([]);

    // T3: Entity marks must not appear on share page
    await page.goto('/silvercord/23456789abcdefgh', { waitUntil: 'domcontentloaded' });
    const shareHighlights = await page.evaluate(() => {
      if (typeof CSS !== 'undefined' && CSS.highlights && CSS.highlights.has('claire-entity')) {
        return CSS.highlights.get('claire-entity').size;
      }
      return 0;
    });
    expect(shareHighlights).toBe(0);

    // T4: Match engine rules (ASCII boundary, 2-3 char acronyms, longest match, collision suppression, and limits)
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await waitForClaire(page);

    const matchEvaluation = await page.evaluate(() => {
      const docT4 = {
        id: 'doc-t4',
        title: 'T4 Match Validation',
        nodes: [
          { id: 'e-go', label: 'Go', group: 'Concept', aliases: [] },
          { id: 'e-ai', label: 'AI', group: 'Concept', aliases: [] },
          { id: 'e-fedify', label: 'Fedify', group: 'Tool', aliases: [] },
          { id: 'e-ge', label: 'Graph Engine', group: 'Concept', aliases: [] },
          { id: 'e-g', label: 'Graph', group: 'Concept', aliases: [] },
          { id: 'e-c1', label: 'Entity 1', group: 'Concept', aliases: ['SharedCollision'] },
          { id: 'e-c2', label: 'Entity 2', group: 'Concept', aliases: ['SharedCollision'] },
          { id: 'e-short', label: 'X', group: 'Concept', aliases: [] },
        ],
      };
      const b = document.getElementById('rbody');
      b.innerHTML = '<div class="doc-content"><p id="t4-p">We use Go and AI in Fedify에서. Do not match go or ai in BioGraph or Graphics. Test Graph Engine and SharedCollision. Also X.</p></div>';
      applyEntityMarks(docT4);

      const markTexts = [];
      const ranges = (typeof CSS !== 'undefined' && CSS.highlights && CSS.highlights.get('claire-entity')) ? [...CSS.highlights.get('claire-entity')] : [];
      ranges.forEach(r => {
        markTexts.push(r.toString());
      });

      return {
        markTexts: markTexts,
        hasGo: markTexts.includes('Go'),
        hasLowercaseGo: markTexts.includes('go'),
        hasAI: markTexts.includes('AI'),
        hasLowercaseAI: markTexts.includes('ai'),
        hasFedify: markTexts.includes('Fedify'),
        hasGraphEngine: markTexts.includes('Graph Engine'),
        hasBioGraphMatch: markTexts.includes('BioGraph'),
        hasCollision: markTexts.includes('SharedCollision'),
        hasShortChar: markTexts.includes('X'),
      };
    });

    // 2-3 ASCII characters match case-sensitively
    expect(matchEvaluation.hasGo).toBe(true);
    expect(matchEvaluation.hasLowercaseGo).toBe(false);
    expect(matchEvaluation.hasAI).toBe(true);
    expect(matchEvaluation.hasLowercaseAI).toBe(false);

    // ASCII boundaries allow Korean particles (Fedify에서)
    expect(matchEvaluation.hasFedify).toBe(true);

    // ASCII boundaries reject substring inside alphanumeric word (BioGraph)
    expect(matchEvaluation.hasBioGraphMatch).toBe(false);

    // Longest match first and overlap suppression
    expect(matchEvaluation.hasGraphEngine).toBe(true);

    // Collision suppression: candidate belonging to multiple entities receives no mark
    expect(matchEvaluation.hasCollision).toBe(false);

    // Names < 2 characters dropped
    expect(matchEvaluation.hasShortChar).toBe(false);

    // Safety limits: text > 400,000 characters or candidates > 300 names
    const limitsEvaluation = await page.evaluate(() => {
      const giantDoc = {
        id: 'doc-giant',
        nodes: [{ id: 'e-sample', label: 'Sample', group: 'Concept', aliases: [] }],
      };
      const b = document.getElementById('rbody');
      b.innerHTML = '<div class="doc-content"><p>' + 'A'.repeat(400005) + '</p></div>';
      applyEntityMarks(giantDoc);
      const giantMarksCount = (typeof CSS !== 'undefined' && CSS.highlights && CSS.highlights.get('claire-entity')) ? CSS.highlights.get('claire-entity').size : 0;
      const legendText = document.getElementById('rlegend')?.textContent || '';

      const manyCandidatesDoc = {
        id: 'doc-many',
        nodes: Array.from({ length: 305 }, (_, i) => ({ id: `e-${i}`, label: `EntityCandidate${i}`, group: 'Concept', aliases: [] })),
      };
      b.innerHTML = '<div class="doc-content"><p>Sample text for entity marking limits test.</p></div>';
      applyEntityMarks(manyCandidatesDoc);
      const manyMarksCount = (typeof CSS !== 'undefined' && CSS.highlights && CSS.highlights.get('claire-entity')) ? CSS.highlights.get('claire-entity').size : 0;

      return {
        giantMarksCount,
        manyMarksCount,
        legendHasLimitNotice: legendText.length > 0,
      };
    });

    expect(limitsEvaluation.giantMarksCount).toBe(0);
    expect(limitsEvaluation.manyMarksCount).toBe(0);
    expect(limitsEvaluation.legendHasLimitNotice).toBe(true);

    expect(pageErrors).toEqual([]);
  });

  test('the reader shows the summary as plain text and the body from the server HTML, and the page has no AsciiDoc converter', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);

    // The server is the only AsciiDoc converter: the page has the display helpers and no converter function.
    expect(await page.evaluate(() => ['convertAsciidocToHtml', 'renderContent', 'renderAsciidoc', 'inlineAdocFormat'].filter(name => typeof window[name] !== 'undefined'))).toEqual([]);
    expect(await page.evaluate(() => typeof window.renderPlainText + ' ' + typeof window.applyMathRendering)).toBe('function function');

    // doc-page-1 has a summary and a body: the summary is one paragraph of plain text, the body is the HTML of the server.
    await page.locator('#centertab-documents').click();
    await page.locator('#doclist .docitem').filter({ hasText: '페이징 자료 01' }).click();
    await expect(page.locator('#reader')).toHaveAttribute('aria-busy', 'false');
    const blocks = page.locator('#rbody .doc-content');
    await expect(blocks).toHaveCount(2);
    await expect(blocks.nth(0).locator('p')).toHaveCount(1);
    await expect(blocks.nth(0)).toContainText('출처 문서 요약 문단입니다.');
    await expect(blocks.nth(1).locator('p')).toHaveText('페이징 자료 01의 본문입니다.');

    // doc-1 has nine "==" sections: the headings are in the HTML that the server made.
    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await expect(page.locator('#rbody .doc-content h2')).toHaveCount(9);
    await expect(page.locator('#rbody .doc-content h2').first()).toHaveText('섹션 1');

    expect(pageErrors).toEqual([]);
  });

  test('HW-6: verify graph view insight lists, cross-view entity detail, backlink, and escape key deselect', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);

    // 1. In Entity mode without selection, #entws-body displays the ontology overview (hubs & bridges); #detailpane stays hidden.
    await page.locator('#centertab-entities').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(page.locator('#detailpane')).toBeHidden();
    const entws = page.locator('#entws-body');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    const hubRows = entws.locator('section.entws-section').filter({ hasText: '주요 허브 엔티티' }).locator('.entws-link-btn');
    await expect(hubRows).toHaveCount(5);
    await expect(hubRows.nth(0)).toContainText('허브 엔티티');
    await expect(hubRows.nth(1)).toContainText('목록 엔티티 01');

    const bridgeRows = entws.locator('section.entws-section').filter({ hasText: '주제 간 브리지 엔티티' }).locator('.entws-link-btn');
    await expect(bridgeRows.first()).toBeVisible();
    await expect(bridgeRows.nth(0)).toContainText('목록 엔티티 01');

    // 2. Click entity in overview opens entity detail inside #entws-body without changing center view
    await hubRows.nth(0).click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');
    await expect(page.locator('#entws-body .backlink')).toHaveCount(0);

    // 3. Press Escape in Entity mode deselects entity and restores ontology overview
    await page.keyboard.press('Escape');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await expect(hubRows).toHaveCount(5);

    // 4. In home view (no side panes), clicking an entity row in the home knowledge map opens 엔티티 with the graph dock and the entity detail.
    await page.locator('#centertab-home').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
    await expect(page.locator('#docs')).toBeHidden();
    await expect(page.locator('#detailpane')).toBeHidden();

    const homeHubRow = page.locator('#home-map-hubs-rows .home-map-row').first();
    await expect(homeHubRow).toBeVisible();
    await homeHubRow.click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');

    // Press Escape deselects the entity and restores the ontology overview
    await page.keyboard.press('Escape');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // 5. In reader view, entity detail displays back link to document context panel
    await page.locator('#centertab-documents').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');

    await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).click();
    await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);

    const tabEntities = page.locator('#ctx-tab-entities');
    await tabEntities.click();
    const docEntRows = page.locator('.ctx-entity-row');
    await expect(docEntRows).toHaveCount(2);

    await docEntRows.first().click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#panel .backlink')).toBeVisible();
    await expect(page.locator('#panel .backlink')).toContainText('문서로 돌아가기');

    // Click back link returns directly to document context and restores focus to active tab
    await page.locator('#panel .backlink').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#ctx-tab-entities')).toBeVisible();
    await expect(page.locator('#ctx-tab-entities')).toBeFocused();

    // Select entity again and verify Escape deselects entity and returns to document context
    await page.locator('#ctx-tab-entities').click();
    await docEntRows.first().click();
    await expect(page.locator('#panel .backlink')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('body')).not.toHaveClass(/ctx-closed/);
    await expect(page.locator('#ctx-tab-links')).toBeVisible();

    // 6. Cross-view verification: after opening doc in reader, return to Entity mode
    await page.locator('#centertab-entities').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // Click entity in Entity mode: backlink must NOT appear
    await hubRows.nth(0).click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');
    await expect(page.locator('#entws-body .backlink')).toHaveCount(0);

    // Press Escape to deselect: ontology overview restored
    await page.keyboard.press('Escape');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // Press Escape again when nothing is selected: overview stays visible
    await page.keyboard.press('Escape');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await expect(page.locator('#detailpane')).toBeHidden();

    // 7. Switching from Entity mode back to reader view restores the document context panel
    await page.locator('#centertab-documents').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#ctx-tab-links')).toBeVisible();

    // 8. Entity selected in reader view shows in #entws-body (no backlink) in Entity mode, and restores #panel backlink when returning
    await page.locator('#ctx-tab-entities').click();
    await docEntRows.first().click();
    await expect(page.locator('#panel .backlink')).toBeVisible();
    // An earlier test can change the primary label of this entity (alias promotion), thus the expected name comes from the panel.
    const selectedEntityName = (await page.locator('#panel h2').innerText()).trim();
    await page.locator('#centertab-entities').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText(selectedEntityName.split(' ')[0]);
    await expect(page.locator('#entws-body .backlink')).toHaveCount(0);
    await page.locator('#centertab-documents').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#panel .backlink')).toBeVisible();
    await page.locator('#panel .backlink').click();
    await expect(page.locator('#ctx-tab-entities')).toBeVisible();

    // 9. Document selection does not overwrite ontology overview in Entity mode
    await page.locator('#centertab-entities').click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await page.evaluate(() => setActiveDoc('test-doc-1'));
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await expect(page.locator('#detailpane')).toBeHidden();
    await page.evaluate(() => setActiveDoc(null));
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // 10. Empty model fallback renders cleanly in #entws-body without throwing
    await page.evaluate(() => {
      const wg = window.ClaireWorkspaceGraph;
      const origGetModel = wg.getModel;
      try {
        wg.getModel = () => null;
        renderGraphInsights();
      } finally {
        wg.getModel = origGetModel;
      }
    });
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await page.evaluate(() => renderGraphInsights());
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // 11. Cross-view verification: return to home view (no side panes), select an entity in the knowledge map, and Escape restores the overview in 엔티티
    await page.locator('#centertab-home').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
    await expect(page.locator('#docs')).toBeHidden();
    await expect(page.locator('#detailpane')).toBeHidden();

    const homeMapRows = page.locator('#home-map-hubs-rows .home-map-row');
    await expect(homeMapRows.first()).toBeVisible();
    await homeMapRows.first().click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');
    await expect(page.locator('#entws-body .backlink')).toHaveCount(0);

    await page.keyboard.press('Escape');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    expect(pageErrors).toEqual([]);
  });

  test('HW-6: verify mobile sheet behavior for entity details and graph insight lists', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 375, height: 667 });
    await waitForClaire(page);

    // 1. On mobile launch, navigate to home view via bottom navigation bar
    await page.locator('#botnav-home').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
    await expect(page.locator('body')).not.toHaveClass(/drawer-open/);
    await openHomeKnowledgeTab(page);
    await expect(page.locator('#botnav-list')).toBeHidden();
    await expect(page.locator('#botnav-context')).toBeHidden();

    // 홈 has no context sheet: an entity row opens 엔티티 with the entity detail.
    const homeMapHubRow = page.locator('#home-map-hubs-rows .home-map-row').first();
    await expect(homeMapHubRow).toBeVisible();
    await homeMapHubRow.click();

    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(page.locator('#entws-body h1.entws-hero-title')).toContainText('허브 엔티티');

    // Press Escape on mobile deselects the entity; the dock sheet that opened with the entity closes with its own button.
    await page.keyboard.press('Escape');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    await expect(page.locator('body')).not.toHaveClass(/drawer-open/);
    if ((await page.locator('#entity-dock').getAttribute('aria-hidden')) === 'false') {
      await page.locator('#entity-dock-close').click();
      await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');
    }

    // 2. In mobile Entity mode, #entws-body shows the ontology overview and #botnav-context opens #entity-dock
    await page.locator('#botnav-entities').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    const entws = page.locator('#entws-body');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    const mobileHubRow = entws.locator('section.entws-section').filter({ hasText: '주요 허브 엔티티' }).locator('.entws-link-btn').first();
    await mobileHubRow.click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');

    // Escape deselects entity and restores ontology overview
    await page.keyboard.press('Escape');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');

    // Tapping #botnav-context opens #entity-dock (not #detailpane); close button closes it
    await page.locator('#botnav-context').click();
    await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
    await expect(page.locator('#detailpane')).toBeHidden();
    await page.locator('#entity-dock-close').click();
    await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

    // 3. Resize screen from desktop to mobile when an entity is selected in Entity mode
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.locator('#centertab-entities').click();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');
    const desktopHubRow = entws.locator('section.entws-section').filter({ hasText: '주요 허브 엔티티' }).locator('.entws-link-btn').first();
    await desktopHubRow.click();
    await expect(entws.locator('h1.entws-hero-title')).toContainText('허브 엔티티');

    // Resize to mobile viewport and deselect with Escape
    await page.setViewportSize({ width: 375, height: 667 });
    await page.keyboard.press('Escape');
    await expect(entws.locator('h1.entws-hero-title')).toContainText('온톨로지 개요');
    await page.locator('#botnav-context').click();
    await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'false');
    await page.locator('#entity-dock-close').click();
    await expect(page.locator('#entity-dock')).toHaveAttribute('aria-hidden', 'true');

    expect(pageErrors).toEqual([]);
  });

});

test.describe('command palette (HW-7)', () => {

  test('HW-7: Ctrl+K opens palette, filters documents and entities, and runs commands', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);

    const dialog = page.locator('#cmdpalette');
    const input = page.locator('#cmdpalette-input');
    await expect(dialog).toBeHidden();

    // 1. Open palette with Ctrl+K and close with Escape. The dialog has an opaque background.
    await page.keyboard.press('Control+k');
    await expect(dialog).toBeVisible();
    await expect(input).toBeFocused();
    const paletteBg = await dialog.evaluate(el => getComputedStyle(el).backgroundColor);
    expect(paletteBg).not.toBe('rgba(0, 0, 0, 0)');
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();

    // 2. Open palette from the hamburger menu and filter for a document.
    await page.locator('#hamburger-btn').click();
    await page.locator('#palettebtn').click();
    await expect(dialog).toBeVisible();

    await input.fill('테스트 문서 1');
    const docRow = page.locator('#cmdpalette-list .cmd-palette-row').filter({ hasText: '테스트 문서 1' }).first();
    await expect(docRow).toBeVisible();
    await docRow.click();

    await expect(dialog).toBeHidden();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#rtitle')).toContainText('테스트 문서 1');

    // 3. Reopen palette with the header button, select an entity, and keep the reader view.
    await page.locator('#palettetrigger').click();
    await expect(dialog).toBeVisible();
    await input.fill('허브 엔티티');
    const entRow = page.locator('#cmdpalette-list .cmd-palette-row').filter({ hasText: '허브 엔티티' }).first();
    await expect(entRow).toBeVisible();
    await entRow.click();

    await expect(dialog).toBeHidden();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
    await expect(page.locator('#panel h2')).toContainText('허브 엔티티');

    // 4. Reopen palette with Ctrl+K and run the Go to Entity/Graph command with Enter.
    await page.keyboard.press('Control+k');
    await expect(dialog).toBeVisible();
    await input.fill('엔티티로 이동');
    await expect(page.locator('#cmdpalette-list .cmd-palette-row.is-active')).toBeVisible();
    await page.keyboard.press('Enter');

    await expect(dialog).toBeHidden();
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'entities');

    expect(pageErrors).toEqual([]);
  });

  test('the list filter is in the list pane and filters only the list that shows; the palette starts the search in the bodies', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForClaire(page);

    // Unified appbar left-to-right order: brand -> primary nav -> palette -> center tabs -> KB picker; #listtoggle removed on desktop and tablet.
    await expect(page.locator('#listtoggle')).toHaveCount(0);
    const leftOrder = await page.evaluate(() => ['#appbar-brand', '.pub-appbar-nav', '#palettetrigger', '#centertab-group', '#kb-picker-wrap'].map((sel) => {
      const el = document.querySelector(`header.appbar ${sel}`);
      return el ? Math.round(el.getBoundingClientRect().left) : -1;
    }));
    expect(leftOrder.every((x) => x >= 0)).toBe(true);
    expect(leftOrder[0]).toBeLessThan(leftOrder[1]);
    expect(leftOrder[1]).toBeLessThan(leftOrder[2]);
    expect(leftOrder[2]).toBeLessThan(leftOrder[3]);
    expect(leftOrder[3]).toBeLessThan(leftOrder[4]);
    await page.setViewportSize({ width: 900, height: 800 });
    await expect(page.locator('#listtoggle')).toHaveCount(0);
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(page.locator('#bar input')).toHaveCount(0);

    // Documents: the filter is below the list switch. "/" is text in the field and is not a shortcut. Ctrl+K opens the palette from the field too.
    await page.locator('#centertab-documents').click();
    const q = page.locator('#docs #q');
    await expect(q).toBeVisible();
    await expect(q).toHaveAttribute('placeholder', /제목·초록/);
    await q.fill('테스트 문서 1');
    await expect(page.locator('#doclist .docitem').first()).toContainText('테스트 문서 1');
    await q.press('/');
    await expect(page.locator('#cmdpalette')).toBeHidden();
    await q.blur();
    await page.keyboard.press('/');
    await expect(page.locator('#cmdpalette')).toBeHidden();
    await q.press('Control+k');
    await expect(page.locator('#cmdpalette')).toBeVisible();
    await page.keyboard.press('Control+k');
    await expect(page.locator('#cmdpalette')).toBeHidden();

    // Entities: switching to Entity mode (#centertab-entities; #listswitch retired) clears the text and filters entities.
    await page.locator('#centertab-entities').click();
    await expect(q).toHaveValue('');
    await expect(q).toHaveAttribute('placeholder', /엔티티 이름/);

    // The palette has the command for a search in the document bodies. The result shows in the document list.
    await page.locator('#palettetrigger').click();
    await page.locator('#cmdpalette-input').fill('테스트');
    await page.locator('#cmdpalette-list .cmd-palette-row').filter({ hasText: '본문에서' }).click();
    await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');
    await expect(q).toHaveValue('테스트');

    expect(pageErrors).toEqual([]);
  });

});

test.describe('stage strip (HW-8)', () => {
  // The first page load registers the service worker, and a request that the service worker sends does not go through page.route(). This test replaces responses after the first load, thus it blocks service workers.
  test.use({ serviceWorkers: 'block' });

  test('HW-8: the stage strip shows for the owner with counts from routes that exist and links to /syndication', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    await page.setViewportSize({ width: 1400, height: 900 });

    // An anonymous session has no strip.
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('anonymous');
    await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
    await expect(page.locator('#home-flow')).toBeHidden();

    // A route that fails gives no count: the stage keeps its link only.
    await page.route('**/api/federation/status', route => route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not_found"}' }));
    // The timeline route works in both modes; here it fails, so the unread count is that of the feeds.
    await page.route('**/api/federation/timeline?limit=1', route => route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not_found"}' }));
    await page.route('**/api/syndication/mediation', route => route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not_found"}' }));
    await page.route('**/api/federation/following?limit=1&state=accepted', route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ total: 3, limit: 1, items: [], next_max_id: null }) }));
    await page.route('**/api/feeds', route => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ feeds: [{ id: 1, unread: 4 }, { id: 2, unread: 1 }], folders: [], limit: 1000 }) }));
    // A login token of the seed database is for one login. This test has its own token.
    await authenticateWithCookie(page, 'e2e-flow-token-0123456789abcdef012', '/');
    await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
    const flow = page.locator('#home-flow');
    await expect(flow).toBeVisible();
    await expect(flow.locator('a.home-flow-stage')).toHaveCount(3);
    // FP4-5: each stage of the strip goes to its stage of /syndication.
    for (const stage of ['collect', 'ingest', 'mediate']) {
      await expect(page.locator('#home-flow-' + stage)).toHaveAttribute('href', '/syndication?stage=' + stage);
    }
    await expect(page.locator('#home-flow-collect-counts')).toHaveText('피드 2 · 안 읽음 5 · 팔로잉 3');
    const documents = await page.evaluate(() => fetch('stats').then(r => r.json()).then(d => d.documents));
    await expect(page.locator('#home-flow-ingest-counts')).toHaveText('문서 ' + documents + ' · 진행 중 0');
    await expect(page.locator('#home-flow-mediate-counts')).toHaveText('');
    expect(pageErrors).toEqual([]);
  });
});

test('the home button from the reader view goes to the home view without the graph view between them', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await waitForClaire(page);
  await page.locator('#centertab-documents').click();
  await page.locator('#doclist .docitem').first().click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  // Record each value of data-center-view from here.
  await page.evaluate(() => {
    window.__views = [];
    new MutationObserver(() => window.__views.push(document.body.dataset.centerView)).observe(document.body, { attributes: true, attributeFilter: ['data-center-view'] });
  });
  await page.locator('#centertab-home').click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'home');
  await expect(page.locator('#homewrap')).toBeVisible();
  await page.waitForTimeout(500);
  const views = await page.evaluate(() => window.__views);
  expect(views).not.toContain('graph');
  expect(views[views.length - 1]).toBe('home');
  expect(pageErrors).toEqual([]);
});

test('WebUI purge menu and command palette dry-run and purge a document for owner without losing session', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await authenticateWithCookie(page, 'e2e-purgedoc1-token-0123456789abc', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  // 1. Open doc-1 in reader (홈 has no list pane), then open hamburger menu and check retired #dedupbtn absence and #purgebtn visibility.
  await page.locator('#centertab-documents').click();
  await page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 1' }).first().click();
  await expect(page.locator('body')).toHaveAttribute('data-center-view', 'documents');
  await page.locator('#hamburger-btn').click();
  await expect(page.locator('#pop-hamburger-menu')).toBeVisible();
  await expect(page.locator('#dedupbtn')).toHaveCount(0);
  await expect(page.locator('#purgebtn')).toBeVisible();

  // 2. Click #purgebtn -> #modal-purge opens with #purgetarget pre-filled with doc-1.
  await page.locator('#purgebtn').click();
  const modal = page.locator('dialog#modal-purge');
  await expect(modal).toBeVisible();
  const targetInput = modal.locator('#purgetarget');
  await expect(targetInput).toHaveValue('doc-1');

  // 3. Dry-run with a non-matching target shows an error without expiring owner session.
  await targetInput.fill('no-such-doc-purge-test');
  await modal.locator('.claire-dialog-foot button').filter({ hasText: '영향 분석' }).click();
  await expect(modal.locator('#purgeresult')).toContainText('소각 처리 실패');
  expect(await page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');

  // 4. Dry-run on doc-purge-1 lists the target and shows the confirmation run button.
  await targetInput.fill('doc-purge-1');
  await modal.locator('.claire-dialog-foot button').filter({ hasText: '영향 분석' }).click();
  await expect(modal.locator('#purgeresult')).toContainText('소각 대상 테스트 문서');
  await expect(modal.locator('#purgeresult')).toContainText('doc-purge-1');

  // 5. Accept confirmation dialog, execute purge, verify completion and removal from backend.
  page.once('dialog', dialog => dialog.accept());
  await modal.locator('#purgeresult button').filter({ hasText: '소각 실행' }).click();
  await expect(modal.locator('#purgeresult')).toContainText('영구 소각 완료');
  const docsResp = await page.evaluate(() => {
    const base = document.querySelector('meta[name="claire-api-base"]')?.content || '/';
    return fetch(base + 'documents?id=doc-purge-1').then(r => r.json());
  });
  expect(docsResp.documents).toEqual([]);

  // 6. Close modal and open purge again via the command palette (Ctrl+K).
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await page.keyboard.press('Control+k');
  const palette = page.locator('#cmdpalette');
  await expect(palette).toBeVisible();
  await page.locator('#cmdpalette-input').fill('소각');
  const purgeCmd = page.locator('#cmdpalette-list .cmd-palette-row').filter({ hasText: '문서 소각' }).first();
  await expect(purgeCmd).toBeVisible();
  await purgeCmd.click();
  await expect(palette).toBeHidden();
  await expect(modal).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();

  expect(pageErrors).toEqual([]);
});

test('document list defaults to titles only, places hide below favorite within two-line height, and opens document text from context source rows', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });
  await authenticateWithCookie(page, 'e2e-doclisthide1-token-0123456789abc', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  await page.locator('#centertab-documents').click();
  await expect(page.locator('#docs')).toHaveAttribute('data-list', 'docs');

  // 1. Fresh session defaults to titles only (lc0).
  await expect(page.locator('#docs')).toHaveClass(/\blc0\b/);
  await expect(page.locator('#desclines')).toHaveValue('0');
  const firstWithSummary = page.locator('#doclist .docitem').filter({ has: page.locator('p') }).first();
  await expect(firstWithSummary.locator('p')).toBeHidden();
  await page.locator('#desclines').selectOption('3');
  await expect(page.locator('#docs')).toHaveClass(/\blc3\b/);
  await expect(firstWithSummary.locator('p')).toBeVisible();
  await page.locator('#desclines').selectOption('0');
  await expect(page.locator('#docs')).toHaveClass(/\blc0\b/);
  await expect(firstWithSummary.locator('p')).toBeHidden();

  // 2. Hide button sits directly below favorite button inside .docitem-rail within the two-line row height budget.
  const firstDoc = page.locator('#doclist .docitem').first();
  const pinBox = await firstDoc.locator('.docpin-btn').boundingBox();
  const hideBox = await firstDoc.locator('.dochide-btn').boundingBox();
  expect(pinBox).not.toBeNull();
  expect(hideBox).not.toBeNull();
  expect(hideBox.y).toBeGreaterThanOrEqual(pinBox.y + pinBox.height - 0.5);
  expect(Math.abs(hideBox.x - pinBox.x)).toBeLessThanOrEqual(2);

  const desktopMetrics = await page.locator('#doclist .docitem').evaluateAll(rows => rows.slice(0, 10).map(row => {
    const rail = row.querySelector('.docitem-rail');
    return { rowHeight: row.getBoundingClientRect().height, railHeight: rail ? rail.getBoundingClientRect().height : 0 };
  }));
  for (const m of desktopMetrics) {
    expect(m.rowHeight).toBeLessThanOrEqual(55);
    expect(m.railHeight).toBeLessThanOrEqual(37);
  }

  // Mobile viewport also preserves the two-line row height budget.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => openDocDrawer());
  await expect(page.locator('#doclist .docitem').first()).toBeVisible();
  const mobileMetrics = await page.locator('#doclist .docitem').evaluateAll(rows => rows.slice(0, 10).map(row => {
    const rail = row.querySelector('.docitem-rail');
    return { rowHeight: row.getBoundingClientRect().height, railHeight: rail ? rail.getBoundingClientRect().height : 0 };
  }));
  for (const m of mobileMetrics) {
    expect(m.rowHeight).toBeLessThanOrEqual(64);
    expect(m.railHeight).toBeLessThanOrEqual(42);
  }
  await page.evaluate(() => closeDocDrawer(false));
  await page.setViewportSize({ width: 1280, height: 800 });

  // 3. Clicking the list hide button hides the document and syncs the open Context panel checkbox; unhiding needs no confirm.
  const targetDoc = page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' }).first();
  await targetDoc.click();
  await expect(page.locator('#panelhidechk')).not.toBeChecked();

  page.once('dialog', dialog => dialog.accept());
  await targetDoc.locator('.dochide-btn').click();
  await expect(page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' })).toHaveCount(0);
  await expect(page.locator('#panelhidechk')).toBeChecked();

  await page.locator('#showhidden').click();
  const hiddenTarget = page.locator('#hiddenlist .docitem').filter({ hasText: '테스트 문서 2' }).first();
  await expect(hiddenTarget).toBeVisible();
  let unhideDialogCount = 0;
  const onDialog = dialog => { unhideDialogCount += 1; dialog.dismiss(); };
  page.on('dialog', onDialog);
  await hiddenTarget.locator('.dochide-btn').click();
  page.off('dialog', onDialog);
  expect(unhideDialogCount).toBe(0);
  await expect(page.locator('#doclist .docitem').filter({ hasText: '테스트 문서 2' })).toHaveCount(1);
  await expect(page.locator('#panelhidechk')).not.toBeChecked();

  // 4. Context panel source rows remove the 본문 열기 text button and show the 원문 열기 icon link in the header.
  await page.evaluate(() => selectEntity('ent-list-01'));
  const firstSrc = page.locator('#panel .srcrow').first();
  await firstSrc.locator('.srctitle').click();
  await expect(firstSrc.locator('.srcbody .srcopen')).toHaveCount(0);
  await expect(firstSrc.locator('.srcbody')).not.toContainText('본문 열기');
  await expect(firstSrc.locator('.srchead .srcurl')).toHaveAttribute('aria-label', '원문 열기');
  await expect(firstSrc.locator('.srchead .srcurl')).toHaveAttribute('target', '_blank');
  await expect(firstSrc.locator('.srchead .srcurl')).toHaveAttribute('href', 'https://example.com/page/1');
  await firstSrc.locator('.srcread').click();
  await expect(page.locator('#reader')).toContainText('페이징 자료 01의 본문입니다.');

  expect(pageErrors).toEqual([]);
});

test('5-lens switcher, frozen strength filter, Thought Trail URL restore and synthesize, and search emphasis without cl_', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  await page.locator('#centertab-entities').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  // 1. Legacy #lensbar/#strengthbar/#trailbar are retired; #entity-workspace tabs and collapsible #entws-filter-drawer replace them.
  await expect(page.locator('#lensbar')).toHaveCount(0);
  await expect(page.locator('#strengthbar')).toHaveCount(0);
  await expect(page.locator('#trailbar')).toHaveCount(0);

  for (const tab of ['detail', 'audit', 'paths', 'candidates']) {
    const tabBtn = page.locator(`#entws-tab-${tab}`);
    await expect(tabBtn).toBeVisible();
    await tabBtn.click();
    await expect(tabBtn).toHaveAttribute('aria-selected', 'true');
  }
  await page.locator('#entws-tab-detail').click();

  // Fused Option C dock controls: 별자리 전체 (atlas), 단위 요약 (meta), 윤곽선 (contours), 중심 연결 (focus)
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  await expect(page.locator('#dock-mapmodebar [data-dock-mapmode="atlas"]')).toHaveAttribute('aria-pressed', 'true');
  await page.locator('#dock-mapmodebar [data-dock-mapmode="meta"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug?.mapViewMode)).toBe('meta');
  await page.locator('#dock-mapmodebar [data-dock-mapmode="atlas"]').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug?.mapViewMode)).toBe('atlas');

  // Verify programmatic lens switcher still supports all 5 SceneSpec lenses (including discovery, replaced in UI by #entws-tab-candidates).
  for (const lens of ['map', 'focus', 'bridge', 'contradiction', 'discovery']) {
    await page.evaluate((l) => window.ClaireWorkspaceGraph.setLens(l), lens);
    await expect.poll(() => page.evaluate(() => window.claireDebug?.lens)).toBe(lens);
  }

  // Return to map lens -> open collapsible #entws-filter-drawer and verify frozen home coordinates across strength tiers
  await page.evaluate(() => window.ClaireWorkspaceGraph.setLens('map'));
  await expect.poll(() => page.evaluate(() => window.claireDebug?.lens)).toBe('map');
  await page.locator('#entws-filter-toggle').click();
  const filterDrawer = page.locator('#entws-filter-drawer');
  await expect(filterDrawer).toBeVisible();
  const strengthGroup = page.locator('#entws-strength-group');

  await strengthGroup.locator('[data-ws-strength="all"]').click();
  const sampleIds = await page.evaluate(() => window.claireDebug.visibleNodes().slice(0, 4).map(n => n.id));
  expect(sampleIds.length).toBeGreaterThanOrEqual(2);
  const homePosAll = await page.evaluate((ids) => window.claireDebug.positions(ids), sampleIds);

  for (const tier of ['balanced', 'core', 'all']) {
    await strengthGroup.locator(`[data-ws-strength="${tier}"]`).click();
    await expect(strengthGroup.locator(`[data-ws-strength="${tier}"]`)).toHaveAttribute('aria-pressed', 'true');
  }
  const homePosAfter = await page.evaluate((ids) => window.claireDebug.positions(ids), sampleIds);
  for (const id of sampleIds) {
    expect(Math.abs(homePosAll[id].x - homePosAfter[id].x)).toBeLessThan(1e-3);
    expect(Math.abs(homePosAll[id].y - homePosAfter[id].y)).toBeLessThan(1e-3);
  }

  // 2. Search emphasis works declaratively without injecting synthetic cl_ nodes
  const targetLabel = await page.evaluate((id) => window.claireDebug.model.byId.get(id)?.label || '', sampleIds[0]);
  await page.evaluate((q) => hl(q), targetLabel);
  const searchCheck = await page.evaluate(() => {
    const m = window.claireDebug.model;
    const sc = window.claireDebug.sceneSpec;
    return {
      hasClInModel: m.nodes.some(n => String(n.id).startsWith('cl_')),
      hasClInScene: sc.nodes.some(n => String(n.id).startsWith('cl_')),
      highlightCount: (window.claireDebug.highlight || []).length,
    };
  });
  expect(searchCheck.hasClInModel).toBe(false);
  expect(searchCheck.hasClInScene).toBe(false);
  expect(searchCheck.highlightCount).toBeGreaterThanOrEqual(1);
  await page.evaluate(() => hl(''));

  // 3. Thought Trail / Queue: add nodes via addToSelection (+), verify #dock-pane-selection items, and verify POST /synthesize payload carries ordered trail
  const trailPair = sampleIds.slice(0, 2);
  await page.evaluate((ids) => {
    ids.forEach(id => addToSelection(id));
  }, trailPair);
  await page.locator('#dock-tab-queue').click();
  const queuePane = page.locator('#dock-pane-selection');
  await expect(queuePane).toBeVisible();
  await expect(queuePane.locator('.dock-queue-item')).toHaveCount(2);
  expect(await page.evaluate(() => window.claireDebug.synth)).toEqual(trailPair);

  let synthPayload = null;
  await page.route('**/synthesize', async (route) => {
    synthPayload = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        answer: 'Trail synthesis OK',
        entities: trailPair,
        trail_ids: trailPair,
      }),
    });
  });
  await queuePane.locator('#dock-synth-btn').click();
  await expect.poll(() => synthPayload).not.toBeNull();
  expect(synthPayload.node_ids).toEqual(trailPair);
  expect(Array.isArray(synthPayload.trail) && synthPayload.trail.map(s => s.id)).toEqual(trailPair);
  await page.unroute('**/synthesize');

  // 4. Thought Trail ?trail= URL restore
  const trailUrl = `/entities?dock=open&dockView=queue&trail=${encodeURIComponent(trailPair.join(','))}`;
  await page.goto(trailUrl, { waitUntil: 'domcontentloaded' });
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
  await expect.poll(() => page.evaluate(() => window.claireDebug?.synth)).toEqual(trailPair);
  await page.locator('#dock-tab-queue').click();
  await expect(page.locator('#dock-pane-selection .dock-queue-item')).toHaveCount(2);

  expect(pageErrors).toEqual([]);
});

test('map mode bar toggles collapsed unit_supernode meta-graph, local unit expansion, and collapseAllUnits', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.setViewportSize({ width: 1400, height: 900 });

  // Deterministic 3-unit 36-node fixture so this test never depends on shared DB mutation order.
  const fixtureNodes = [];
  const fixtureEdges = [];
  const types = ['Concept', 'Tool', 'Org'];
  const unitAnchors = [];
  for (let u = 0; u < 3; u++) {
    const members = [];
    for (let k = 0; k < 12; k++) {
      const id = `mm_u${u}_n${k}`;
      members.push(id);
      fixtureNodes.push({
        id,
        label: `Unit${u + 1} Item${k}`,
        group: types[(u + k) % types.length],
        sources: [`mm_doc_${u}`, `mm_doc_${u}_b`],
      });
    }
    unitAnchors.push(members[0]);
    for (let k = 1; k < members.length; k++) {
      fixtureEdges.push({
        id: `mm_es_${u}_${k}`,
        from: members[0],
        to: members[k],
        label: 'contains',
        sources: [`mm_doc_${u}`, `mm_doc_${u}_b`],
      });
      if (k >= 2) {
        fixtureEdges.push({
          id: `mm_er_${u}_${k}`,
          from: members[k - 1],
          to: members[k],
          label: 'relates_to',
          sources: [`mm_doc_${u}`],
        });
      }
    }
  }
  for (let a = 0; a < unitAnchors.length; a++) {
    for (let b = a + 1; b < unitAnchors.length; b++) {
      fixtureEdges.push({
        id: `mm_br_${a}_${b}`,
        from: unitAnchors[a],
        to: unitAnchors[b],
        label: 'bridges',
        sources: [`mm_doc_${a}`, `mm_doc_${b}`],
      });
    }
  }

  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph\/intelligence(?:\?.*)?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ status: 'unavailable' }),
    });
  });
  await page.route(/\/api\/v1\/kbs\/[^/]+\/graph(?:\?.*)?$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        nodes: fixtureNodes,
        edges: fixtureEdges,
        stats: { max_degree: 13 },
      }),
    });
  });

  await waitForClaire(page);

  await page.locator('#centertab-entities').click();
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);

  const macroUnits = await page.evaluate(() => (window.claireDebug.units || []).filter(u => u.isMacro).map(u => ({ id: u.id, size: u.size })));
  expect(macroUnits.length).toBeGreaterThanOrEqual(3);

  // 1. #dock-mapmodebar replaces legacy #mapmodebar with 별자리 전체 (atlas) / 단위 요약 (meta) + 윤곽선 toggle
  await expect(page.locator('#mapmodebar')).toHaveCount(0);
  await expect(page.locator('#strengthbar')).toHaveCount(0);
  const dock = page.locator('#entity-dock');
  if ((await dock.getAttribute('aria-hidden')) === 'true') {
    await page.locator('#toggle-entity-dock-btn').click();
  }
  const mapModeBar = page.locator('#dock-mapmodebar');
  await expect(mapModeBar).toBeVisible();
  const metaBtn = mapModeBar.locator('[data-dock-mapmode="meta"]');
  const atlasBtn = mapModeBar.locator('[data-dock-mapmode="atlas"]');
  await expect(metaBtn).toBeVisible();
  await expect(atlasBtn).toBeVisible();

  const atlasVisibleCount = await page.evaluate(() => window.claireDebug.visibleNodes().length);

  // 2. Switch to 단위 요약 (meta) -> emits unit_supernode contours and reduces visible nodes
  await metaBtn.click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('meta');
  await expect(metaBtn).toHaveAttribute('aria-pressed', 'true');

  const metaSnapshot = await page.evaluate(() => {
    const supers = (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_supernode');
    return {
      superContourCount: supers.length,
      hasMstEdges: supers.every(c => Array.isArray(c.badge?.previewEdges) && c.badge.previewEdges.length === (c.badge.previewDots?.length || 1) - 1),
      visibleCount: window.claireDebug.visibleNodes().length,
      expandedCount: (window.claireDebug.expandedUnitIds || []).length,
    };
  });
  expect(metaSnapshot.superContourCount).toBe(macroUnits.length);
  expect(metaSnapshot.hasMstEdges).toBe(true);
  expect(metaSnapshot.visibleCount).toBeLessThan(atlasVisibleCount);
  expect(metaSnapshot.expandedCount).toBe(0);

  // 3. In-place local expansion reveals one unit's members
  const targetUnit = macroUnits[0];
  await page.evaluate((uid) => window.ClaireWorkspaceGraph.expandUnitLocal(uid), targetUnit.id);
  await expect.poll(() => page.evaluate(() => window.claireDebug.expandedUnitIds)).toContain(targetUnit.id);

  const expandedSnapshot = await page.evaluate(() => ({
    superContourCount: (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_supernode').length,
    visibleCount: window.claireDebug.visibleNodes().length,
  }));
  expect(expandedSnapshot.superContourCount).toBe(macroUnits.length - 1);
  expect(expandedSnapshot.visibleCount).toBeGreaterThan(metaSnapshot.visibleCount);

  // 4. collapseAllUnits collapses back to full supernode overview
  await page.evaluate(() => window.ClaireWorkspaceGraph.collapseAllUnits());
  await expect.poll(() => page.evaluate(() => (window.claireDebug.expandedUnitIds || []).length)).toBe(0);
  await expect.poll(() => page.evaluate(() => (window.claireDebug.sceneSpec?.contours || []).filter(c => c.kind === 'unit_supernode').length)).toBe(macroUnits.length);

  // 5. Switch back to 별자리 전체 (atlas) and restore all visible nodes
  await atlasBtn.click();
  await expect.poll(() => page.evaluate(() => window.claireDebug.mapViewMode)).toBe('atlas');
  await expect(atlasBtn).toHaveAttribute('aria-pressed', 'true');
  const restoredCount = await page.evaluate(() => window.claireDebug.visibleNodes().length);
  expect(restoredCount).toBe(atlasVisibleCount);

  expect(pageErrors).toEqual([]);
});
