// Presentations are sealed for redesign: presentation routes return 410 Gone without leaking or mutating deck files, and enabling presentation_enabled is rejected with 400.
const fs = require('node:fs');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie } = require('./support/console_pages');
const { startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

const OWNER_DOC = 'doc_e2e0000a0001';
const ATTACK_DECK = '= Overwritten\n\n++++\n<script>window.attackerRan = true;</script>\n++++\n';

let srv = null;
let seeded = null;

test.describe.serial('Presentation routes stay sealed for redesign', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
    const { mod } = srv.manifest.accounts;
    seeded = srv.runSeeder(['seed-presentation-doc', mod.personal_kb_number, OWNER_DOC]);
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('enabling presentation_enabled is rejected and all presentation routes return 410 without leaking files', async ({ browser }) => {
    const { mod, member } = srv.manifest.accounts;
    const toggleRes = await srv.cookieRequest('PATCH', `/@${mod.username}/`, mod.cookie_token, { presentation_enabled: true });
    expect(toggleRes.status).toBe(400);
    expect(toggleRes.json.error).toBe('presentation_sealed');

    const htmlBefore = fs.readFileSync(seeded.html_path, 'utf8');
    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block' });
    const page = await ctx.newPage();
    await authenticateWithCookie(page, member.cookie_token, '/', { origin: srv.origin });

    const results = await page.evaluate(async ({ own, victim, docId, deck }) => {
      const call = async (method, url, body) => {
        const res = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
        return { status: res.status, cacheControl: res.headers.get('cache-control') || '', text: await res.text() };
      };
      return {
        putOwn: await call('PUT', `/@${own}/document/presentation/adoc`, { id: docId, presentation_adoc: deck, recompile: false }),
        putVictim: await call('PUT', `/@${victim}/document/presentation/adoc`, { id: docId, presentation_adoc: deck, recompile: false }),
        getOwn: await call('GET', `/@${own}/document/presentation/adoc?id=${docId}`),
        compileOwn: await call('POST', `/@${own}/document/presentation/compile`, { id: docId }),
        composeOwn: await call('POST', `/@${own}/document/presentation/compose`, { id: docId }),
        generateOwn: await call('POST', `/@${own}/document/presentation/generate`, { id: docId }),
        statusOwn: await call('GET', `/@${own}/document/presentation?id=${docId}`),
        traversal: await call('PUT', `/@${own}/document/presentation/adoc`, { id: '../../escape', presentation_adoc: deck, recompile: false }),
      };
    }, { own: member.username, victim: mod.username, docId: OWNER_DOC, deck: ATTACK_DECK });

    for (const [key, res] of Object.entries(results)) {
      expect(res.status, key).toBe(410);
      expect(res.cacheControl, key).toContain('no-store');
      expect(res.text, key).not.toContain('owner-deck-source');
    }

    const pageResp = await page.goto(`/p/presentation?id=${OWNER_DOC}&kb=${mod.personal_kb_number}`);
    expect(pageResp.status()).toBe(410);
    expect(pageResp.headers()['cache-control'] || '').toContain('no-store');
    expect(await page.content()).not.toContain('owner-slide-text');
    await ctx.close();

    expect(fs.readFileSync(seeded.html_path, 'utf8')).toBe(htmlBefore);
    const ownerRead = await srv.cookieRequest('GET', `/@${mod.username}/document/presentation/adoc?id=${OWNER_DOC}`, mod.cookie_token);
    expect(ownerRead.status).toBe(410);
    expect(ownerRead.json.error).toBe('presentation_sealed');
    expect(fs.existsSync(`${srv.tmpDir}/escape.adoc`)).toBe(false);
  });
});
