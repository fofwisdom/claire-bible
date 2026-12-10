const { test, expect } = require('@playwright/test');
const { authenticateOwner, json, watchErrors, expectNoRawKeys, recordCall } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// /admin/federation (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 11): the tabs "switches and state", "known servers", and "inbox journal", against answers in the shapes of the handlers: "entry_view" (knowledge_federation/journal.py), "server_entry" (accounts_routes/federation_servers.py), and the automatic contribution switch (api/server.py). The page itself and GET /api/admin/federation come from the E2E server. e2e/federation_servers.spec.js tests the tab "known servers" against the real routes.

function journalEntry(id, status, over) {
  return { id, activity_iri: 'https://b.example/activities/' + id, activity_type: 'Offer', kind: 'offer_contribution', actor: 'https://b.example/ap/actors/7', actor_domain: 'b.example', recipient: 'http://127.0.0.1:8766/ap/kb/101', verified_by: 'http-signature', status, error_code: null, error_detail: null, attempts: 1, received_at: '2026-11-17T10:00:00Z', processed_at: status === 'processed' ? '2026-11-17T10:00:01Z' : null, replayable: status === 'failed' || status === 'received', ...over };
}

// One entry of GET /api/admin/federation/servers in the shape of "server_entry" for a known server without a rule.
function serverEntry(domain) {
  return { domain, known: true, moderation: null, status: 'active', blocked_by: null, source: 'admin', created_at: 1700000000, verified: true, verified_at: 1700000000, last_contact_at: null, last_rejected_at: null, last_rejected_reason: null, rejected_count: 0, claire: false, server_actor: null, software_name: null, software_version: null, user_count: null, kb_count: null, last_read_at: null, read_requested_at: null, error_count: 0, last_error: null, last_error_at: null, availability: 'available', delivery_last_success_at: null, delivery_last_failure_at: null, delivery_last_error: null, delivery_failing_since: null, delivery_failure_days: 0, delivery_last_failure_day: null, delivery_unavailable_at: null, delivery_restarted_at: null, delivery_restarted_by: null };
}

