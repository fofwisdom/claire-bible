// Publication and cross-theme dispatch in the knowledge base view of /syndication (owner change list of 2026-12-01).
// - The reader has no "collected source text" view: that view was made by an agent and is sealed.
// - "Publish" (ActivityPub, a public object that also goes to the followers) and "Send to another theme" are two functions. Publish opens the publish view in place of the document list, with no dialog (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1); dispatch has its dialog.
// - Stage 2 lists all documents with no "ingested" badge on each row; a published document has the badge "published".
// - Stage 2 merges ingestion and publication: its left tree has a "published" stream filter (with ?stage=publish backward compatibility), while Stage 3 is the Mediation Hub.
// - The two-panel layout keeps the header, the actions, and the text of the reader in one column.
// The federation routes are answered by this file (the server of this test directory is in single mode).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

const NOW = Math.floor(Date.now() / 1000);
const STATUS = { handle: '@owner@claire.example', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 3, servers: 2, claire_servers: 1 }, pending_tasks: 0 };
const PREVIEW = {
  name: 'Rendition Title of the Document',
  summary: 'The abstract of the document.',
  text: 'The abstract of the document.',
  url: 'https://claire.example/silvercord/tokenabc',
  card: { title: 'Card Title', description: 'Card description.', image: '/icon?p=android-chrome-512x512.png', large: false },
  renditions: ['standard', 'concise'],
  published: false,
  object_id: null
};

function json(route, body, status) {
  return route.fulfill({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });
}

async function mockFederation(page, published, publishRequests, publishStatus, withdrawRequests, previewOverrides) {
  await page.route('**/api/federation/status', route => json(route, STATUS));
  // A document of the published list gets the preview of a published object.
  await page.route('**/api/federation/publish-preview?**', route => {
    const id = new URL(route.request().url()).searchParams.get('document_id');
    const item = published.items.find(x => x.document_id === id);
    const base = Object.assign({}, PREVIEW, (previewOverrides && previewOverrides[id]) || {});
    return json(route, item ? Object.assign({}, base, { published: true, object_id: item.id }) : base);
  });
  // A withdraw (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) is an edit: the object stays on the server, the task is an update, and the lists of published documents do not have the object.
  await page.route('**/api/federation/withdraw', route => {
    const body = route.request().postDataJSON();
    if (withdrawRequests) withdrawRequests.push(body);
    published.items = published.items.filter(x => x.id !== body.object_id);
    return json(route, { withdrawn: true, object_id: body.object_id, task: { id: 2, kind: 'update' } }, 202);
  });
  await page.route('**/api/federation/timeline?**', route => json(route, { items: [], next_max_id: null, counts: { total: 0, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: published.items.length } }));
  await page.route('**/api/federation/objects?**', route => json(route, { total: published.items.length, items: published.items, next_max_id: null }));
  await page.route('**/api/federation/objects/*/opinions', route => json(route, { queued: false }, 202));
  await page.route('**/api/federation/publish', route => {
    publishRequests.push(route.request().postDataJSON());
    if (publishStatus && publishStatus.fail) return json(route, { error: 'theme_not_public' }, 409);
    return json(route, { object: { id: '951', url: 'https://claire.example/ap/objects/951', published_at: NOW, updated_at: NOW }, task: { id: 1, kind: 'create' }, created: true }, 202);
  });
  await page.route('**/api/syndication/mediation', route => json(route, { contributions: [], bridges: [], counts: { total: 0, contributions: 0, bridges: 0 }, routable_kbs: [] }));
}

