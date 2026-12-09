// ActivityPub Question polls UI: compose poll with mutual exclusion vs media, interactive single/multiple voting, closed results, and FNU1a post lookup (FNU2d).
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, json, watchErrors, expectNoRawKeys } = require('./support/console_pages');

async function signIn(page) {
  await authenticateWithCookie(page, 'e2e-owner-token-0123456789abcdef', '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
}

const NOW = Math.floor(Date.now() / 1000);
const TINY_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
const CAROL = { iri: 'https://remote.example/users/carol', name: 'Carol', handle: '@carol@remote.example' };

test.use({ serviceWorkers: 'block' });

test('/syndication: compose poll with 2-4 options, duration, multiple choice, and mutual exclusion with media', async ({ page }) => {
  const errors = watchErrors(page);
  const posted = [];
  const counts = { total: 0, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0, private_messages: 0 };

  await page.route('**/media/**', (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TINY_PNG }));
  await page.route('**/api/federation/timeline?**', (route) => json(route, { items: [], next_max_id: null, counts }));
  await page.route('**/api/federation/follows', (route) => json(route, { items: [] }));
  await page.route('**/api/account/federation/blocks**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/quotes**', (route) => json(route, { requests: [], authorizations: [], pending: 0 }));
  await page.route('**/api/federation/media', (route) => json(route, {
    media: { id: 'img-1', kind: 'image', status: 'ready', url: '/media/outbound/img-1.png', poster_url: null, media_type: 'image/png', byte_size: TINY_PNG.length, width: 1, height: 1, duration: null, blurhash: null, alt_text: '', focal_point: null, error: null },
  }, 201));
  await page.route('**/api/federation/notes', (route) => {
    const body = route.request().postDataJSON();
    posted.push(body);
    return json(route, {
      note: {
        id: '910',
        content: body.content,
        summary: null,
        sensitive: false,
        language: 'ko',
        edited_at: null,
        likes: 0,
        announces: 0,
        quotes: 0,
        quote_policy: body.quote_policy || 'public',
        quote: null,
        media: [],
        poll: { multiple: Boolean(body.poll.multiple), options: body.poll.options.map((title) => ({ title, votes_count: 0 })), voters_count: 0, closed_at: NOW + body.poll.expires_in, closed: false, own_votes: [] },
      },
      item_id: '110',
    }, 201);
  });

  await signIn(page);
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

  await page.locator('#btn-note-new').click();
  const panel = page.locator('#panel-note-compose');
  await expect(panel).toBeVisible();

  // Attaching media disables the poll toggle (mutual exclusion).
  await panel.locator('#note-compose-media-file').setInputFiles({ name: 'pic.png', mimeType: 'image/png', buffer: TINY_PNG });
  await expect(panel.locator('[data-compose-media-item="img-1"]')).toBeVisible();
  await expect(panel.locator('#btn-note-compose-poll')).toBeDisabled();
  await panel.locator('[data-compose-media-remove="img-1"]').click();
  await expect(panel.locator('#btn-note-compose-poll')).toBeEnabled();

  // Enabling poll disables the media upload button.
  await panel.locator('#btn-note-compose-poll').click();
  await expect(panel.locator('#note-compose-poll-box')).toBeVisible();
  await expect(panel.locator('#btn-note-compose-media')).toBeDisabled();

  // Options count bounds: 2 initially, add to 4 disables add button, remove 1 returns to 3.
  const opts = panel.locator('[data-compose-poll-option]');
  await expect(opts).toHaveCount(2);
  await panel.locator('#btn-note-compose-poll-add').click();
  await panel.locator('#btn-note-compose-poll-add').click();
  await expect(opts).toHaveCount(4);
  await expect(panel.locator('#btn-note-compose-poll-add')).toBeDisabled();
  await panel.locator('[data-compose-poll-remove="3"]').click();
  await expect(opts).toHaveCount(3);
  await expect(panel.locator('#btn-note-compose-poll-add')).toBeEnabled();

  // Submitting with fewer than 2 non-empty options fails validation locally.
  await panel.locator('#note-compose-text').fill('Morning drink?');
  await opts.nth(0).fill('Tea');
  await panel.locator('#btn-note-compose').click();
  await expect(panel.locator('#note-compose-msg')).not.toBeEmpty();
  expect(posted.length).toBe(0);

  await opts.nth(1).fill('Coffee');
  await opts.nth(2).fill('Matcha');
  await panel.locator('#note-compose-poll-expiry').selectOption('3600');
  await panel.locator('#note-compose-poll-multiple').check();
  await panel.locator('#btn-note-compose').click();

  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toEqual({
    content: 'Morning drink?',
    quote_policy: 'public',
    poll: { options: ['Tea', 'Coffee', 'Matcha'], expires_in: 3600, multiple: true },
  });

  await expectNoRawKeys(page, '#panel-client');
  expect(errors.filter((e) => !e.includes('sandboxed'))).toEqual([]);
});