async function installApi(page, opts) {
  const options = opts || {};
  const calls = [];
  const state = {
    servers: [serverEntry('b.example')],
    autoState: 'on',
    // The number of change requests that get 401 "reauth_required" before POST /api/auth/reauth gives 200.
    reauthNeeded: !!options.reauth,
    reauthAnswers: (options.reauthAnswers || []).slice()
  };
  // The codes are those of the handlers: "handler_error" (journal.process), "blocked_domain" (access.exchange_refusal at a replay), "revision_too_soon" (contributions.remote_revision_refusal), "follower_limit" (handlers.follow). A refused row has no kind when the contract check refused it, else the kind of the activity.
  const journalRows = [
    journalEntry(40, 'failed', { error_code: 'handler_error', error_detail: 'KeyError: document' }),
    journalEntry(39, 'processed'),
    journalEntry(38, 'received', { attempts: 0, activity_type: 'Follow', kind: null, actor: 'https://b.example/ap/actors/server', recipient: null }),
    journalEntry(37, 'refused', { error_code: 'blocked_domain', actor: 'https://c.example/ap/actors/3', actor_domain: 'c.example' }),
    journalEntry(36, 'refused', { error_code: 'revision_too_soon', activity_type: 'Update', kind: 'update_document', actor: 'https://b.example/ap/kb/901', recipient: null }),
    journalEntry(35, 'refused', { error_code: 'follower_limit', activity_type: 'Follow', kind: 'follow', actor: 'https://d.example/ap/actors/server', actor_domain: 'd.example' })
  ];
  const olderRows = [journalEntry(12, 'processed', { activity_type: 'Update', kind: 'update_document', actor: 'https://b.example/ap/kb/901', recipient: null })];

  if (options.reauth) {
    // The seed owner has no password, so the step-up dialogs hide the password field (XI6). These tests answer POST /api/auth/reauth themselves: the page gets the step-up options of an account with a usable password.
    await page.route((u) => u.pathname === '/admin/federation', async (route) => {
      const response = await route.fetch();
      const html = await response.text();
      const pattern = /(<script id="console-bootstrap" type="application\/json">)([\s\S]*?)(<\/script>)/;
      const match = html.match(pattern);
      if (!match) throw new Error('console-bootstrap is missing on /admin/federation');
      const bootstrap = JSON.parse(match[2]);
      bootstrap.reauth = { password: true, idps: [] };
      const json = JSON.stringify(bootstrap).replace(/</g, '\\u003c');
      await route.fulfill({ response, body: html.replace(pattern, (_all, open, _body, close) => open + json + close) });
    });
  }
  await page.route((u) => u.pathname.startsWith('/api/admin/federation/') || u.pathname === '/api/admin/auto-contribution' || u.pathname === '/api/auth/reauth', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method();
    // The reading settings of the server are not a subject of this spec.
    if (path === '/api/admin/federation/reading') return route.fallback();
    recordCall(calls, req);
    if (path === '/api/auth/reauth') {
      const answer = state.reauthAnswers.shift();
      if (answer) return json(route, { error: answer.error }, answer.status);
      state.reauthNeeded = false;
      return json(route, { ok: true, authenticated_at: 1700001000 });
    }
    if (method !== 'GET' && path !== '/api/admin/auto-contribution' && state.reauthNeeded) return json(route, { error: 'reauth_required', reauth: '/api/auth/reauth' }, 401);
    // The tab "known servers" reads its list when the page opens: the shapes of servers_get, server_get, and servers_post (accounts_routes/federation_servers.py).
    if (path === '/api/admin/federation/servers' && method === 'GET') {
      const counts = { all: state.servers.length, claire: 0, failing: 0, unavailable: 0, limit: 0, suspend: 0, unverified: 0 };
      return json(route, { servers: state.servers, counts, filter: url.searchParams.get('filter'), next_cursor: null });
    }
    if (path === '/api/admin/federation/servers' && method === 'POST') {
      const domain = JSON.parse(req.postData()).domain;
      const known = state.servers.find((s) => s.domain === domain);
      if (known) return json(route, { server: known, created: false });
      const made = serverEntry(domain);
      state.servers.push(made);
      return json(route, { server: made, created: true }, 201);
    }
    const one = /^\/api\/admin\/federation\/servers\/([^/]+)$/.exec(path);
    if (one && method === 'GET') {
      const server = state.servers.find((s) => s.domain === decodeURIComponent(one[1]));
      if (!server) return json(route, { error: 'known_server_not_found' }, 404);
      return json(route, { server, rule: null, obfuscated_domain: server.domain, counts: {}, knowledge: null });
    }
    if (path === '/api/admin/federation/journal' && method === 'GET') {
      const status = url.searchParams.get('status');
      if (url.searchParams.get('max_id')) return json(route, { entries: olderRows.filter((e) => !status || e.status === status), next_max_id: null });
      const entries = journalRows.filter((e) => !status || e.status === status);
      // A full page has the cursor of the next page. Only the list without a filter is "full" here.
      return json(route, { entries, next_max_id: status ? null : 35 });
    }
    const replay = /^\/api\/admin\/federation\/journal\/(\d+)\/replay$/.exec(path);
    if (replay && method === 'POST') {
      if (replay[1] === '38') return json(route, { error: 'journal_entry_not_replayable', states: ['failed', 'received'] }, 409);
      return json(route, { entry: journalEntry(Number(replay[1]), 'processed', { attempts: 2 }) });
    }
    if (path === '/api/admin/federation/reports' && method === 'GET') {
      const status = url.searchParams.get('status') || 'open';
      const domain = (url.searchParams.get('domain') || '').toLowerCase();
      const cursor = url.searchParams.get('cursor');
      const baseReports = state.reports || [
        { id: 'r1', status: 'open', reporter_actor_iri: 'https://b.example/users/mod', reporter_host: 'b.example', target_actor_iri: 'https://spam.example/users/bad', target_actor_handle: '@bad@spam.example', object_iris: ['https://spam.example/notes/1'], content: 'Spam link <script>window.__pwned=1</script>', created_at: 1700000500, resolved_at: null, resolution_note: '' },
        { id: 'r2', status: 'open', reporter_actor_iri: 'https://c.example/users/mod', reporter_host: 'c.example', target_actor_iri: 'https://spam.example/users/other', target_actor_handle: '@other@spam.example', object_iris: [], content: 'Harassment', created_at: 1700000400, resolved_at: null, resolution_note: '' },
        { id: 'r3', status: 'resolved', reporter_actor_iri: 'https://b.example/users/mod', reporter_host: 'b.example', target_actor_iri: 'https://old.example/users/u1', target_actor_handle: '@u1@old.example', object_iris: [], content: 'Old issue', created_at: 1700000100, resolved_at: 1700000200, resolution_note: 'Handled' },
      ];
      state.reports = baseReports;
      const byDomain = domain ? baseReports.filter((r) => r.reporter_host.toLowerCase().includes(domain) || r.target_actor_iri.toLowerCase().includes(domain)) : baseReports;
      const counts = {
        all: byDomain.length,
        open: byDomain.filter((r) => r.status === 'open').length,
        resolved: byDomain.filter((r) => r.status === 'resolved').length,
        dismissed: byDomain.filter((r) => r.status === 'dismissed').length,
      };
      const filtered = status === 'all' ? byDomain : byDomain.filter((r) => r.status === status);
      if (options.reportPages && !cursor && status === 'open' && !domain) {
        return json(route, { reports: filtered.slice(0, 1), counts, status, next_cursor: 'page-2' });
      }
      if (options.reportPages && cursor === 'page-2') {
        return json(route, { reports: filtered.slice(1), counts, status, next_cursor: null });
      }
      return json(route, { reports: filtered, counts, status, next_cursor: null });
    }
    const reportAct = /^\/api\/admin\/federation\/reports\/([^/]+)\/(resolve|dismiss)$/.exec(path);
    if (reportAct && method === 'POST') {
      const id = decodeURIComponent(reportAct[1]);
      const act = reportAct[2];
      const reqBody = req.postData() ? JSON.parse(req.postData()) : {};
      const item = (state.reports || []).find((r) => r.id === id);
      if (!item) return json(route, { error: 'report_not_found' }, 404);
      if (item.status !== 'open') return json(route, { error: 'report_already_closed' }, 409);
      item.status = act === 'resolve' ? 'resolved' : 'dismissed';
      item.resolved_at = 1700000900;
      item.resolution_note = String(reqBody.note || '');
      return json(route, { report: item });
    }
    if (path === '/api/admin/federation/private-allowlist' && method === 'GET') {
      return json(route, { entries: [], blocked_events: [], max_entries: 100, dev_allow_all_private: false, sidecar_available: true });
    }
    if (path === '/api/admin/auto-contribution' && method === 'GET') return json(route, { ok: true, state: state.autoState, settings: { auto_match_threshold: 0.5, auto_run_documents: 50 } });
    if (path === '/api/admin/auto-contribution' && method === 'PUT') {
      state.autoState = JSON.parse(req.postData()).state;
      return json(route, { ok: true, state: state.autoState, settings: { auto_match_threshold: 0.5, auto_run_documents: 50 } });
    }
    return json(route, { error: 'not found' }, 404);
  });
  return { calls, state };
}

