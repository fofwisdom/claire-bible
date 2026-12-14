// Presentation isolation (security review 2026-12-14: AUTHZ-1, PATH-1, XSS-1): a second account cannot read or overwrite the presentation of a document of another knowledge base, and the deck runs in a sandbox, not with the rights of the app origin.
const fs = require('node:fs');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie } = require('./support/console_pages');
const { startIsolatedServer } = require('./support/isolated_harness');

test.use({ serviceWorkers: 'block' });

const OWNER_DOC = 'doc_e2e0000a0001';
const ATTACK_DECK = '= Overwritten\n\n++++\n<script>window.attackerRan = true;</script>\n++++\n';

let srv = null;
let seeded = null;

test.describe.serial('Presentation isolation between knowledge bases', () => {
  test.beforeAll(async () => {
    test.setTimeout(90_000);
    srv = await startIsolatedServer();
    const { mod, member } = srv.manifest.accounts;
    // Each owner turns on presentations in the own personal knowledge base.
    expect((await srv.cookieRequest('PATCH', `/@${mod.username}/`, mod.cookie_token, { presentation_enabled: true })).status).toBe(200);
    expect((await srv.cookieRequest('PATCH', `/@${member.username}/`, member.cookie_token, { presentation_enabled: true })).status).toBe(200);
    seeded = srv.runSeeder(['seed-presentation-doc', mod.personal_kb_number, OWNER_DOC]);
  });

  test.afterAll(async () => {
    if (srv) await srv.stop();
  });

  test('the second account gets 404 for the deck of another knowledge base and the deck does not change', async ({ browser }) => {
    const { mod, member } = srv.manifest.accounts;
    const htmlBefore = fs.readFileSync(seeded.html_path, 'utf8');
    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block' });
    const page = await ctx.newPage();
    await authenticateWithCookie(page, member.cookie_token, '/', { origin: srv.origin });

    // The member sends the requests from the own workspace page (same origin, own session cookie).
    const results = await page.evaluate(async ({ own, victim, docId, deck }) => {
      const call = async (method, url, body) => {
        const res = await fetch(url, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
        return { status: res.status, text: await res.text() };
      };
      return {
        putOwn: await call('PUT', `/@${own}/document/presentation/adoc`, { id: docId, presentation_adoc: deck, recompile: false }),
        putVictim: await call('PUT', `/@${victim}/document/presentation/adoc`, { id: docId, presentation_adoc: deck, recompile: false }),
        getOwn: await call('GET', `/@${own}/document/presentation/adoc?id=${docId}`),
        compileOwn: await call('POST', `/@${own}/document/presentation/compile`, { id: docId }),
        composeOwn: await call('POST', `/@${own}/document/presentation/compose`, { id: docId }),
        traversal: await call('PUT', `/@${own}/document/presentation/adoc`, { id: '../../escape', presentation_adoc: deck, recompile: false }),
      };
    }, { own: member.username, victim: mod.username, docId: OWNER_DOC, deck: ATTACK_DECK });

    expect(results.putOwn.status).toBe(404);
    expect([403, 404]).toContain(results.putVictim.status);
    expect(results.getOwn.status).toBe(404);
    expect(results.getOwn.text).not.toContain('owner-deck-source');
    expect(results.compileOwn.status).toBe(404);
    expect(results.composeOwn.status).toBe(404);
    expect(results.traversal.status).toBe(400);
    await ctx.close();

    // The deck of the owner is the same: the file on the disk and the source that the owner reads.
    expect(fs.readFileSync(seeded.html_path, 'utf8')).toBe(htmlBefore);
    const ownerRead = await srv.cookieRequest('GET', `/@${mod.username}/document/presentation/adoc?id=${OWNER_DOC}`, mod.cookie_token);
    expect(ownerRead.status).toBe(200);
    expect(ownerRead.json.presentation_adoc).toBe(seeded.presentation_adoc);
    expect(fs.existsSync(`${srv.tmpDir}/escape.adoc`)).toBe(false);
  });

  test('the deck runs in a sandbox: a script inside a slide does not run, and the record has no server path', async ({ browser }) => {
    const { mod } = srv.manifest.accounts;
    const record = await srv.cookieRequest('GET', `/@${mod.username}/document/presentation?id=${OWNER_DOC}`, mod.cookie_token);
    expect(record.status).toBe(200);
    expect(record.json.status).toBe('ready');
    expect(record.json).not.toHaveProperty('file_path');

    const ctx = await browser.newContext({ baseURL: srv.baseUrl, serviceWorkers: 'block' });
    const page = await ctx.newPage();
    const response = await page.goto(`/p/presentation?id=${OWNER_DOC}&kb=${mod.personal_kb_number}`);
    expect(response.status()).toBe(200);
    const csp = response.headers()['content-security-policy'] || '';
    expect(csp).toContain('sandbox allow-scripts');
    expect(csp).not.toContain('allow-same-origin');
    await expect(page.getByText('owner-slide-text')).toBeVisible();
    // The script of the converter (after the slides) has the nonce; the script inside the slide does not.
    await expect.poll(() => page.evaluate(() => window.converterScriptRan === true)).toBe(true);
    expect(await page.evaluate(() => window.deckBodyScriptRan === true)).toBe(false);
    // The deck has an opaque origin: it cannot read the cookies of the app origin.
    expect(await page.evaluate(() => { try { return document.cookie; } catch (_err) { return 'blocked'; } })).toBe('blocked');
    await ctx.close();
  });
});
