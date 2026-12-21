// The tab "Known servers" of /admin/federation (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 10 and 11) against the real routes of the E2E server, with no mock of its API.
// The data: beforeAll runs e2e/support/seed_federation_servers.py, which makes the known servers and the moderation rules with the store functions (a Claire server, a server of other software, a server that is not verified, a failing server, an unavailable server, a server with the rule "limit", a server for the purge, and a rule whose domain is not a known server).
// The tests run in the sequence of the file: each test changes other servers, and the screenshots come before the changes.
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

// An external server (CLAIRE_E2E_BASE_URL) has no local database for the seed.
test.skip(Boolean(process.env.CLAIRE_E2E_BASE_URL), 'An external server has no local database for the seed.');

const REPO_ROOT = path.resolve(__dirname, '..');
const PYTHON = process.env.CLAIRE_E2E_PYTHON || path.join(REPO_ROOT, '.venv', 'bin', 'python');
const TOKEN = 'e2e-fedservers1-token-0123456789abc';
const ALL = ['big.social.example', 'fedi.old.example', 'gone.example', 'kbase.claire.example', 'lab.claire.example', 'loud.example', 'spam.example', 'unsigned.example'];

test.beforeAll(() => {
  const env = { ...process.env, PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src', CLAIRE_DB_PATH: process.env.CLAIRE_DB_PATH || 'data/e2e.db' };
  execFileSync(PYTHON, [path.join(REPO_ROOT, 'e2e', 'support', 'seed_federation_servers.py')], { cwd: REPO_ROOT, env, stdio: 'pipe' });
});

// Record each JavaScript error, each answer with a status of 400 or more, and each request that failed.
function watchPage(page) {
  const errors = watchErrors(page);
  page.on('response', (res) => { if (res.status() >= 400) errors.push('response: ' + res.status() + ' ' + res.request().method() + ' ' + res.url()); });
  page.on('requestfailed', (req) => errors.push('requestfailed: ' + req.method() + ' ' + req.url() + ' ' + (req.failure() ? req.failure().errorText : '')));
  return errors;
}

async function openTab(page) {
  await authenticateWithCookie(page, TOKEN, '/admin/federation');
  await page.locator('#admin-federation-tabs [role="tab"][data-tab="known"]').click();
  await expect(page.locator('#admin-federation-tabs [role="tabpanel"][data-tabpanel="known"]')).toBeVisible();
  await expect(page.locator('#admin-servers-list [data-server-pick]').first()).toBeVisible();
}

const row = (page, domain) => page.locator(`#admin-servers-list [data-server-pick="${domain}"]`);
const chip = (page, name) => page.locator(`#admin-servers-filters label[data-server-filter="${name}"]`);
const chipCount = (page, name) => page.locator(`#admin-servers-filters b[data-server-filter-count="${name}"]`);
const toast = (page) => page.locator('.claire-toast').last();

async function pick(page, domain) {
  await row(page, domain).click();
  await expect(row(page, domain)).toHaveAttribute('aria-current', 'true');
  await expect(page.locator('#admin-server-overview')).toContainText(domain);
}

async function listed(page) {
  return page.locator('#admin-servers-list [data-server-pick]').evaluateAll((els) => els.map((el) => el.getAttribute('data-server-pick')));
}

test('known servers: the list with the badges of each kind, the filter chips with their numbers, the search, and add a domain', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchPage(page);
  await openTab(page);
  // The Korean name of the tab and of the toolbar card.
  await expect(page.locator('#admin-federation-tabs [role="tab"][data-tab="known"]')).toHaveText(/알려진 서버/);
  await expect(page.locator('#admin-servers-toolbar h2')).toContainText('알려진 서버');

  // The list: the known servers and the domain with a rule only, in the order of the domain.
  await expect.poll(() => listed(page)).toEqual(ALL);
  // The first row is the selected one.
  await expect(row(page, ALL[0])).toHaveAttribute('aria-current', 'true');
  const badges = async (domain) => row(page, domain).locator('[data-server-badge]').evaluateAll((els) => els.map((el) => el.getAttribute('data-server-badge')));
  expect(await badges('kbase.claire.example')).toEqual(['claire']);
  expect(await badges('lab.claire.example')).toEqual(['claire', 'failing']);
  expect(await badges('fedi.old.example')).toEqual(['unavailable']);
  expect(await badges('loud.example')).toEqual(['limit']);
  expect(await badges('spam.example')).toEqual(['suspend', 'rule_only']);
  expect(await badges('unsigned.example')).toEqual(['unverified']);
  expect(await badges('big.social.example')).toEqual([]);
  expect(await badges('gone.example')).toEqual([]);
  await expect(row(page, 'kbase.claire.example')).toContainText('claire-bible 0.42.0');
  await expect(row(page, 'kbase.claire.example').locator('[data-server-badge="claire"]')).toHaveText('Claire');
  await expect(row(page, 'lab.claire.example').locator('[data-server-badge="failing"]')).toHaveText('실패 중 3/7일');
  await expect(row(page, 'fedi.old.example').locator('[data-server-badge="unavailable"]')).toHaveText('사용 불가');
  await expect(row(page, 'loud.example').locator('[data-server-badge="limit"]')).toHaveText('제한');
  await expect(row(page, 'spam.example').locator('[data-server-badge="suspend"]')).toHaveText('정지');
  await expect(row(page, 'spam.example').locator('[data-server-badge="rule_only"]')).toHaveText('규칙만');
  await expect(row(page, 'spam.example')).toContainText('중재 규칙만 있음');
  await expect(row(page, 'unsigned.example').locator('[data-server-badge="unverified"]')).toHaveText('검증 안 됨');
  await expect(row(page, 'unsigned.example')).toContainText('아직 읽지 않음');
  await expect(row(page, 'big.social.example')).toContainText('mastodon 4.5.3');

  // Each filter chip: its Korean text, its number, and the rows of the filter. The number is the number of rows.
  const expected = {
    all: { text: '전체', domains: ALL },
    claire: { text: 'Claire 서버', domains: ['kbase.claire.example', 'lab.claire.example'] },
    failing: { text: '실패 중', domains: ['lab.claire.example'] },
    unavailable: { text: '사용 불가', domains: ['fedi.old.example'] },
    limit: { text: '제한', domains: ['loud.example'] },
    suspend: { text: '정지', domains: ['spam.example'] },
    unverified: { text: '검증 안 됨', domains: ['unsigned.example'] }
  };
  await expect(page.locator('#admin-servers-filters label[data-server-filter]')).toHaveCount(7);
  for (const [name, want] of Object.entries(expected)) {
    await expect(chip(page, name)).toContainText(want.text);
    await expect(chipCount(page, name)).toHaveText(String(want.domains.length));
  }
  for (const name of ['claire', 'failing', 'unavailable', 'limit', 'suspend', 'unverified', 'all']) {
    await chip(page, name).click();
    await expect(chip(page, name).locator('input[type="radio"]')).toBeChecked();
    await expect.poll(() => listed(page), { message: 'rows of the filter ' + name }).toEqual(expected[name].domains);
    // One row is the selected one: the selected server when it is in the filter, else the first row. The detail shows it.
    const current = page.locator('#admin-servers-list [data-server-pick][aria-current="true"]');
    await expect(current).toHaveCount(1);
    const selected = await current.getAttribute('data-server-pick');
    expect(expected[name].domains).toContain(selected);
    await expect(page.locator('#admin-server-overview')).toContainText(selected);
  }

  // The search: a part of the domain or of the software name. The numbers of the chips do not change.
  const search = page.locator('#admin-servers-q');
  await search.fill('claire');
  await expect.poll(() => listed(page)).toEqual(['kbase.claire.example', 'lab.claire.example']);
  await search.fill('mastodon');
  await expect.poll(() => listed(page)).toEqual(['big.social.example', 'fedi.old.example']);
  await expect(chipCount(page, 'all')).toHaveText('8');
  await search.fill('MISSKEY');
  await expect.poll(() => listed(page)).toEqual(['loud.example']);
  await search.fill('no-such-server');
  await expect.poll(() => listed(page)).toEqual([]);
  await expect(page.locator('#admin-servers-list [data-servers-empty]')).toHaveText('이 조건에 맞는 서버가 없습니다.');
  await expect(page.locator('#admin-servers-detail [data-server-none]')).toHaveText('서버를 선택하세요.');
  // The search and a filter together.
  await search.fill('example');
  await chip(page, 'claire').click();
  await expect.poll(() => listed(page)).toEqual(['kbase.claire.example', 'lab.claire.example']);
  await chip(page, 'all').click();
  await search.fill('');
  await expect.poll(() => listed(page)).toEqual(ALL);

  // Add a domain: the stored form is lowercase; the new server is the selected one, with the source "admin".
  await page.locator('#admin-servers-add-domain').fill('New.Example');
  await page.locator('#admin-servers-add-btn').click();
  await expect(toast(page)).toContainText('new.example 서버를 알려진 서버에 추가했습니다.');
  await expect(row(page, 'new.example')).toHaveAttribute('aria-current', 'true');
  await expect(chipCount(page, 'all')).toHaveText('9');
  await expect(page.locator('#admin-servers-add-domain')).toHaveValue('');
  await expect(page.locator('#admin-server-overview [data-server-field="source"]')).toHaveText('관리자가 도메인을 추가함');
  await expect(page.locator('#admin-server-overview [data-server-field="software"]')).toHaveText('아직 읽지 않음');
  // The same domain again: the text tells that the server is known; no second row.
  await page.locator('#admin-servers-add-domain').fill('new.example');
  await page.locator('#admin-servers-add-btn').click();
  await expect(toast(page)).toContainText('new.example 서버는 이미 알려진 서버입니다.');
  await expect(row(page, 'new.example')).toHaveCount(1);
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('known servers: the detail subcards of a Claire server, a server of other software, a server that is not verified, a failing server, a server with "limit", and a rule without a known server', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchPage(page);
  await openTab(page);

  // The subcards in the sequence of the design: overview, availability, moderation, knowledge federation, purge.
  await pick(page, 'kbase.claire.example');
  const detail = page.locator('#admin-servers-detail');
  expect(await detail.locator(':scope > *').evaluateAll((els) => els.map((el) => el.id))).toEqual(['admin-server-overview', 'admin-server-availability', 'admin-server-moderation', 'admin-server-knowledge', 'admin-server-purge']);
  // Each subcard keeps its head above its body in the narrow detail column: the shell does not split one into two columns.
  await expect(detail.locator('#admin-server-availability')).toBeVisible();
  // The shell enhances new cards after a mutation: wait for it, then look.
  await page.waitForTimeout(300);
  await expect(detail.locator('.is-split')).toHaveCount(0);
  const field = (name) => detail.locator(`[data-server-field="${name}"]`);
  await expect(field('software')).toHaveText('claire-bible 0.42.0 · 서버 액터 확인됨');
  await expect(field('source')).toHaveText('그 서버의 계정이 이 서버에 기여함');
  await expect(field('created')).not.toHaveText('—');
  await expect(field('last_contact')).not.toHaveText('—');
  await expect(field('last_rejected')).toHaveText('—');
  await expect(field('last_read')).not.toHaveText('—');
  await expect(detail.locator('#admin-server-overview [data-server-count]')).toHaveCount(7);
  await expect(detail.locator('#admin-server-read')).toHaveText('지금 읽기');
  await expect(detail.locator('[data-server-availability]')).toHaveAttribute('data-server-availability', 'available');
  await expect(detail.locator('[data-server-availability]')).toHaveText('사용 가능');
  await expect(detail.locator('.console-days .console-day')).toHaveCount(7);
  await expect(detail.locator('.console-days .console-day.is-on')).toHaveCount(0);
  await expect(detail.locator('#admin-server-restart')).toHaveCount(0);
  await expect(detail.locator('#admin-server-severity input[name="severity"][value="none"]')).toBeChecked();
  await expect(detail.locator('#admin-server-moderation-save')).toBeDisabled();
  await expect(detail.locator('#admin-server-moderation-remove')).toHaveCount(0);
  await expect(detail.locator('[data-server-knowledge="claire"]')).toBeVisible();
  await expect(field('server_actor')).toHaveText('https://kbase.claire.example/ap/actors/server');
  await expect(field('kb_count')).toHaveText('3');
  await expect(field('root_page')).toHaveText('표시함');
  await expect(detail.locator('#admin-server-purge-open')).toBeVisible();
  await expect(detail.locator('#admin-server-purge [data-purge-counts] li')).toHaveCount(19);
  // The Korean texts of the severities.
  await expect(detail.locator('#admin-server-severity [data-severity-option] strong')).toHaveText(['없음', '제한', '정지']);
  await expect(detail.locator('#admin-server-severity [data-severity-option="limit"]')).toContainText('이 도메인 계정의 게시물은 그 계정을 팔로우하지 않는 사람에게 보이지 않습니다.');
  await expect(detail.locator('#admin-server-severity [data-severity-option="suspend"]')).toContainText('이 도메인 계정의 모든 콘텐츠, 미디어, 프로필 데이터를 이 서버에서 삭제합니다.');
  await expectNoRawKeys(page);

  // A server of other software: NodeInfo data, and one line instead of the knowledge federation.
  await pick(page, 'big.social.example');
  await expect(field('software')).toHaveText('mastodon 4.5.3');
  await expect(field('source')).toContainText('목록이 모든 서버를 담기 전부터');
  await expect(detail.locator('[data-server-knowledge="none"]')).toHaveText(/Claire Bible 서버가 아닙니다/);
  await expect(detail.locator('[data-server-knowledge="claire"]')).toHaveCount(0);

  // A server that is not verified: the note, the refusal with its reason and count, and no software.
  await pick(page, 'unsigned.example');
  await expect(detail.locator('[data-server-note="unverified"]')).toContainText('서명이 검증된 접촉이 아직 없습니다.');
  await expect(field('last_rejected')).toContainText('서명 검증 실패');
  await expect(field('last_rejected')).toContainText('누적 3건');
  await expect(field('source')).toHaveText('이 서버가 그 서버의 요청을 거부함');
  await expect(field('software')).toHaveText('아직 읽지 않음');
  await expect(field('last_contact')).toHaveText('—');

  // A failing server: three marks of seven, the dates, and no restart.
  await pick(page, 'lab.claire.example');
  await expect(detail.locator('[data-server-availability]')).toHaveAttribute('data-server-availability', 'failing');
  await expect(detail.locator('[data-server-availability]')).toHaveText('실패 중');
  await expect(detail.locator('.console-days .console-day.is-on')).toHaveCount(3);
  await expect(detail.locator('.console-days')).not.toHaveClass(/is-full/);
  await expect(field('failure_days')).toContainText('3 / 7일');
  await expect(field('failing_since')).toContainText('마지막 오류 timeout');
  await expect(field('last_success')).not.toHaveText('—');
  await expect(detail.locator('#admin-server-restart')).toHaveCount(0);
  await expect(detail.locator('#admin-server-availability')).toContainText('성공 없이 실패한 날이 7일이 되면 사용 불가가 됩니다.');

  // A server with "limit": the stored rule in the form, and the root page note of a Claire server is not here.
  await pick(page, 'loud.example');
  await expect(detail.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'limit');
  await expect(detail.locator('#admin-server-severity input[value="limit"]')).toBeChecked();
  await expect(detail.locator('#admin-server-reject-media')).toBeChecked();
  await expect(detail.locator('#admin-server-reject-reports')).not.toBeChecked();
  await expect(detail.locator('#admin-server-obfuscate')).not.toBeChecked();
  await expect(detail.locator('#admin-server-note')).toHaveValue('멘션 스팸이 반복됨');
  await expect(detail.locator('#admin-server-moderation-remove')).toBeVisible();
  await expect(detail.locator('#admin-server-overview [data-server-count="followers"]')).toContainText('1');

  // A rule without a known server: the note, the rule "suspend" with the two switches that have no effect not active, and no availability card.
  await pick(page, 'spam.example');
  await expect(detail.locator('[data-server-note="rule_only"]')).toBeVisible();
  await expect(detail.locator('#admin-server-availability')).toHaveCount(0);
  await expect(detail.locator('#admin-server-read')).toHaveCount(0);
  await expect(detail.locator('#admin-server-severity input[value="suspend"]')).toBeChecked();
  await expect(detail.locator('#admin-server-reject-media')).toBeDisabled();
  await expect(detail.locator('#admin-server-reject-reports')).toBeDisabled();
  await expect(detail.locator('#admin-server-obfuscate')).toBeChecked();
  await expect(detail.locator('#admin-server-obfuscate')).toBeEnabled();
  await expect(detail.locator('code[data-obfuscated-domain]')).toHaveText('s***.example');
  await expect(detail.locator('#admin-server-public-comment')).toHaveValue('스팸');
  await expect(detail.locator('[data-server-knowledge="none"]')).toBeVisible();
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('known servers: screenshots for the owner in Korean, in the light and the dark theme', async ({ browser }, testInfo) => {
  test.setTimeout(120_000);
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ serviceWorkers: 'block', locale: 'ko-KR', viewport: { width: 1360, height: 1000 }, deviceScaleFactor: 2 });
    await context.addInitScript((value) => { try { localStorage.setItem('claireColorScheme', value); } catch (_err) { /* no storage */ } }, theme);
    const page = await context.newPage();
    const errors = watchPage(page);
    await openTab(page);
    await expect(page.locator('html')).toHaveAttribute('data-color-scheme', theme);
    const shot = (name) => testInfo.outputPath(`${name}-${theme}.png`);
    // Wait for the end of each transition and the end of the toasts.
    const settle = () => page.waitForTimeout(400);

    await pick(page, 'kbase.claire.example');
    await settle();
    await page.locator('#admin-federation-known-host').screenshot({ path: shot('servers-list-claire'), animations: 'disabled' });

    await pick(page, 'fedi.old.example');
    await expect(page.locator('#admin-server-restart')).toBeVisible();
    await settle();
    await page.locator('#admin-federation-known-host').screenshot({ path: shot('server-unavailable'), animations: 'disabled' });

    await pick(page, 'loud.example');
    await settle();
    await page.locator('#admin-server-moderation').screenshot({ path: shot('moderation-limit'), animations: 'disabled' });

    // The suspend dialog of loud.example; a cancel sends no change.
    await page.locator('#admin-server-severity [data-severity-option="suspend"]').click();
    await page.locator('#admin-server-moderation-save').click();
    const suspendDialog = page.locator('#admin-server-suspend-dialog');
    await expect(suspendDialog).toBeVisible();
    await settle();
    await page.screenshot({ path: shot('suspend-dialog'), animations: 'disabled' });
    await suspendDialog.locator('.claire-dlg-foot .claire-btn.sec').click();
    await expect(suspendDialog).toHaveCount(0);

    await page.locator('#admin-server-purge-open').click();
    const purgeDialog = page.locator('#admin-server-purge-dialog');
    await expect(purgeDialog).toBeVisible();
    await settle();
    await page.screenshot({ path: shot('purge-dialog'), animations: 'disabled' });
    await purgeDialog.locator('.claire-dlg-foot .claire-btn.sec').click();
    await expect(purgeDialog).toHaveCount(0);
    expect(errors).toEqual([]);
    await context.close();
  }
});

