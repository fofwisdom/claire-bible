// Document Merge and Split E2E coverage (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Sections 11 and 19) against the real E2E server.
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors, expectNoRawKeys } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

test.skip(Boolean(process.env.CLAIRE_E2E_BASE_URL), 'An external server has no local database for the document merge seed.');

const REPO_ROOT = path.resolve(__dirname, '..');
const PYTHON = process.env.CLAIRE_E2E_PYTHON || path.join(REPO_ROOT, '.venv', 'bin', 'python');
const KB_ID = 203;
const KB_NUMBER = String((1n << 56n) | 203n);
const TOKEN = 'e2e-docmerge01-token-0123456789abc';
const REP_ID = 'doc-dm-rep';
const COPY_ID = 'doc-dm-copy';
const REP_TITLE = 'Duplicate Guide Primary';
const COPY_TITLE = 'Duplicate Guide Mirror';

let seeded = null;

function seedDocumentMergeFixture() {
  const pyCode = `
import json, os, sys, time
from pathlib import Path
import claire_bible.bootstrap
claire_bible.bootstrap.configure()
from claire.ingest import normalize
from claire.ontology.base import Document
from claire.store import db as dbm, document_merge as dm, permalinks

db_path = Path(os.environ.get("CLAIRE_DB_PATH") or "data/e2e.db")
kb_id = int(sys.argv[1])
kb_num = int(sys.argv[2])
token = sys.argv[3]
rep_id = sys.argv[4]
copy_id = sys.argv[5]
rep_title = sys.argv[6]
copy_title = sys.argv[7]

rep_raw = "This guide explains the shared knowledge base merge lifecycle in clear detail. " * 3
copy_raw = "This guide explains the shared knowledge base merge lifecycle in clear detail."
rep_detail = "== Overview\\n\\nRepresentative document body for duplicate merge E2E testing."
copy_detail = "== Overview\\n\\nCopy document body that must remain identical before merge and after split."

conn = dbm.connect_existing(db_path)
try:
    now = time.time()
    conn.execute(
        "INSERT OR IGNORE INTO knowledge_bases (id, seq, label, description, is_personal, is_public, created_at, updated_at, account_id, number, created_by_account_id, join_policy, state, knowledge_type, seed_entities) "
        "VALUES (?, ?, 'Document Merge E2E', 'Duplicate merge and split test', 0, 1, ?, ?, NULL, ?, 1, 'approval', 'active', 'real', '[]')",
        (kb_id, kb_id, now, now, kb_num),
    )
    conn.execute(
        "INSERT OR IGNORE INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 1, 203001, 'moderator', 'active', ?, ?)",
        (kb_id, now, now),
    )
    rep_hash = normalize.content_hash(rep_title, rep_raw)
    copy_hash = normalize.content_hash(copy_title, copy_raw)
    dbm.insert_document(
        conn,
        Document(id=rep_id, url="https://example.test/dm/rep", canonical_url="https://example.test/dm/rep", title=rep_title, raw_text=rep_raw, fetched_at=1700000100.0, content_hash=rep_hash),
        kb_id=kb_id,
    )
    dbm.insert_document(
        conn,
        Document(id=copy_id, url="https://example.test/dm/copy", canonical_url="https://example.test/dm/copy", title=copy_title, raw_text=copy_raw, fetched_at=1700000200.0, content_hash=copy_hash),
        kb_id=kb_id,
    )
    dbm.set_document_detail(conn, rep_id, detail=rep_detail, format="adoc", kb_id=kb_id)
    dbm.set_document_detail(conn, copy_id, detail=copy_detail, format="adoc", kb_id=kb_id)
    rep_tok = permalinks.ensure_document(conn, rep_id, kb_id)
    copy_tok = permalinks.ensure_document(conn, copy_id, kb_id)
    conn.execute("UPDATE permalinks SET link_access = 1 WHERE token IN (?, ?)", (rep_tok, copy_tok))
    cand_id = dm.create_candidate(
        conn,
        kb_id=kb_id,
        member_ids=[rep_id, copy_id],
        signals={"reasons": ["minhash", "title_author_date"], "max_score": 0.94},
    )
    dm.set_candidate_status(conn, cand_id, "judged")
    proposal_id = dm.create_proposal(
        conn,
        kb_id=kb_id,
        candidate_id=cand_id,
        kind="duplicate",
        member_ids=[rep_id, copy_id],
        member_content_hashes={rep_id: rep_hash, copy_id: copy_hash},
        judgement={
            "relation": "duplicate",
            "confidence": 0.96,
            "rationale": "Both documents contain the same guide text.",
            "verified_quotes": {
                rep_id: ["shared knowledge base merge lifecycle"],
                copy_id: ["shared knowledge base merge lifecycle"],
            },
        },
        provider="mock",
        model="mock-model",
        prompt_version="v1",
        status="open",
    )
    conn.execute(
        "INSERT OR REPLACE INTO auth_sessions(nonce, session_token, approved, created_at, expires_at, scope, authenticated_at, account_id) VALUES (?,?,1,?,?,?,?,1)",
        (dbm.hash_session_token("e2e-docmerge01-nonce"), dbm.hash_session_token(token), time.time(), 2500000000.0, "owner", now),
    )
    conn.commit()
    print(json.dumps({"proposal_id": proposal_id, "rep_token": rep_tok, "copy_token": copy_tok}))
finally:
    conn.close()
`;
  const env = {
    ...process.env,
    PYTHONPATH: process.env.PYTHONPATH ? `src:${process.env.PYTHONPATH}` : 'src',
    CLAIRE_DB_PATH: process.env.CLAIRE_DB_PATH || 'data/e2e.db',
  };
  const out = execFileSync(PYTHON, ['-c', pyCode, String(KB_ID), KB_NUMBER, TOKEN, REP_ID, COPY_ID, REP_TITLE, COPY_TITLE], { cwd: REPO_ROOT, env, encoding: 'utf8' });
  return JSON.parse(out.trim().split('\n').pop());
}

