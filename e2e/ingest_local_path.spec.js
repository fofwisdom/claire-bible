// Security review 2026-12-14, FILE-1: an ingest through the HTTP API never reads a local file of the server. A payload that names a local path or a file:// URL is a text note with that text; only the operator CLI (claire ingest on the host) reads a local file.
const path = require('path');
const { test, expect } = require('@playwright/test');
const { authenticateOwner, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

test('the API ingest of a local path keeps the path as a text note and does not read the file', async ({ page }) => {
  const errors = watchErrors(page);
  await authenticateOwner(page, 'localpath01');
  const origin = new URL(page.url()).origin;
  // A file that the E2E server can read: the project file of the repository, and the host name file of the host.
  const projectFile = path.resolve(__dirname, '..', 'pyproject.toml');
  const payloads = [projectFile, `file://${projectFile}`, '/etc/hostname', 'file:///etc/hostname'];

  for (const payload of payloads) {
    const res = await page.request.post('/ingest', { headers: { Origin: origin }, data: { payload, extraction_mode: 'client', renditions: [] } });
    expect(res.status(), await res.text()).toBe(200);
    const report = await res.json();
    expect(report.error).toBeNull();
    // The document is the text of the payload: the same title, the same length, and the kind "text". A read file would give its own name and length.
    expect(report.source_type).toBe('text');
    expect(report.title).toBe(payload.slice(0, 80));
    expect(report.raw_chars).toBe(payload.length);
    expect(JSON.stringify(report)).not.toContain('[project]');

    const detailRes = await page.request.get(`/document?id=${encodeURIComponent(report.document_id)}`);
    expect(detailRes.status()).toBe(200);
    const detail = await detailRes.json();
    expect(detail.source_type).toBe('text');
    expect(detail.title).toBe(payload.slice(0, 80));
    expect(detail.raw_chars).toBe(payload.length);
  }

  // API v1 has the same rule.
  const v1 = await page.request.post('/api/v1/kbs/personal/ingest', { headers: { Origin: origin }, data: { payload: `file://${projectFile}`, extraction_mode: 'client', renditions: [] } });
  expect(v1.status(), await v1.text()).toBe(200);
  expect(await v1.text()).not.toContain('[project]');

  expect(errors).toEqual([]);
});