test('known servers: a rule change to "limit" with the three switches and the texts, a change to "suspend" through the confirmation, and the removal of the rule', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchPage(page);
  await openTab(page);
  await pick(page, 'big.social.example');
  const form = page.locator('#admin-server-moderation');
  const save = form.locator('#admin-server-moderation-save');
  const media = form.locator('#admin-server-reject-media');
  const reports = form.locator('#admin-server-reject-reports');
  const obfuscate = form.locator('#admin-server-obfuscate');
  await expect(form.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'none');
  await expect(save).toBeDisabled();
  await expect(form.locator('code[data-obfuscated-domain]')).toHaveText('b**.s*****.example');

  // "limit" with the three switches, the private note, and the public comment.
  await form.locator('#admin-server-severity [data-severity-option="limit"]').click();
  await expect(form.locator('input[name="severity"][value="limit"]')).toBeChecked();
  await expect(save).toBeEnabled();
  await media.check();
  await reports.check();
  await obfuscate.check();
  await form.locator('#admin-server-note').fill('광고 계정이 많음');
  await form.locator('#admin-server-public-comment').fill('광고');
  await save.click();
  await expect(toast(page)).toContainText('big.social.example: 중재 규칙을 저장했습니다.');
  await expect(form.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'limit');
  await expect(form.locator('[data-server-severity]')).toHaveText('제한');
  await expect(media).toBeChecked();
  await expect(reports).toBeChecked();
  await expect(obfuscate).toBeChecked();
  await expect(form.locator('#admin-server-note')).toHaveValue('광고 계정이 많음');
  await expect(form.locator('#admin-server-public-comment')).toHaveValue('광고');
  await expect(save).toBeDisabled();
  await expect(row(page, 'big.social.example').locator('[data-server-badge="limit"]')).toHaveText('제한');
  await expect(chipCount(page, 'limit')).toHaveText('2');
  const stored = await page.evaluate(() => fetch('/api/admin/federation/servers/big.social.example', { credentials: 'same-origin' }).then((r) => r.json()));
  expect(stored.rule).toMatchObject({ severity: 'limit', reject_media: true, reject_reports: true, obfuscate: true, obfuscated_domain: 'b**.s*****.example', note: '광고 계정이 많음', public_comment: '광고' });

  // "suspend": the two switches that have no effect are off and not active at once; the obfuscation stays.
  await form.locator('#admin-server-severity [data-severity-option="suspend"]').click();
  await expect(media).toBeDisabled();
  await expect(reports).toBeDisabled();
  await expect(media).not.toBeChecked();
  await expect(reports).not.toBeChecked();
  await expect(obfuscate).toBeEnabled();
  await expect(obfuscate).toBeChecked();
  // The confirmation lists what is deleted. A cancel sends no change.
  await save.click();
  const dialog = page.locator('#admin-server-suspend-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('h2')).toContainText('big.social.example 서버 정지');
  // The keys of server_purge.suspend_counts: the data of the accounts of the domain and the records of the knowledge federation.
  expect(await dialog.locator('[data-suspend-counts] li').evaluateAll((els) => els.map((el) => el.getAttribute('data-deleted-key')))).toEqual(['followers', 'following', 'timeline_items', 'opinions', 'reactions', 'quote_authorizations', 'notifications', 'media_entries', 'knowledge_bases', 'listed_documents', 'kb_followers']);
  await expect(dialog).toContainText('지식베이스에 들어온 문서 사본은 남고, 개정만 멈춥니다.');
  await expectNoRawKeys(page);
  await dialog.locator('.claire-dlg-foot .claire-btn.sec').click();
  await expect(dialog).toHaveCount(0);
  await expect(form.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'limit');
  await save.click();
  await expect(dialog).toBeVisible();
  await dialog.locator('#admin-server-suspend-confirm').click();
  await expect(dialog).toHaveCount(0);
  await expect(toast(page)).toContainText('big.social.example: 중재 규칙을 저장했습니다.');
  await expect(form.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'suspend');
  await expect(form.locator('input[name="severity"][value="suspend"]')).toBeChecked();
  await expect(media).toBeDisabled();
  await expect(reports).toBeDisabled();
  await expect(media).not.toBeChecked();
  await expect(reports).not.toBeChecked();
  await expect(obfuscate).toBeChecked();
  await expect(row(page, 'big.social.example').locator('[data-server-badge="suspend"]')).toHaveText('정지');
  await expect(row(page, 'big.social.example').locator('[data-server-badge="limit"]')).toHaveCount(0);
  await expect(chipCount(page, 'suspend')).toHaveText('2');
  await expect(chipCount(page, 'limit')).toHaveText('1');
  // A suspended server is not read, and its availability does not change.
  await expect(page.locator('#admin-server-read')).toHaveCount(0);
  await expect(page.locator('#admin-server-availability')).toContainText('정지된 서버로는 전달을 만들지 않으므로');

  // Remove the rule through its dialog: no badge, the numbers go back, and "Read now" comes back.
  await form.locator('#admin-server-moderation-remove').click();
  const removeDialog = page.locator('#admin-server-remove-rule-dialog');
  await expect(removeDialog).toBeVisible();
  await expect(removeDialog.locator('h2')).toContainText('big.social.example');
  await removeDialog.locator('.claire-dlg-foot .claire-btn.pri').click();
  await expect(removeDialog).toHaveCount(0);
  await expect(toast(page)).toContainText('big.social.example: 중재 규칙을 삭제했습니다.');
  await expect(form.locator('[data-server-severity]')).toHaveAttribute('data-server-severity', 'none');
  await expect(form.locator('#admin-server-moderation-remove')).toHaveCount(0);
  await expect(row(page, 'big.social.example').locator('[data-server-badge]')).toHaveCount(0);
  await expect(chipCount(page, 'suspend')).toHaveText('1');
  await expect(page.locator('#admin-server-read')).toBeVisible();
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('known servers: "Restart deliveries" ends the state "unavailable"', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchPage(page);
  await openTab(page);
  await pick(page, 'fedi.old.example');
  const card = page.locator('#admin-server-availability');
  await expect(card.locator('[data-server-availability]')).toHaveAttribute('data-server-availability', 'unavailable');
  await expect(card.locator('.console-days.is-full .console-day.is-on')).toHaveCount(7);
  await expect(card.locator('[data-server-field="unavailable_at"]')).not.toHaveText('—');
  await expect(card).toContainText('이 도메인으로는 전달을 만들지 않습니다.');
  // The sidecar reads no server that is unavailable: no "Read now".
  await expect(page.locator('#admin-server-read')).toHaveCount(0);
  await expect(card.locator('#admin-server-restart')).toHaveText('전달 재시작');
  await card.locator('#admin-server-restart').click();
  await expect(toast(page)).toContainText('fedi.old.example 전달을 재시작했습니다.');
  await expect(card.locator('[data-server-availability]')).toHaveAttribute('data-server-availability', 'available');
  await expect(card.locator('[data-server-availability]')).toHaveText('사용 가능');
  await expect(card.locator('#admin-server-restart')).toHaveCount(0);
  await expect(card.locator('.console-day.is-on')).toHaveCount(0);
  await expect(card.locator('[data-server-field="restarted"]')).toContainText('관리자');
  await expect(card.locator('[data-server-field="unavailable_at"]')).toHaveText('—');
  await expect(page.locator('#admin-server-read')).toBeVisible();
  await expect(row(page, 'fedi.old.example').locator('[data-server-badge]')).toHaveCount(0);
  await expect(chipCount(page, 'unavailable')).toHaveText('0');
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
});

test('known servers: the English text of the tab, the chips, and the severities', async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: 'block', locale: 'en-US', viewport: { width: 1360, height: 1000 } });
  const page = await context.newPage();
  const errors = watchPage(page);
  await openTab(page);
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expect(page.locator('#admin-federation-tabs [role="tab"]')).toHaveText([/Switches & Readiness/, /Known Servers/, /Inbox Journal/, /Reports/, /Private networks/]);
  await expect(page.locator('#admin-servers-toolbar h2')).toContainText('Known servers');
  await expect(page.locator('#admin-servers-filters label[data-server-filter] span')).toHaveText([/^All \d+$/, /^Claire servers \d+$/, /^Failing \d+$/, /^Unavailable \d+$/, /^Limit \d+$/, /^Suspend \d+$/, /^Not verified \d+$/]);
  await pick(page, 'loud.example');
  const severity = page.locator('#admin-server-severity');
  await expect(severity.locator('[data-severity-option] strong')).toHaveText(['None', 'Limit', 'Suspend']);
  await expect(severity.locator('[data-severity-option="limit"]')).toContainText("Makes posts from accounts at this domain invisible to anyone who isn't following them.");
  await expect(severity.locator('[data-severity-option="suspend"]')).toContainText("Removes all content, media, and profile data for this domain's accounts from this server.");
  await expect(row(page, 'loud.example').locator('[data-server-badge="limit"]')).toHaveText('Limit');
  await expect(row(page, 'lab.claire.example').locator('[data-server-badge="failing"]')).toHaveText('Failing 3/7 days');
  await expectNoRawKeys(page);
  expect(errors).toEqual([]);
  await context.close();
});

