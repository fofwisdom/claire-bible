const { test, expect } = require('@playwright/test');
const { authenticateOwner } = require('./support/console_pages');

// The name and the description of a personal knowledge base are interface text in the language of the page, and no request changes them (owner decisions 2026-12-04 and 2026-12-05, claire.db v69).

async function patchPersonalKb(page, body) {
  return page.evaluate(async (payload) => {
    const r = await fetch('/@e2eadmin/', { method: 'PATCH', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(payload) });
    return { status: r.status, body: await r.json().catch(() => null) };
  }, body);
}

test.describe('an English browser', () => {
  test.use({ locale: 'en-US' });

  test('the workspace names the personal knowledge base in English, and a change of its name or description is refused', async ({ page }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await authenticateOwner(page, 'kbname0001');
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');
    await expect(page.locator('#centerhead')).toContainText('Default knowledge base');
    await expect(page.locator('#centerhead')).not.toContainText('기본 지식베이스');

    // The settings request of the personal knowledge base refuses a name; another setting of the same request path still works.
    expect(await patchPersonalKb(page, { label: 'My own notes' })).toEqual({ status: 400, body: { error: 'kb_shared_only' } });
    expect(await patchPersonalKb(page, { description: 'Notes of the E2E owner' })).toEqual({ status: 400, body: { error: 'kb_shared_only' } });
    const changed = await patchPersonalKb(page, { presentation_enabled: false });
    expect(changed.status).toBe(200);
    expect(changed.body.knowledge_base.label).toBe('Default knowledge base');
    expect(changed.body.knowledge_base.description).toBe('General collected material and base knowledge');

    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator('#centerhead')).toContainText('Default knowledge base');
    await expect(page.locator('#centerhead')).not.toContainText('My own notes');
  });
});

test.describe('a Korean browser', () => {
  test.use({ locale: 'ko-KR' });

  test('the workspace names the same personal knowledge base in Korean', async ({ page }) => {
    await page.setViewportSize({ width: 1360, height: 860 });
    await authenticateOwner(page, 'kbname0002');
    await expect(page.locator('html')).toHaveAttribute('lang', 'ko');
    await expect(page.locator('#centerhead')).toContainText('기본 지식베이스');
    await expect(page.locator('#centerhead')).not.toContainText('Default knowledge base');
  });
});
