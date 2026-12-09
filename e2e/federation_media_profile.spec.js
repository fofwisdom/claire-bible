// Federation media attachments, BlurHash, sensitive cover toggle, and actor profile media/links/indexable UI (FNU2c-1).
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

test('/account/profile: avatar, header upload & remove, up to 4 profile links, and indexable toggle', async ({ page }) => {
  const errors = watchErrors(page);
  const calls = { patch: [], upload: [], remove: [] };
  const profile = {
    public_id: '1',
    display_name: 'Owner',
    summary: 'Writer',
    profile_public: true,
    indexable: true,
    avatar: null,
    header: null,
    fields: [{ name: 'Blog', value: 'https://blog.example' }],
  };

  await page.route('**/media/profile/**', (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TINY_PNG }));
  await page.route('**/api/account/profile/avatar', (route) => {
    const method = route.request().method();
    if (method === 'POST') {
      const contentType = route.request().headers()['content-type'] || '';
      calls.upload.push({ kind: 'avatar', multipart: contentType.includes('multipart/form-data') });
      if (calls.upload.length === 1) {
        return json(route, { error: 'unsupported_media_type' }, 400);
      }
      profile.avatar = { url: '/media/profile/avatar-1.png', media_type: 'image/png', width: 400, height: 400, blurhash: 'LEHV6nWB2yk8pyo0adR*.7kCMdnj' };
      return json(route, profile);
    }
    if (method === 'DELETE') {
      calls.remove.push('avatar');
      profile.avatar = null;
      return json(route, profile);
    }
    return route.fallback();
  });
  await page.route('**/api/account/profile/header', (route) => {
    const method = route.request().method();
    if (method === 'POST') {
      calls.upload.push({ kind: 'header', multipart: (route.request().headers()['content-type'] || '').includes('multipart/form-data') });
      profile.header = { url: '/media/profile/header-1.png', media_type: 'image/png', width: 1500, height: 500, blurhash: 'LEHV6nWB2yk8pyo0adR*.7kCMdnj' };
      return json(route, profile);
    }
    if (method === 'DELETE') {
      calls.remove.push('header');
      profile.header = null;
      return json(route, profile);
    }
    return route.fallback();
  });
  await page.route('**/api/account/profile', (route) => {
    const method = route.request().method();
    if (method === 'GET') return json(route, profile);
    if (method === 'PATCH') {
      const body = route.request().postDataJSON();
      calls.patch.push(body);
      if (typeof body.indexable === 'boolean') profile.indexable = body.indexable;
      if (Array.isArray(body.fields)) profile.fields = body.fields;
      return json(route, profile);
    }
    return route.fallback();
  });

  await signIn(page);
  await page.goto('/account/profile', { waitUntil: 'domcontentloaded' });

  // Indexable native switch toggles PATCH /api/account/profile.
  const indexableSwitch = page.locator('input[type="checkbox"][switch][data-settings-toggle="indexable"]');
  await expect(indexableSwitch).toBeChecked();
  await indexableSwitch.click();
  await expect.poll(() => calls.patch.filter((b) => typeof b.indexable === 'boolean')).toEqual([{ indexable: false }]);
  await expect(indexableSwitch).not.toBeChecked();

  // Avatar upload error then success then removal.
  const mediaCard = page.locator('#settings-profile-media');
  await mediaCard.locator('[data-profile-avatar-file]').setInputFiles({ name: 'bad.txt', mimeType: 'text/plain', buffer: Buffer.from('not-an-image') });
  await mediaCard.locator('[data-profile-avatar-upload]').click();
  await expect(mediaCard.locator('[data-settings-result]')).toContainText('PNG, JPEG, WEBP, GIF');

  await mediaCard.locator('[data-profile-avatar-file]').setInputFiles({ name: 'avatar.png', mimeType: 'image/png', buffer: TINY_PNG });
  await mediaCard.locator('[data-profile-avatar-upload]').click();
  await expect(mediaCard.locator('[data-profile-avatar-img]')).toHaveAttribute('src', '/media/profile/avatar-1.png');
  await expect(mediaCard.locator('[data-profile-avatar-remove]')).toBeVisible();
  expect(calls.upload[1]).toEqual({ kind: 'avatar', multipart: true });

  await mediaCard.locator('[data-profile-avatar-remove]').click();
  await expect.poll(() => calls.remove).toEqual(['avatar']);
  await expect(mediaCard.locator('[data-profile-avatar-remove]')).toBeHidden();

  // Header upload and removal.
  await mediaCard.locator('[data-profile-header-file]').setInputFiles({ name: 'header.png', mimeType: 'image/png', buffer: TINY_PNG });
  await mediaCard.locator('[data-profile-header-upload]').click();
  await expect(mediaCard.locator('[data-profile-header-img]')).toHaveAttribute('src', '/media/profile/header-1.png');
  await mediaCard.locator('[data-profile-header-remove]').click();
  await expect.poll(() => calls.remove).toEqual(['avatar', 'header']);

  // Profile links (up to 4) + save.
  const fieldsForm = page.locator('#settings-profile-fields');
  const addBtn = fieldsForm.locator('[data-profile-field-add]');
  await expect(fieldsForm.locator('[data-profile-field-row]')).toHaveCount(1);
  await addBtn.click();
  await addBtn.click();
  await addBtn.click();
  await expect(fieldsForm.locator('[data-profile-field-row]')).toHaveCount(4);
  await expect(addBtn).toBeDisabled();

  const secondRow = fieldsForm.locator('[data-profile-field-row]').nth(1);
  await secondRow.locator('input[name="field_name"]').fill('GitHub');
  await secondRow.locator('input[name="field_value"]').fill('https://github.com/claire');
  await fieldsForm.locator('button[type="submit"]').click();
  await expect.poll(() => calls.patch.filter((b) => Array.isArray(b.fields))).toEqual([
    { fields: [{ name: 'Blog', value: 'https://blog.example' }, { name: 'GitHub', value: 'https://github.com/claire' }] },
  ]);

  await expectNoRawKeys(page, '.console-host');
  expect(errors).toEqual([]);
});