test('known servers: at a width of 390 px the two columns collapse and nothing overflows the viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const errors = watchPage(page);
  await openTab(page);
  await pick(page, 'kbase.claire.example');
  const list = await page.locator('#admin-servers-list').boundingBox();
  const detail = await page.locator('#admin-servers-detail').boundingBox();
  // One column: the detail is below the list, and the two have the same width.
  expect(detail.y).toBeGreaterThanOrEqual(list.y + list.height - 1);
  expect(Math.abs(detail.width - list.width)).toBeLessThanOrEqual(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  // No element of the tab goes past the right edge of the viewport, except inside a container that scrolls.
  const outside = await page.evaluate(() => {
    const host = document.getElementById('admin-federation-known-host');
    const scrolls = (el) => { for (let p = el.parentElement; p && p !== host; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll') return true; } return false; };
    return Array.from(host.querySelectorAll('*')).filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.right > window.innerWidth + 0.5 && !scrolls(el); }).map((el) => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + '.' + String(el.className).replace(/\s+/g, '.') + ' right=' + Math.round(el.getBoundingClientRect().right));
  });
  expect(outside).toEqual([]);
  for (const id of ['#admin-servers-add-btn', '#admin-server-read', '#admin-server-purge-open', '#admin-server-moderation-save']) {
    const box = await page.locator(id).boundingBox();
    expect(box.x + box.width, id).toBeLessThanOrEqual(390);
  }
  // The dialog of the purge fits the viewport.
  await page.locator('#admin-server-purge-open').click();
  const dialog = await page.locator('#admin-server-purge-dialog').boundingBox();
  expect(dialog.x).toBeGreaterThanOrEqual(0);
  expect(dialog.x + dialog.width).toBeLessThanOrEqual(390);
  await page.locator('#admin-server-purge-dialog .claire-dlg-foot .claire-btn.sec').click();
  expect(errors).toEqual([]);
});