function tab(page, id) {
  return page.locator('#admin-federation-tabs [role="tab"][data-tab="' + id + '"]');
}

function panel(page, id) {
  return page.locator('#admin-federation-tabs [role="tabpanel"][data-tabpanel="' + id + '"]');
}

test('/admin/federation: the five tabs, one panel at a time, and no tab of domain blocks', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin1');
  await installApi(page);
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  const tabs = page.locator('#admin-federation-tabs [role="tab"]');
  await expect(tabs).toHaveCount(5);
  await expect(tabs).toHaveText([/스위치 · 준비 상태/, /알려진 서버/, /수신 저널/, /신고/, /사설망 허용 목록/]);
  await expect(page.locator('#admin-federation-tabs [role="tab"][data-tab="blocks"]')).toHaveCount(0);
  await expect(page.locator('#admin-federation-domain-blocks')).toHaveCount(0);
  await expect(panel(page, 'sw')).toBeVisible();
  await expect(panel(page, 'known')).toBeHidden();
  await expect(panel(page, 'journal')).toBeHidden();
  await expect(panel(page, 'reports')).toBeHidden();
  await expect(panel(page, 'private')).toBeHidden();
  for (const id of ['known', 'journal', 'reports', 'private', 'sw']) {
    await tab(page, id).click();
    await expect(tab(page, id)).toHaveAttribute('aria-selected', 'true');
    await expect(panel(page, id)).toBeVisible();
    for (const other of ['sw', 'known', 'journal', 'reports', 'private'].filter((x) => x !== id)) await expect(panel(page, other)).toBeHidden();
  }
  await tab(page, 'known').click();
  await expect(page.locator('#admin-servers-list [data-server-pick="b.example"]')).toBeVisible();
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('/admin/federation: the journal filter sends each state, replay shows only for a replayable row, and "more" sends the cursor', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin3');
  const { calls } = await installApi(page);
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'journal').click();
  const journal = page.locator('#admin-federation-journal-host');
  const rows = journal.locator('tbody tr');
  await expect(rows).toHaveCount(6);
  await expect(journal.locator('thead th')).toHaveText(['액티비티', '액터', '상태', '시도 횟수', '수신 시각', '']);
  // The first request has no filter and no cursor.
  expect(calls.filter((c) => c.path.startsWith('/api/admin/federation/journal'))[0].path).toBe('/api/admin/federation/journal');

  // One row: the activity with its kind, the actor, the state as text with the catalog text of the error code, the detail, the attempts, and the time in the format of the locale.
  await expect(rows.nth(0)).toContainText('Offer');
  await expect(rows.nth(0)).toContainText('offer_contribution');
  await expect(rows.nth(0)).toContainText('https://b.example/ap/actors/7');
  await expect(rows.nth(0).locator('.claire-tag')).toHaveText('실패');
  await expect(rows.nth(0).locator('[data-journal-code="handler_error"]')).toHaveText('처리 중에 오류가 났습니다. 이 서버는 변경을 취소했습니다.');
  await expect(rows.nth(0)).toContainText('KeyError: document');
  await expect(rows.nth(0)).toContainText('2026');
  await expect(rows.nth(0)).not.toContainText('T10:00:00Z');
  await expect(rows.nth(1).locator('.claire-tag')).toHaveText('처리됨');
  await expect(rows.nth(2).locator('.claire-tag')).toHaveText('수신됨');
  await expect(rows.nth(3).locator('.claire-tag')).toHaveText('거부됨');
  // The refusal codes of the handlers and of the controls show as catalog text: a blocked domain at a replay, a revision before the minimum time, a follow over the limit of followers.
  await expect(rows.nth(3).locator('[data-journal-code="blocked_domain"]')).toHaveText('관리자가 액터의 도메인을 차단했습니다.');
  await expect(rows.nth(4).locator('.claire-tag')).toHaveText('거부됨');
  await expect(rows.nth(4).locator('[data-journal-code="revision_too_soon"]')).toHaveText('사본이 최소 간격보다 짧은 시간 안에 개정을 받았습니다 (remote_revision_min_seconds).');
  await expect(rows.nth(5).locator('[data-journal-code="follower_limit"]')).toHaveText('지식 베이스의 팔로워 수가 한도에 이르렀습니다 (kb_followers_limit).');
  // No row shows a code as its text; the code is in the attribute "title".
  for (const el of await journal.locator('[data-journal-code]').all()) {
    const code = await el.getAttribute('data-journal-code');
    await expect(el).toHaveAttribute('title', code);
    await expect(journal.locator('tbody')).not.toContainText(code);
  }
  // Replay: only for the rows with "replayable" (failed, received).
  await expect(journal.locator('[data-replay-j]')).toHaveCount(2);
  await expect(rows.nth(0).locator('[data-replay-j="40"]')).toBeVisible();
  await expect(rows.nth(1).locator('[data-replay-j]')).toHaveCount(0);
  await expect(rows.nth(2).locator('[data-replay-j="38"]')).toBeVisible();
  await expect(rows.nth(3).locator('[data-replay-j]')).toHaveCount(0);
  await expect(rows.nth(4).locator('[data-replay-j]')).toHaveCount(0);

  // More: the request has the cursor "next_max_id"; the rows of the next page go below, and the control goes away when there is no next page.
  await journal.locator('[data-journal-more]').click();
  await expect(rows).toHaveCount(7);
  expect(calls.some((c) => c.path === '/api/admin/federation/journal?max_id=35')).toBe(true);
  await expect(rows.nth(6)).toContainText('Update');
  await expect(journal.locator('[data-journal-more]')).toHaveCount(0);

  // Replay of a failed row: POST with an empty object; the row gets the new state and loses the control.
  await rows.nth(0).locator('[data-replay-j="40"]').click();
  await expect(rows.nth(0).locator('.claire-tag')).toHaveText('처리됨');
  await expect(rows.nth(0).locator('[data-replay-j]')).toHaveCount(0);
  const replayCall = calls.find((c) => c.method === 'POST' && c.path === '/api/admin/federation/journal/40/replay');
  expect(replayCall.body).toEqual({});
  await expect(page.locator('.claire-toast').last()).toContainText('새 상태: 처리됨');
  // The rows of the second page stay after the replay.
  await expect(rows).toHaveCount(7);
  // A replay that the server refuses: the catalog text of the code.
  await rows.nth(2).locator('[data-replay-j="38"]').click();
  await expect(page.locator('.claire-toast').last()).not.toContainText('journal_entry_not_replayable');
  await expect(page.locator('.claire-toast').last()).toContainText('이 저널 행은 다시 처리할 수 없습니다.');
  await expect(rows.nth(2).locator('[data-replay-j="38"]')).toBeEnabled();

  // The state filter: each state sends "status"; "all" sends no parameter.
  const chip = (value) => journal.locator('input[name="fed-journal-status"][value="' + value + '"]').locator('..');
  await expect(journal.locator('.claire-chip')).toHaveText(['전체', '수신됨', '처리됨', '실패', '거부됨']);
  for (const [state, count] of [['received', 1], ['processed', 1], ['failed', 1], ['refused', 3]]) {
    await chip(state).click();
    await expect(rows).toHaveCount(count);
    await expect(journal.locator('input[name="fed-journal-status"][value="' + state + '"]')).toBeChecked();
    expect(calls[calls.length - 1].path).toBe('/api/admin/federation/journal?status=' + state);
    await expect(journal.locator('[data-journal-more]')).toHaveCount(0);
  }
  await chip('all').click();
  await expect(rows).toHaveCount(6);
  expect(calls[calls.length - 1].path).toBe('/api/admin/federation/journal');
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('/admin/federation: the switch of the automatic contribution reads its state and sends the new state', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin4');
  const { calls } = await installApi(page);
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  const toggle = page.locator('#admin-fed-auto-contrib-toggle');
  await expect(toggle).toBeVisible();
  await expect(toggle).toBeChecked();
  // The switch has a visible label.
  await expect(page.locator('label[for="admin-fed-auto-contrib-toggle"]')).toBeVisible();
  await toggle.click();
  await expect.poll(() => calls.find((c) => c.method === 'PUT' && c.path === '/api/admin/auto-contribution')?.body).toEqual({ state: 'off' });
  await expect(toggle).not.toBeChecked();
  await expect(page.locator('.claire-toast').last()).toBeVisible();
  await toggle.click();
  await expect.poll(() => calls.filter((c) => c.method === 'PUT').map((c) => c.body)).toEqual([{ state: 'off' }, { state: 'on' }]);
  await expect(toggle).toBeChecked();
  await expectNoRawKeys(page);

  // Narrow screen: each tab can be reached and the controls of a panel are inside the screen.
  await page.setViewportSize({ width: 390, height: 800 });
  for (const id of ['known', 'journal']) {
    await tab(page, id).scrollIntoViewIfNeeded();
    await tab(page, id).click();
    await expect(panel(page, id)).toBeVisible();
  }
  const replayBox = await page.locator('#admin-federation-journal-host [data-replay-j]').first().boundingBox();
  expect(replayBox).not.toBeNull();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  await tab(page, 'known').click();
  const addBox = await page.locator('#admin-servers-add-btn').boundingBox();
  expect(addBox.x + addBox.width).toBeLessThanOrEqual(391);
  expect(errors).toEqual([]);
});