test.describe('publication and cross-theme dispatch of /syndication', () => {
  test.use({ serviceWorkers: 'block' });

  test('the reader has separate publish and dispatch functions, no source text view, and stage 2 published stream lists only published documents', async ({ page }) => {
    const errors = watchErrors(page);
    const published = { items: [] };
    const publishRequests = [];
    const withdrawRequests = [];
    await page.setViewportSize({ width: 1500, height: 900 });
    await mockFederation(page, published, publishRequests, null, withdrawRequests);
    await authenticateOwner(page, 'syndpub001');

    await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('#headlines-container [data-row-id]');
    await expect(rows.first()).toBeVisible();
    // The second document of the list is published.
    const key = await page.evaluate(() => {
      const theme = window.ClaireSyndication.curTheme();
      const ids = [...document.querySelectorAll('#headlines-container [data-row-id]')].map(el => el.getAttribute('data-row-id'));
      return { kb_id: theme.id, first: ids[0], second: ids[1], themes: Object.keys(window.ClaireSyndication.themes).length };
    });
    expect(key.themes).toBeGreaterThan(1);
    published.items = [{ id: '950', kb_id: key.kb_id, document_id: key.second, published_at: NOW, updated_at: NOW, likes: 0, announces: 0, quotes: 0, opinions: 0, renditions: [] }];
    await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
    await expect(rows.first()).toBeVisible();

    // Each row of stage 2 is an ingested document: no row has the badge "ingested". Only the published document has the badge "published".
    await expect(page.locator('#headlines-container .tt-flat-row .tt-link-dot.linked')).toHaveCount(0);
    // The badge is an icon only: no text, and the name for assistive technology.
    const badge = page.locator(`#headlines-container [data-row-id="${key.second}"] [data-published-badge]`);
    await expect(badge).toHaveText('');
    await expect(badge).toHaveAttribute('aria-label', '발행됨');
    await expect(badge.locator('svg')).toHaveCount(1);
    await expect(page.locator('#headlines-container [data-published-badge]')).toHaveCount(1);
    // The quick dispatch button of a row has the icon of a theme folder, not the broadcast icon of feeds.
    // The markup of the icon as the browser writes it back (a parsed <path/> becomes <path></path>).
    const folderArrow = await page.evaluate(() => { const box = document.createElement('div'); box.innerHTML = window.ClaireIcons.svg('folder-arrow'); return box.innerHTML; });
    expect(await page.locator(`#headlines-container [data-row-id="${key.first}"] [data-quick-dispatch] svg`).evaluate(el => el.outerHTML)).toBe(folderArrow);

    // The reader shows the ingested text only. It has no switch to a "collected source text".
    await page.locator(`#headlines-container [data-row-id="${key.first}"] [data-click-row]`).click();
    const reader = page.locator('#reader-content');
    await expect(reader.locator(`[data-reader-for="${key.first}"]`)).toBeVisible();
    await expect(page.locator('[data-switch-body], [data-target-tab]')).toHaveCount(0);
    await expect(reader).not.toContainText('수집 원문');
    await expect(page.locator('#activity-ticker')).not.toContainText('v(');

    // Two actions with two names: publish to the followers, and send to another theme.
    await expect(reader.locator('[data-open-publish]')).toHaveText(/^\s*발행\s*$/);
    await expect(reader.locator('[data-open-publish]')).toBeEnabled();
    await expect(reader.locator('[data-open-dispatch]')).toHaveText(/다른 테마로 적재 전달/);
    expect(await reader.locator('[data-open-dispatch] svg').evaluate(el => el.outerHTML)).toBe(folderArrow);

    // The dispatch dialog has only the themes other than the current theme and no publish control.
    await reader.locator('[data-open-dispatch]').click();
    const dispatchDialog = page.locator('#modal-dispatch');
    await expect(dispatchDialog).toBeVisible();
    const targets = await dispatchDialog.locator('#dispatch-target-theme option').evaluateAll(opts => opts.map(o => o.value));
    expect(targets.length).toBe(key.themes - 1);
    expect(targets).not.toContain(String(key.kb_id));
    await expect(dispatchDialog.locator('[data-publish-handle], #btn-confirm-publish, #publish-renditions')).toHaveCount(0);
    await dispatchDialog.locator('#btn-cancel-dispatch').click();
    await expect(dispatchDialog).toBeHidden();

    // Publish opens the publish view in place of the document list, not a dialog. Its text has no protocol words for the user.
    await reader.locator('[data-open-publish]').click();
    const view = page.locator('#headlines-container [data-publish-view]');
    await expect(view).toBeVisible();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    await expect(rows).toHaveCount(0);
    await expect(view.locator('#synd-pv-title')).toHaveText(/^\s*발행\s*$/);
    await expect(view.locator('[data-publish-handle]')).toHaveText('@owner@claire.example');
    await expect(view).not.toContainText('액터');
    await expect(view).not.toContainText('Article');
    // The publication is public, not only for the followers.
    await expect(view).toContainText('누구나');
    await expect(view).not.toContainText('팔로워에게 발행');
    await view.locator('#btn-confirm-publish').click();
    await expect(view).toBeHidden();
    await expect(rows.first()).toBeVisible();
    expect(publishRequests).toEqual([{ kb: expect.any(String), document_id: key.first }]);

    // The key "p" opens the publish view of the selected document, and Escape closes it.
    await page.keyboard.press('p');
    await expect(view).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(view).toBeHidden();

    // The context menu has the two functions as two commands.
    await page.locator(`#headlines-container [data-row-id="${key.first}"]`).click({ button: 'right' });
    const menu = page.locator('#pop-doc-context');
    await expect(menu.locator('[data-art-cmd="publish"]')).toHaveText('발행…');
    await expect(menu.locator('[data-art-cmd="dispatch"]')).toHaveText('다른 테마로 적재 전달…');
    await page.keyboard.press('Escape');

    // Stage 2 published stream lists only the published documents, with published count shown in the Stage 2 badge.
    await page.locator('[data-tree-kind="virtual"][data-tree-val="published"]').click();
    await expect(rows).toHaveCount(1);
    await expect(page.locator(`#headlines-container [data-row-id="${key.second}"]`)).toBeVisible();
    await expect(page.locator('#headlines-container [data-published-badge]')).toHaveCount(0);
    await expect(page.locator('#pub-filter, [data-pub-filter]')).toHaveCount(0);
    await expect(page.locator('#stage-ingest-counts')).toContainText('발행됨 1');
    // A published document has no manual update. Its control is the withdraw: the view shows the post as it is now, the automatic update, and what a withdraw does (an edit to a masked post, not a deletion).
    const withdrawOpen = reader.locator(`[data-reader-for="${key.second}"] [data-open-publish]`);
    await expect(withdrawOpen).toHaveText(/^\s*발행 취소\s*$/);
    await page.locator(`#headlines-container [data-row-id="${key.second}"]`).click({ button: 'right' });
    await expect(menu.locator('[data-art-cmd="publish"]')).toHaveText('발행 취소…');
    await page.keyboard.press('Escape');
    await withdrawOpen.click();
    const withdrawView = page.locator(`#headlines-container [data-publish-view="${key.second}"][data-publish-mode="withdraw"]`);
    await expect(withdrawView).toBeVisible();
    await expect(withdrawView.locator('#synd-pv-title')).toHaveText(/^\s*발행 취소\s*$/);
    await expect(withdrawView.locator('#btn-confirm-publish')).toHaveCount(0);
    await expect(withdrawView).toContainText('자동으로 갱신');
    await expect(withdrawView).toContainText('발행 취소: 받은 서버의 글이 「발행을 취소했습니다」와 가림 표시로 바뀝니다. 삭제가 아니므로 글에 달린 의견·좋아요·부스트는 그대로 남습니다.');
    await expect(withdrawView).toContainText('문서와 공개 주소는 그대로 남습니다. 다시 발행하면 같은 글이 원래 내용으로 돌아옵니다.');
    await expect(withdrawView.locator('#btn-cancel-publish')).toHaveText('닫기');
    await withdrawView.locator('#btn-confirm-withdraw').click();
    await expect(withdrawView).toBeHidden();
    expect(withdrawRequests).toEqual([{ object_id: '950' }]);
    // Published stream has no published document now.
    await expect(page.locator('#headlines-container [data-publish-empty]')).toBeVisible();
    await expect(page.locator('#stage-ingest-counts')).not.toContainText('발행됨 1');
    // Returning to all documents in stage 2 shows the withdrawn document as not published: its control is "발행" again.
    await page.locator('[data-tree-kind="virtual"][data-tree-val="all"]').click();
    await page.locator(`#headlines-container [data-row-id="${key.second}"] [data-click-row]`).click();
    await expect(reader.locator(`[data-reader-for="${key.second}"] [data-open-publish]`)).toHaveText(/^\s*발행\s*$/);
    await expect(page.locator(`#headlines-container [data-row-id="${key.second}"] [data-published-badge]`)).toHaveCount(0);

    expect(errors).toEqual([]);
  });

  test('stage 2 published stream empty state leads to all documents, and two-panel reader keeps one column', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1600, height: 900 });
    await mockFederation(page, { items: [] }, []);
    await authenticateOwner(page, 'syndpub002');

    await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('[data-stage-btn="ingest"]')).toHaveAttribute('aria-current', 'page');
    await expect(page.locator('#panel-kb')).toBeVisible();
    await page.locator('[data-tree-kind="virtual"][data-tree-val="published"]').click();
    const empty = page.locator('#headlines-container [data-publish-empty]');
    await expect(empty).toContainText('아직 발행한 문서가 없습니다');
    await empty.locator('[data-goto-stage="ingest"]').click();
    await expect(page).toHaveURL(/\/syndication\?stage=ingest$/);
    await expect(page.locator('#headlines-container [data-row-id]').first()).toBeVisible();

    await page.locator('#btn-toggle-layout').click();
    await expect(page.locator('body')).toHaveAttribute('data-layout', 'two-panel');
    const card = page.locator('#reader-content .tt-article-card');
    await expect(card).toBeVisible();
    const box = await page.evaluate(() => {
      const r = (sel) => document.querySelector(sel).getBoundingClientRect();
      const pane = r('#pane-reader');
      const cardBox = r('#reader-content .tt-article-card');
      const header = r('#reader-content .tt-art-header');
      const actions = r('#reader-content .tt-view-switcher');
      const body = r('#reader-content .tt-reader-body');
      return { pane: { left: pane.left, right: pane.right }, card: { left: cardBox.left, right: cardBox.right, width: cardBox.width }, header: { left: header.left, right: header.right }, actions: { left: actions.left, right: actions.right }, body: { left: body.left, right: body.right } };
    });
    // The card is a centered column of reading width in the wide pane.
    expect(box.card.width).toBeLessThanOrEqual(920);
    expect(Math.abs((box.card.left - box.pane.left) - (box.pane.right - box.card.right))).toBeLessThan(24);
    // The header, the action bar, and the text have the same edges.
    for (const part of [box.actions, box.body]) {
      expect(Math.abs(part.left - box.header.left)).toBeLessThan(2);
      expect(Math.abs(part.right - box.header.right)).toBeLessThan(2);
    }

    expect(errors).toEqual([]);
  });

  test('the publish view shows the recipients, three previews with the rendition title, and closes with Escape, back, and a failed publish stays', async ({ page }) => {
    const errors = watchErrors(page);
    const publishRequests = [];
    const publishStatus = { fail: false };
    await page.setViewportSize({ width: 1500, height: 900 });
    await mockFederation(page, { items: [] }, publishRequests, publishStatus);
    await authenticateOwner(page, 'syndpub003');

    await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('#headlines-container [data-row-id]');
    await expect(rows.nth(2)).toBeVisible();
    const third = await rows.nth(2).getAttribute('data-row-id');
    await page.locator(`#headlines-container [data-row-id="${third}"] [data-click-row]`).click();
    await page.locator('#headlines-container').evaluate(el => { el.scrollTop = 40; });
    await page.locator('#reader-content [data-open-publish]').click();
    const view = page.locator(`#headlines-container [data-publish-view="${third}"]`);
    await expect(view).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`publish=${third}`));
    await expect(page.locator('#synd-pv-title')).toBeFocused();
    // The reader keeps the same document in the three-panel layout.
    await expect(page.locator(`#reader-content [data-reader-for="${third}"]`)).toBeVisible();

    // Recipients and renditions.
    await expect(view.locator('[data-publish-recipients]')).toHaveText('팔로워 3명 · 서버 2곳 (그 가운데 클레어바이블 서버 1곳)');
    await expect(view.locator('#publish-renditions [data-publish-rendition]')).toHaveCount(2);

    // Three tabs with counts. The first line of each preview is the rendition title.
    const tabs = view.locator('[role="tab"]');
    await expect(tabs).toHaveText([/Mastodon 등\s*서버 1곳/, /클레어바이블 서버\s*서버 1곳/, /공개 주소\s*누구나/]);
    const pane = view.locator('[role="tabpanel"]');
    await expect(pane.locator('[data-preview-post="other"] [data-preview-name]')).toHaveText(PREVIEW.name);
    await expect(pane.locator('[data-preview-summary]')).toHaveText(PREVIEW.summary);
    await expect(pane).toContainText('Card description.');
    await tabs.first().focus();
    await page.keyboard.press('ArrowRight');
    await expect(view.locator('#synd-pv-tab-claire')).toBeFocused();
    await expect(view.locator('#synd-pv-tab-claire')).toHaveAttribute('aria-selected', 'true');
    await expect(pane.locator('[data-preview-post="claire"] [data-preview-name]')).toHaveText(PREVIEW.name);
    await page.keyboard.press('ArrowRight');
    await expect(pane.locator('[data-preview-post="public"]')).toContainText(PREVIEW.url);
    await expect(pane).toContainText('로그인 없이 누구나 본문까지');
    await expect(view.locator('.synd-pv-notice li')).toHaveCount(3);

    // Escape closes the view: the list, the selected row, and the scroll position come back.
    await page.keyboard.press('Escape');
    await expect(view).toBeHidden();
    await expect(page).not.toHaveURL(/publish=/);
    await expect(page.locator(`#headlines-container [data-row-id="${third}"]`)).toHaveClass(/is-selected/);
    expect(await page.locator('#headlines-container').evaluate(el => el.scrollTop)).toBe(await page.locator('#headlines-container').evaluate(el => Math.min(40, el.scrollHeight - el.clientHeight)));

    // The browser back button closes the view, and forward opens it again.
    await page.locator('#reader-content [data-open-publish]').click();
    await expect(view).toBeVisible();
    await page.goBack();
    await expect(view).toBeHidden();
    await page.goForward();
    await expect(view).toBeVisible();

    // A reload with the parameter opens the view again.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator(`#headlines-container [data-publish-view="${third}"]`)).toBeVisible();

    // A failed publish stays in the view with the error.
    publishStatus.fail = true;
    await page.locator('#btn-confirm-publish').click();
    await expect(page.locator('#publish-msg')).toContainText('theme_not_public');
    await expect(page.locator(`#headlines-container [data-publish-view="${third}"]`)).toBeVisible();
    await expect(page.locator('#btn-confirm-publish')).toBeEnabled();

    // The two-panel layout: the view takes the stream column and the reader is hidden while it is open.
    await page.locator('#btn-toggle-layout').click();
    await expect(page.locator('body')).toHaveAttribute('data-layout', 'two-panel');
    await expect(page.locator('#pane-reader')).toBeHidden();
    await page.locator('[data-close-publish]').first().click();
    await expect(page.locator('#pane-reader')).toBeVisible();
    await page.locator('#btn-toggle-layout').click();

    expect(publishRequests.length).toBe(1);
    expect(errors).toEqual([]);
  });

  test('the default Mastodon publish preview tab shows the 500-character cut caption only when the preview summary ends with an ellipsis', async ({ page }) => {
    const errors = watchErrors(page);
    const previewOverrides = {};
    const cutCaption = '초록이 500자를 넘어 낱말 끝에서 잘리고 「…」가 붙습니다.';
    const cutSummary = `${'이 문서는 지식베이스 발행 미리보기에서 500자를 넘는 초록이 낱말 끝에서 잘릴 때 안내 문구가 표시되는지 확인하기 위한 예시 초록입니다. '.repeat(6).slice(0, 499).trimEnd()}…`;
    await page.setViewportSize({ width: 1500, height: 900 });
    await mockFederation(page, { items: [] }, [], null, null, previewOverrides);
    await authenticateOwner(page, 'syndpub003');

    await page.goto('/syndication?stage=ingest', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('#headlines-container [data-row-id]');
    await expect(rows.nth(1)).toBeVisible();
    const first = await rows.nth(0).getAttribute('data-row-id');
    const second = await rows.nth(1).getAttribute('data-row-id');
    previewOverrides[second] = { summary: cutSummary, text: cutSummary };

    // A document whose abstract is within 500 characters does not render the cut caption on the default Mastodon tab.
    await page.locator(`#headlines-container [data-row-id="${first}"] [data-click-row]`).click();
    await page.locator('#reader-content [data-open-publish]').click();
    const firstView = page.locator(`#headlines-container [data-publish-view="${first}"]`);
    const firstPane = firstView.locator('[role="tabpanel"]');
    await expect(firstView.locator('#synd-pv-tab-other')).toHaveAttribute('aria-selected', 'true');
    await expect(firstPane.locator('[data-preview-post="other"]')).toBeVisible();
    await expect(firstPane.locator('[data-preview-cut]')).toHaveCount(0);
    await expect(firstPane).not.toContainText(cutCaption);
    await firstView.locator('#synd-pv-tab-claire').click();
    await expect(firstPane.locator('[data-preview-post="claire"]')).toBeVisible();
    await expect(firstPane.locator('[data-preview-cut]')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(firstView).toBeHidden();

    // A document whose preview summary ends with an ellipsis shows the cut caption on the default Mastodon tab and the Claire server tab.
    await page.locator(`#headlines-container [data-row-id="${second}"] [data-click-row]`).click();
    await page.locator('#reader-content [data-open-publish]').click();
    const secondView = page.locator(`#headlines-container [data-publish-view="${second}"]`);
    const secondPane = secondView.locator('[role="tabpanel"]');
    await expect(secondView.locator('#synd-pv-tab-other')).toHaveAttribute('aria-selected', 'true');
    await expect(secondPane.locator('[data-preview-post="other"]')).toBeVisible();
    await expect(secondPane.locator('[data-preview-summary]')).toHaveText(cutSummary);
    await expect(secondPane.locator('[data-preview-cut]')).toBeVisible();
    await expect(secondPane.locator('[data-preview-cut]')).toHaveText(cutCaption);
    await secondView.locator('#synd-pv-tab-claire').click();
    await expect(secondPane.locator('[data-preview-post="claire"]')).toBeVisible();
    await expect(secondPane.locator('[data-preview-cut]')).toHaveText(cutCaption);
    await secondView.locator('#synd-pv-tab-public').click();
    await expect(secondPane.locator('[data-preview-post="public"]')).toBeVisible();
    await expect(secondPane.locator('[data-preview-cut]')).toHaveCount(0);

    expect(errors).toEqual([]);
  });
});
