"""Heads-Up Display (HUD) toolbar injector for Claire Bible presentations.

Provides an unobtrusive floating glassmorphic toolbar with navigation return,
2D slide coordinate tracking, speaker notes, overview, PDF print, and fullscreen toggle.
Adopts BookStack theme aesthetics (Light/Dark) and decorates vertical subslides in headings.
"""

from __future__ import annotations

import re

HUD_SNIPPET = """
<!-- Claire Bible Presentation HUD Toolbar -->
<style>
.cb-hud {
  position: fixed;
  top: 0;
  left: 0;
  width: 100%;
  height: 48px;
  background: rgba(255, 255, 255, 0.9);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
  border-bottom: 1px solid rgba(0, 0, 0, 0.12);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 16px;
  box-sizing: border-box;
  z-index: 99999;
  opacity: 0;
  transform: translateY(-8px);
  transition: opacity 0.25s ease, transform 0.25s ease;
  pointer-events: none;
  font-family: var(--cb-font-sans, 'Noto Sans KR', sans-serif);
  font-size: 13px;
  color: #1f2328;
}
[data-theme="dark"] .cb-hud, body.theme-dark .cb-hud {
  background: rgba(14, 17, 22, 0.88);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
  color: #c9d1d9;
}
.cb-hud.visible, .cb-hud:hover {
  opacity: 1;
  transform: translateY(0);
  pointer-events: auto;
}
.cb-hud-left, .cb-hud-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
.cb-hud-center {
  font-weight: 600;
  font-family: var(--cb-font-mono, 'D2Coding', 'JetBrains Mono', monospace);
  color: var(--cb-accent-blue, #0969da);
  letter-spacing: 0.05em;
}
[data-theme="dark"] .cb-hud-center, body.theme-dark .cb-hud-center {
  color: #58a6ff;
}
.cb-hud-btn {
  background: rgba(0, 0, 0, 0.05);
  border: 1px solid rgba(0, 0, 0, 0.12);
  color: #1f2328;
  padding: 5px 10px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: all 0.15s ease;
}
[data-theme="dark"] .cb-hud-btn, body.theme-dark .cb-hud-btn {
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.15);
  color: #f0f6fc;
}
.cb-hud-btn:hover {
  background: rgba(9, 105, 218, 0.12);
  border-color: #0969da;
  color: #0969da;
}
[data-theme="dark"] .cb-hud-btn:hover, body.theme-dark .cb-hud-btn:hover {
  background: rgba(88, 166, 255, 0.2);
  border-color: #58a6ff;
  color: #ffffff;
}
.cb-hud-title {
  color: var(--cb-muted, #656d76);
  font-size: 12px;
  max-width: 380px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  margin-left: 6px;
}
.cb-hud-sharebox {
  position: fixed;
  top: 54px;
  right: 16px;
  display: none;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: #ffffff;
  border: 1px solid #0969da;
  border-radius: 6px;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.15);
  z-index: 100000;
  font-size: 12px;
}
[data-theme="dark"] .cb-hud-sharebox, body.theme-dark .cb-hud-sharebox {
  background: rgba(22, 27, 34, 0.96);
  border-color: #58a6ff;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.5);
}
.cb-hud-sharebox input {
  width: 280px;
  background: #f6f8fa;
  border: 1px solid #d0d7de;
  border-radius: 4px;
  color: #1f2328;
  padding: 5px 8px;
  font-size: 12px;
  font-family: var(--cb-font-mono, 'D2Coding', monospace);
  outline: none;
}
[data-theme="dark"] .cb-hud-sharebox input, body.theme-dark .cb-hud-sharebox input {
  background: rgba(13, 17, 23, 0.9);
  border-color: rgba(255, 255, 255, 0.2);
  color: #f0f6fc;
}
.cb-hud-sharebox input:focus {
  border-color: var(--cb-accent-blue, #0969da);
}
.cb-hud-sharebox button {
  background: #0969da;
  color: #fff;
  border: 0;
  border-radius: 4px;
  padding: 5px 10px;
  font-size: 12px;
  cursor: pointer;
  font-weight: 600;
  white-space: nowrap;
}
@media (max-width: 768px) {
  .cb-hud-title { display: none; }
  .cb-hud-btn span { display: none; }
}
/* --- Minimal Vertical Dots Indicator (Alternative 1) --- */
.cb-v-dots {
  position: fixed;
  right: 18px;
  top: 50%;
  transform: translateY(-50%);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  z-index: 9998;
  padding: 8px 5px;
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.55);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border: 1px solid rgba(0, 0, 0, 0.08);
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.06);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.3s ease, background 0.2s ease;
}
[data-theme="dark"] .cb-v-dots, body.theme-dark .cb-v-dots {
  background: rgba(22, 27, 34, 0.65);
  border-color: rgba(255, 255, 255, 0.1);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3);
}
.cb-v-dots.visible {
  opacity: 0.7;
  pointer-events: auto;
}
.cb-v-dots.visible:hover {
  opacity: 1;
  background: rgba(255, 255, 255, 0.9);
}
[data-theme="dark"] .cb-v-dots.visible:hover {
  background: rgba(22, 27, 34, 0.95);
}
.cb-v-dot {
  width: 8px;
  height: 8px;
  padding: 0;
  margin: 0;
  border-radius: 50%;
  background: rgba(31, 35, 40, 0.3);
  cursor: pointer;
  transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
  border: 1px solid transparent;
  outline: none;
}
[data-theme="dark"] .cb-v-dot {
  background: rgba(201, 209, 217, 0.35);
}
.cb-v-dot:hover {
  transform: scale(1.25);
  background: var(--cb-accent-blue, #0969da);
}
.cb-v-dot.active {
  width: 8px;
  height: 20px;
  border-radius: 4px;
  background: var(--cb-accent-blue, #0969da);
  box-shadow: 0 0 6px rgba(9, 105, 218, 0.45);
}
[data-theme="dark"] .cb-v-dot.active {
  background: var(--cb-accent-blue, #58a6ff);
  box-shadow: 0 0 8px rgba(88, 166, 255, 0.45);
}
@media print {
  #cb-hud, .cb-hud-sharebox, .cb-v-dots { display: none !important; }
  @page {
    size: landscape;
    margin: 0;
  }
  html, body, .reveal {
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
    color-adjust: exact !important;
    background: #ffffff !important;
    color: #1f2328 !important;
  }
  [data-theme="dark"] html, [data-theme="dark"] body, [data-theme="dark"] .reveal {
    background: #0e1116 !important;
    color: #d7dbe0 !important;
  }
}
/* When embedded in an iframe (e.g. Claire Bible workspace), hide in-frame floating HUD */
html.is-embedded #cb-hud, body.is-embedded #cb-hud {
  display: none !important;
}
</style>

<div id="cb-hud" class="cb-hud">
  <div class="cb-hud-left">
    <span class="cb-hud-logo" style="font-weight:700;color:var(--cb-accent-blue,#0969da);margin-right:6px">📊 Claire Bible</span>
    <span class="cb-hud-title" id="cb-hud-title"></span>
  </div>
  <div class="cb-hud-center">
    <span id="cb-hud-coords">01 / 01</span>
  </div>
  <div class="cb-hud-right">
    <button class="cb-hud-btn" data-cb-action="speaker" title="발표자 모드 (S)">
      🎙️ <span>발표자</span>
    </button>
    <button class="cb-hud-btn" data-cb-action="overview" title="프레젠테이션 개요 (O / ESC)">
      🗂️ <span>개요</span>
    </button>
    <button class="cb-hud-btn" id="cb-hud-download-btn" data-cb-action="pdf" title="PDF로 저장" aria-label="PDF로 저장">
      📥 <span>PDF로 저장</span>
    </button>
    <button class="cb-hud-btn" data-cb-action="link" title="현재 프레젠테이션 링크 복사">
      🔗 <span>공유</span>
    </button>
    <button class="cb-hud-btn" data-cb-action="fullscreen" title="전체화면 (F)">
      ⛶
    </button>
  </div>
</div>

<div id="cb-v-dots" class="cb-v-dots" aria-label="Vertical navigation"></div>

<div id="cb-hud-sharebox" class="cb-hud-sharebox" style="display:none">
  <input id="cb-hud-shareurl" readonly value=""/>
  <button id="cb-hud-sharecopybtn" data-cb-action="copy-share">✓ 복사됨</button>
</div>

<!-- Claire Bible HUD Script -->
<script>
(function() {
  const hud = document.getElementById('cb-hud');
  const titleEl = document.getElementById('cb-hud-title');
  const coordsEl = document.getElementById('cb-hud-coords');

  // The deck is on another origin than the workspace (usercontent host or sandbox), so the parent page sends its theme with postMessage ('cb-theme-change'). Before that message the system setting decides.
  let themeFromParent = false;
  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    if (theme === 'dark') {
      document.documentElement.classList.add('theme-dark');
      document.body.classList.add('theme-dark');
    } else {
      document.documentElement.classList.remove('theme-dark');
      document.body.classList.remove('theme-dark');
    }
  }
  function syncTheme() {
    if (themeFromParent) return;
    let theme = 'light';
    try {
      if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) theme = 'dark';
    } catch (_) {}
    applyTheme(theme);
  }
  syncTheme();

  // Messages are accepted only from the parent page: the theme and the commands of the workspace toolbar.
  window.addEventListener('message', function(e) {
    if (!e || e.source !== window.parent || window.parent === window || !e.data) return;
    if (e.data.type === 'cb-theme-change' && (e.data.theme === 'dark' || e.data.theme === 'light')) {
      themeFromParent = true;
      applyTheme(e.data.theme);
    } else if (e.data.type === 'cb-command') {
      if (e.data.command === 'overview') {
        if (window.Reveal) Reveal.toggleOverview();
      } else if (e.data.command === 'speaker') {
        window.cbToggleSpeaker();
      } else if (e.data.command === 'coords') {
        updateCoords();
      } else if (e.data.command === 'print') {
        printWhenReady();
      }
    }
  });

  function printWhenReady() {
    const doPrint = function() { try { window.focus(); window.print(); } catch (_) {} };
    if (window.Reveal && typeof Reveal.isReady === 'function' && Reveal.isReady()) {
      setTimeout(doPrint, 250);
    } else if (window.Reveal && typeof Reveal.on === 'function') {
      Reveal.on('pdf-ready', function() { setTimeout(doPrint, 150); });
      Reveal.on('ready', function() { setTimeout(doPrint, 250); });
    } else {
      setTimeout(doPrint, 500);
    }
  }

  if (window.self !== window.top || new URLSearchParams(window.location.search).get('embed') === 'true') {
    document.documentElement.classList.add('is-embedded');
    document.body.classList.add('is-embedded');
    if (hud) hud.style.display = 'none';
  }

  if (document.title) {
    titleEl.textContent = document.title;
  }

  // Show HUD when mouse is near the top
  let hideTimer = null;
  function showHud() {
    if (document.documentElement.classList.contains('is-embedded')) return;
    hud.classList.add('visible');
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      hud.classList.remove('visible');
    }, 3500);
  }

  document.addEventListener('mousemove', function(e) {
    if (e.clientY < 60) {
      showHud();
    }
  });
  document.addEventListener('touchstart', showHud, { passive: true });

  // Update slide coordinates and UI indicators
  function updateCoords() {
    if (!window.Reveal) return;
    const indices = Reveal.getIndices();
    const total = Reveal.getTotalSlides ? Reveal.getTotalSlides() : '?';
    const h = String(indices.h + 1).padStart(2, '0');
    const v = indices.v > 0 ? '.' + String(indices.v + 1) : '';
    const text = h + v + ' / ' + total;
    coordsEl.textContent = text;
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          type: 'cb-slidechanged',
          coords: text,
          h: indices.h,
          v: indices.v,
          total: total
        }, '*');
      }
    } catch (_) {}
  }

  const vDotsEl = document.getElementById('cb-v-dots');

  // Update minimal vertical subslide dots on right edge
  function updateVerticalDots() {
    if (!vDotsEl || !window.Reveal) return;
    const indices = Reveal.getIndices();
    const currentH = indices.h;
    const currentV = indices.v || 0;

    const hSlides = document.querySelectorAll('.reveal .slides > section');
    const curHSlide = hSlides[currentH];
    if (!curHSlide) {
      vDotsEl.classList.remove('visible');
      vDotsEl.innerHTML = '';
      return;
    }

    const vSlides = curHSlide.querySelectorAll(':scope > section');
    const totalV = vSlides.length;

    if (totalV <= 1) {
      vDotsEl.classList.remove('visible');
      vDotsEl.innerHTML = '';
      return;
    }

    if (vDotsEl.children.length !== totalV) {
      vDotsEl.innerHTML = '';
      for (let i = 0; i < totalV; i++) {
        const dot = document.createElement('button');
        dot.className = 'cb-v-dot' + (i === currentV ? ' active' : '');
        dot.setAttribute('aria-label', (currentH + 1) + '.' + (i + 1));
        dot.title = (currentH + 1) + '.' + (i + 1);
        dot.addEventListener('click', (function(idx) {
          return function(ev) {
            ev.stopPropagation();
            if (window.Reveal) Reveal.slide(currentH, idx);
          };
        })(i));
        vDotsEl.appendChild(dot);
      }
    } else {
      for (let i = 0; i < vDotsEl.children.length; i++) {
        const dot = vDotsEl.children[i];
        if (i === currentV) {
          dot.classList.add('active');
        } else {
          dot.classList.remove('active');
        }
      }
    }

    vDotsEl.classList.add('visible');
  }

  function cleanSubslideBadges() {
    try {
      const badges = document.querySelectorAll('[class*="subslide-badge"], [id*="down-hint"]');
      badges.forEach(function(el) {
        el.remove();
      });
    } catch (_) {}
  }

  function onRevealReady() {
    syncTheme();
    cleanSubslideBadges();
    updateCoords();
    updateVerticalDots();
    fitCodeBlocks();
  }

  function onSlideChanged() {
    cleanSubslideBadges();
    updateCoords();
    updateVerticalDots();
    fitCodeBlocks();
  }

  if (window.Reveal) {
    Reveal.on('ready', onRevealReady);
    Reveal.on('slidechanged', onSlideChanged);
  } else {
    window.addEventListener('load', function() {
      if (window.Reveal) {
        Reveal.on('ready', onRevealReady);
        Reveal.on('slidechanged', onSlideChanged);
      }
    });
  }

  window.cbToggleSpeaker = function() {
    if (!window.Reveal) return;
    const notesPlugin = Reveal.getPlugin('notes');
    if (notesPlugin && typeof notesPlugin.open === 'function') {
      notesPlugin.open();
    } else {
      const notesUrl = '/static/vendor/reveal.js/plugin/notes/speaker-view.html';
      window.open(notesUrl, 'reveal.js - Notes', 'width=1100,height=700');
    }
  };

  window.cbDownloadPdf = function() {
    if (window.location.search.includes('print-pdf')) {
      window.print();
      return;
    }
    let printFrame = document.getElementById('cb-hud-print-frame');
    if (!printFrame) {
      printFrame = document.createElement('iframe');
      printFrame.id = 'cb-hud-print-frame';
      printFrame.style.position = 'fixed';
      printFrame.style.right = '0';
      printFrame.style.bottom = '0';
      printFrame.style.width = '0';
      printFrame.style.height = '0';
      printFrame.style.border = '0';
      printFrame.style.opacity = '0.01';
      printFrame.style.pointerEvents = 'none';
      document.body.appendChild(printFrame);
    }
    const url = new URL(window.location.href);
    url.searchParams.set('print-pdf', '');
    printFrame.src = url.toString();
    printFrame.onload = function() {
      const cw = printFrame.contentWindow;
      const R = cw && cw.Reveal;
      const doPrint = function() {
        try { cw.focus(); cw.print(); } catch(_) { window.print(); }
      };
      if (R && typeof R.isReady === 'function' && R.isReady()) {
        setTimeout(doPrint, 250);
      } else if (R && typeof R.on === 'function') {
        R.on('pdf-ready', function() { setTimeout(doPrint, 150); });
        R.on('ready', function() { setTimeout(doPrint, 250); });
      } else {
        setTimeout(doPrint, 500);
      }
    };
  };
  window.cbOpenPrintPdf = window.cbDownloadPdf;

  window.cbCopySlideLink = async function() {
    let shareUrl = window.location.href;
    const urlObj = new URL(window.location.href);
    urlObj.searchParams.delete('embed');
    shareUrl = urlObj.toString();

    const docId = urlObj.searchParams.get('id');
    const existingToken = urlObj.searchParams.get('s');
    if (docId && !existingToken) {
      try {
        const r = await fetch('/share', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({doc_id: docId})
        });
        if (r.ok) {
          const d = await r.json();
          if (d.path) {
            const pUrl = new URL(d.path, window.location.origin);
            const token = pUrl.searchParams.get('s');
            if (token) {
              shareUrl = window.location.origin + '/p/presentation?s=' + encodeURIComponent(token);
            }
          }
        }
      } catch(_) {}
    }

    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(shareUrl);
        copied = true;
      }
    } catch(_) {}

    const sb = document.getElementById('cb-hud-sharebox');
    const inp = document.getElementById('cb-hud-shareurl');
    const btn = document.getElementById('cb-hud-sharecopybtn');
    if (sb && inp && btn) {
      inp.value = shareUrl;
      btn.textContent = copied ? '✓ 복사됨' : '복사';
      sb.style.display = 'flex';
      inp.select();
      setTimeout(function() {
        if (sb) sb.style.display = 'none';
      }, 5000);
    }
  };
  window.cbCopyPresentationLink = window.cbCopySlideLink;

  window.cbCopyHudShareInput = function() {
    const inp = document.getElementById('cb-hud-shareurl');
    const btn = document.getElementById('cb-hud-sharecopybtn');
    if (inp) {
      inp.select();
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(inp.value).then(function() {
          if (btn) btn.textContent = '✓ 복사됨';
        }).catch(function() {
          try { document.execCommand('copy'); if (btn) btn.textContent = '✓ 복사됨'; } catch(_) {}
        });
      } else {
        try { document.execCommand('copy'); if (btn) btn.textContent = '✓ 복사됨'; } catch(_) {}
      }
    }
  };

  window.cbToggleFullscreen = function() {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
    } else {
      document.exitFullscreen().catch(() => {});
    }
  };

  // The content security policy of the deck refuses inline event handlers, so the buttons have data-cb-action and this listener.
  const hudActions = {
    'speaker': function() { window.cbToggleSpeaker(); },
    'overview': function() { if (window.Reveal) Reveal.toggleOverview(); },
    'pdf': function() { window.cbDownloadPdf(); },
    'link': function() { window.cbCopySlideLink(); },
    'fullscreen': function() { window.cbToggleFullscreen(); },
    'copy-share': function() { window.cbCopyHudShareInput(); }
  };
  document.addEventListener('click', function(ev) {
    const target = ev.target && ev.target.closest ? ev.target.closest('[data-cb-action]') : null;
    if (!target || !hud || !(hud.contains(target) || target.id === 'cb-hud-sharecopybtn')) return;
    const action = hudActions[target.getAttribute('data-cb-action')];
    if (action) action();
  });
  const shareInput = document.getElementById('cb-hud-shareurl');
  if (shareInput) shareInput.addEventListener('click', function() { this.select(); });

  // Auto-fit code blocks to prevent horizontal overflow and scrollbars
  function fitCodeBlocks() {
    const pres = document.querySelectorAll('.reveal pre');
    pres.forEach(function(pre) {
      const code = pre.querySelector('code') || pre;
      code.style.fontSize = '';
      let fs = parseFloat(window.getComputedStyle(code).fontSize);
      const containerWidth = pre.clientWidth - 28;
      let safety = 30;
      while (code.scrollWidth > containerWidth && fs > 8 && safety > 0) {
        fs -= 0.5;
        code.style.fontSize = fs + 'px';
        safety--;
      }
    });
  }

  window.addEventListener('resize', fitCodeBlocks);
})();
</script>
<!-- End Claire Bible HUD Script -->
<!-- End Claire Bible Presentation HUD Toolbar -->
"""