test('the step-up dialog of the shared request function: the catalog text for each error code, and the request goes one more time after the sign-in', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin5');
  const { calls } = await installApi(page, { reauth: true, reauthAnswers: [{ status: 403, error: 'invalid_password' }, { status: 409, error: 'password_not_set' }, { status: 429, error: 'too_many_attempts' }] });
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'known').click();
  const known = page.locator('#admin-federation-known-host');
  // Add a server: POST gives 401 "reauth_required", thus the dialog of shared_ui.js opens.
  await known.locator('#admin-servers-add-domain').fill('f.example');
  await known.locator('#admin-servers-add-btn').click();
  const dlg = page.locator('dialog.claire-dlg[open]');
  await expect(dlg).toBeVisible();
  await expect(dlg.locator('h2')).toContainText('최근 로그인이 필요합니다');
  await expect(dlg.locator('label[for="claire-stepup-pw"]')).toHaveText('계정 비밀번호');
  const pw = dlg.locator('#claire-stepup-pw');
  const err = dlg.locator('#claire-stepup-err');
  const submit = dlg.locator('.claire-dlg-foot .claire-btn.pri');
  await expect(err).toBeHidden();

  // 403 "invalid_password": the text of the catalog, and the field is marked as not valid.
  await pw.fill('wrong-password');
  await submit.click();
  await expect(err).toHaveText('비밀번호가 맞지 않습니다.');
  await expect(pw).toHaveAttribute('aria-invalid', 'true');
  await expect(dlg).toBeVisible();
  await expect(submit).toBeEnabled();
  // 409 "password_not_set". The Enter key in the field sends the form also after a failure.
  await pw.fill('wrong-password-2');
  await pw.press('Enter');
  await expect(err).toContainText('계정에 비밀번호가 없어');
  await expect(err).not.toContainText('password_not_set');
  // 429 "too_many_attempts": a text, not the code.
  await pw.press('Enter');
  await expect(err).toHaveText('시도가 너무 많습니다. 잠시 뒤에 다시 시도하세요.');
  await expectNoRawKeys(page);
  // The correct password: the dialog closes, and POST goes one more time with the same body.
  await pw.fill('e2e-password');
  await pw.press('Enter');
  await expect(dlg).toHaveCount(0);
  await expect(page.locator('.claire-toast').last()).toContainText('f.example 서버를 알려진 서버에 추가했습니다.');
  expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/federation/servers').map((c) => c.body)).toEqual([{ domain: 'f.example' }, { domain: 'f.example' }]);
  expect(calls.filter((c) => c.path === '/api/auth/reauth').map((c) => c.body)).toEqual([{ password: 'wrong-password' }, { password: 'wrong-password-2' }, { password: 'wrong-password-2' }, { password: 'e2e-password' }]);
  await expect(known.locator('[data-server-pick="f.example"]')).toBeVisible();
  await expect(known.locator('#admin-server-overview')).toContainText('f.example');
  expect(errors).toEqual([]);
});

