// Publication and cross-theme dispatch in the knowledge base view of /syndication (owner change list of 2026-12-01).
// - The reader has no "collected source text" view: that view was made by an agent and is sealed.
// - "Publish publicly" (ActivityPub, a public object that also goes to the followers) and "Send to another theme" are two functions with two dialogs.
// - Stage 2 lists all documents with no "ingested" badge on each row; a published document has the badge "published".
// - Stage 3 lists only the published documents and has no filter.
// - The two-panel layout keeps the header, the actions, and the text of the reader in one column.
// The federation routes are answered by this file (the server of this test directory is in single mode).
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

const NOW = Math.floor(Date.now() / 1000);
const STATUS = { handle: '@owner@claire.example', actor_id: 'https://claire.example/ap/actors/1', is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 };

function json(route, body, status) {
  return route.fulfill({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });
}

async function mockFederation(page, published, publishRequests) {
  await page.route('**/api/federation/status', route => json(route, STATUS));
  await page.route('**/api/federation/timeline?**', route => json(route, { items: [], next_max_id: null, counts: { total: 0, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: published.items.length } }));
  await page.route('**/api/federation/objects?**', route => json(route, { total: published.items.length, items: published.items, next_max_id: null }));
  await page.route('**/api/federation/objects/*/opinions', route => json(route, { queued: false }, 202));
  await page.route('**/api/federation/publish', route => {
    publishRequests.push(route.request().postDataJSON());
    return json(route, { object: { id: '951', url: 'https://claire.example/ap/objects/951', published_at: NOW, updated_at: NOW }, task: { id: 1, kind: 'create' }, created: true }, 202);
  });
}

test.describe('publication and cross-theme dispatch of /syndication', () => {
  test.use({ serviceWorkers: 'block' });

  test('the reader has separate publish and dispatch functions, no source text view, and stage 3 lists only published documents', async ({ page }) => {
    const errors = watchErrors(page);
    const published = { items: [] };
    const publishRequests = [];
    await page.setViewportSize({ width: 1500, height: 900 });
    await mockFederation(page, published, publishRequests);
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
    await expect(page.locator(`#headlines-container [data-row-id="${key.second}"] [data-published-badge]`)).toHaveText('발행됨');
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
    await expect(reader.locator('[data-open-publish]')).toHaveText(/공개 발행/);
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

    // The publish dialog is its own dialog. Its text has no protocol words for the user.
    await reader.locator('[data-open-publish]').click();
    const publishDialog = page.locator('#modal-publish');
    await expect(publishDialog).toBeVisible();
    await expect(page.locator('#modal-dispatch')).toBeHidden();
    await expect(publishDialog.locator('#modal-publish-title')).toHaveText(/공개 발행/);
    await expect(publishDialog.locator('[data-publish-handle]')).toHaveText('@owner@claire.example');
    await expect(publishDialog).not.toContainText('액터');
    await expect(publishDialog).not.toContainText('Article');
    // The publication is public, not only for the followers.
    await expect(publishDialog).toContainText('누구나 볼 수 있고');
    await expect(publishDialog).not.toContainText('팔로워에게 발행');
    await publishDialog.locator('#btn-confirm-publish').click();
    await expect(publishDialog).toBeHidden();
    expect(publishRequests).toEqual([{ kb: expect.any(String), document_id: key.first }]);

    // The key "p" opens the publish dialog of the selected document.
    await page.keyboard.press('p');
    await expect(publishDialog).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(publishDialog).toBeHidden();

    // The context menu has the two functions as two commands.
    await page.locator(`#headlines-container [data-row-id="${key.first}"]`).click({ button: 'right' });
    const menu = page.locator('#pop-doc-context');
    await expect(menu.locator('[data-art-cmd="publish"]')).toHaveText('공개 발행…');
    await expect(menu.locator('[data-art-cmd="dispatch"]')).toHaveText('다른 테마로 적재 전달…');
    await page.keyboard.press('Escape');

    // Stage 3 lists only the published documents, with no filter and no "not published" count.
    await page.locator('[data-stage-btn="publish"]').click();
    await expect(rows).toHaveCount(1);
    await expect(page.locator(`#headlines-container [data-row-id="${key.second}"]`)).toBeVisible();
    await expect(page.locator('#headlines-container [data-published-badge]')).toHaveCount(0);
    await expect(page.locator('#pub-filter, [data-pub-filter]')).toHaveCount(0);
    await expect(page.locator('#stage-publish-counts')).toHaveText('발행됨 1');
    await expect(reader.locator(`[data-reader-for="${key.second}"] [data-open-publish]`)).toHaveText(/발행 갱신/);

    expect(errors).toEqual([]);
  });

  test('stage 3 with no published document leads to stage 2, and the two-panel reader keeps one column', async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width: 1600, height: 900 });
    await mockFederation(page, { items: [] }, []);
    await authenticateOwner(page, 'syndpub002');

    await page.goto('/syndication?stage=publish', { waitUntil: 'domcontentloaded' });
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
});
