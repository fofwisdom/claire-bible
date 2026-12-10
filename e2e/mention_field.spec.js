// The mention field of the compose dialogs and the mention row of a post (owner request 2026-12-02; static/js/mention_field.js).
// - The user selects the targets in a mention field above the text: a combobox with suggestions and removable chips (Enter or Tab selects, Backspace on an empty input removes the last chip, the arrow keys move in the list, Escape closes the list only).
// - The content of the note is the mention line, two line breaks, and the text. An edit shows the mentions of the first paragraph as chips again.
// - A post whose first paragraph starts with mentions shows them as a row of chips above the text, and the text does not repeat them. Since 2026-12-02 (owner decision) this includes the usual reply form of Mastodon (the mentions and then the text in one paragraph); a mention in the middle stays in the text, and the row stays visible above a closed content warning.
// - The server adds no mention (owner decision 2026-12-02): a reply whose author chip the user removed sends no handle.
// The server of this test directory is in single mode. This file answers the federation routes itself, as federation_compose.spec.js does. tests/test_federation_mention_row.py tests the suggestion route and the server helper with a real app.
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

const ORIGIN = 'http://127.0.0.1:8766';
const NOW = Math.floor(Date.now() / 1000);
const carol = { iri: 'https://remote.example/users/carol', name: 'Carol', handle: '@carol@remote.example' };
const me = { iri: ORIGIN + '/ap/actors/1', name: 'Owner', handle: '@owner@127.0.0.1:8766' };
const SUGGESTIONS = [
  { handle: '@carol@remote.example', iri: carol.iri, name: 'Carol', source: 'following' },
  { handle: '@erin@forum.example', iri: 'https://forum.example/users/erin', name: 'Erin', source: 'timeline' },
];
const json = (body, status) => ({ status: status || 200, contentType: 'application/json', body: JSON.stringify(body) });

function item(id, changes) {
  return Object.assign({
    id: String(id), object_iri: 'https://remote.example/notes/' + id, url: 'https://remote.example/@carol/' + id, type: 'Note', author: carol, announced_by: null, name: null, summary: null, sensitive: false,
    text: 'Plain text of post ' + id, lead_mentions: [], language: 'en', attachments: 0, in_reply_to: null, in_timeline: true, published_at: NOW - 600, updated_at: null, received_at: NOW - 500, unread: false, starred: false, mention: false, linked: null,
    favourited: false, boosted: false, note: null, quote: null,
  }, changes || {});
}

async function mockSuggestions(page, queries) {
  await page.route('**/api/federation/mention-suggestions?**', route => {
    const q = new URL(route.request().url()).searchParams.get('q').replace(/^@/, '').toLowerCase();
    queries.push(q);
    return route.fulfill(json({ suggestions: SUGGESTIONS.filter(entry => entry.handle.slice(1).startsWith(q) || entry.name.toLowerCase().startsWith(q)) }));
  });
}