test('the step-up dialog of the shared request function: a cancel sends no second request and shows the text of the cancel', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await authenticateOwner(page, 'fedadmin6');
  const { calls } = await installApi(page, { reauth: true });
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'journal').click();
  const journal = page.locator('#admin-federation-journal-host');
  await journal.locator('[data-replay-j="40"]').click();
  const dlg = page.locator('dialog.claire-dlg[open]');
  await expect(dlg).toBeVisible();
  await dlg.locator('.claire-dlg-foot .claire-btn.sec').click();
  await expect(dlg).toHaveCount(0);
  await expect(page.locator('.claire-toast').last()).toContainText('다시 로그인하지 않았습니다');
  expect(calls.filter((c) => c.method === 'POST' && c.path.endsWith('/replay'))).toHaveLength(1);
  expect(calls.some((c) => c.path === '/api/auth/reauth')).toBe(false);
  // The control is ready for a new attempt.
  await expect(journal.locator('[data-replay-j="40"]')).toBeEnabled();
});

test('/admin/federation: readiness checks GF1-GF20 in three groups with levels, not-applicable rows, warning items, the party of a failed answer, and the sidecar state', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin8');
  await installApi(page);
  const nowSec = Math.floor(Date.now() / 1000);
  await page.route((u) => u.pathname === '/api/admin/federation', (route) => {
    const items = [
      { id: 'GF1', name: 'Server mode allows federation', group: 'account', level: 'required', applies: true, passed: true, code: 'mode_network', detail: 'The server mode is network.', values: {} },
      { id: 'GF2', name: 'Sidecar heartbeat and contract version', group: 'account', level: 'required', applies: true, passed: true, code: 'heartbeat_ok', detail: 'Heartbeat ok.', values: { expected: '1' } },
      { id: 'GF3', name: 'Service key file', group: 'account', level: 'required', applies: true, passed: true, code: 'service_key_ok', detail: 'Service key ok.', values: {} },
      { id: 'GF4', name: 'Master key', group: 'account', level: 'required', applies: true, passed: true, code: 'master_key_ok', detail: 'Master key ok.', values: {} },
      { id: 'GF5', name: 'Canonical origin uses HTTPS in production', group: 'account', level: 'required', applies: true, passed: true, code: 'https_ok', detail: 'HTTPS ok.', values: {} },
      { id: 'GF6', name: 'Sidecar public self-check', group: 'account', level: 'required', applies: true, passed: true, code: 'webfinger_self_check_ok', detail: 'WebFinger ok.', values: {} },
      { id: 'GF7', name: 'OAuth metadata through the public origin', group: 'account', level: 'required', applies: true, passed: true, code: 'oauth_metadata_ok', detail: 'Metadata ok.', values: {} },
      // A failed item has the code of the party that answered (FEDERATION_GO_LIVE_DESIGN.md Section 5.3) and the values of its text.
      { id: 'GF8', name: 'Knowledge federation paths reach this sidecar', group: 'knowledge', level: 'required', applies: true, passed: false, code: 'intermediary', detail: 'An intermediary answered.', values: { path: '/ap/kb', party: 'intermediary', source: 'sidecar', status: 403, server: 'waf', paths: '/ap/kb, /ap/themes' } },
      { id: 'GF9', name: 'Signed request through the public origin', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'signed_ok', detail: 'Signed ok.', values: {} },
      { id: 'GF10', name: 'Inbox body of the largest size through the public origin', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'inbox_body_ok', detail: 'Inbox body ok.', values: { bytes: 1040384 } },
      { id: 'GF11', name: 'Knowledge federation loops of the sidecar make progress', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'loops_ok', detail: 'Loops ok.', values: {} },
      { id: 'GF12', name: 'Actor keys can be decrypted', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'actor_keys_empty', detail: 'No actor key yet.', values: {} },
      { id: 'GF13', name: 'Settings of the knowledge federation and the public name', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'settings_ok', detail: 'Settings ok.', values: {} },
      { id: 'GF14', name: 'First-contact documents through the public origin', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'first_contact_ok', detail: 'First contact ok.', values: {} },
      { id: 'GF15', name: 'Knowledge base actor document through the public origin', group: 'knowledge', level: 'required', applies: false, passed: true, code: 'no_shared_kb', detail: 'There is no shared knowledge base.', values: {} },
      { id: 'GF16', name: 'Collections refuse an unsigned read', group: 'knowledge', level: 'required', applies: true, passed: true, code: 'collections_refused_unsigned', detail: 'Collections refuse.', values: {} },
      { id: 'GF17', name: 'JSON-LD context and vocabulary page through the public origin', group: 'knowledge', level: 'warning', applies: true, passed: false, code: 'ns_context_failed', detail: 'Missing CORS header.', values: { problem: 'missing header Access-Control-Allow-Origin: *' } },
      { id: 'GF18', name: 'The checks take the path of other servers', group: 'operation', level: 'warning', applies: true, passed: false, code: 'public_host_private', detail: 'Private address.', values: { host: 'claire.example.com', address: '192.168.10.5', source: 'sidecar' } },
      { id: 'GF19', name: 'Other servers reach this server', group: 'operation', level: 'warning', applies: true, passed: false, code: 'no_inbound', detail: 'No request.', values: { host: 'claire.example.com', rejected: 0 } },
      { id: 'GF20', name: 'Deliveries to other servers succeed', group: 'operation', level: 'warning', applies: false, passed: true, code: 'no_deliveries', detail: 'No delivery.', values: {} },
    ];
    return json(route, {
      mode: 'network',
      readiness: { passed: false, items },
      heartbeat: {
        received_at: nowSec - 3,
        contract_version: '1.13',
        sidecar_version: '0.1.0',
        queue_depth: 0,
        marker: '5b1f6f0e-3c56-4d0a-9d55-0c1a2b3c4d5e',
        public_host: { host: 'claire.example.com', addresses: [{ address: '192.168.10.5', class: 'private' }], error: null },
        self_check: { ok: true, checked_at: nowSec - 3, answer: null },
        knowledge_self_check: { checked_at: nowSec - 3, failed_paths: ['/ap/kb', '/ap/themes'], answers: [], signed: { draft_cavage: { result: 'ok', answer: null }, rfc9421: { result: 'ok', answer: null } } },
        traffic: { window_seconds: 86400, inbound_verified: { count: 4, hosts: 2, last_at: nowSec - 60 }, inbound_rejected: { count: 1, last_at: nowSec - 90 }, deliveries: { succeeded: 3, failed: { dns: 0, tls: 0, timeout: 2, http_4xx: 0, http_5xx: 0, other: 0 }, last_success_at: nowSec - 30 } },
        loops: {
          knowledge_reads: { running: false, progress_at: nowSec - 12, error: null, error_at: null },
          knowledge_exchange: { running: false, progress_at: nowSec - 40, error: 'ECONNREFUSED', error_at: nowSec - 20 },
        },
      },
    });
  });

  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#admin-federation-readiness-result')).toContainText('통과하지 못한 필수 준비 검사가 있습니다.');
  await expect(page.locator('[data-readiness-group="account"]')).toContainText('계정 연합 (GF1–GF7)');
  await expect(page.locator('[data-readiness-group-summary="account"]')).toContainText('필수 7/7 통과');
  await expect(page.locator('[data-readiness-group="knowledge"]')).toContainText('공유 지식 연합 (GF8–GF17)');
  await expect(page.locator('[data-readiness-group-summary="knowledge"]')).toContainText('필수 7/8 통과');
  await expect(page.locator('[data-readiness-group-summary="knowledge"]')).toContainText('1개 실패');
  await expect(page.locator('[data-readiness-group-summary="knowledge"]')).toContainText('경고 1개');
  await expect(page.locator('[data-readiness-group-summary="knowledge"]')).toContainText('1개 해당 없음');

  // Federation has no switch: the checks of the documents apply at once. GF15 needs a shared knowledge base.
  await expect(page.locator('tr[data-readiness-item="GF14"]')).toHaveAttribute('data-readiness-applies', '1');
  const gf15 = page.locator('tr[data-readiness-item="GF15"]');
  await expect(gf15).toHaveAttribute('data-readiness-applies', '0');
  await expect(gf15).toContainText('해당 없음');
  // The state card has no control that turns federation on or off.
  await expect(page.locator('#admin-federation-switch')).toContainText('켜짐 · 항상');
  await expect(page.locator('[data-federation-switch]')).toHaveCount(0);

  const gf17 = page.locator('tr[data-readiness-item="GF17"]');
  await expect(gf17).toHaveAttribute('data-readiness-level', 'warning');
  await expect(gf17).toHaveAttribute('data-readiness-passed', '0');
  await expect(gf17).toContainText('경고');
  await expect(gf17).toContainText('실패');

  // The failed item tells which party answered, what to do, and all failed paths.
  const gf8 = page.locator('tr[data-readiness-item="GF8"]');
  await expect(gf8).toHaveAttribute('data-readiness-passed', '0');
  await expect(gf8).toContainText('중간 장비가 /ap/kb에 HTTP 403로 응답했습니다 (Server: waf).');
  await expect(gf8).toContainText('WAF라면 로그에서 규칙 ID를 찾으세요.');
  await expect(gf8).toContainText('실패한 경로: /ap/kb, /ap/themes.');

  // The third group has the path and the traffic checks. They are warnings.
  await expect(page.locator('[data-readiness-group="operation"]')).toContainText('경로와 트래픽 (GF18–GF20)');
  await expect(page.locator('[data-readiness-group-summary="operation"]')).toContainText('경고 2개');
  await expect(page.locator('[data-readiness-group-summary="operation"]')).toContainText('1개 해당 없음');
  await expect(page.locator('tr[data-readiness-item="GF19"]')).toContainText('@username@claire.example.com');
  const gf18 = page.locator('tr[data-readiness-item="GF18"]');
  await expect(gf18).toHaveAttribute('data-readiness-level', 'warning');
  await expect(gf18).toContainText('공개 호스트 claire.example.com가 sidecar에서 사설 주소 192.168.10.5로 해석됩니다.');
  await expect(gf18).toContainText('ops/federation_outside_probe.sh');

  // The sidecar card shows the path record and the traffic counters of the heartbeat.
  await expect(page.locator('#admin-federation-heartbeat [data-sidecar-row="public_host"]')).toContainText('192.168.10.5 (private)');
  await expect(page.locator('#admin-federation-heartbeat [data-sidecar-row="traffic_inbound"]')).toContainText('서버 2곳에서 4건 검증 · 검증 실패 1건');
  await expect(page.locator('#admin-federation-heartbeat [data-sidecar-row="traffic_deliveries"]')).toContainText('성공 3건 · 실패한 시도 2건');

  await expect(page.locator('#admin-federation-heartbeat [data-sidecar-loop="knowledge_reads"]')).toContainText('없음');
  await expect(page.locator('#admin-federation-heartbeat [data-sidecar-loop="knowledge_exchange"]')).toContainText('ECONNREFUSED');
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('/admin/federation: the Flag reports queue lists open reports, resolves/dismisses with note, filters, and links to Known Servers', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  const errors = watchErrors(page);
  await authenticateOwner(page, 'fedadmin6');
  const { calls } = await installApi(page, { reportPages: true });
  await page.goto('/admin/federation', { waitUntil: 'domcontentloaded' });
  await tab(page, 'reports').click();

  const host = page.locator('#admin-federation-reports-host');
  const rows = host.locator('tbody tr');
  await expect(rows).toHaveCount(1);
  await expect(rows.nth(0)).toContainText('@bad@spam.example');
  await expect(rows.nth(0)).toContainText('<script>window.__pwned=1</script>');
  expect(await page.evaluate(() => window.__pwned)).toBeUndefined();

  // Pagination: load more reports
  await host.locator('[data-reports-more]').click();
  await expect(rows).toHaveCount(2);
  expect(calls.some((c) => c.path === '/api/admin/federation/reports?status=open&cursor=page-2')).toBe(true);

  // Resolve first report with a note
  await rows.nth(0).locator('[data-report-act="resolve"][data-report-id="r1"]').click();
  const dlg = page.locator('#admin-report-decide-dialog');
  await expect(dlg).toHaveAttribute('open', '');
  await dlg.locator('#admin-report-note').fill('Verified spam');
  await dlg.locator('.claire-btn.pri').click();
  await expect(dlg).toHaveCount(0);
  expect(calls.find((c) => c.method === 'POST' && c.path === '/api/admin/federation/reports/r1/resolve')?.body).toEqual({ note: 'Verified spam' });
  await expect(rows).toHaveCount(1);

  // Dismiss second report
  await rows.nth(0).locator('[data-report-act="dismiss"][data-report-id="r2"]').click();
  await page.locator('#admin-report-decide-dialog .claire-btn.pri').click();
  expect(calls.find((c) => c.method === 'POST' && c.path === '/api/admin/federation/reports/r2/dismiss')?.body).toEqual({});
  await expect(rows).toHaveCount(1);
  await expect(rows.nth(0)).toContainText('신고가 없습니다.');

  // Switch to resolved filter and jump to Known Servers via domain rule button
  await host.locator('input[name="fed-report-status"][value="resolved"]').locator('..').click();
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText('Verified spam');
  await rows.nth(0).locator('[data-report-domain-rule="b.example"]').click();
  await expect(tab(page, 'known')).toHaveAttribute('aria-selected', 'true');
  await expect(panel(page, 'known')).toBeVisible();
  await expect(page.locator('#admin-servers-q')).toHaveValue('b.example');
  await expect(page.locator('#admin-server-overview')).toContainText('b.example');

  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});