def sanitize_presentation_assets(html_content: str) -> str:
    """Ensure relative reveal.js asset paths and slide images are sanitized properly."""
    import re
    # 1. Sanitize reveal.js vendor paths
    html_content = re.sub(r"""(['"])reveal\.js/(dist|plugin)/""", r"""\1/static/vendor/reveal.js/\2/""", html_content)

    # 2. Rewrite relative image paths images/foo.ext to /image?p=images/foo.ext
    html_content = re.sub(
        r"""(<img\s+[^>]*?src=["'])images/([A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|webp|gif))(["'])""",
        r"""\1/image?p=images/\2\3""",
        html_content,
    )
    html_content = re.sub(
        r"""(data-background-image=["'])images/([A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|webp|gif))(["'])""",
        r"""\1/image?p=images/\2\3""",
        html_content,
    )
    html_content = re.sub(
        r"""(url\(['"]?)images/([A-Za-z0-9_.-]+\.(?:jpg|jpeg|png|webp|gif))(['"]?\))""",
        r"""\1/image?p=images/\2\3""",
        html_content,
    )

    # 3. Inject <base href="/"> into <head> if not already present
    if "<base " not in html_content:
        if "<head>" in html_content:
            html_content = html_content.replace("<head>", '<head>\n<base href="/">', 1)
        elif "<head " in html_content:
            html_content = re.sub(r"(<head[^>]*>)", r'\1\n<base href="/">', html_content, count=1)

    # 4. Inject standard favicon tags if not already present
    if 'rel="icon"' not in html_content and "rel='icon'" not in html_content:
        from ..web.favicon import inject_favicon_head_tags
        html_content = inject_favicon_head_tags(html_content)

    return html_content


