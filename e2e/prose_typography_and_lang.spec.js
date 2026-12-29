// Unified .cb-prose Card B HWP typography, per-language profiles, lang="" isolation, line-clamp previews, and exclusions.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');
const { authenticateWithCookie, watchErrors } = require('./support/console_pages');

test.use({ serviceWorkers: 'block' });

const OWNER_COOKIE_TOKEN = 'e2e-owner-token-0123456789abcdef';
const SCREENSHOT_DIR = process.env.CLAIRE_PROSE_SCREENSHOT_DIR || '';

async function setTheme(page, mode) {
  await page.evaluate((m) => {
    localStorage.setItem('claireColorScheme', m);
    document.documentElement.setAttribute('data-color-scheme', m);
  }, mode);
}

test('cb-prose Card B typography, language profiles, lang="" isolation, clamps, and exclusions under <html lang="ko">', async ({ page }) => {
  if (SCREENSHOT_DIR) fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const errors = watchErrors(page);

  await page.setViewportSize({ width: 1280, height: 800 });
  await authenticateWithCookie(page, OWNER_COOKIE_TOKEN, '/');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.authScope)).toBe('owner');
  await expect.poll(() => page.evaluate(() => window.claireDebug?.stabilized)).toBe(true);
  await setTheme(page, 'light');

  // Verify the host document is Korean UI locale (<html lang="ko">).
  expect(await page.evaluate(() => document.documentElement.getAttribute('lang'))).toBe('ko');

  // Verify real workspace #panel .srcsum vs .srcsum.srcnone exclusion.
  await page.locator('#centertab-documents').click();
  await expect(page.locator('#doclist .docitem').first()).toBeVisible();
  const doclistClampCheck = await page.evaluate(() => {
    const p = document.querySelector('#doclist .docitem p');
    if (!p) return null;
    const cs = getComputedStyle(p);
    return {
      hasProse: p.classList.contains('cb-prose'),
      hasClamp: p.classList.contains('cb-prose-clamp'),
      hasLangAttr: p.hasAttribute('lang'),
      textIndent: cs.textIndent,
      textAlign: cs.textAlign,
      wordBreak: cs.wordBreak,
      overflowWrap: cs.overflowWrap,
      lineBreak: cs.lineBreak,
    };
  });
  if (doclistClampCheck) {
    expect(doclistClampCheck.hasProse).toBe(true);
    expect(doclistClampCheck.hasClamp).toBe(true);
    expect(doclistClampCheck.hasLangAttr).toBe(true);
    expect(doclistClampCheck.textIndent).toBe('0px');
    expect(doclistClampCheck.textAlign).toBe('justify');
    expect(doclistClampCheck.wordBreak).toBe('normal');
    expect(doclistClampCheck.overflowWrap).toBe('break-word');
    expect(doclistClampCheck.lineBreak).toBe('strict');
  }

  // Mount a clean full-window showcase overlay styled purely by the loaded theme.css + prose.css + surface CSS.
  const results = await page.evaluate(() => {
    const overlay = document.createElement('div');
    overlay.id = 'cb-prose-e2e-showcase';
    overlay.style.cssText = 'position:fixed;inset:0;z-index:99999;overflow:auto;background:var(--bg,#fff);color:var(--fg,#111);padding:16px 28px;font-size:16px;line-height:1.5;';
    overlay.innerHTML = `
      <div style="max-width:1180px;margin:0 auto;">
        <header style="display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid var(--border,#ddd);padding-bottom:6px;margin-bottom:12px;">
          <h1 style="font-size:18px;margin:0;">Unified .cb-prose Typography &amp; lang="" Isolation (under &lt;html lang="ko"&gt;)</h1>
          <span style="font-size:12px;opacity:.75;">Card B · HWP justify · Zero backfill</span>
        </header>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
          <section style="border:1px solid var(--border,#ddd);border-radius:8px;padding:10px 14px;">
            <div style="font-size:11px;font-weight:600;margin-bottom:4px;opacity:.8;">lang="ko" (1em indent, hyphens: none)</div>
            <div class="doc-content cb-prose" lang="ko">
              <h2 id="h2-ko" style="margin:.2em 0;font-size:15px;">한국어 소제목 어절 유지 테스트</h2>
              <p id="p-ko" style="margin:.35em 0;">한국어 본문 문단은 첫 줄 들여쓰기 1em과 양쪽 정렬, 엄격한 줄바꿈 규칙을 적용하여 단어 간격이 과도하게 벌어지지 않도록 정리합니다. TypeScript의 <code id="inline-code">DiscriminatedUnionWithVeryLongIdentifierName</code>과 Exhaustiveness Check를 쓰는 이유도 자연스럽게 정렬됩니다.</p>
              <p id="p-ko-2" style="margin:.35em 0;">한국어 후속 문단 역시 첫 줄 들여쓰기 1em과 문단 간 여백을 유지하며 <a id="link-bare-url" class="cb-prose-url" href="https://www.yna.co.kr/view/AKR20261217068500009">https://www.yna.co.kr/view/AKR20261217068500009</a> 같은 긴 URL을 자연스럽게 줄바꿈합니다.</p>
              <blockquote id="bq-ko" style="margin:.35em 0;"><p id="p-bq-ko" style="margin:0;">인용문 내부 문단은 들여쓰기 0과 하이픈 비활성을 유지합니다.</p><p id="p-bq-ko-2" style="margin:0;">인용문 후속 문단도 들여쓰기 0을 유지합니다.</p></blockquote>
              <div lang="ru" id="nested-ru"><p id="p-nested-ru" style="margin:.35em 0;">Вложенный текст на русском языке не наследует корейский отступ 1em.</p><p id="p-nested-ru-2" style="margin:.35em 0;">Второй абзац также сохраняет отступ 0.</p></div>
              <div lang="" id="nested-empty"><p id="p-nested-empty" style="margin:.35em 0;">Nested unlabelled text with explicit lang="" blocks parent ko inheritance.</p></div>
            </div>
          </section>
          <section style="border:1px solid var(--border,#ddd);border-radius:8px;padding:10px 14px;">
            <div style="font-size:11px;font-weight:600;margin-bottom:4px;opacity:.8;">lang="ja" (1em) &amp; lang="zh"/"zh-Hans"/"zh-Hant" (2em)</div>
            <div class="doc-content cb-prose" lang="ja"><p id="p-ja" style="margin:.35em 0;">日本語の段落では字下げ1emと両端揃えを適用し、ハイフネーションは無効のまま自然な改行規則を維持します。</p></div>
            <div class="doc-content cb-prose" lang="zh"><p id="p-zh" style="margin:.35em 0;">中文段落默认采用首行缩进2em与两端对齐排版，避免行末空白不均并保持标点避头尾规则。</p></div>
            <div class="doc-content cb-prose" lang="zh-Hans"><p id="p-zh-hans" style="margin:.35em 0;">简体中文内容使用相同的首行缩进2em配置，在韩语界面环境下保持独立语言属性。</p></div>
            <div class="doc-content cb-prose" lang="zh-Hant"><p id="p-zh-hant" style="margin:.35em 0;">繁體中文內容同樣使用首行縮排2em設定，並維持嚴格的換行與兩端對齊規則。</p></div>
          </section>
          <section style="border:1px solid var(--border,#ddd);border-radius:8px;padding:10px 14px;">
            <div style="font-size:11px;font-weight:600;margin-bottom:4px;opacity:.8;">lang="en" &amp; lang="fr" (print/book: p=0, p+p=1.5em, hyphens: auto)</div>
            <div class="doc-content cb-prose" lang="en"><p id="p-en">English prose uses zero first-line indentation on the opening paragraph with automatic hyphenation so justified paragraphs across internationalization boundaries remain balanced without rivers of whitespace.</p><p id="p-en-2">Subsequent English paragraphs apply a 1.5em first-line indent with collapsed vertical margins, matching classic print typography while preserving <a id="link-prose" href="https://github.com/mastodon/mastodon/releases">GitHub releases page</a> wrapping.</p></div>
            <div class="doc-content cb-prose" lang="fr"><p id="p-fr">La typographie française utilise la césure automatique et un alignement justifié sans retrait de première ligne pour assurer une lecture fluide.</p><p id="p-fr-2">Le paragraphe suivant applique un retrait de 1.5em sans espace vertical supplémentaire entre les alinéas.</p></div>
            <div class="doc-content cb-prose" lang="en"><p id="p-one-line">Short one-line note stays start-aligned.</p></div>
            <div class="doc-content cb-prose" lang="en"><p id="p-media-video"><video></video></p><p id="p-after-media">Paragraph after standalone video restores first-paragraph zero indent.</p></div>
            <div style="width:260px;"><div class="doc-content cb-prose" lang="ko"><p id="p-narrow-ko" style="margin:.35em 0;">좁은 컨테이너에서는 단어 간격 벌어짐을 막기 위해 시작 정렬로 폴백합니다.</p></div></div>
          </section>
          <section style="border:1px solid var(--border,#ddd);border-radius:8px;padding:10px 14px;">
            <div style="font-size:11px;font-weight:600;margin-bottom:4px;opacity:.8;">Top-level lang="" Isolation &amp; Exclusions</div>
            <div class="uh-post-body cb-prose" lang=""><p id="p-top-empty" style="margin:.3em 0;">Unlabelled prose with explicit lang="" inside &lt;html lang="ko"&gt; must have 0px text-indent and hyphens: none.</p><p id="p-top-empty-2" style="margin:.3em 0;">Second unlabelled paragraph also keeps 0px text-indent and hyphens: none.</p></div>
            <div class="cb-prose" lang="ko">
              <pre id="ex-pre" style="margin:.3em 0;padding:4px 8px;font-size:12px;"><code id="pre-code">function hello() { return "long_unbroken_identifier_stays_left"; }</code></pre>
              <div class="mathblock" id="ex-math" style="margin:.25em 0;"><p id="p-ex-math" style="margin:0;font-size:13px;">E = mc^2</p></div>
              <table style="margin:.25em 0;font-size:13px;"><tr><td id="ex-td" style="padding:2px 6px;"><p id="p-ex-td" style="margin:0;">표 셀 문단은 들여쓰기 없음</p></td></tr></table>
            </div>
            <div style="margin-top:6px;font-size:12px;display:grid;gap:4px;">
              <div class="synd-post-text cb-prose cb-prose-clamp" lang="ko" id="cl-synd">미리보기 클램프 영역(.synd-post-text)은 양쪽 정렬과 엄격한 줄바꿈을 유지하지만 첫 줄 들여쓰기는 0px입니다.</div>
              <div class="uh-article-summary cb-prose cb-prose-clamp" lang="en" id="cl-uh">Article summary preview clamp keeps justified alignment with zero first-line indentation.</div>
              <div id="panel"><p class="srcsum cb-prose cb-prose-clamp" lang="ko" id="cl-srcsum" style="margin:0;">엔티티 패널 출처 요약은 Card B inter-word 정렬을 사용하고 들여쓰기는 0px입니다.</p><p class="srcsum srcnone" id="ex-srcnone" style="margin:2px 0 0;">초록 없음</p></div>
            </div>
          </section>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);

    const read = (sel) => {
      const el = document.querySelector(sel);
      const cs = getComputedStyle(el);
      return {
        textIndent: cs.textIndent,
        marginTop: cs.marginTop,
        marginBottom: cs.marginBottom,
        hyphens: cs.hyphens,
        wordBreak: cs.wordBreak,
        overflowWrap: cs.overflowWrap,
        lineBreak: cs.lineBreak,
        textAlign: cs.textAlign,
        textAlignLast: cs.textAlignLast,
        textWrap: cs.textWrap,
      };
    };

    const srcnone = document.getElementById('ex-srcnone');
    return {
      h2Ko: read('#h2-ko'),
      ko: read('#p-ko'),
      ko2: read('#p-ko-2'),
      inlineCode: read('#inline-code'),
      ja: read('#p-ja'),
      zh: read('#p-zh'),
      zhHans: read('#p-zh-hans'),
      zhHant: read('#p-zh-hant'),
      en: read('#p-en'),
      en2: read('#p-en-2'),
      fr: read('#p-fr'),
      fr2: read('#p-fr-2'),
      oneLine: read('#p-one-line'),
      mediaVideo: read('#p-media-video'),
      afterMedia: read('#p-after-media'),
      narrowKo: read('#p-narrow-ko'),
      nestedRu: read('#p-nested-ru'),
      nestedRu2: read('#p-nested-ru-2'),
      nestedEmpty: read('#p-nested-empty'),
      topEmpty: read('#p-top-empty'),
      topEmpty2: read('#p-top-empty-2'),
      bqKo: read('#p-bq-ko'),
      bqKo2: read('#p-bq-ko-2'),
      pre: read('#ex-pre'),
      preCode: read('#pre-code'),
      math: read('#p-ex-math'),
      td: read('#p-ex-td'),
      clSynd: read('#cl-synd'),
      clUh: read('#cl-uh'),
      clSrcsum: read('#cl-srcsum'),
      bareUrl: read('#link-bare-url'),
      proseLink: read('#link-prose'),
      srcnoneExcluded: !srcnone.classList.contains('cb-prose') && !srcnone.hasAttribute('lang'),
    };
  });

  // Per-language indent, margin collapse, and hyphenation profiles.
  expect(results.ko).toMatchObject({ textIndent: '16px', hyphens: 'none', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.ko2).toMatchObject({ textIndent: '16px', hyphens: 'none', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(parseFloat(results.ko.marginBottom)).toBeGreaterThan(0);
  expect(parseFloat(results.ko2.marginTop)).toBeGreaterThan(0);
  expect(results.ja).toMatchObject({ textIndent: '16px', hyphens: 'none', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.zh).toMatchObject({ textIndent: '32px', hyphens: 'none', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.zhHans).toMatchObject({ textIndent: '32px', hyphens: 'none', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.zhHant).toMatchObject({ textIndent: '32px', hyphens: 'none', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.en).toMatchObject({ textIndent: '0px', marginBottom: '0px', hyphens: 'auto', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.en2).toMatchObject({ textIndent: '24px', marginTop: '0px', hyphens: 'auto', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.fr).toMatchObject({ textIndent: '0px', marginBottom: '0px', hyphens: 'auto', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.fr2).toMatchObject({ textIndent: '24px', marginTop: '0px', hyphens: 'auto', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.oneLine).toMatchObject({ textIndent: '0px', textAlign: 'justify', textAlignLast: 'start' });

  // Isolation proofs under <html lang="ko"> and nested inside lang="ko".
  expect(results.nestedRu).toMatchObject({ textIndent: '0px', hyphens: 'none' });
  expect(results.nestedRu2).toMatchObject({ textIndent: '0px', hyphens: 'none' });
  expect(results.nestedEmpty).toMatchObject({ textIndent: '0px', hyphens: 'none' });
  expect(results.topEmpty).toMatchObject({ textIndent: '0px', hyphens: 'none', wordBreak: 'normal', overflowWrap: 'break-word', lineBreak: 'strict', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.topEmpty2).toMatchObject({ textIndent: '0px', hyphens: 'none' });

  // Structural exclusions & KLREQ+HWP refinements.
  expect(results.h2Ko).toMatchObject({ wordBreak: 'keep-all', textWrap: 'balance', textAlign: 'start', textIndent: '0px' });
  expect(results.inlineCode).toMatchObject({ overflowWrap: 'anywhere' });
  expect(results.preCode).toMatchObject({ overflowWrap: 'normal' });
  expect(results.mediaVideo).toMatchObject({ textIndent: '0px', textAlign: 'start' });
  expect(results.afterMedia).toMatchObject({ textIndent: '0px' });
  expect(results.narrowKo).toMatchObject({ textAlign: 'start', textIndent: '16px' });
  expect(results.bqKo).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'start' });
  expect(results.bqKo2).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'start' });
  expect(results.pre).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'start' });
  expect(results.math).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'start' });
  expect(results.td).toMatchObject({ textIndent: '0px', hyphens: 'none' });

  // Link wrapping: bare URL breaks anywhere/break-all without hyphens; prose links keep word-break: normal.
  expect(results.bareUrl).toMatchObject({ overflowWrap: 'anywhere', wordBreak: 'break-all', hyphens: 'none' });
  expect(results.proseLink).toMatchObject({ overflowWrap: 'anywhere', wordBreak: 'normal' });

  // line-clamp previews and UI-chrome exclusion.
  expect(results.clSynd).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.clUh).toMatchObject({ textIndent: '0px', hyphens: 'auto', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.clSrcsum).toMatchObject({ textIndent: '0px', hyphens: 'none', textAlign: 'justify', textAlignLast: 'start' });
  expect(results.srcnoneExcluded).toBe(true);

  // Capture full-window light & dark screenshots when CLAIRE_PROSE_SCREENSHOT_DIR is set.
  if (SCREENSHOT_DIR) {
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'prose_typography_light.png'), fullPage: false });
    await setTheme(page, 'dark');
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, 'prose_typography_dark.png'), fullPage: false });
  }

  await page.evaluate(() => document.getElementById('cb-prose-e2e-showcase')?.remove());
  expect(errors).toEqual([]);
});