test('/syndication: compose note uploads image with alt + sensitive flag, and reader toggles sensitive media cover + alt caption', async ({ page }) => {
  const errors = watchErrors(page);
  const posted = [];
  const uploads = [];
  const remotePost = {
    id: '42',
    object_iri: 'https://remote.example/notes/42',
    url: 'https://remote.example/@carol/42',
    type: 'Note',
    author: CAROL,
    announced_by: null,
    name: null,
    summary: null,
    sensitive: true,
    text: 'Look at this chart',
    language: 'en',
    attachments: 1,
    media: [
      {
        url: '/media/remote/chart.png',
        media_type: 'image/png',
        name: 'Quarterly throughput chart',
        width: 800,
        height: 450,
        blurhash: 'LEHV6nWB2yk8pyo0adR*.7kCMdnj',
      },
    ],
    in_reply_to: null,
    in_timeline: true,
    published_at: NOW - 300,
    updated_at: null,
    received_at: NOW - 200,
    unread: false,
    starred: false,
    mention: false,
    linked: null,
    favourited: false,
    boosted: false,
    note: null,
    quote: null,
  };
  const counts = { total: 1, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0, private_messages: 0 };

  await page.route('**/media/**', (route) => route.fulfill({ status: 200, contentType: 'image/png', body: TINY_PNG }));
  await page.route('**/api/federation/timeline?**', (route) => json(route, { items: [remotePost], next_max_id: null, counts }));
  await page.route('**/api/federation/timeline/42', (route) => {
    const detail = Object.assign({}, remotePost, { render_url: '/render/remote/42?t=test' });
    return json(route, { item: detail, thread: [detail] });
  });
  await page.route('**/render/remote/**', (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><p>Look at this chart</p>' }));
  await page.route('**/api/federation/follows', (route) => json(route, { items: [] }));
  await page.route('**/api/account/federation/blocks**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/quotes**', (route) => json(route, { requests: [], authorizations: [], pending: 0 }));
  await page.route('**/api/federation/media', (route) => {
    uploads.push((route.request().headers()['content-type'] || '').includes('multipart/form-data'));
    return json(route, {
      media: {
        id: 'med-1',
        kind: 'image',
        status: 'ready',
        url: '/media/outbound/med-1.png',
        media_type: 'image/png',
        byte_size: TINY_PNG.length,
        width: 1,
        height: 1,
        blurhash: 'L00000fQfQfQfQfQfQfQfQfQfQfQ',
        alt_text: '',
        focal_point: null,
      },
    }, 201);
  });
  await page.route('**/api/federation/notes', (route) => {
    const body = route.request().postDataJSON();
    posted.push(body);
    return json(route, {
      note: {
        id: '901',
        content: body.content,
        summary: body.summary || null,
        sensitive: Boolean(body.sensitive),
        language: 'ko',
        edited_at: null,
        likes: 0,
        announces: 0,
        quotes: 0,
        quote_policy: body.quote_policy || 'public',
        quote: null,
        media: [{ url: '/media/outbound/med-1.png', media_type: 'image/png', name: body.media_alts['med-1'], width: 1, height: 1, blurhash: 'L00000fQfQfQfQfQfQfQfQfQfQfQ' }],
      },
      item_id: '99',
    }, 201);
  });

  await signIn(page);
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

  // Timeline row renders blurred thumbnail preview indicator while keeping image inside reader gallery.
  await page.locator('.synd-post[data-item-id="42"] .synd-post-text').click();
  const detail = page.locator('#client-reader');
  await expect(detail.locator('.cl-media')).toHaveClass(/is-hidden/);
  const revealBtn = detail.locator('[data-reveal-media="42"]');
  await expect(revealBtn).toBeVisible();
  await revealBtn.click();
  await expect(detail.locator('.cl-media')).not.toHaveClass(/is-hidden/);
  await expect(detail.locator('.synd-media-img')).toHaveAttribute('src', '/media/remote/chart.png');
  await expect(detail.locator('.synd-media-img')).toHaveAttribute('alt', 'Quarterly throughput chart');
  await expect(detail.locator('.synd-media-alt-badge')).toContainText('Quarterly throughput chart');
  await detail.locator('[data-hide-media="42"]').click();
  await expect(detail.locator('.cl-media')).toHaveClass(/is-hidden/);

  // Compose panel: upload image, set alt text, mark sensitive, submit note.
  await page.locator('#btn-note-new').click();
  const dlg = page.locator('#panel-note-compose');
  await expect(dlg).toBeVisible();
  await dlg.locator('#note-compose-media-file').setInputFiles({ name: 'photo.png', mimeType: 'image/png', buffer: TINY_PNG });
  await expect.poll(() => uploads).toEqual([true]);
  await expect(dlg.locator('[data-compose-media-item="med-1"] img')).toHaveAttribute('src', '/media/outbound/med-1.png');
  await dlg.locator('[data-compose-media-alt="med-1"]').fill('Sunny park bench');
  await dlg.locator('#note-compose-sensitive').check();
  await dlg.locator('#note-compose-text').fill('Afternoon photo');
  await dlg.locator('#btn-note-compose').click();

  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toEqual({
    content: 'Afternoon photo',
    quote_policy: 'public',
    media_ids: ['med-1'],
    media_alts: { 'med-1': 'Sunny park bench' },
    sensitive: true,
  });

  await expectNoRawKeys(page, '#panel-client');
  expect(errors.filter((e) => !e.includes('sandboxed'))).toEqual([]);
});

test('/syndication: video/audio async 202 compose upload polling, mutual exclusion, and video/audio reader playback UI', async ({ page }) => {
  const errors = watchErrors(page);
  const posted = [];
  let uploadCalls = 0;
  let pollCalls = 0;

  const videoPost = {
    id: '51',
    object_iri: 'https://remote.example/notes/51',
    url: 'https://remote.example/@carol/51',
    type: 'Note',
    author: CAROL,
    announced_by: null,
    name: null,
    summary: null,
    sensitive: true,
    text: 'Short train clip',
    language: 'en',
    attachments: 1,
    media: [
      {
        kind: 'video',
        url: '/media/remote/clip.mp4',
        poster_url: '/media/remote/clip-poster.jpg',
        media_type: 'video/mp4',
        name: 'Train arriving at station',
        width: 1280,
        height: 720,
        duration: 15.2,
        blurhash: 'LEHV6nWB2yk8pyo0adR*.7kCMdnj',
      },
    ],
    in_reply_to: null,
    in_timeline: true,
    published_at: NOW - 300,
    updated_at: null,
    received_at: NOW - 200,
    unread: false,
    starred: false,
    mention: false,
    linked: null,
    favourited: false,
    boosted: false,
    note: null,
    quote: null,
  };
  const audioPost = {
    id: '52',
    object_iri: 'https://remote.example/notes/52',
    url: 'https://remote.example/@carol/52',
    type: 'Note',
    author: CAROL,
    announced_by: null,
    name: null,
    summary: null,
    sensitive: false,
    text: 'Voice memo',
    language: 'en',
    attachments: 1,
    media: [
      {
        kind: 'audio',
        url: '/media/remote/memo.mp3',
        poster_url: null,
        media_type: 'audio/mpeg',
        name: 'Station chime recording',
        width: null,
        height: null,
        duration: 65,
        blurhash: null,
      },
    ],
    in_reply_to: null,
    in_timeline: true,
    published_at: NOW - 250,
    updated_at: null,
    received_at: NOW - 150,
    unread: false,
    starred: false,
    mention: false,
    linked: null,
    favourited: false,
    boosted: false,
    note: null,
    quote: null,
  };
  const counts = { total: 2, unread: 0, starred: 0, mentions: 0, unread_mentions: 0, ingested: 0, published: 0, private_messages: 0 };

  await page.route('**/media/**', (route) => {
    const url = route.request().url();
    if (url.endsWith('.jpg') || url.endsWith('.png')) return route.fulfill({ status: 200, contentType: 'image/png', body: TINY_PNG });
    return route.fulfill({ status: 200, contentType: url.endsWith('.mp3') ? 'audio/mpeg' : 'video/mp4', body: Buffer.alloc(16) });
  });
  await page.route('**/api/federation/timeline?**', (route) => json(route, { items: [videoPost, audioPost], next_max_id: null, counts }));
  await page.route('**/api/federation/timeline/*', (route) => {
    const id = route.request().url().split('/').pop();
    const found = id === '52' ? audioPost : videoPost;
    const detail = Object.assign({}, found, { render_url: '/render/remote/' + found.id + '?t=test' });
    return json(route, { item: detail, thread: [detail] });
  });
  await page.route('**/render/remote/**', (route) => route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html><p>Media post</p>' }));
  await page.route('**/api/federation/follows', (route) => json(route, { items: [] }));
  await page.route('**/api/account/federation/blocks**', (route) => json(route, { total: 0, items: [], next_max_id: null }));
  await page.route('**/api/federation/quotes**', (route) => json(route, { requests: [], authorizations: [], pending: 0 }));
  await page.route('**/api/federation/media', (route) => {
    uploadCalls += 1;
    if (uploadCalls === 1) return json(route, { error: 'media_processor_unavailable' }, 503);
    return json(route, {
      media: {
        id: 'vid-1',
        kind: 'video',
        status: 'queued',
        url: null,
        poster_url: null,
        media_type: 'video/mp4',
        byte_size: 2048,
        width: null,
        height: null,
        duration: null,
        blurhash: null,
        alt_text: '',
        focal_point: null,
        error: null,
      },
    }, 202);
  });
  await page.route('**/api/federation/media/vid-1', (route) => {
    pollCalls += 1;
    if (pollCalls === 1) {
      return json(route, {
        media: { id: 'vid-1', kind: 'video', status: 'processing', url: null, poster_url: null, media_type: 'video/mp4', byte_size: 2048, width: null, height: null, duration: null, blurhash: null, alt_text: '', focal_point: null, error: null },
      });
    }
    return json(route, {
      media: { id: 'vid-1', kind: 'video', status: 'ready', url: '/media/federation/vid-1', poster_url: '/media/federation/vid-1/poster.jpg', media_type: 'video/mp4', byte_size: 1024, width: 640, height: 360, duration: 15, blurhash: 'LEHV6nWB2yk8pyo0adR*.7kCMdnj', alt_text: '', focal_point: null, error: null },
    });
  });
  await page.route('**/api/federation/notes', (route) => {
    const body = route.request().postDataJSON();
    posted.push(body);
    return json(route, { note: { id: '902', content: body.content, summary: null, sensitive: false, language: 'ko', edited_at: null, likes: 0, announces: 0, quotes: 0, quote_policy: body.quote_policy || 'public', quote: null, media: [] }, item_id: '100' }, 201);
  });

  await signIn(page);
  await page.goto('/syndication?stage=collect', { waitUntil: 'domcontentloaded' });

  // Reader renders sensitive video with poster + duration chip, and hides behind cover until clicked.
  await page.locator('.synd-post[data-item-id="51"] .synd-post-text').click();
  const detail = page.locator('#client-reader');
  await expect(detail.locator('.cl-media')).toHaveClass(/is-hidden/);
  await detail.locator('[data-reveal-media="51"]').click();
  await expect(detail.locator('.cl-media')).not.toHaveClass(/is-hidden/);
  await expect(detail.locator('video.synd-media-video')).toHaveAttribute('src', '/media/remote/clip.mp4');
  await expect(detail.locator('video.synd-media-video')).toHaveAttribute('poster', '/media/remote/clip-poster.jpg');
  await expect(detail.locator('.synd-media-duration')).toHaveText('0:15');
  await expect(detail.locator('.synd-media-alt-badge')).toContainText('Train arriving at station');

  // Reader renders audio player card with duration and ALT caption.
  await page.locator('.synd-post[data-item-id="52"] .synd-post-text').click();
  await expect(detail.locator('audio.synd-media-audio')).toHaveAttribute('src', '/media/remote/memo.mp3');
  await expect(detail.locator('.synd-media-duration')).toHaveText('1:05');
  await expect(detail.locator('.synd-media-alt-badge')).toContainText('Station chime recording');

  // Compose: 503 daemon unavailable surface error cleanly, then 202 queued -> processing -> ready polling unlocks submit.
  await page.locator('#btn-note-new').click();
  const panel = page.locator('#panel-note-compose');
  await expect(panel).toBeVisible();
  await panel.locator('#note-compose-media-file').setInputFiles({ name: 'clip.mp4', mimeType: 'video/mp4', buffer: Buffer.from('mp4') });
  await expect(panel.locator('#note-compose-msg')).not.toBeEmpty();

  await panel.locator('#note-compose-media-file').setInputFiles({ name: 'clip.mp4', mimeType: 'video/mp4', buffer: Buffer.from('mp4') });
  const item = panel.locator('[data-compose-media-item="vid-1"]');
  await expect(item).toHaveAttribute('data-media-status', 'queued');
  await expect(panel.locator('#btn-note-compose')).toBeDisabled();
  await expect(panel.locator('#btn-note-compose-media')).toBeDisabled();

  await expect(item).toHaveAttribute('data-media-status', 'ready', { timeout: 10000 });
  await expect(item.locator('img')).toHaveAttribute('src', '/media/federation/vid-1/poster.jpg');
  await expect(panel.locator('#btn-note-compose')).toBeEnabled();
  await item.locator('[data-compose-media-alt="vid-1"]').fill('Station platform clip');
  await panel.locator('#note-compose-text').fill('Video update');
  await panel.locator('#btn-note-compose').click();

  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toEqual({
    content: 'Video update',
    quote_policy: 'public',
    media_ids: ['vid-1'],
    media_alts: { 'vid-1': 'Station platform clip' },
  });

  await expectNoRawKeys(page, '#panel-client');
  expect(errors.filter((e) => !e.includes('sandboxed'))).toEqual([]);
});