def inject_hud_toolbar(html_content: str) -> str:
    """Inject glassmorphic HUD toolbar before </body> tag in reveal.js presentation HTML."""
    import re
    html_content = sanitize_presentation_assets(html_content)
    # Strip any subslide badges or hint buttons that might have been baked into existing HTML
    html_content = re.sub(r'<span\s+class=["\']cb-subslide-badge[^"\']*["\'].*?</span>', '', html_content, flags=re.DOTALL)
    html_content = re.sub(r'<div\s+id=["\']cb-down-hint["\'].*?</div>', '', html_content, flags=re.DOTALL)

    if "<!-- Claire Bible Presentation HUD Toolbar -->" in html_content:
        return re.sub(
            r"<!-- Claire Bible Presentation HUD Toolbar -->.*?<!-- End Claire Bible Presentation HUD Toolbar -->",
            lambda _m: HUD_SNIPPET.strip(),
            html_content,
            flags=re.DOTALL,
        )

    if "</body>" in html_content:
        return html_content.replace("</body>", f"{HUD_SNIPPET}\n</body>", 1)
    elif "</html>" in html_content:
        return html_content.replace("</html>", f"{HUD_SNIPPET}\n</html>", 1)
    else:
        return html_content + f"\n{HUD_SNIPPET}"