async function readSilvercordContent(page, tokenPath) {
  await page.goto(tokenPath, { waitUntil: 'domcontentloaded' });
  const wrap = page.locator('#wrap');
  await expect(wrap).toBeVisible();
  await expect(wrap).toContainText('Overview');
  return page.evaluate(() => {
    const dataEl = document.getElementById('docdata');
    const data = dataEl ? JSON.parse(dataEl.textContent || '{}') : {};
    const wrapEl = document.getElementById('wrap');
    return {
      id: data.id || null,
      title: data.title || null,
      detail: data.detail || null,
      summary: data.summary || null,
      wrapText: wrapEl ? wrapEl.innerText.trim() : '',
    };
  });
}

async function assertNoNestedConsoleCards(page) {
  const nested = await page.evaluate(() => {
    const isVisible = (el) => {
      if (!el) return false;
      const st = getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden') return false;
      if (el.closest('[hidden], dialog:not([open])')) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    };
    const cardSelector = '.console-subcard, .card, .pref-card, .claire-card';
    const body = document.getElementById('console-section-body');
    const cards = body ? Array.from(body.querySelectorAll(cardSelector)).filter(isVisible) : [];
    const out = [];
    for (const card of cards) {
      const parentCard = card.parentElement ? card.parentElement.closest(cardSelector) : null;
      if (parentCard && body.contains(parentCard)) {
        out.push({ outer: parentCard.id || parentCard.className, inner: card.id || card.className });
      }
    }
    return out;
  });
  expect(nested).toEqual([]);
}

test.beforeAll(() => {
  seeded = seedDocumentMergeFixture();
});