test('known servers: the purge dialog is active only for the typed domain; a purged server goes from the list, and a server with a rule stays as the rule', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 1000 });
  const errors = watchPage(page);
  await openTab(page);
  const before = Number(await chipCount(page, 'all').textContent());
  await pick(page, 'gone.example');
  await page.locator('#admin-server-purge-open').click();
  const dialog = page.locator('#admin-server-purge-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('h2')).toContainText('gone.example 서버 퍼지');
  await expect(dialog.locator('[data-purge-dialog-counts] li')).toHaveCount(19);
  await expect(dialog).toContainText('중재 규칙은 남습니다.');
  const go = dialog.locator('#admin-server-purge-go');
  const confirm = dialog.locator('#admin-server-purge-confirm');
  await expect(go).toBeDisabled();
  await confirm.fill('gone.exampl');
  await expect(go).toBeDisabled();
  await confirm.fill('other.example');
  await expect(go).toBeDisabled();
  await confirm.fill('gone.example');
  await expect(go).toBeEnabled();
  await expectNoRawKeys(page);
  await go.click();
  await expect(dialog).toHaveCount(0);
  await expect(toast(page)).toContainText('gone.example 서버를 퍼지했습니다.');
  await expect(row(page, 'gone.example')).toHaveCount(0);
  await expect(chipCount(page, 'all')).toHaveText(String(before - 1));
  // Another row is the selected one.
  await expect(page.locator('#admin-servers-list [data-server-pick][aria-current="true"]')).toHaveCount(1);

  // A server with a rule: the purge deletes its data, and the domain stays in the list with its rule only.
  await pick(page, 'loud.example');
  await page.locator('#admin-server-purge-open').click();
  await confirm.fill('loud.example');
  await go.click();
  await expect(toast(page)).toContainText('loud.example 서버를 퍼지했습니다.');
  await expect(row(page, 'loud.example').locator('[data-server-badge="rule_only"]')).toBeVisible();
  await expect(row(page, 'loud.example').locator('[data-server-badge="limit"]')).toBeVisible();
  await pick(page, 'loud.example');
  await expect(page.locator('[data-server-note="rule_only"]')).toBeVisible();
  await expect(page.locator('#admin-server-overview [data-server-count="followers"]')).toContainText('0');
  await expect(chipCount(page, 'all')).toHaveText(String(before - 1));
  expect(errors).toEqual([]);
});