test('/syndication: interactive single & multiple poll voting, results toggle, closed polls, XSS safety, and lookup poll', async ({ page }) => {
  const errors = watchErrors(page);
  const voteCalls = [];

  const singlePollItem = {
    id: '71',
    object_iri: 'https://remote.example/notes/71',
    url: 'https://remote.example/@carol/71',
    type: 'Question',
    author: CAROL,
    announced_by: null,
    name: null,
    summary: null,
    sensitive: false,
    text: 'Best transit mode?',
    language: 'en',
    attachments: 0,
    media: [],
    poll: {
      multiple: false,
      options: [
        { title: 'Rail <img src=x onerror="window.__pwned=1">', votes_count: 3 },
        { title: 'Bus', votes_count: 1 },
      ],
      voters_count: 4,
      closed_at: NOW + 7200,
      closed: false,
      own_votes: [],
    },
    in_reply_to: null,
    in_timeline: true,
    published_at: NOW - 600,
    updated_at: null,
    received_at: NOW - 500,
    unread: false,
    starred: false,
    mention: false,
    linked: null,
    favourited: false,
    boosted: false,
    note: null,
    quote: null,
  };
  const multiPollItem = Object.assign({}, singlePollItem, {
    id: '72',
    object_iri: 'https://remote.example/notes/72',
    url: 'https://remote.example/@carol/72',
    text: 'Preferred languages?',
    poll: {
      multiple: true,
      options: [
        { title: 'Python', votes_count: 2 },
        { title: 'TypeScript', votes_count: 2 },
        { title: 'Rust', votes_count: 1 },
      ],
      voters_count: 3,
      closed_at: NOW + 7200,
      closed: false,
      own_votes: [],
    },
  });
  const closedPollItem = Object.assign({}, singlePollItem, {
    id: '73',
    object_iri: 'https://remote.example/notes/73',
    url: 'https://remote.example/@carol/73',
    text: 'Finished poll',
    poll: {
      multiple: false,
      options: [
        { title: 'Yes', votes_count: 7 },
        { title: 'No', votes_count: 3 },
      ],
      voters_count: 10,
      closed_at: NOW - 60,
      closed: true,
      own_votes: [],
    },
  });
  const items = [singlePollItem, multiPollItem, closedPollItem];
  const counts = { total: 3, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0, private_messages: 0 };

  await page.route('**/api/federation/timeline?**', (route) => json(route, { items, next_max_id: null, counts }));
  await page.route('**/api/federation/timeline/*/vote', (route) => {
    const parts = route.request().url().split('/');
    const itemId = parts[parts.length - 2];
    const body = route.request().postDataJSON();
    voteCalls.push({ itemId, choices: body.choices });
    const target = items.find((x) => x.id === itemId);
    const updated = Object.assign({}, target.poll, {
      options: target.poll.options.map((opt, idx) => ({ title: opt.title, votes_count: opt.votes_count + (body.choices.includes(idx) ? 1 : 0) })),
      voters_count: (target.poll.voters_count || 0) + 1,
      own_votes: body.choices,
    });
    target.poll = updated;
    return json(route, { poll: updated });
  });
  await page.route('**/api/federation/timeline/*', (route) => {
    const id = route.request().url().split('/').pop();
    const found = items.find((x) => x.id === id) || singlePollItem;
    const detail = Object.assign({}, found, { render_url: '/render/remote/' + found.id + '?t=test' });
    return json(route, { item: detail, thread: [detail] });
  });
  await page.route('**/api/federation/lookup', (route) => json(route, {
    kind: 'post',
    item_id: '72',
    created: false,
    object_iri: multiPollItem.object_iri,
    url: multiPollItem.url,
    type: 'Question',
    author: CAROL,
    name: null,
    summary: null,
    sensitive: false,
    text: multiPollItem.text,
    poll: multiPollItem.poll,
  }));
  await page.route('**/render/remote/**', (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><p>Poll prompt</p>' }));
  await page.route('**/api/federation/follows', (route) => json(route, { items: [] }));
  await page.route('**/api/account/federation/blocks**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/quotes**', (route) => json(route, { requests: [], authorizations: [], pending: 0 }));

  await signIn(page);
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

  // Timeline shows poll badge on poll posts.
  await expect(page.locator('.synd-post[data-item-id="71"] [data-poll-badge]')).toBeVisible();

  // Single-choice poll: preview results & go back, empty choice guard, then vote choice 1.
  await page.locator('.synd-post[data-item-id="71"] .synd-post-text').click();
  const poll71 = page.locator('#client-reader [data-poll="71"]');
  await expect(poll71).toBeVisible();
  await expect(poll71.locator('input[type="radio"]')).toHaveCount(2);

  await poll71.locator('[data-poll-results="71"]').click();
  await expect(poll71.locator('.cl-poll-result')).toHaveCount(2);
  await poll71.locator('[data-poll-back="71"]').click();
  await expect(poll71.locator('input[type="radio"]')).toHaveCount(2);

  await poll71.locator('[data-poll-vote="71"]').click();
  await expect(poll71.locator('[data-poll-msg="71"]')).not.toBeEmpty();
  expect(voteCalls.length).toBe(0);

  await poll71.locator('input[type="radio"][value="1"]').check();
  await poll71.locator('[data-poll-vote="71"]').click();
  await expect.poll(() => voteCalls.length).toBe(1);
  expect(voteCalls[0]).toEqual({ itemId: '71', choices: [1] });
  await expect(poll71.locator('[data-poll-option-idx="1"]')).toHaveClass(/mine/);
  await expect(poll71.locator('[data-poll-option-idx="1"]')).toContainText('40% (2)');
  expect(await page.evaluate(() => window.__pwned || 0)).toBe(0);

  // Closed poll renders results immediately with no vote action.
  await page.locator('.synd-post[data-item-id="73"] .synd-post-text').click();
  const poll73 = page.locator('#client-reader [data-poll="73"]');
  await expect(poll73.locator('.cl-poll-result')).toHaveCount(2);
  await expect(poll73.locator('[data-poll-vote]')).toHaveCount(0);
  await expect(poll73.locator('.cl-poll-foot')).toContainText('마감됨');

  // FNU1a lookup opens multiple-choice poll post, preserves draft choices across background refresh, and votes for [0, 2].
  await page.goto('/syndication?stage=collect&lookup=' + encodeURIComponent(multiPollItem.url), { waitUntil: 'domcontentloaded' });
  const poll72 = page.locator('#client-reader [data-poll="72"]');
  await expect(poll72.locator('input[type="checkbox"]')).toHaveCount(3);
  await poll72.locator('input[type="checkbox"][value="0"]').check();
  await poll72.locator('input[type="checkbox"][value="2"]').check();
  await page.locator('#btn-client-refresh').click();
  await expect(poll72.locator('input[type="checkbox"][value="0"]')).toBeChecked();
  await expect(poll72.locator('input[type="checkbox"][value="2"]')).toBeChecked();
  await poll72.locator('[data-poll-vote="72"]').click();
  await expect.poll(() => voteCalls.length).toBe(2);
  expect(voteCalls[1]).toEqual({ itemId: '72', choices: [0, 2] });
  await expect(poll72.locator('[data-poll-option-idx="0"]')).toHaveClass(/mine/);
  await expect(poll72.locator('[data-poll-option-idx="2"]')).toHaveClass(/mine/);

  await expectNoRawKeys(page, '#panel-client');
  expect(errors.filter((e) => !e.includes('sandboxed'))).toEqual([]);
});