_LEGACY_REVEAL_ASSET_RE = re.compile(r"""['"]reveal\.js/(?:dist|plugin)/""")
_SCRIPT_ELEMENT_RE = re.compile(r"<script\b(?P<attrs>[^>]*)>(?:(?P<body>.*?)</script>)?", re.IGNORECASE | re.DOTALL)
_NONCE_ATTR_RE = re.compile(r"""\s+nonce\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_SRC_ATTR_RE = re.compile(r"""\bsrc\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<bare>[^\s>]+))""", re.IGNORECASE)
_HUD_SCRIPT_BLOCK_RE = re.compile(
    r"<!--\s*Claire Bible HUD Script\s*-->\s*<script\b[^>]*>(?P<body>.*?)</script>\s*<!--\s*End Claire Bible HUD Script\s*-->",
    re.IGNORECASE | re.DOTALL,
)
_REVEAL_INIT_PREFIX_RE = re.compile(r"^Reveal\.initialize\s*\(")


def needs_hud_upgrade(html_content: str) -> bool:
    """Return True when compiled deck HTML lacks the current HUD toolbar or has legacy HUD or asset markers."""
    return (
        "<!-- Claire Bible Presentation HUD Toolbar -->" not in html_content
        or "<!-- Claire Bible HUD Script -->" not in html_content
        or "data-cb-action=" not in html_content
        or "cb-subslide-badge" in html_content
        or "cb-down-hint" in html_content
        or "decorateSubslides" in html_content
        or "하위 슬라이드로 계속" in html_content
        or "is-embedded" not in html_content
        or "문서로" in html_content
        or "cbReturnToDoc" in html_content
        or _LEGACY_REVEAL_ASSET_RE.search(html_content) is not None
    )


def _is_safe_converter_init_script(body: str) -> bool:
    """Return True only when an inline tail script is a single ``Reveal.initialize(...)`` call."""
    lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("//")]
    code = "\n".join(lines).strip()
    prefix_match = _REVEAL_INIT_PREFIX_RE.match(code)
    if prefix_match is None:
        return False
    depth = 1
    quote: str | None = None
    escaped = False
    end_idx = -1
    for idx in range(prefix_match.end(), len(code)):
        ch = code[idx]
        if escaped:
            escaped = False
            continue
        if quote is not None:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'", "`"):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end_idx = idx
                break
    if end_idx < 0:
        return False
    return code[end_idx + 1 :].strip() in ("", ";")


def nonce_trusted_deck_scripts(html_content: str, nonce: str) -> str:
    """Give ``nonce`` only to the scripts that the converter and the HUD put around the slides.

    The trusted scripts are in ``<head>`` and after the slides closing boundary (both ``</section>`` and ``<div class="slides">...</div>``): the reveal.js runtime, its plugins, the ``Reveal.initialize(...)`` converter script, and the HUD script inside its marker block. A script inside the slides or an unrecognized inline script gets no nonce, so the content security policy of the deck refuses it. A trusted script with ``src`` gets the nonce only when its address is a path of this server below ``/static/``. Each ``nonce`` attribute that the file already has is removed first.
    """
    from .converter import _find_slides_region

    lowered = html_content.lower()
    body_start = lowered.find("<body")
    head_end = body_start if body_start >= 0 else 0
    last_section_idx = lowered.rfind("</section>")
    last_section_end = (last_section_idx + len("</section>")) if last_section_idx >= 0 else 0
    slides_region = _find_slides_region(html_content)
    slides_close_end = slides_region[1] if slides_region is not None else 0
    if last_section_end == 0 and slides_close_end == 0:
        tail_start = len(html_content)
    else:
        tail_start = max(last_section_end, slides_close_end)

    hud_spans = [
        (m.start(), m.end())
        for m in _HUD_SCRIPT_BLOCK_RE.finditer(html_content, tail_start)
        if "<script" not in m.group("body").lower()
    ]

    def _tag(match: re.Match[str]) -> str:
        attrs = _NONCE_ATTR_RE.sub("", match.group("attrs"))
        body = match.group("body")
        if body is None:
            return f"<script{attrs}>"
        in_head = match.start() < head_end
        in_tail = match.start() >= tail_start
        if in_head or in_tail:
            src_match = _SRC_ATTR_RE.search(attrs)
            if src_match is not None:
                src = (src_match.group("dq") or src_match.group("sq") or src_match.group("bare") or "").strip()
                if src.startswith("/static/") and ".." not in src and "\\" not in src:
                    return f'<script nonce="{nonce}"{attrs}>{body}</script>'
            elif in_head:
                return f'<script nonce="{nonce}"{attrs}>{body}</script>'
            elif any(span_start <= match.start() and match.end() <= span_end for span_start, span_end in hud_spans) or _is_safe_converter_init_script(body):
                return f'<script nonce="{nonce}"{attrs}>{body}</script>'
        return f"<script{attrs}>{body}</script>"

    return _SCRIPT_ELEMENT_RE.sub(_tag, html_content)