test.describe('mention field and mention row', () => {
  // A request that the service worker sends does not go through page.route().
  test.use({ serviceWorkers: 'block' });

  test('/syndication: the mention field selects targets by keyboard and pointer, the note gets the mention line, an edit shows the chips again, and the list shows the row apart', async ({ page }) => {
    const errors = watchErrors(page);
    const sent = [];
    const queries = [];
    await page.setViewportSize({ width: 1400, height: 900 });
    const own = item(8, { object_iri: ORIGIN + '/ap/objects/900', author: me, text: 'My note', lead_mentions: [{ label: '@carol@remote.example', href: carol.iri }], note: { id: '900', content: '@carol@remote.example\n\nMy note', summary: null, sensitive: false, language: 'en', edited_at: null, likes: 0, announces: 0, quotes: 0, quote_policy: 'public', quote: null } });
    // A post with a content warning: the server gives its lead_mentions and no text (owner decision 2026-12-02). An own note in the usual reply form of Mastodon: the edit gives back the chip and the text.
    const warned = item(6, { summary: 'Spoiler', text: '', lead_mentions: [{ label: '@carol@remote.example', href: carol.iri }] });
    const mastodonForm = item(5, { object_iri: ORIGIN + '/ap/objects/902', author: me, text: 'thanks a lot', lead_mentions: [{ label: '@carol@remote.example', href: carol.iri }], note: { id: '902', content: '@carol@remote.example thanks a lot', summary: null, sensitive: false, language: 'en', edited_at: null, likes: 0, announces: 0, quotes: 0, quote_policy: 'public', quote: null } });
    const items = [own, item(7), warned, mastodonForm];
    const counts = { total: 4, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0, private_messages: 0 };
    await page.route('**/api/federation/timeline?**', route => route.fulfill(json({ items, next_max_id: null, counts })));
    await page.route('**/api/federation/timeline/*', route => {
      const found = items.find(entry => entry.id === route.request().url().split('/').pop());
      const detail = Object.assign({}, found, { render_url: '/render/remote/' + found.id + '?t=test' });
      return route.fulfill(json({ item: detail, thread: [detail] }));
    });
    await page.route('**/api/federation/notes', route => {
      sent.push({ method: 'POST', body: route.request().postDataJSON() });
      return route.fulfill(json({ note: { id: '901' }, item_id: '9' }, 201));
    });
    await page.route('**/api/federation/notes/*', route => {
      sent.push({ method: route.request().method(), body: route.request().postDataJSON() });
      return route.fulfill(json({ note: Object.assign({}, own.note, route.request().postDataJSON()) }));
    });
    await page.route('**/render/remote/**', route => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><html><body><p>Body</p></body></html>' }));
    await page.route('**/api/federation/following?**', route => route.fulfill(json({ total: 0, limit: 1000, items: [], next_max_id: null })));
    await page.route('**/api/federation/status', route => route.fulfill(json({ handle: me.handle, actor_id: me.iri, is_actor: true, actor_state: 'active', discoverable: true, followers: { total: 0 }, pending_tasks: 0 })));
    await page.route('**/api/federation/objects?**', route => route.fulfill(json({ total: 0, items: [], next_max_id: null })));
    await page.route('**/api/federation/quotes', route => route.fulfill(json({ requests: [], authorizations: [], counts: { pending: 0, approved: 0 } })));
    await page.route('**/api/account/federation/blocks?**', route => route.fulfill(json({ items: [] })));
    await mockSuggestions(page, queries);

    await authenticateOwner(page, 'mentionfld01');
    await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });
    const posts = page.locator('.synd-post');
    await expect(posts).toHaveCount(4);
    // The list: the lead mentions of a post are a row of chips above its text, and the text does not repeat them.
    await expect(posts.nth(0).locator('.mention-row .mention-chip')).toHaveText(['@carol@remote.example']);
    await expect(posts.nth(0).locator('.synd-post-text')).toHaveText('My note');
    await expect(posts.nth(1).locator('.mention-row')).toHaveCount(0);
    // A warned post: the row stays visible above the warning.
    await expect(posts.nth(2).locator('.mention-row .mention-chip')).toHaveText(['@carol@remote.example']);
    await expect(posts.nth(2).locator('.synd-post-cw')).toContainText('Spoiler');
    await expect.poll(async () => {
      const rowBox = await posts.nth(2).locator('.mention-row').boundingBox();
      const cwBox = await posts.nth(2).locator('.synd-post-cw').boundingBox();
      return Boolean(rowBox && cwBox && rowBox.y < cwBox.y);
    }).toBe(true);

    // A new note: the mention field is above the text inside the inline compose panel, with the combobox pattern.
    await page.locator('#btn-note-new').click();
    const panel = page.locator('#panel-note-compose');
    await expect(panel).toBeVisible();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    const field = panel.locator('.mention-field');
    const input = field.getByRole('combobox', { name: '멘션' });
    await expect(input).toHaveAttribute('aria-expanded', 'false');
    const box = await field.boundingBox();
    const text = await panel.locator('#note-compose-text').boundingBox();
    expect(box.y).toBeLessThan(text.y);

    // Keyboard: the list opens with the suggestions; the arrow keys move the active option; Enter selects it.
    await input.fill('ca');
    const listbox = field.getByRole('listbox');
    await expect(listbox.getByRole('option')).toHaveCount(1);
    await expect(input).toHaveAttribute('aria-expanded', 'true');
    await expect(listbox.getByRole('option').first()).toHaveAttribute('aria-selected', 'true');
    await expect(input).toHaveAttribute('aria-activedescendant', await listbox.getByRole('option').first().getAttribute('id'));
    await input.press('Enter');
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example']);
    await expect(input).toHaveValue('');
    await expect(listbox).toBeHidden();

    // A typed full handle is always a choice. Tab selects it; Backspace on the empty input removes the last chip.
    await input.fill('@dan@other.example');
    await expect(listbox.getByRole('option').first()).toContainText('@dan@other.example');
    await input.press('Tab');
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example', '@dan@other.example']);
    await input.press('Backspace');
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example']);

    // Escape closes the list and not the compose panel. A selected target is not a suggestion again.
    await input.fill('e');
    await expect(listbox.getByRole('option')).toHaveText([/@erin@forum\.example/]);
    await input.press('Escape');
    await expect(listbox).toBeHidden();
    await expect(panel).toBeVisible();
    await input.fill('car');
    await expect(listbox).toBeHidden();

    // Pointer: a click on an option selects it, and a click on the remove button of a chip removes it.
    await input.fill('er');
    await listbox.getByRole('option').first().click();
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example', '@erin@forum.example']);
    await field.getByRole('button', { name: '@carol@remote.example 빼기' }).click();
    await input.fill('carol');
    await listbox.getByRole('option').first().click();
    await expect(field.locator('.mention-chip-label')).toHaveText(['@erin@forum.example', '@carol@remote.example']);
    expect(queries.length).toBeGreaterThan(0);

    // The note: the mention line, two line breaks, and the text.
    await page.locator('#note-compose-text').fill('Hello both');
    await page.screenshot({ path: 'test-results/mention-field.png' });
    await page.locator('#btn-note-compose').click();
    await expect(panel).toBeHidden();
    expect(sent.at(-1)).toEqual({ method: 'POST', body: { content: '@erin@forum.example @carol@remote.example\n\nHello both', quote_policy: 'public' } });

    // Text in the field that is not a handle stops the send, with a message.
    await page.locator('#btn-note-new').click();
    await expect(field.locator('.mention-chip')).toHaveCount(0);
    await input.fill('not a handle');
    await page.locator('#note-compose-text').fill('Hello');
    await page.locator('#btn-note-compose').click();
    await expect(field.locator('.mention-field-msg')).toHaveText('전체 핸들(@이름@서버)을 입력하거나 추천에서 고르세요.');
    await expect(panel).toBeVisible();
    await panel.locator('[data-close-compose]').first().click();
    await expect(panel).toBeHidden();

    // Edit from the menu of the row: the mentions of the first paragraph are chips again, and the text field has the text only.
    await posts.nth(0).locator('[data-post-menu]').click();
    await page.locator('#client-post-menu [data-note-edit]').click();
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example']);
    await expect(page.locator('#note-compose-text')).toHaveValue('My note');
    await page.locator('#note-compose-text').fill('My note, changed');
    await page.locator('#btn-note-compose').click();
    expect(sent.at(-1)).toEqual({ method: 'PATCH', body: { content: '@carol@remote.example\n\nMy note, changed', summary: null, language: 'en', quote_policy: 'public' } });

    // Edit of a note in the usual reply form of Mastodon: the leading handle is a chip, the rest of the line is the text, and a save writes the form of the project.
    await expect(panel).toBeHidden();
    await posts.nth(3).locator('[data-post-menu]').click();
    await page.locator('#client-post-menu [data-note-edit]').click();
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example']);
    await expect(page.locator('#note-compose-text')).toHaveValue('thanks a lot');
    await page.locator('#btn-note-compose').click();
    expect(sent.at(-1)).toEqual({ method: 'PATCH', body: { content: '@carol@remote.example\n\nthanks a lot', summary: null, language: 'en', quote_policy: 'public' } });

    // A reply starts with the author chip. When the user removes it, the content has no handle: the server adds no mention (owner decision 2026-12-02).
    await expect(panel).toBeHidden();
    await posts.nth(1).locator('[data-api-action="reply"]').click();
    await expect(field.locator('.mention-chip-label')).toHaveText(['@carol@remote.example']);
    await field.getByRole('button', { name: '@carol@remote.example 빼기' }).click();
    await expect(field.locator('.mention-chip')).toHaveCount(0);
    await page.locator('#note-compose-text').fill('No mention here');
    await page.locator('#btn-note-compose').click();
    await expect(panel).toBeHidden();
    expect(sent.at(-1)).toEqual({ method: 'POST', body: { content: 'No mention here', quote_policy: 'public', in_reply_to: '7' } });

    // The reader of a warned post: the row (with links) is above the closed warning; the frame is not loaded.
    await posts.nth(2).locator('.synd-post-author').click();
    const reader = page.locator('#client-reader');
    await expect(reader.locator('.synd-cw')).toBeVisible();
    await expect(reader.locator('.synd-frame')).toHaveCount(0);
    await expect(reader.locator('.mention-row a.mention-chip')).toHaveAttribute('href', carol.iri);
    expect((await reader.locator('.mention-row').boundingBox()).y).toBeLessThan((await reader.locator('.synd-cw').boundingBox()).y);
    expect(errors).toEqual([]);
  });

  test('User Home: a note with a mention line and a Mastodon reply show the row apart, a mention in the middle stays, a warned post shows the row while closed, and the new note dialog sends the mention line', async ({ page }) => {
    const errors = watchErrors(page);
    const sent = [];
    const queries = [];
    await page.setViewportSize({ width: 1400, height: 900 });
    const actor = { public_id: '900', username: 'alice', display_name: 'Alice', handle: '@alice@127.0.0.1:8766', actor_url: ORIGIN + '/ap/actors/900', profile_url: ORIGIN + '/@alice/', summary: '', activated_at: NOW - 9000, discoverable: true, manually_approves_followers: false, followers_count: 0, following_count: 0, outbox_count: 2 };
    const post = (id, html) => ({ id: String(id), kind: 'Note', object_url: ORIGIN + '/ap/objects/' + id, title: null, summary_text: null, content_html: html, share_url: null, document_id: null, source_type: null, published_at: NOW - 600, updated_at: NOW - 600, edited_at: null, sensitive: false, cw_summary: null, language: 'en', tags: [], in_reply_to: null, quote_policy: 'public', quote: null, likes: 0, announces: 0, quotes: 0 });
    const items = [
      post(41, '<p><span class="h-card"><a href="https://remote.example/users/carol" class="u-url mention">@<span>carol</span></a></span> <span class="h-card">@dan@other.example</span></p><p>Hello Carol and Dan</p>'),
      post(42, '<p><span class="h-card"><a href="https://remote.example/users/carol" class="u-url mention">@<span>carol</span></a></span> thank you</p><p>More</p>'),
      post(43, '<p>thanks <span class="h-card"><a href="https://remote.example/users/carol" class="u-url mention">@<span>carol</span></a></span></p>'),
      post(44, '<p><a href="https://remote.example/tags/x" class="mention hashtag">#x</a> <span class="h-card"><a href="https://remote.example/users/carol" class="u-url mention">@<span>carol</span></a></span> hi</p>'),
      Object.assign(post(45, '<p><span class="h-card"><a href="https://remote.example/users/carol" class="u-url mention">@<span>carol</span></a></span> the secret</p>'), { sensitive: true, cw_summary: 'Spoiler' }),
    ];
    await page.route('**/home-profile', route => route.fulfill(json({ actor, viewer: { account: true }, kb_summary: { label: 'KB', is_public: true, documents: 1, entities: 0, relations: 0, last_ingest_at: null } })));
    await page.route('**/home-timeline?**', route => route.fulfill(json({ items, total: items.length, next_max_id: null })));
    await page.route('**/api/federation/posts/states', route => route.fulfill(json({ actor: true, states: {} })));
    await page.route('**/api/federation/notes', route => {
      sent.push(route.request().postDataJSON());
      return route.fulfill(json({ note: { id: '901' }, item_id: '9' }, 201));
    });
    await mockSuggestions(page, queries);
    await authenticateOwner(page, 'mentionfld02');
    const posts = page.locator('#home-ap-timeline .uh-post');
    await expect(posts).toHaveCount(5);

    // The first paragraph has only mentions: a row of chips, a link for a mention with an address, and the body without the paragraph.
    const row = posts.nth(0).locator('.mention-row');
    await expect(row.locator('.mention-chip')).toHaveText(['@carol', '@dan@other.example']);
    await expect(row.locator('a.mention-chip')).toHaveAttribute('href', 'https://remote.example/users/carol');
    await expect(row).toHaveAttribute('aria-label', '멘션');
    await expect(posts.nth(0).locator('.uh-post-body')).toHaveText('Hello Carol and Dan');
    // The usual reply form of Mastodon (owner decision 2026-12-02): the leading mention is a row, and the paragraph starts after it.
    await expect(posts.nth(1).locator('.mention-row .mention-chip')).toHaveText(['@carol']);
    await expect(posts.nth(1).locator('.uh-post-body p').first()).toHaveText('thank you');
    // A mention in the middle, and a first paragraph that starts with a hashtag: no row, and the body is as it was.
    await expect(posts.nth(2).locator('.mention-row')).toHaveCount(0);
    await expect(posts.nth(2).locator('.uh-post-body')).toHaveText('thanks @carol');
    await expect(posts.nth(3).locator('.mention-row')).toHaveCount(0);
    await expect(posts.nth(3).locator('.uh-post-body')).toHaveText('#x @carol hi');
    // A warned post: the row is visible above the closed warning, and the text is hidden.
    const warned = posts.nth(4);
    await expect(warned.locator('details.uh-cw')).not.toHaveAttribute('open', '');
    await expect(warned.locator('.mention-row .mention-chip')).toHaveText(['@carol']);
    await expect(warned.locator('.mention-row')).toBeVisible();
    await expect(warned.locator('.uh-post-body')).toBeHidden();
    await warned.locator('details.uh-cw summary').click();
    await expect(warned.locator('.uh-post-body')).toHaveText('the secret');

    // The new note inline panel of the User Home has the mention field above the text.
    await page.locator('#uh-new-note-btn').click();
    const panel = page.locator('#uh-inline-note-panel');
    await expect(panel).toBeVisible();
    await expect(page.locator('dialog[open]')).toHaveCount(0);
    const input = panel.getByRole('combobox', { name: '멘션' });
    await input.fill('@dan@other.example');
    await input.press('Enter');
    await expect(panel.locator('.mention-chip-label')).toHaveText(['@dan@other.example']);
    await panel.locator('#uh-note-content').fill('Hi Dan');
    await panel.locator('#uh-note-submit').click();
    await expect(panel).toBeHidden();
    expect(sent.at(-1).content).toBe('@dan@other.example\n\nHi Dan');
    expect(errors).toEqual([]);
  });
});