test('document merge proposal in /moderation/kb/{n}, apply hides copy with badge, split restores copy and keeps exact copy content', async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1360, height: 960 });
  const errors = watchErrors(page);

  const workspacePath = `/silvercord/${seeded.rep_token}/workspace`;
  await authenticateWithCookie(page, TOKEN, workspacePath);
  await expect(page.locator('#doclist')).toBeVisible();
  const repRow = page.locator('#doclist .docitem').filter({ hasText: REP_TITLE });
  const copyRow = page.locator('#doclist .docitem').filter({ hasText: COPY_TITLE });
  await expect(repRow).toHaveCount(1);
  await expect(copyRow).toHaveCount(1);
  await expect(page.locator('#doclist [data-merge-badge]')).toHaveCount(0);

  // Capture copy page content before merge (M1 invariant).
  const copyPath = `/silvercord/${seeded.copy_token}`;
  const repPath = `/silvercord/${seeded.rep_token}`;
  const beforeCopy = await readSilvercordContent(page, copyPath);
  expect(beforeCopy.id).toBe(COPY_ID);
  expect(beforeCopy.title).toBe(COPY_TITLE);
  expect(beforeCopy.detail).toContain('Copy document body that must remain identical before merge and after split.');
  await expect(page.locator('.sc-merge-banner')).toHaveCount(0);

  // Open Stage 3 Shared KB Manage merge tab and check console UI consistency and proposal details.
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}&subtab=merge`, { waitUntil: 'networkidle' });
  await expect(page).toHaveURL(new RegExp(`/syndication\\?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}&subtab=merge`));
  const mergeTab = page.locator('#kb-manage-tabs [role="tab"][data-tab="merge"]');
  await expect(mergeTab).toBeVisible();
  await expect(mergeTab).toHaveAttribute('aria-selected', 'true');
  await expect(mergeTab).toContainText('문서 병합');

  const dmHost = page.locator('#kb-manage-tabs [role="tabpanel"][data-tabpanel="merge"] [data-console-host="document-merge"]');
  await expect(dmHost).toHaveClass(/console-host/);
  await expect(dmHost).toBeVisible();
  await expect(page.locator('.claire-switch')).toHaveCount(0);
  await assertNoNestedConsoleCards(page);

  const proposalRow = dmHost.locator(`tr[data-dm-proposal-row="${seeded.proposal_id}"]`);
  await expect(proposalRow).toBeVisible();
  await proposalRow.locator(`[data-dm-open-proposal="${seeded.proposal_id}"]`).click();

  const proposalView = dmHost.locator(`[data-dm-proposal-view="${seeded.proposal_id}"]`);
  await expect(proposalView).toBeVisible();
  await assertNoNestedConsoleCards(page);
  // R1: no checkboxes or representative selection controls on proposal cards.
  await expect(proposalView.locator('input[type="checkbox"], input[type="radio"], select')).toHaveCount(0);
  await expect(proposalView).toContainText(REP_TITLE);
  await expect(proposalView).toContainText(COPY_TITLE);

  const applyBtn = proposalView.locator('[data-dm-verdict="apply"]');
  await expect(applyBtn).toHaveClass(/pref-btn-accent/);
  await expect(applyBtn).toHaveText('적용');
  await expectNoRawKeys(page, '#panel-mediate');

  // Apply the merge proposal.
  await applyBtn.click();
  await expect(dmHost.locator('[data-dm-message="ok"]')).toBeVisible();
  const mergesCard = dmHost.locator('[data-dm-merges-card="shared"]');
  const mergeRow = mergesCard.locator('tr[data-dm-merge-row]').first();
  await expect(mergeRow).toBeVisible();
  const mergeId = await mergeRow.getAttribute('data-dm-merge-row');
  expect(mergeId).toBeTruthy();

  // Copy leaves the KB document list and representative shows the member count badge.
  await page.goto(workspacePath, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#doclist .docitem').filter({ hasText: REP_TITLE })).toHaveCount(1);
  await expect(page.locator('#doclist .docitem').filter({ hasText: COPY_TITLE })).toHaveCount(0);
  const badge = page.locator('#doclist .docitem').filter({ hasText: REP_TITLE }).locator('.doc-merge-badge[data-merge-badge="1"]');
  await expect(badge).toBeVisible();
  await expect(badge).toHaveAttribute('data-merge-count', '2');

  // Representative and copy Silvercord pages show merge links while merge is open.
  await page.goto(repPath, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('section.sc-merge-section[data-merge-role="representative"]')).toContainText('Copies (1)');
  await expect(page.locator('section.sc-merge-section[data-merge-role="representative"]')).toContainText(COPY_TITLE);
  await page.goto(copyPath, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('aside.sc-merge-banner[data-merge-role="copy"]')).toContainText(REP_TITLE);

  // Split the merge with a reason.
  await page.goto(`/syndication?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}&subtab=merge&merge=${mergeId}`, { waitUntil: 'networkidle' });
  await expect(page).toHaveURL(new RegExp(`/syndication\\?stage=contribute&tab=kb_manage&kb=${KB_NUMBER}&subtab=merge&merge=${mergeId}`));
  const mergeView = dmHost.locator(`[data-dm-merge-view="${mergeId}"]`);
  await expect(mergeView).toBeVisible();
  await assertNoNestedConsoleCards(page);
  await mergeView.locator('[data-dm-split-reason]').fill('Separate mirror retained for audit comparison');
  const splitBtn = mergeView.locator(`[data-dm-split="${mergeId}"]`);
  await expect(splitBtn).toHaveClass(/pref-btn-danger/);
  await expect(splitBtn).toHaveText('분리');
  await expectNoRawKeys(page, '#panel-mediate');

  await splitBtn.click();
  await expect(dmHost.locator('[data-dm-message="ok"]')).toBeVisible();
  await expect(mergeView.locator('[data-dm-merge-state="split"]')).toBeVisible();

  // Copy returns to the KB document list and the member count badge is removed.
  await page.goto(workspacePath, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#doclist .docitem').filter({ hasText: REP_TITLE })).toHaveCount(1);
  await expect(page.locator('#doclist .docitem').filter({ hasText: COPY_TITLE })).toHaveCount(1);
  await expect(page.locator('#doclist [data-merge-badge]')).toHaveCount(0);

  // Copy page retains the exact same content after split and banner is gone.
  const afterCopy = await readSilvercordContent(page, copyPath);
  await expect(page.locator('.sc-merge-banner')).toHaveCount(0);
  expect(afterCopy).toEqual(beforeCopy);
  expect(errors).toEqual([]);
});
