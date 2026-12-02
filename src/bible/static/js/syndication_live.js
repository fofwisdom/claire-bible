/* Claire Bible — Live Syndication & Cross-Theme Knowledge Workspace (/syndication) */
(function () {
  "use strict";

  // Line icon as inline SVG (static/js/icons.js).
  const ic = (name) => (window.ClaireIcons ? window.ClaireIcons.svg(name) : "");

  const ST = {
    PREFS_SLOT_PREFIX: "claire_synd_prefs_v2:",
    LIST_STYLES: ["list", "compact", "card", "roomy"],
    LEGACY_LIST_STYLES: { flat: "list" },
    DEFAULT_PREFS: {
      appTab: "kb",
      layoutMode: "three-panel",
      listStyle: "list",
      showExcerpt: true,
      readerFont: "sans",
      readerFontSize: 15,
      autoMarkReadOnOpen: true,
      autoIngestThreshold: 85,
      tagPolicy: {
        autoMapSourceTagsToEntities: true,
        createProvisionalEntityForUnknownTag: true,
        attachEntityHashtagsOnPublish: true,
        ignoredNoiseTags: "uncategorized, general, news, sponsor"
      },
      outboundPolicy: {
        rssDefaultMode: "quote_boost",
        apDefaultMode: "boost",
        atDefaultMode: "boost",
        includeCanonicalShareLink: true,
        quoteTemplate: "📌 {{title}} — {{url}} {{hashtags}}"
      }
    }
  };

  const LIST_STYLE_META = {
    list: { icon: "☰", label: "synd.kb.list_style.list", desc: "synd.kb.list_style.list_desc" },
    compact: { icon: "≡", label: "synd.kb.list_style.compact", desc: "synd.kb.list_style.compact_desc" },
    card: { icon: "▤", label: "synd.kb.list_style.card", desc: "synd.kb.list_style.card_desc" },
    roomy: { icon: "▭", label: "synd.kb.list_style.roomy", desc: "synd.kb.list_style.roomy_desc" }
  };

  // Each text of this view is a catalog key (ClaireI18n, static/locales/{en,ko}.json).
  const tr = (key, params) => window.ClaireI18n.t(key, params);
  const UI_LOCALE = document.documentElement.lang || "en";
  function i18n(key) { return tr(key); }
  function esc(s) { return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;"); }

  const cfg = window.__CLAIRE_CONFIG || {};
  const RAW_THEMES = Array.isArray(cfg.themes) && cfg.themes.length
    ? cfg.themes
    : [{ id: 0, seq: 0, number: "0", label: tr("synd.kb.default_theme"), icon: "📚", is_personal: true, is_public: true }];

  const THEMES = {};
  RAW_THEMES.forEach((srv) => {
    const k = String(srv.id);
    THEMES[k] = {
      id: srv.id,
      seq: srv.seq != null ? srv.seq : srv.id,
      number: srv.number != null ? String(srv.number) : String(srv.id),
      icon: srv.icon || "📚",
      label: srv.label || tr("synd.kb.theme_number", { id: srv.id }),
      isPublic: srv.is_public !== false,
      isPersonal: !!srv.is_personal,
      documents: [],
      entities: [],
      dispatches: [],
      loaded: false
    };
  });

  function normalizeListStyle(v) {
    const mapped = (ST.LEGACY_LIST_STYLES || {})[v] || v;
    return ST.LIST_STYLES.includes(mapped) ? mapped : ST.DEFAULT_PREFS.listStyle;
  }

  function normalizePrefs(p) {
    p.listStyle = normalizeListStyle(p.listStyle);
    if (p.outboundPolicy && p.outboundPolicy.apDefaultMode === "announce") p.outboundPolicy.apDefaultMode = "boost";
    return p;
  }

  const STORAGE_ACCOUNT_KEY = (() => {
    const meta = document.querySelector('meta[name="claire-storage-key"]');
    const v = meta ? String(meta.getAttribute("content") || "") : "";
    return v && !v.includes("__") ? v : "";
  })();

  function themeRefOf(themeKey) {
    const t = THEMES[String(themeKey)];
    return t && t.number != null ? String(t.number) : String(themeKey);
  }

  // Design Sections 5.2 and 7: the path selects the knowledge base. The personal knowledge base has the plain path; a shared one has "/kb/<number>" before the route.
  function kbPath(themeKey, route) {
    const t = THEMES[String(themeKey)];
    if (!t || t.isPersonal || String(themeKey) === "0") return route;
    return `/kb/${encodeURIComponent(themeRefOf(themeKey))}${route}`;
  }

  function kbBaseOf(themeKey) {
    const t = THEMES[String(themeKey)];
    if (!t || t.isPersonal || String(themeKey) === "0") return "";
    return `/kb/${encodeURIComponent(themeRefOf(themeKey))}`;
  }

  function apiUrlFor(key, params, query, themeKey) {
    if (window.ClaireApi && typeof window.ClaireApi.url === "function") {
      const opts = themeKey !== undefined ? { kbBase: kbBaseOf(themeKey) } : undefined;
      return window.ClaireApi.url(key, params, query, opts);
    }
    const basePaths = {
      "federation.status": "/api/federation/status",
      "federation.publish": "/api/federation/publish",
      "federation.publishPreview": "/api/federation/publish-preview",
      "federation.withdraw": "/api/federation/withdraw",
      "syndication.dispatch": "/api/syndication/dispatch",
      "syndication.dispatches": "/api/syndication/dispatches",
      "ingest.create": "/ingest",
      "system.stats": "/stats",
      "kb.document": "/document",
      "kb.documentSeen": "/document/seen",
      "kb.documentPin": "/document/pin",
      "kb.documentExport": "/document/export",
      "kb.graph": "/graph",
      "kb.documents": "/documents",
      "kb.stats": "/stats",
      "kb.reingest": "/reingest",
      "kb.regenerate": "/regenerate",
      "v1.documentRenditions": "/api/v1/kbs/{kb}/documents/{doc_id}/renditions"
    };
    const p = params || {};
    let path = (basePaths[key] || "").replace(/\{([a-zA-Z0-9_]+)\}/g, (_, name) => encodeURIComponent(String(p[name])));
    if (themeKey !== undefined) path = kbPath(themeKey, path);
    if (query) {
      const sp = new URLSearchParams();
      Object.keys(query).forEach((qKey) => {
        if (query[qKey] !== null && query[qKey] !== undefined) sp.set(qKey, String(query[qKey]));
      });
      const qs = sp.toString();
      if (qs) path += (path.indexOf("?") === -1 ? "?" : "&") + qs;
    }
    return path;
  }

  function apiPriorityOf(key) {
    return window.ClaireApi && typeof window.ClaireApi.priorityOf === "function" ? window.ClaireApi.priorityOf(key) : undefined;
  }

  function slotKey(themeKey) {
    return STORAGE_ACCOUNT_KEY ? `${ST.PREFS_SLOT_PREFIX}${STORAGE_ACCOUNT_KEY}:t${themeRefOf(themeKey)}` : null;
  }

  function readSlot(themeKey) {
    const key = slotKey(themeKey);
    if (!key) return null;
    try {
      const parsed = JSON.parse(localStorage.getItem(key) || "null");
      return parsed && typeof parsed === "object" && parsed.v === 2 ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function writeSlot(themeKey, slotPrefs, slotCustom) {
    const key = slotKey(themeKey);
    if (!key) return;
    try { localStorage.setItem(key, JSON.stringify({ v: 2, prefs: slotPrefs, custom: slotCustom || {} })); } catch (_) {}
  }

  function loadPrefs(themeKey) {
    const slot = readSlot(themeKey);
    const p = slot && slot.prefs && typeof slot.prefs === "object" ? slot.prefs : null;
    if (!p) return JSON.parse(JSON.stringify(ST.DEFAULT_PREFS));
    return normalizePrefs({
      ...ST.DEFAULT_PREFS,
      ...p,
      tagPolicy: { ...ST.DEFAULT_PREFS.tagPolicy, ...(p.tagPolicy || {}) },
      outboundPolicy: { ...ST.DEFAULT_PREFS.outboundPolicy, ...(p.outboundPolicy || {}) }
    });
  }

  function loadCustom(themeKey) {
    const slot = readSlot(themeKey);
    return slot && slot.custom && typeof slot.custom === "object" ? slot.custom : {};
  }

  function resolveInitialThemeKey() {
    const urlParams = new URLSearchParams(window.location.search);
    const reqTheme = urlParams.get("kb");
    if (reqTheme) {
      if (THEMES[reqTheme]) return reqTheme;
      const byNum = Object.keys(THEMES).find((k) => String(THEMES[k].number) === String(reqTheme));
      if (byNum) return byNum;
    }
    const activeKey = String(cfg.activeThemeId != null ? cfg.activeThemeId : "0");
    if (THEMES[activeKey]) return activeKey;
    return Object.keys(THEMES)[0] || "0";
  }

  const initThemeKey = resolveInitialThemeKey();
  const prefs = loadPrefs(initThemeKey);

  const state = {
    themeId: initThemeKey,
    layoutMode: prefs.layoutMode === "two-panel" ? "two-panel" : "three-panel",
    listStyle: prefs.listStyle,
    treeSel: { kind: "virtual", value: "all", label: tr("synd.kb.stream.all") },
    sortBy: "newest",
    searchQuery: "",
    selectedDocId: null,
    checkedIds: new Set(),
    activeArticleMenuDocId: null,
    loading: false,
    // Stage 3 of the stage bar shows only the published documents ("published"); stage 2 shows all documents ("all"). publishedKeys has "themeId:documentId" of each published document of the account.
    pubFilter: "all",
    publishedKeys: new Set(),
    publishedLoaded: false,
    // The counters of each published document (FP4-8): "themeId:documentId" gives the text that the client script made from the catalog.
    reactionLabels: {},
    // The publish view that replaces the document list (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1), or null.
    publishView: null
  };

  function reactionBadge(doc) {
    const theme = curTheme();
    const label = theme && state.reactionLabels[`${theme.id}:${doc.id}`];
    return label ? `<span class="tt-link-dot cl-inbox" data-reactions="${esc(doc.id)}">${esc(label)}</span>` : "";
  }

  function savePrefs() {
    writeSlot(state.themeId, prefs, loadCustom(state.themeId));
  }

  function curTheme() {
    return THEMES[state.themeId] || THEMES[Object.keys(THEMES)[0]];
  }

  function sanitizeContentHtml(html) {
    if (!html) return "";
    const purifier = window.DOMPurify;
    if (purifier && typeof purifier.sanitize === "function") {
      return purifier.sanitize(html, {
        ALLOWED_TAGS: ["p", "br", "b", "i", "em", "strong", "a", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "code", "pre", "span", "div", "table", "thead", "tbody", "tr", "th", "td", "img", "figure", "figcaption", "hr", "sub", "sup"],
        ALLOWED_ATTR: ["href", "src", "alt", "title", "class", "target", "rel", "width", "height"],
        ALLOW_DATA_ATTR: false
      });
    }
    const doc = new DOMParser().parseFromString(html, "text/html");
    doc.querySelectorAll("script, iframe, object, embed, style, form, input, button, link").forEach((el) => el.remove());
    doc.body.querySelectorAll("*").forEach((el) => {
      for (const attr of Array.from(el.attributes)) {
        if (attr.name.toLowerCase().startsWith("on") || attr.value.toLowerCase().startsWith("javascript:")) {
          el.removeAttribute(attr.name);
        }
      }
    });
    return doc.body.innerHTML;
  }

  function ticker(msg) {
    const el = document.getElementById("activity-ticker");
    if (el) el.textContent = `${window.ClaireTime.clock(Date.now() / 1000)} · ${msg}`;
  }

  function formatTimestamp(ts) {
    if (!ts) return tr("synd.kb.time.now");
    const num = Number(ts);
    if (!Number.isFinite(num) || num <= 0) return String(ts);
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - num));
    if (diff < 60) return tr("synd.kb.time.now");
    if (diff < 3600) return tr("synd.kb.time.minutes", { count: Math.floor(diff / 60) });
    if (diff < 86400) return tr("synd.kb.time.hours", { count: Math.floor(diff / 3600) });
    return window.ClaireTime.date(num);
  }

  // Cross-theme dispatch needs a target theme that is not the current theme.
  function hasOtherTheme() {
    return Object.keys(THEMES).length > 1;
  }

  function isPublished(theme, doc) {
    return !!(theme && doc && state.publishedKeys.has(`${theme.id}:${doc.id}`));
  }

  function getVisibleDocuments() {
    const theme = curTheme();
    if (state.treeSel.kind === "virtual" && state.treeSel.value === "dispatches") return [];
    const q = state.searchQuery.trim().toLowerCase();
    const list = (theme.documents || []).filter((doc) => {
      if (state.pubFilter === "published" && !isPublished(theme, doc)) return false;
      const s = state.treeSel;
      if (s.kind === "virtual") {
        if (s.value === "unread" && !doc.unread) return false;
        if (s.value === "starred" && !doc.starred) return false;
        if (s.value === "syndicated" && !doc.syndicationMeta && !doc.dispatchedCount) return false;
      } else if (s.kind === "source") {
        if ((doc.sourceType || "web") !== s.value) return false;
      } else if (s.kind === "entity") {
        const target = s.value.toLowerCase();
        const hasEnt = (doc.entities || []).some((e) => String(e.name || "").toLowerCase() === target);
        const inTitleOrBody = `${doc.title} ${doc.summary}`.toLowerCase().includes(target);
        if (!hasEnt && !inTitleOrBody) return false;
      }
      if (q) {
        const entStr = (doc.entities || []).map((e) => e.name).join(" ");
        const tagStr = (doc.sourceTags || []).join(" ");
        const hay = `${doc.title} ${doc.author} ${doc.summary} ${entStr} ${tagStr}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    return list.sort((a, b) => {
      if (state.sortBy === "oldest") return (a.timestamp || 0) - (b.timestamp || 0);
      if (state.sortBy === "entities") return (b.entityCount || 0) - (a.entityCount || 0);
      return (b.timestamp || 0) - (a.timestamp || 0);
    });
  }

  function listStyleLabel(style) {
    const m = LIST_STYLE_META[style] || LIST_STYLE_META.list;
    return `${m.icon} ${i18n(m.label)}`;
  }

  function applyLayoutAttr() {
    document.body.setAttribute("data-layout", state.layoutMode);
    document.body.setAttribute("data-list-style", state.listStyle);

    const listBtn = document.getElementById("btn-list-style-label");
    if (listBtn) listBtn.textContent = listStyleLabel(state.listStyle);
    document.querySelectorAll("[data-set-list-style]").forEach((btn) => {
      const style = btn.getAttribute("data-set-list-style");
      const on = style === state.listStyle;
      btn.setAttribute("aria-checked", on ? "true" : "false");
      const lbl = btn.querySelector("[data-list-style-label]");
      if (lbl) lbl.textContent = `${on ? "✓ " : "　"}${listStyleLabel(style)}`;
      const desc = btn.querySelector("[data-list-style-desc]");
      if (desc && LIST_STYLE_META[style]) desc.textContent = i18n(LIST_STYLE_META[style].desc);
    });

    const layoutBtn = document.getElementById("btn-layout-label");
    if (layoutBtn) layoutBtn.textContent = state.layoutMode === "three-panel" ? `◫ ${tr("synd.kb.layout.three")}` : `⬒ ${tr("synd.kb.layout.two")}`;
    const menu3p = document.getElementById("menu-layout-3pane-label");
    if (menu3p) menu3p.textContent = `${state.layoutMode === "three-panel" ? "✓ " : "　"}${tr("synd.kb.layout.three_long")}`;
    const menu2p = document.getElementById("menu-layout-2pane-label");
    if (menu2p) menu2p.textContent = `${state.layoutMode === "two-panel" ? "✓ " : "　"}${tr("synd.kb.layout.two_long")}`;

    const cur = THEMES[String(state.themeId)];
    const kbQuery = cur && !cur.isPersonal && String(state.themeId) !== "0" ? `?kb=${encodeURIComponent(themeRefOf(state.themeId))}` : "";
    document.querySelectorAll("a[data-settings-path]").forEach((a) => {
      a.href = `${a.getAttribute("data-settings-path")}${kbQuery}`;
    });
  }

  function renderTopBar() {
    const sel = document.getElementById("theme-selector");
    if (sel) {
      sel.innerHTML = Object.values(THEMES).map((t) => `<option value="${esc(t.id)}" ${String(t.id) === String(state.themeId) ? "selected" : ""}>${esc(t.icon)} ${esc(t.label)}</option>`).join("");
      // The same rule as in the workspace: the picker shows only when there is more than one theme.
      const wrap = sel.closest(".theme-picker-wrap");
      if (wrap) wrap.hidden = Object.keys(THEMES).length <= 1;
    }
    const streamTitle = document.getElementById("active-stream-title");
    if (streamTitle) streamTitle.textContent = state.treeSel.label;
    const cntEl = document.getElementById("selected-count-label");
    if (cntEl) cntEl.textContent = state.checkedIds.size > 0 ? tr("synd.kb.selected", { count: state.checkedIds.size }) : "";
    const sortEl = document.getElementById("btn-sort-label");
    if (sortEl) sortEl.textContent = tr("synd.kb.sort." + (["newest", "oldest", "entities"].includes(state.sortBy) ? state.sortBy : "newest"));
  }

  function renderTree() {
    const theme = curTheme();
    const docs = theme.documents || [];
    const unreadCnt = docs.filter((d) => d.unread).length;
    const starredCnt = docs.filter((d) => d.starred).length;
    const dispatchCnt = (theme.dispatches || []).length;

    const specials = [
      { v: "all", icon: ic("inbox"), label: tr("synd.kb.stream.all"), cnt: docs.length, fresh: false },
      { v: "unread", icon: ic("dot"), label: tr("synd.kb.stream.unread"), cnt: unreadCnt, fresh: unreadCnt > 0 },
      { v: "starred", icon: "★", label: tr("synd.kb.stream.starred"), cnt: starredCnt, fresh: false },
      { v: "dispatches", icon: ic("folder-arrow"), label: tr("synd.kb.stream.dispatches"), cnt: dispatchCnt, fresh: false }
    ];
    const specEl = document.getElementById("tree-specials");
    if (specEl) {
      specEl.innerHTML = specials.map((s) => {
        const act = state.treeSel.kind === "virtual" && state.treeSel.value === s.v ? "active" : "";
        return `<button type="button" class="tt-tree-item ${act}" data-tree-kind="virtual" data-tree-val="${esc(s.v)}" data-tree-lbl="${esc(s.label)}"><span>${s.icon} ${esc(s.label)}</span><span class="tt-count-pill ${s.fresh ? "fresh" : ""}">${s.cnt}</span></button>`;
      }).join("");
    }

    const sourceCounts = {};
    docs.forEach((d) => {
      const k = d.sourceType || "web";
      sourceCounts[k] = (sourceCounts[k] || 0) + 1;
    });
    const srcEl = document.getElementById("tree-sources");
    if (srcEl) {
      const entries = Object.entries(sourceCounts);
      srcEl.innerHTML = entries.length
        ? entries.map(([srcType, cnt]) => {
            const act = state.treeSel.kind === "source" && state.treeSel.value === srcType ? "active" : "";
            return `<button type="button" class="tt-tree-item ${act}" data-tree-kind="source" data-tree-val="${esc(srcType)}" data-tree-lbl="${esc(tr("synd.kb.source_label", { type: srcType.toUpperCase() }))}"><span>${ic("folder")} ${esc(srcType.toUpperCase())}</span><span class="tt-count-pill">${cnt}</span></button>`;
          }).join("")
        : `<div style="padding:6px 10px;font-size:11.5px;color:var(--muted)">${esc(tr("synd.kb.empty.documents"))}</div>`;
    }

    const entEl = document.getElementById("tree-entities");
    if (entEl) {
      const ents = (theme.entities || []).slice(0, 20);
      entEl.innerHTML = ents.length
        ? ents.map((ent) => {
            const act = state.treeSel.kind === "entity" && state.treeSel.value === ent.name ? "active" : "";
            return `<button type="button" class="tt-tree-item ${act}" data-tree-kind="entity" data-tree-val="${esc(ent.name)}" data-tree-lbl="[[${esc(ent.name)}]]"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">[[${esc(ent.name)}]] <small style="color:var(--muted)">(${esc(ent.type)})</small></span><span class="tt-count-pill">${ent.count || 1}</span></button>`;
          }).join("")
        : `<div style="padding:6px 10px;font-size:11.5px;color:var(--muted)">${esc(tr("synd.kb.empty.entities"))}</div>`;
    }

    document.querySelectorAll("[data-tree-kind]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.treeSel = {
          kind: btn.getAttribute("data-tree-kind"),
          value: btn.getAttribute("data-tree-val"),
          label: btn.getAttribute("data-tree-lbl")
        };
        renderAll();
      });
    });
  }

  // The reason that the current account cannot publish a document of the theme, as a catalog key, or "" when it can. ``null``: the page does not know the federation state of the account, thus it shows no publish control.
  function publishBlockKey(theme) {
    if (!actorStatus) return null;
    if (!theme || !theme.isPersonal) return "synd.kb.publish.blocked.shared";
    if (!actorStatus.isActor) return actorStatus.state === "account_not_active" ? "synd.kb.publish.blocked.account_not_active" : "synd.kb.publish.blocked.no_username";
    if (!theme.isPublic) return "synd.kb.publish.private_note";
    return "";
  }

  // The publish control of the reader. A published document has "발행 취소" (withdraw) in its place: the server sends the changes of a published document itself, so there is no manual update (owner, 2026-12-02).
  function publishButtonHtml(theme, doc) {
    const block = publishBlockKey(theme);
    if (block === null) return "";
    if (isPublished(theme, doc)) return `<button type="button" class="tt-btn" data-open-publish="${esc(doc.id)}" data-publish-mode="withdraw" title="${esc(tr("synd.kb.publish.withdraw_title"))}">${ic("megaphone")} ${esc(tr("synd.kb.publish.withdraw_action"))}</button>`;
    const title = block ? tr(block) : tr("synd.kb.publish.action_title");
    return `<button type="button" class="tt-btn tt-btn-pri" data-open-publish="${esc(doc.id)}" data-publish-mode="publish" title="${esc(title)}" ${block ? "disabled" : ""}>${ic("megaphone")} ${esc(tr("synd.kb.publish.action"))}</button>`;
  }

  function publishedBadgeHtml(theme, doc) {
    // Stage 3 shows only published documents: there the badge tells nothing.
    if (state.pubFilter === "published" || !isPublished(theme, doc)) return "";
    // Icon only (owner, 2026-12-02). The title gives the tooltip, and role and aria-label give the name to assistive technology.
    return `<span class="tt-link-dot published" data-published-badge role="img" title="${esc(tr("synd.kb.publish.published_title"))}" aria-label="${esc(tr("synd.kb.publish.published_badge"))}">${ic("megaphone")}</span>`;
  }

  function buildReaderHtml(doc) {
    const theme = curTheme();
    const fontCls = prefs.readerFont === "serif" ? "font-serif" : "";

    const safeDetail = sanitizeContentHtml(doc.detailHtml || `<p>${esc(doc.summary || doc.title || "")}</p>`);
    const syndNote = doc.syndicationMeta
      ? ` · ${esc(tr("synd.kb.reader.cross_source", { theme: doc.syndicationMeta.source_kb_id, document: doc.syndicationMeta.source_document_id }))}`
      : "";
    const bodySection = `<div class="tt-reader-body ${fontCls}" style="--read-fs:${prefs.readerFontSize}px">
        <div class="tt-summary-callout"><strong>${ic("pin")} ${esc(tr("synd.kb.reader.summary_title", { id: doc.id }))}</strong> — ${esc(doc.summary || doc.title)}<div style="margin-top:4px;font-size:11.5px;color:var(--muted)">${esc(tr("synd.kb.reader.summary_meta", { time: doc.timeAgo, entities: doc.entityCount || 0, relations: doc.relationCount || 0 }))}${syndNote}</div></div>
        <article class="doc-content">${safeDetail}</article>
      </div>`;

    const entities = doc.entities || [];
    const entChips = entities.map((ent) => `<button type="button" class="tt-entity-chip resolved" data-filter-entity="${esc(ent.name)}" title="${esc(tr("synd.kb.entity_filter_title"))}">[[${esc(ent.name)}]] <small style="opacity:0.8">(${esc(ent.type || "Concept")})</small></button>`).join("");
    const sourceTags = doc.sourceTags || [];
    const tagChips = sourceTags.map((tag) => `<span class="tt-entity-chip candidate">#${esc(tag)}</span>`).join("");

    const bottomMetaBar = `<footer class="tt-entity-bar" aria-label="${esc(tr("synd.kb.reader.meta_bar"))}">
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        <span style="font-weight:700;color:var(--accent)">${ic("link")} ${esc(tr("synd.kb.reader.entities_label"))}:</span>
        ${entChips || `<span style="color:var(--muted)">${esc(tr("synd.kb.reader.no_entities"))}</span>`}
      </div>
      ${sourceTags.length ? `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:4px"><span style="font-weight:700;color:var(--muted)">${ic("tag")} ${esc(tr("synd.kb.reader.tags_label"))}:</span>${tagChips}</div>` : ""}
    </footer>`;

    const dispatchBtn = hasOtherTheme()
      ? `<button type="button" class="tt-btn" data-open-dispatch="${esc(doc.id)}" title="${esc(tr("synd.kb.dispatch.action_title"))}">${ic("folder-arrow")} ${esc(tr("synd.kb.dispatch.action"))}</button>`
      : "";

    return `<div class="tt-article-card" data-reader-for="${esc(doc.id)}">
      <header class="tt-art-header">
        <div class="tt-art-title-row">
          <h2 class="tt-art-title"><a href="${esc(doc.url)}" target="_blank" rel="noopener noreferrer">${esc(doc.title)}</a></h2>
          <div style="display:inline-flex;align-items:center;gap:4px;flex-shrink:0">
            <button type="button" class="tt-btn" data-font-delta="-1" title="${esc(tr("synd.kb.reader.font_smaller"))}">A-</button>
            <button type="button" class="tt-btn" data-font-delta="1" title="${esc(tr("synd.kb.reader.font_larger"))}">A+</button>
            <button type="button" class="tt-btn" data-toggle-serif="1" title="${esc(tr("synd.kb.reader.font_toggle"))}">${esc(tr(prefs.readerFont === "serif" ? "synd.kb.reader.font_serif" : "synd.kb.reader.font_sans"))}</button>
            <button type="button" class="tt-btn" popovertarget="pop-article-actions" data-art-menu-doc="${esc(doc.id)}" title="${esc(tr("synd.kb.reader.more_actions"))}">⋯</button>
          </div>
        </div>
        <div class="tt-art-meta">
          <span><strong>${esc(theme.label)}</strong> · ${esc(tr("synd.kb.reader.author"))}: ${esc(doc.author)} · ${esc(doc.timeAgo)} · ${esc(tr("synd.kb.reader.type"))}: <code>${esc((doc.sourceType || "web").toUpperCase())}</code></span>
          <span style="display:inline-flex;gap:10px;align-items:center">
            <a href="${esc(doc.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:none;font-weight:600">${esc(tr("synd.kb.reader.open_source"))} ↗</a>
          </span>
        </div>
      </header>

      <div class="tt-view-switcher" role="toolbar" aria-label="${esc(tr("synd.kb.reader.actions_label"))}">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="tt-link-dot linked">${ic("link")} ${esc(doc.id)}</span>
          ${publishedBadgeHtml(theme, doc)}
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          ${dispatchBtn}
          ${publishButtonHtml(theme, doc)}
        </div>
      </div>

      ${bodySection}
      ${bottomMetaBar}
    </div>`;
  }

  function renderDispatchesStream(container, readerPane, theme) {
    const dispatches = theme.dispatches || [];
    if (!dispatches.length) {
      container.innerHTML = `<div style="padding:42px 20px;text-align:center;color:var(--muted);font-size:13px">${esc(tr("synd.kb.dispatch.history_empty"))}</div>`;
      readerPane.innerHTML = `<div style="padding:36px;color:var(--muted);font-size:13px">${esc(tr("synd.kb.dispatch.history_hint"))}</div>`;
      return;
    }
    container.innerHTML = dispatches.map((d) => {
      const statusBadge = d.status === "done"
        ? `<span class="tt-link-dot linked">● ${esc(tr("synd.kb.dispatch.done"))}</span>`
        : `<span class="tt-link-dot unlinked">● ${esc(d.status || "pending")}</span>`;
      return `<article class="tt-card-row" data-dispatch-doc="${esc(d.document_id || "")}">
        <div class="tt-card-topbar">
          <div class="tt-card-meta-left">
            ${statusBadge}
            <span class="tt-feed-pill proto-rss">${esc(d.mode || "cross_theme")}</span>
            <span class="tt-card-feed-title">Theme #${esc(d.kb_id)} → Theme #${esc(d.target_kb_id)}</span>
          </div>
          <div class="tt-card-meta-right">
            <span class="tt-card-time">${esc(formatTimestamp(d.created_at))}</span>
          </div>
        </div>
        <h3 class="tt-card-title">${esc(tr("synd.kb.dispatch.source_doc"))}: ${esc(d.document_id)} → ${esc(tr("synd.kb.dispatch.target_doc"))}: ${esc(d.remote_ref || "-")}</h3>
        <p class="tt-card-snippet">${d.error ? `${esc(tr("synd.kb.error"))}: ${esc(d.error)}` : ""}</p>
      </article>`;
    }).join("");
    readerPane.innerHTML = `<div style="padding:36px;color:var(--muted);font-size:13px">${esc(tr("synd.kb.dispatch.history_count", { count: dispatches.length }))}</div>`;
  }

  function renderStreamAndReader() {
    const theme = curTheme();
    const container = document.getElementById("headlines-container");
    const readerPane = document.getElementById("reader-content");
    if (!container || !readerPane) return;

    if (state.treeSel.kind === "virtual" && state.treeSel.value === "dispatches") {
      renderDispatchesStream(container, readerPane, theme);
      const footer = document.getElementById("footer-stats");
      if (footer) footer.textContent = tr("synd.kb.footer.dispatches", { id: theme.id, count: theme.dispatches.length });
      return;
    }

    const pvDoc = state.publishView && String(state.publishView.themeId) === String(theme.id) ? (theme.documents || []).find((x) => x.id === state.publishView.docId) : null;
    if (state.publishView && !pvDoc && theme.loaded && !state.loading) state.publishView = null;
    document.body.toggleAttribute("data-publish-view", !!state.publishView);
    container.classList.toggle("is-publish-view", !!state.publishView);
    if (state.publishView) {
      if (pvDoc) {
        container.innerHTML = publishViewHtml(theme, pvDoc);
        bindPublishViewEvents(theme, pvDoc);
        readerPane.innerHTML = buildReaderHtml(pvDoc);
        bindStreamAndReaderEvents();
      }
      return;
    }

    const visible = getVisibleDocuments();
    if ((state.loading && !theme.loaded) || (state.pubFilter === "published" && !state.publishedLoaded)) {
      container.innerHTML = `<div style="padding:42px 20px;text-align:center;color:var(--muted);font-size:13px">${esc(tr("synd.kb.loading"))}</div>`;
    } else if (visible.length === 0 && state.pubFilter === "published") {
      // Stage 3 lists the published documents. A publish starts from a document of stage 2.
      container.innerHTML = `<div class="synd-publish-empty" data-publish-empty><p>${esc(tr("synd.kb.publish.empty"))}</p><button type="button" class="tt-btn" data-goto-stage="ingest">${esc(tr("synd.kb.publish.go_ingest"))}</button></div>`;
    } else if (visible.length === 0) {
      container.innerHTML = `<div style="padding:42px 20px;text-align:center;color:var(--muted);font-size:13px">${esc(tr("synd.kb.empty.stream"))}</div>`;
    } else {
      container.innerHTML = visible.map((doc) => {
        const isSel = state.selectedDocId === doc.id;
        const checked = state.checkedIds.has(doc.id) ? "checked" : "";
        const srcLabel = (doc.sourceType || "web").toUpperCase();

        if (state.listStyle !== "list") {
          const entChips = (doc.entities || []).slice(0, 6).map((e) => `<span class="tt-entity-chip resolved">[[${esc(e.name)}]]</span>`).join("");
          let summaryHtml = "";
          if (state.listStyle === "card") {
            summaryHtml = `<p class="tt-card-snippet">${esc(doc.summary || "")}</p>`;
          } else if (state.listStyle === "roomy") {
            summaryHtml = `<p class="tt-card-snippet is-full">${esc(doc.summary || "")}</p>`;
          }

          return `<article class="tt-card-row ${doc.unread ? "is-unread" : ""} ${isSel ? "is-selected" : ""}" data-card-id="${esc(doc.id)}">
            <div class="tt-card-topbar">
              <div class="tt-card-meta-left">
                <input type="checkbox" class="tt-row-check" data-check-id="${esc(doc.id)}" ${checked} aria-label="${esc(tr("synd.kb.row.select", { title: doc.title }))}"/>
                <button type="button" class="tt-icon-btn ${doc.starred ? "starred" : ""}" data-star-id="${esc(doc.id)}" title="${esc(tr("synd.kb.row.star"))}">${doc.starred ? "★" : "☆"}</button>
                <span class="tt-feed-pill proto-rss">${esc(srcLabel)}</span>
                <span class="tt-card-feed-title">${esc(doc.author)}</span>
              </div>
              <div class="tt-card-meta-right">
                ${publishedBadgeHtml(theme, doc)}
                ${reactionBadge(doc)}
                <span class="tt-link-dot linked">${ic("link")} ${esc(doc.id)}</span>
                <span class="tt-card-time">${esc(doc.timeAgo)}</span>
              </div>
            </div>
            <h3 class="tt-card-title">${esc(doc.title)}</h3>
            ${summaryHtml}
            <div class="tt-card-bottom">
              <div class="tt-card-tags">${entChips || `<span style="font-size:11px;color:var(--muted)">${esc(tr("synd.kb.row.entity_count", { count: doc.entityCount || 0 }))}</span>`}</div>
              <div class="tt-card-actions">
                ${hasOtherTheme() ? `<button type="button" data-quick-dispatch="${esc(doc.id)}" class="tt-btn" style="height:23px;padding:0 7px;font-size:11px" title="${esc(tr("synd.kb.dispatch.action"))}">${ic("folder-arrow")} ${esc(tr("synd.kb.row.dispatch_short"))}</button>` : ""}
                <a class="tt-ext-link" href="${esc(doc.url)}" target="_blank" rel="noopener noreferrer" title="${esc(tr("synd.kb.row.open_new_tab"))}">↗</a>
              </div>
            </div>
          </article>`;
        }

        const excerptHtml = prefs.showExcerpt ? `<span class="tt-flat-excerpt">— ${esc(doc.summary || "")}</span>` : "";
        return `<div class="tt-row-wrap ${doc.unread ? "is-unread" : ""} ${isSel ? "is-selected" : ""}" data-row-id="${esc(doc.id)}">
          <div class="tt-flat-row" data-click-row="${esc(doc.id)}">
            <input type="checkbox" class="tt-row-check" data-check-id="${esc(doc.id)}" ${checked} aria-label="${esc(tr("synd.kb.row.select", { title: doc.title }))}"/>
            <button type="button" class="tt-icon-btn ${doc.starred ? "starred" : ""}" data-star-id="${esc(doc.id)}" title="${esc(tr("synd.kb.row.star"))}">${doc.starred ? "★" : "☆"}</button>
            ${hasOtherTheme() ? `<button type="button" class="tt-icon-btn" data-quick-dispatch="${esc(doc.id)}" title="${esc(tr("synd.kb.dispatch.action"))}" aria-label="${esc(tr("synd.kb.dispatch.action"))}">${ic("folder-arrow")}</button>` : ""}
            ${publishedBadgeHtml(theme, doc)}
            ${reactionBadge(doc)}
            <div class="tt-flat-main">
              <span class="tt-flat-title">${esc(doc.title)}</span>
              <span class="tt-flat-author">${esc(doc.author)}</span>
              ${excerptHtml}
            </div>
            <div class="tt-flat-right">
              <span class="tt-feed-pill proto-rss">${esc(srcLabel)}</span>
              <span class="tt-flat-time">${esc(doc.timeAgo)}</span>
              <a class="tt-ext-link" href="${esc(doc.url)}" target="_blank" rel="noopener noreferrer" title="${esc(tr("synd.kb.row.open_source"))}">→</a>
            </div>
          </div>
        </div>`;
      }).join("");
    }

    // Stage 3 reads only the documents of its list.
    const selDoc = (state.pubFilter === "published" ? visible : (theme.documents || [])).find((x) => x.id === state.selectedDocId) || visible[0];
    if (selDoc && state.selectedDocId !== selDoc.id) {
      state.selectedDocId = selDoc.id;
      hydrateLiveDocument(selDoc);
    }
    readerPane.innerHTML = selDoc
      ? buildReaderHtml(selDoc)
      : `<div style="padding:36px;color:var(--muted);font-size:13px">${esc(tr("synd.kb.reader.empty"))}</div>`;

    const footer = document.getElementById("footer-stats");
    if (footer) {
      footer.textContent = tr("synd.kb.footer.summary", { id: theme.id, label: theme.label, documents: theme.documents.length, entities: theme.entities.length, dispatches: theme.dispatches.length });
    }
    bindStreamAndReaderEvents();
    openPendingPublishView();
  }

  async function togglePinDocument(doc) {
    if (!doc) return;
    const nextPinned = !doc.starred;
    doc.starred = nextPinned;
    renderAll();
    try {
      await fetch(apiUrlFor("kb.documentPin", null, null, state.themeId), {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ id: doc.id, pinned: nextPinned })
      });
    } catch (_) {}
  }

  async function markDocumentSeen(doc) {
    if (!doc || !doc.unread) return;
    doc.unread = false;
    try {
      const priority = apiPriorityOf("kb.documentSeen") || "low";
      await fetch(apiUrlFor("kb.documentSeen", null, null, state.themeId), {
        method: "POST",
        priority,
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ id: doc.id })
      });
    } catch (_) {}
  }

  /* The federation state of the account (Fedify sidecar design Section 9.2): the account publishes with its own actor when it is a federation actor. ``null`` until the status arrives or when the page cannot read it. */
  let actorStatus = null;
  (async () => {
    try {
      const resp = await fetch(apiUrlFor("federation.status"), { headers: { Accept: "application/json" } });
      if (!resp.ok) return;
      const st = await resp.json();
      if (!st || typeof st !== "object") return;
      actorStatus = { isActor: !!(st.is_actor && st.handle), handle: st.handle ? String(st.handle) : "", state: String(st.actor_state || ""), followers: st.followers || null };
      renderStreamAndReader();
    } catch (_) {}
  })();

  function themeOptionLabel(t) {
    return `${t.icon} ${t.label} (#${themeRefOf(t.id)})`;
  }

  // Cross-theme dispatch: the target theme ingests the document again. This function does not send anything to other servers.
  function openDispatchModal(docId) {
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => x.id === docId);
    if (!doc || !hasOtherTheme()) return;
    const modal = document.getElementById("modal-dispatch");
    const body = document.getElementById("modal-dispatch-body");
    if (!modal || !body) return;

    const targets = Object.values(THEMES).filter((t) => String(t.id) !== String(theme.id));
    const targetOptions = targets.map((t) => `<option value="${esc(t.id)}">${esc(themeOptionLabel(t))}</option>`).join("");

    body.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center">
        <h2 id="modal-dispatch-title" style="margin:0;font-size:16px;font-weight:700">${ic("folder-arrow")} ${esc(tr("synd.kb.dispatch.dialog_title"))}</h2>
        <button type="button" id="btn-close-dispatch" class="tt-btn" aria-label="${esc(tr("common.action.close"))}">✕</button>
      </div>
      <div style="font-size:12.5px;color:var(--muted)"><code>${esc(doc.id)}</code> · <strong>${esc(doc.title)}</strong><br/>${esc(tr("synd.kb.dispatch.dialog_note"))}</div>
      <div>
        <label for="dispatch-target-theme" style="display:block;font-size:12px;font-weight:700;margin-bottom:4px">${esc(tr("synd.kb.dispatch.target_theme"))}</label>
        <select id="dispatch-target-theme" class="tt-btn" style="width:100%;height:34px">${targetOptions}</select>
      </div>
      <div id="dispatch-status-msg" style="font-size:12px;color:var(--muted)"></div>
      <div style="display:flex;justify-content:flex-end;gap:8px;padding-top:10px;border-top:1px solid var(--border)">
        <button type="button" id="btn-cancel-dispatch" class="tt-btn">${esc(tr("common.action.cancel"))}</button>
        <button type="button" id="btn-confirm-dispatch" class="tt-btn tt-btn-pri">${ic("folder-arrow")} ${esc(tr("synd.kb.dispatch.confirm"))}</button>
      </div>
    `;

    const closeBtn = document.getElementById("btn-close-dispatch");
    const cancelBtn = document.getElementById("btn-cancel-dispatch");
    const confirmBtn = document.getElementById("btn-confirm-dispatch");
    if (closeBtn) closeBtn.addEventListener("click", () => modal.close());
    if (cancelBtn) cancelBtn.addEventListener("click", () => modal.close());

    if (confirmBtn) {
      confirmBtn.addEventListener("click", async () => {
        const targetThemeId = document.getElementById("dispatch-target-theme").value;
        const msgEl = document.getElementById("dispatch-status-msg");
        confirmBtn.disabled = true;
        if (msgEl) msgEl.textContent = tr("synd.kb.dispatch.sending");
        try {
          const resp = await fetch(apiUrlFor("syndication.dispatch"), {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({
              document_id: doc.id,
              source_kb_id: Number(theme.id),
              target_kb_id: Number(targetThemeId)
            })
          });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok || !data.ok) {
            const errText = data.detail || data.error || `HTTP ${resp.status}`;
            if (msgEl) msgEl.textContent = tr("synd.kb.dispatch.failed", { error: errText });
            ticker(tr("synd.kb.dispatch.failed", { error: errText }));
            confirmBtn.disabled = false;
            return;
          }
          modal.close();
          ticker(tr("synd.kb.dispatch.completed", { id: doc.id, theme: targetThemeId, target: data.target_document_id }));
          await syncLiveThemeDb();
        } catch (err) {
          if (msgEl) msgEl.textContent = tr("synd.kb.network_error", { error: err.message || err });
          confirmBtn.disabled = false;
        }
      });
    }

    modal.showModal();
  }

  // --- Publish view (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1) ---------------------------------------------
  // Publication (ActivityPub, FEDERATION.md Section 7.6): the object is addressed to the public and delivered also to the followers. Only a document of the public personal knowledge base of the account can be published.
  // The publish view replaces the document list of the stream column. It shows what the publish sends: the preview of GET /api/federation/publish-preview, and the followers of GET /api/federation/status.
  const PUBLISH_PARAM = "publish";
  const PREVIEW_TABS = ["other", "claire", "public"];
  const RENDITION_ORDER = { standard: 0, concise: 1, academic: 2 };
  // A document ID in the address when the page opens: the view opens when the documents and the federation state are known.
  let pendingPublishId = new URLSearchParams(window.location.search).get(PUBLISH_PARAM);

  function publishUrl(docId) {
    const url = new URL(window.location.href);
    if (docId) url.searchParams.set(PUBLISH_PARAM, docId); else url.searchParams.delete(PUBLISH_PARAM);
    return url;
  }

  function openPublishView(docId, options) {
    const opts = options || {};
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => x.id === docId);
    if (!doc) return false;
    const block = publishBlockKey(theme);
    if (block === null) return false;
    // A withdraw is permitted also when a new publish is not (FEDERATION.md Section 7.6).
    if (block && !isPublished(theme, doc)) { ticker(tr(block)); return false; }
    if (state.publishView && state.publishView.docId === docId) return true;
    const container = document.getElementById("headlines-container");
    const scrollTop = state.publishView ? state.publishView.scrollTop : (container ? container.scrollTop : 0);
    state.publishView = { docId, themeId: theme.id, tab: "other", preview: null, previewError: "", followers: actorStatus.followers, sending: false, message: "", scrollTop };
    state.selectedDocId = docId;
    if (!opts.fromHistory) window.history.pushState({ claireSyndPublish: docId }, "", publishUrl(docId));
    hydrateLiveDocument(doc);
    renderAll();
    const title = document.getElementById("synd-pv-title");
    if (title) title.focus();
    loadPublishPreview(theme, doc);
    return true;
  }

  function closePublishView(options) {
    const opts = options || {};
    const view = state.publishView;
    if (!view) return;
    if (!opts.fromHistory) {
      // The view that this page opened has its own history entry: "back" closes it (popstate). Else the address loses the parameter.
      if (!opts.replace && window.history.state && window.history.state.claireSyndPublish === view.docId) { window.history.back(); return; }
      window.history.replaceState(null, "", publishUrl(null));
    }
    state.publishView = null;
    renderAll();
    const container = document.getElementById("headlines-container");
    if (container) container.scrollTop = view.scrollTop;
    const row = document.querySelector(`[data-row-id="${CSS.escape(view.docId)}"] .tt-row-check, [data-card-id="${CSS.escape(view.docId)}"] .tt-row-check`);
    if (row) row.focus();
  }

  window.addEventListener("popstate", () => {
    const wanted = new URLSearchParams(window.location.search).get(PUBLISH_PARAM);
    if (wanted) {
      if (!state.publishView || state.publishView.docId !== wanted) {
        if (!openPublishView(wanted, { fromHistory: true })) window.history.replaceState(null, "", publishUrl(null));
      }
    } else if (state.publishView) {
      closePublishView({ fromHistory: true });
    }
  });

  // Opens the view of the address parameter when the documents of the theme and the federation state are known. A document that the view cannot open loses the parameter.
  function openPendingPublishView() {
    if (!pendingPublishId || actorStatus === null || !curTheme().loaded || state.loading) return;
    const docId = pendingPublishId;
    pendingPublishId = null;
    if (document.body.getAttribute("data-stage") === "collect" || !openPublishView(docId, { fromHistory: true })) window.history.replaceState(null, "", publishUrl(null));
  }

  async function loadPublishPreview(theme, doc) {
    const view = state.publishView;
    try {
      const [previewResp, statusResp] = await Promise.all([
        fetch(apiUrlFor("federation.publishPreview", null, { kb: themeRefOf(theme.id), document_id: doc.id }), { headers: { Accept: "application/json" } }),
        fetch(apiUrlFor("federation.status"), { headers: { Accept: "application/json" } })
      ]);
      if (state.publishView !== view) return;
      const preview = await previewResp.json().catch(() => ({}));
      if (previewResp.ok) view.preview = preview; else view.previewError = preview.error || `HTTP ${previewResp.status}`;
      if (statusResp.ok) {
        const st = await statusResp.json().catch(() => null);
        if (st && st.followers) view.followers = st.followers;
      }
    } catch (err) {
      if (state.publishView !== view) return;
      view.previewError = String((err && err.message) || err);
    }
    renderPublishView();
  }

  function renditionChipsHtml(templates) {
    const ordered = Array.from(new Set(templates.length ? templates : ["standard"])).sort((a, b) => (RENDITION_ORDER[a] ?? 99) - (RENDITION_ORDER[b] ?? 99));
    return ordered.map((tpl) => `<span class="synd-publish-rendition-chip ${tpl === "standard" ? "is-primary" : ""}" data-publish-rendition="${esc(tpl)}">${esc(tr(`rendition.template.${tpl}.label`))}</span>`).join("");
  }

  function followerCounts(view) {
    const f = view.followers || {};
    const total = Number(f.total || 0);
    const servers = Number(f.servers || 0);
    const claire = Number(f.claire_servers || 0);
    return { total, servers, claire, other: Math.max(0, servers - claire) };
  }

  function recipientsHtml(view) {
    const c = followerCounts(view);
    if (!c.total) return esc(tr("synd.kb.publish.recipients_none"));
    const claire = c.claire ? ` <span class="synd-pv-muted">${esc(tr("synd.kb.publish.recipients_claire", { count: c.claire }))}</span>` : "";
    return `${esc(tr("synd.kb.publish.recipients", { total: c.total, servers: c.servers }))}${claire}`;
  }

  // An image of the link card: this origin or https only (the page allows no other image source).
  function cardImageHtml(src, large) {
    const ok = src && (src.startsWith("https://") || src.startsWith(`${window.location.origin}/`) || src.startsWith("/"));
    if (!ok) return `<span class="synd-pv-card-img ${large ? "is-large" : ""}" aria-hidden="true">${esc(tr("synd.kb.publish.preview.image"))}</span>`;
    return `<img class="synd-pv-card-img ${large ? "is-large" : ""}" src="${esc(src)}" alt="" loading="lazy" referrerpolicy="no-referrer"/>`;
  }

  function previewMetaHtml(published) {
    const handle = actorStatus.handle;
    const name = handle.replace(/^@/, "").split("@")[0];
    return `<div class="synd-pv-post-meta"><span class="synd-pv-avatar" aria-hidden="true"></span><span class="synd-pv-post-name"><b>${esc(name)}</b><span>${esc(handle)}</span></span><span class="synd-pv-post-time">${esc(tr(published ? "synd.kb.publish.published_badge" : "synd.kb.publish.preview.now"))}</span></div>`;
  }

  // The abstract of the publish preview is plain text: two line breaks between paragraphs, one line break in a paragraph. Each paragraph becomes one <p>, a single line break becomes <br>.
  function previewParagraphsHtml(text) {
    return String(text || "").split("\n\n").filter(Boolean).map((paragraph) => `<p>${paragraph.split("\n").map(esc).join("<br>")}</p>`).join("");
  }

  function previewOtherHtml(p) {
    const link = p.url ? `<p><a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.url.replace(/^https?:\/\//, ""))}</a></p>` : `<p class="synd-pv-muted">${esc(tr("synd.kb.publish.preview.url_pending"))}</p>`;
    const host = p.url ? new URL(p.url).host : window.location.host;
    return `      <article class="synd-pv-post synd-pv-other" data-preview-post="other">
        ${previewMetaHtml(p.published)}
        <div class="synd-pv-post-body"><p><strong data-preview-name>${esc(p.name)}</strong></p>${p.summary ? `<div class="synd-pv-abstract" data-preview-summary>${previewParagraphsHtml(p.summary)}</div>` : ""}${link}</div>
        <div class="synd-pv-card ${p.card.large ? "" : "is-small"}">${cardImageHtml(p.card.image, p.card.large)}<span class="synd-pv-card-text"><span class="synd-pv-muted">${esc(host)}</span><b>${esc(p.card.title)}</b><span class="synd-pv-muted">${esc(p.card.description)}</span></span></div>
      </article>
      <p class="synd-pv-caption">${esc(tr("synd.kb.publish.preview.other_caption"))}</p>`;
  }

  function previewClaireHtml(p) {
    const cut = p.summary && p.summary.endsWith("…") ? `<p class="synd-pv-caption">${esc(tr("synd.kb.publish.preview.cut"))}</p>` : "";
    // The list of the client view shows the plain text of the content in one block of three lines at most (usercontent.remote_item_text): the preview has the same form.
    const link = p.url ? ` <a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.url)}</a>` : "";
    return `      <article class="synd-post synd-pv-post" data-preview-post="claire">
        <div class="synd-post-meta"><span class="synd-post-author">${esc(actorStatus.handle.replace(/^@/, "").split("@")[0])}</span><span class="synd-post-handle">${esc(actorStatus.handle)}</span><span class="synd-post-time">${esc(tr(p.published ? "synd.kb.publish.published_badge" : "synd.kb.publish.preview.now"))}</span></div>
        <div class="synd-post-title" data-preview-name>${esc(p.name)}</div>
        <div class="synd-post-text">${esc(String(p.text || "").replace(/\s*\n+\s*/g, " "))}${link}</div>
      </article>
      ${cut}
      <div class="synd-pv-hint"><span>${esc(tr("synd.kb.publish.preview.claire_open"))}</span><span class="synd-publish-rendition-chips">${renditionChipsHtml(p.renditions || [])}</span></div>`;
  }

  function previewPublicHtml(p, doc) {
    const url = p.url || tr("synd.kb.publish.preview.url_pending");
    return `<div class="synd-pv-page" data-preview-post="public">
        <div class="synd-pv-page-bar"><span class="synd-pv-page-url">${esc(url)}</span></div>
        <div class="synd-pv-page-body"><b class="synd-pv-page-title">${esc(p.name)}</b><span class="synd-pv-muted">${esc(actorStatus.handle)}</span><span class="synd-publish-rendition-chips">${renditionChipsHtml(p.renditions || [])}</span>${p.summary ? `<div class="synd-pv-page-abstract">${previewParagraphsHtml(p.summary)}</div>` : ""}<span class="synd-pv-muted">${esc(doc.title)}</span></div>
      </div>
      <p class="synd-pv-caption"><b>${esc(tr("synd.kb.publish.preview.public_caption"))}</b></p>`;
  }

  function previewPaneHtml(view, doc) {
    if (view.previewError) return `<p class="synd-pv-error" role="alert">${esc(tr("synd.kb.publish.preview_failed", { error: view.previewError }))}</p>`;
    if (!view.preview) return `<p class="synd-pv-muted">${esc(tr("synd.kb.loading"))}</p>`;
    if (view.tab === "claire") return previewClaireHtml(view.preview);
    if (view.tab === "public") return previewPublicHtml(view.preview, doc);
    return previewOtherHtml(view.preview);
  }

  function publishViewHtml(theme, doc) {
    const view = state.publishView;
    const published = isPublished(theme, doc);
    const actionKey = published ? "synd.kb.publish.withdraw_action" : "synd.kb.publish.action";
    const c = followerCounts(view);
    const counts = { other: c.total ? tr("synd.kb.publish.preview.count", { count: c.other }) : "", claire: c.total ? tr("synd.kb.publish.preview.count", { count: c.claire }) : "", public: tr("synd.kb.publish.preview.anyone") };
    const tabs = PREVIEW_TABS.map((key) => {
      const on = view.tab === key;
      return `<button type="button" role="tab" class="synd-pv-tab" id="synd-pv-tab-${key}" aria-controls="synd-pv-pane" aria-selected="${on}" tabindex="${on ? 0 : -1}" data-publish-tab="${key}">${esc(tr(`synd.kb.publish.preview.${key}`))}${counts[key] ? ` <span class="synd-pv-muted">${esc(counts[key])}</span>` : ""}</button>`;
    }).join("");
    const templates = view.preview && Array.isArray(view.preview.renditions) ? view.preview.renditions : [];
    return `<section class="synd-pv" role="region" aria-labelledby="synd-pv-title" data-publish-view="${esc(doc.id)}" data-publish-mode="${published ? "withdraw" : "publish"}">
      <div class="synd-pv-head">
        <button type="button" class="tt-btn" data-close-publish>← ${esc(tr("synd.kb.publish.back"))}</button>
        <h2 id="synd-pv-title" tabindex="-1">${ic("megaphone")} ${esc(tr(actionKey))}</h2>
        <span class="synd-pv-doc" title="${esc(doc.title)}">${esc(doc.title)}</span>
      </div>
      <div class="synd-pv-body">
        <dl class="synd-pv-facts">
          <dt>${esc(tr("synd.kb.publish.target"))}</dt><dd><b data-publish-handle>${esc(actorStatus.handle)}</b></dd>
          <dt>${esc(tr("synd.kb.publish.recipients_label"))}</dt><dd data-publish-recipients>${recipientsHtml(view)}</dd>
          <dt>${esc(tr("synd.kb.publish.renditions_label"))}</dt><dd id="publish-renditions"><span class="synd-publish-rendition-chips">${renditionChipsHtml(templates)}</span> <span class="synd-pv-muted">${esc(tr("synd.kb.publish.renditions_hint"))}</span></dd>
        </dl>
        <div>
          <h3 class="synd-pv-label" id="synd-pv-preview-label">${esc(tr(published ? "synd.kb.publish.preview_label_now" : "synd.kb.publish.preview_label"))}</h3>
          <div class="synd-pv-tabs" role="tablist" aria-labelledby="synd-pv-preview-label">${tabs}</div>
          <div class="synd-pv-pane" id="synd-pv-pane" role="tabpanel" aria-labelledby="synd-pv-tab-${view.tab}">${previewPaneHtml(view, doc)}</div>
        </div>
        <ul class="synd-pv-notice">
          ${published
            ? `<li>${esc(tr("synd.kb.publish.notice.auto_update"))}</li><li>${esc(tr("synd.kb.publish.notice.withdraw_effect"))}</li><li>${esc(tr("synd.kb.publish.notice.withdraw_keeps"))}</li>`
            : `<li>${esc(tr("synd.kb.publish.notice.who"))}</li><li>${esc(tr("synd.kb.publish.notice.what"))}</li><li>${esc(tr("synd.kb.publish.notice.remove"))}</li>`}
        </ul>
      </div>
      <div class="synd-pv-foot">
        <span id="publish-msg" class="synd-pv-muted" role="status">${esc(view.message)}</span>
        <span class="synd-pv-actions">
          ${published
            ? `<button type="button" class="tt-btn" id="btn-cancel-publish" data-close-publish>${esc(tr("common.action.close"))}</button>
          <button type="button" class="tt-btn synd-btn-danger" id="btn-confirm-withdraw" ${view.sending || !(view.preview && view.preview.object_id) ? "disabled" : ""}>${esc(tr("synd.kb.publish.withdraw_action"))}</button>`
            : `<button type="button" class="tt-btn" id="btn-cancel-publish" data-close-publish>${esc(tr("common.action.cancel"))}</button>
          <button type="button" class="tt-btn tt-btn-pri" id="btn-confirm-publish" ${view.sending ? "disabled" : ""}>${ic("megaphone")} ${esc(tr("synd.kb.publish.action"))}</button>`}
        </span>
      </div>
    </section>`;
  }

  // Renders the view again in place (tab change, preview arrival, status message) and keeps the focus on the same control.
  function renderPublishView() {
    const view = state.publishView;
    const container = document.getElementById("headlines-container");
    if (!view || !container) return;
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => x.id === view.docId);
    if (!doc) return;
    const focusedId = document.activeElement && document.activeElement.id;
    container.innerHTML = publishViewHtml(theme, doc);
    bindPublishViewEvents(theme, doc);
    if (focusedId) {
      const el = document.getElementById(focusedId);
      if (el && container.contains(el)) el.focus();
    }
  }

  function bindPublishViewEvents(theme, doc) {
    const view = state.publishView;
    document.querySelectorAll("[data-close-publish]").forEach((btn) => btn.addEventListener("click", () => closePublishView()));
    document.querySelectorAll("[data-publish-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        view.tab = btn.getAttribute("data-publish-tab");
        renderPublishView();
        const tab = document.getElementById(`synd-pv-tab-${view.tab}`);
        if (tab) tab.focus();
      });
      btn.addEventListener("keydown", (e) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
        e.preventDefault();
        const i = PREVIEW_TABS.indexOf(view.tab);
        const next = e.key === "Home" ? 0 : e.key === "End" ? PREVIEW_TABS.length - 1 : (i + (e.key === "ArrowRight" ? 1 : PREVIEW_TABS.length - 1)) % PREVIEW_TABS.length;
        view.tab = PREVIEW_TABS[next];
        renderPublishView();
        const tab = document.getElementById(`synd-pv-tab-${view.tab}`);
        if (tab) tab.focus();
      });
    });
    const confirmBtn = document.getElementById("btn-confirm-publish");
    if (confirmBtn) confirmBtn.addEventListener("click", () => sendPublish(theme, doc));
    const withdrawBtn = document.getElementById("btn-confirm-withdraw");
    if (withdrawBtn) withdrawBtn.addEventListener("click", () => sendWithdraw(theme, doc));
  }

  async function sendPublish(theme, doc) {
    const view = state.publishView;
    if (!view || view.sending) return;
    view.sending = true;
    view.message = tr("synd.kb.publish.sending");
    renderPublishView();
    try {
      const resp = await fetch(apiUrlFor("federation.publish"), {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ kb: themeRefOf(theme.id), document_id: doc.id })
      });
      const data = await resp.json().catch(() => ({}));
      if (state.publishView !== view) return;
      if (resp.status !== 202 || !data.object) {
        const errText = data.error || `HTTP ${resp.status}`;
        view.sending = false;
        view.message = tr("synd.kb.publish.failed", { error: errText });
        ticker(view.message);
        renderPublishView();
        return;
      }
      state.publishedKeys.add(`${theme.id}:${doc.id}`);
      closePublishView();
      ticker(tr("synd.kb.publish.created", { id: doc.id, handle: actorStatus.handle }));
      if (typeof bridge.onPublished === "function") bridge.onPublished();
    } catch (err) {
      if (state.publishView !== view) return;
      view.sending = false;
      view.message = tr("synd.kb.network_error", { error: (err && err.message) || err });
      renderPublishView();
    }
  }

  // Withdraw (POST /api/federation/withdraw, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7): the object stays, and the followers get an Update to the title of a withdrawn publication and a mask. The document shows as not published; a new publish gives the same object its content again. The object number comes from the preview.
  async function sendWithdraw(theme, doc) {
    const view = state.publishView;
    if (!view || view.sending || !(view.preview && view.preview.object_id)) return;
    view.sending = true;
    view.message = tr("synd.kb.publish.withdrawing");
    renderPublishView();
    try {
      const resp = await fetch(apiUrlFor("federation.withdraw"), {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ object_id: view.preview.object_id })
      });
      const data = await resp.json().catch(() => ({}));
      if (state.publishView !== view) return;
      if (resp.status !== 202 || !data.withdrawn) {
        view.sending = false;
        view.message = tr("synd.kb.publish.withdraw_failed", { error: data.error || `HTTP ${resp.status}` });
        ticker(view.message);
        renderPublishView();
        return;
      }
      state.publishedKeys.delete(`${theme.id}:${doc.id}`);
      closePublishView();
      ticker(tr("synd.kb.publish.withdrawn", { id: doc.id }));
      if (typeof bridge.onPublished === "function") bridge.onPublished();
    } catch (err) {
      if (state.publishView !== view) return;
      view.sending = false;
      view.message = tr("synd.kb.network_error", { error: (err && err.message) || err });
      renderPublishView();
    }
  }

  // The publish command of the two menus has the name of what it opens for the document of the menu: "발행…" or "발행 취소…".
  ["pop-article-actions", "pop-doc-context"].forEach((id) => {
    const pop = document.getElementById(id);
    if (!pop) return;
    pop.addEventListener("beforetoggle", (e) => {
      if (e.newState !== "open") return;
      const theme = curTheme();
      const doc = (theme.documents || []).find((x) => x.id === state.activeArticleMenuDocId);
      const label = pop.querySelector('[data-art-cmd="publish"] [data-i18n]');
      if (label) label.textContent = tr(doc && isPublished(theme, doc) ? "synd.kb.publish.withdraw_menu" : "synd.kb.publish.menu");
    });
  });

  function bindStreamAndReaderEvents() {
    document.querySelectorAll("[data-check-id]").forEach((chk) => {
      chk.addEventListener("click", (e) => e.stopPropagation());
      chk.addEventListener("change", (e) => {
        const id = chk.getAttribute("data-check-id");
        if (e.target.checked) state.checkedIds.add(id); else state.checkedIds.delete(id);
        renderTopBar();
      });
    });

    document.querySelectorAll("[data-star-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const doc = (curTheme().documents || []).find((x) => x.id === btn.getAttribute("data-star-id"));
        togglePinDocument(doc);
      });
    });

    document.querySelectorAll("[data-quick-dispatch], [data-open-dispatch]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const id = btn.getAttribute("data-quick-dispatch") || btn.getAttribute("data-open-dispatch");
        openDispatchModal(id);
      });
    });

    document.querySelectorAll("[data-open-publish]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openPublishView(btn.getAttribute("data-open-publish"));
      });
    });

    document.querySelectorAll("[data-goto-stage]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (typeof bridge.requestStage === "function") bridge.requestStage(btn.getAttribute("data-goto-stage"));
      });
    });

    document.querySelectorAll(".tt-ext-link").forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));

    document.querySelectorAll("[data-card-id], [data-click-row]").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("button") || e.target.closest("input") || e.target.closest("a")) return;
        const id = el.getAttribute("data-card-id") || el.getAttribute("data-click-row");
        const doc = (curTheme().documents || []).find((x) => x.id === id);
        state.selectedDocId = id;
        if (doc && prefs.autoMarkReadOnOpen) markDocumentSeen(doc);
        hydrateLiveDocument(doc);
        // The view of a published document asks for the opinions of other servers (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 B1).
        if (typeof bridge.onOpenDocument === "function") bridge.onOpenDocument(curTheme().id, id);
        renderAll();
      });
    });

    document.querySelectorAll("[data-font-delta]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const delta = Number(btn.getAttribute("data-font-delta")) || 0;
        prefs.readerFontSize = Math.min(22, Math.max(13, (prefs.readerFontSize || 15) + delta));
        savePrefs();
        renderStreamAndReader();
      });
    });

    document.querySelectorAll("[data-toggle-serif]").forEach((btn) => {
      btn.addEventListener("click", () => {
        prefs.readerFont = prefs.readerFont === "serif" ? "sans" : "serif";
        savePrefs();
        renderStreamAndReader();
      });
    });

    document.querySelectorAll("[data-filter-entity]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const entName = btn.getAttribute("data-filter-entity");
        state.treeSel = { kind: "entity", value: entName, label: `[[${entName}]]` };
        renderAll();
      });
    });

    document.querySelectorAll("[data-art-menu-doc]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeArticleMenuDocId = btn.getAttribute("data-art-menu-doc");
      });
    });
  }

  async function hydrateLiveDocument(doc) {
    if (!doc || doc.hydrated) return;
    try {
      const resp = await fetch(apiUrlFor("kb.document", null, { id: doc.id }, state.themeId), { headers: { Accept: "application/json" } });
      if (!resp.ok) return;
      const d = await resp.json();
      doc.hydrated = true;
      if (d.detail_html) doc.detailHtml = d.detail_html;
      else if (d.detail || d.summary) doc.detailHtml = `<p>${esc(d.detail || d.summary)}</p>`;
      if (Array.isArray(d.nodes) && d.nodes.length) {
        doc.entities = d.nodes.map((n) => ({
          name: String(n.label || n.name || n.id || "").trim(),
          type: n.group || n.type || "Concept"
        })).filter((e) => e.name);
        doc.entityCount = doc.entities.length;
      }
      if (d.meta && typeof d.meta === "object") {
        if (Array.isArray(d.meta.tags)) doc.sourceTags = d.meta.tags.map(String);
        if (d.meta.syndication) doc.syndicationMeta = d.meta.syndication;
      }
      renderStreamAndReader();
    } catch (_) {}
  }

  async function syncLiveThemeDb() {
    const theme = curTheme();
    const ref = themeRefOf(state.themeId);
    state.loading = true;
    renderStreamAndReader();
    try {
      const [gResp, dResp, dispResp] = await Promise.all([
        fetch(apiUrlFor("kb.graph", null, null, state.themeId), { headers: { Accept: "application/json" } }),
        fetch(apiUrlFor("kb.documents", null, null, state.themeId), { headers: { Accept: "application/json" } }),
        fetch(apiUrlFor("syndication.dispatches", null, { kb_id: theme.id }), { headers: { Accept: "application/json" } })
      ]);

      if (gResp.ok) {
        const g = await gResp.json();
        theme.entities = (g.nodes || []).map((n) => ({
          name: String(n.label || n.name || "").trim(),
          type: n.group || n.type || "Concept",
          count: n.degree || 1
        })).filter((e) => e.name);
      }

      if (dResp.ok) {
        const dJson = await dResp.json();
        const rawDocs = Array.isArray(dJson.documents) ? dJson.documents : (Array.isArray(dJson.items) ? dJson.items : []);
        theme.documents = rawDocs.map((doc) => ({
          id: doc.id,
          title: doc.title || doc.id,
          author: doc.author || "Claire DB",
          url: doc.url || `/p?id=${encodeURIComponent(doc.id)}`,
          sourceType: doc.source_type || "web",
          timestamp: Number(doc.fetched_at || 0),
          timeAgo: formatTimestamp(doc.fetched_at),
          unread: !doc.seen,
          starred: !!doc.pinned,
          summary: doc.summary || doc.title || "",
          detailHtml: doc.detail_html || `<p>${esc(doc.summary || doc.title || "")}</p>`,
          entityCount: Number(doc.entity_count || 0),
          relationCount: Number(doc.relation_count || 0),
          entities: [],
          sourceTags: [],
          syndicationMeta: null,
          hydrated: false
        }));
      }

      if (dispResp.ok) {
        const dispJson = await dispResp.json();
        theme.dispatches = Array.isArray(dispJson.dispatches) ? dispJson.dispatches : [];
      }

      theme.loaded = true;
      if (!state.selectedDocId && theme.documents.length > 0) {
        state.selectedDocId = theme.documents[0].id;
      }
      const sel = theme.documents.find((d) => d.id === state.selectedDocId);
      if (sel) hydrateLiveDocument(sel);
    } catch (_) {
      theme.loaded = true;
    } finally {
      state.loading = false;
    }
    renderAll();
  }

  function closeOpenPopovers() {
    document.querySelectorAll(".tt-popover").forEach((p) => {
      try { if (p.matches(":popover-open") || p.classList.contains(":popover-open")) p.hidePopover(); } catch (_) {}
    });
    if (window.ClaireAppBar) window.ClaireAppBar.closePopovers();
  }

  function setListStyle(style) {
    state.listStyle = normalizeListStyle(style);
    prefs.listStyle = state.listStyle;
    savePrefs();
    closeOpenPopovers();
    ticker(`${tr("synd.kb.list_style.title")}: ${listStyleLabel(state.listStyle)} — ${i18n(LIST_STYLE_META[state.listStyle].desc)}`);
    renderAll();
  }

  function cycleListStyle() {
    const i = ST.LIST_STYLES.indexOf(state.listStyle);
    setListStyle(ST.LIST_STYLES[(i + 1) % ST.LIST_STYLES.length]);
  }

  function toggleLayoutMode(forced) {
    if (forced) state.layoutMode = forced;
    else state.layoutMode = state.layoutMode === "three-panel" ? "two-panel" : "three-panel";
    prefs.layoutMode = state.layoutMode;
    savePrefs();
    closeOpenPopovers();
    ticker(`${tr("synd.kb.layout.title")}: ${tr(state.layoutMode === "three-panel" ? "synd.kb.layout.three_long" : "synd.kb.layout.two_long")}`);
    renderAll();
  }

  function bindGlobalControls() {
    document.querySelectorAll('dialog[closedby="any"]').forEach((dlg) => {
      if (!("closedBy" in HTMLDialogElement.prototype)) {
        dlg.addEventListener("click", (ev) => { if (ev.target === dlg) dlg.close(); });
      }
    });
    document.querySelectorAll("[data-close-dialog]").forEach((b) => {
      b.addEventListener("click", () => {
        const d = document.getElementById(b.getAttribute("data-close-dialog"));
        if (d) d.close();
      });
    });

    const themeSel = document.getElementById("theme-selector");
    if (themeSel) {
      themeSel.addEventListener("change", (e) => {
        selectTheme(e.target.value);
        syncLiveThemeDb();
      });
    }

    document.querySelectorAll("[data-set-list-style]").forEach((btn) => {
      btn.addEventListener("click", () => setListStyle(btn.getAttribute("data-set-list-style")));
    });

    const btnLayout = document.getElementById("btn-toggle-layout");
    if (btnLayout) btnLayout.addEventListener("click", () => toggleLayoutMode());

    const menuLayout3p = document.getElementById("menu-layout-3pane");
    if (menuLayout3p) menuLayout3p.addEventListener("click", () => toggleLayoutMode("three-panel"));

    const menuLayout2p = document.getElementById("menu-layout-2pane");
    if (menuLayout2p) menuLayout2p.addEventListener("click", () => toggleLayoutMode("two-panel"));

    const btnRefresh = document.getElementById("btn-refresh");
    if (btnRefresh) btnRefresh.addEventListener("click", () => syncLiveThemeDb());

    const btnMarkRead = document.getElementById("btn-mark-read");
    if (btnMarkRead) {
      btnMarkRead.addEventListener("click", () => {
        const docs = curTheme().documents || [];
        const targets = state.checkedIds.size > 0 ? docs.filter((x) => state.checkedIds.has(x.id)) : getVisibleDocuments();
        targets.forEach((d) => markDocumentSeen(d));
        ticker(tr("synd.kb.marked_read", { count: targets.length }));
        renderAll();
      });
    }

    const searchInput = document.getElementById("stream-search");
    if (searchInput) {
      searchInput.addEventListener("input", (e) => {
        state.searchQuery = e.target.value;
        renderStreamAndReader();
      });
    }

    document.querySelectorAll("[data-sort]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.sortBy = btn.getAttribute("data-sort");
        closeOpenPopovers();
        renderAll();
      });
    });

    document.querySelectorAll("[data-art-cmd]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cmd = btn.getAttribute("data-art-cmd");
        const doc = (curTheme().documents || []).find((x) => x.id === state.activeArticleMenuDocId);
        closeOpenPopovers();
        if (!doc) return;
        if (cmd === "open-url") window.open(doc.url, "_blank", "noopener");
        else if (cmd === "show-url") window.prompt(tr("synd.kb.url_prompt"), doc.url);
        else if (cmd === "toggle-unread") { markDocumentSeen(doc); renderAll(); }
        else if (cmd === "toggle-star") togglePinDocument(doc);
        else if (cmd === "dispatch") openDispatchModal(doc.id);
        else if (cmd === "publish") openPublishView(doc.id);
        // MD-3: the Markdown export of a knowledge base document. The response is a file (Content-Disposition: attachment).
        else if (cmd === "export-md") window.location.assign(apiUrlFor("kb.documentExport", null, { id: doc.id, format: "markdown" }, state.themeId));
      });
    });

    let latestSyndEffortSpec = null;

    // The path selects the knowledge base (design Section 5.2). ``personal`` true: the effort options of the personal knowledge base, where an ingest writes.
    async function refreshSyndEffortSpec(personal) {
      try {
        const statsKey = personal ? "system.stats" : "kb.stats";
        const statsUrl = personal ? apiUrlFor("system.stats") : apiUrlFor("kb.stats", null, null, state.themeId);
        const priority = apiPriorityOf(statsKey) || "low";
        const r = await fetch(statsUrl, { cache: "no-store", priority });
        if (!r.ok) return;
        const d = await r.json();
        // The extraction modes of the ingest dialogs (AED4-rev): the API first and checked when the account has one, then the agent client queue.
        if (d && Array.isArray(d.extraction_modes) && window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.setExtractionModes === "function") {
          window.ClaireIngestDialogs.setExtractionModes(d.extraction_modes);
        }
        if (d && d.ingest_effort) {
          latestSyndEffortSpec = d.ingest_effort;
          if (window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.setEffortSpec === "function") {
            window.ClaireIngestDialogs.setEffortSpec(d.ingest_effort);
          }
        }
      } catch (_) {}
    }

    function openIngestModal() {
      closeOpenPopovers();
      if (!window.ClaireIngestDialogs) return;
      // Ingest writes only to the personal knowledge base of the account: the form has no knowledge base selector.
      window.ClaireIngestDialogs.openIngestDialog({ effortSpec: latestSyndEffortSpec });
      refreshSyndEffortSpec(true);
    }

    async function submitIngestModal() {
      const payloadEl = document.getElementById("ingin");
      const submitBtn = document.getElementById("btn-submit-ingest");
      const payload = payloadEl ? payloadEl.value.trim() : "";
      const amountChoice = document.querySelector('input[name="ingest-amount"]:checked');
      const effortChoice = document.querySelector('input[name="ingest-effort"]:checked');
      const extractionMode = window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedExtractionMode === "function" ? window.ClaireIngestDialogs.selectedExtractionMode("ingest-extraction") : "";
      const toClient = extractionMode === "client";
      if (!payload) return;
      if (submitBtn) submitBtn.disabled = true;
      ticker(tr("synd.kb.ingest.sending"));
      try {
        // The queue of the agent client keeps the full source and calls no LLM: amount and effort do not apply.
        const renditions = window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedRenditions === "function" ? window.ClaireIngestDialogs.selectedRenditions() : [];
        const bodyObj = { payload, full_content: !toClient && !!(amountChoice && amountChoice.value === "full"), extraction_mode: extractionMode, renditions, async_renditions: true };
        if (!toClient && effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        const resp = await fetch(apiUrlFor("ingest.create"), {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(bodyObj)
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          const errText = tr("synd.kb.ingest.failed", { error: data.detail || data.error || resp.status });
          if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("ingest-modal-msg", errText, true);
          ticker(errText);
        } else {
          // Design Section 8.7: a document that looks like fiction shows with the action "Contribute to this theme". The dialog stays open for that action.
          const noticesHtml = window.ClaireIngestDialogs ? window.ClaireIngestDialogs.ingestNoticesHtml(data) : "";
          const noticesEl = document.getElementById("ingest-notices");
          const rendList = Array.isArray(data.renditions) ? data.renditions : [];
          const hasRendErr = !!data.detail_error || rendList.some((r) => r && r.state === "failed");
          const rendSummary = rendList.map((r) => {
            if (!r || !r.template) return "";
            const tplKey = "rendition.template." + r.template + ".label";
            const label = tr(tplKey) !== tplKey ? tr(tplKey) : r.template;
            if (r.state === "failed") return tr("ws.ingest.rendition_state.failed", { label, error: r.error || "failed" });
            if (r.state === "queued" || r.state === "waiting_parent" || r.state === "made" || r.state === "existing") return tr("ws.ingest.rendition_state." + r.state, { label });
            return label;
          }).filter(Boolean).join(" · ");
          let baseMsg = data.staged ? tr("synd.ingest.staged", { id: data.document_id || "" }) : tr("synd.kb.ingest.completed", { id: data.document_id || "" });
          if (data.detail_error) baseMsg += " · " + tr("ws.ingest.standard_failed", { error: data.detail_error });
          if (rendSummary) baseMsg += " (" + rendSummary + ")";
          if (noticesHtml && noticesEl) {
            noticesEl.innerHTML = noticesHtml;
            window.ClaireIngestDialogs.showMsg("ingest-modal-msg", baseMsg, hasRendErr);
          } else if (hasRendErr && window.ClaireIngestDialogs) {
            window.ClaireIngestDialogs.showMsg("ingest-modal-msg", baseMsg, true);
          } else if (window.ClaireIngestDialogs) {
            window.ClaireIngestDialogs.closeDialog("modal-ingest");
          }
          if (payloadEl) payloadEl.value = "";
          if (data.document_id && !data.staged) state.selectedDocId = data.document_id;
          ticker(baseMsg);
          if (window.ClaireAppBar && typeof window.ClaireAppBar.refreshIngestQueue === "function") {
            window.ClaireAppBar.refreshIngestQueue();
          }
          await syncLiveThemeDb();
        }
      } catch (err) {
        const errText = tr("synd.kb.ingest.failed", { error: err.message || err });
        if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("ingest-modal-msg", errText, true);
        ticker(errText);
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    }

    function openReingestModal() {
      closeOpenPopovers();
      if (!window.ClaireIngestDialogs) return;
      const curDoc = (curTheme().documents || []).find((x) => x.id === state.selectedDocId);
      window.ClaireIngestDialogs.openReingestDialog({
        effortSpec: latestSyndEffortSpec,
        target: curDoc ? (curDoc.url || curDoc.id || "") : "",
        selectedDocLabel: curDoc ? `${esc(tr("ws.common.selected_doc"))} <b>${esc(curDoc.title || curDoc.id)}</b>` : ""
      });
      refreshSyndEffortSpec(false);
    }

    async function submitReingestModal() {
      const targetEl = document.getElementById("reingtarget");
      const untombEl = document.getElementById("reinguntombstone");
      const submitBtn = document.getElementById("btn-submit-reingest");
      const target = targetEl ? targetEl.value.trim() : "";
      const amountChoice = document.querySelector('input[name="reingest-amount"]:checked');
      const effortChoice = document.querySelector('input[name="reingest-effort"]:checked');
      if (!target) return;
      if (submitBtn) submitBtn.disabled = true;
      ticker(tr("ws.reingest.starting"));
      try {
        const bodyObj = { target, full_content: !!(amountChoice && amountChoice.value === "full"), untombstone: !!(untombEl && untombEl.checked) };
        if (effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        const resp = await fetch(apiUrlFor("kb.reingest", null, null, state.themeId), {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(bodyObj)
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          const errText = `${tr("ws.reingest.failed")} ${data.detail || data.error || resp.status}`;
          if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("reingest-modal-msg", errText, true);
          ticker(errText);
        } else {
          if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.closeDialog("modal-reingest");
          if (data.document_id) state.selectedDocId = data.document_id;
          ticker(tr("ws.ingest.updated"));
          await syncLiveThemeDb();
        }
      } catch (err) {
        const errText = `${tr("ws.reingest.failed")} ${err.message || err}`;
        if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("reingest-modal-msg", errText, true);
        ticker(errText);
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    }

    function openRegenModal() {
      closeOpenPopovers();
      if (!window.ClaireIngestDialogs) return;
      const curDoc = (curTheme().documents || []).find((x) => x.id === state.selectedDocId);
      window.ClaireIngestDialogs.openRegenDialog({
        effortSpec: latestSyndEffortSpec,
        target: curDoc ? (curDoc.id || curDoc.url || "") : "",
        selectedDocLabel: curDoc ? `${esc(tr("ws.common.selected_doc"))} <b>${esc(curDoc.title || curDoc.id)}</b>` : ""
      });
      refreshSyndEffortSpec(false);
    }

    async function submitRegenModal(isDryRun) {
      const targetEl = document.getElementById("regentarget");
      const refetchEl = document.getElementById("regenrefetch");
      const resDiv = document.getElementById("regenresult");
      const submitBtn = document.getElementById("btn-submit-regen");
      const compChoice = document.querySelector('input[name="regen-comp"]:checked');
      const effortChoice = document.querySelector('input[name="regen-effort"]:checked');
      const target = targetEl ? targetEl.value.trim() : "";
      const component = compChoice ? compChoice.value : "all";
      if (!target) return;
      if (isDryRun && resDiv) resDiv.innerHTML = `<p class="synd-note">${esc(tr("ws.regen.analyzing"))}</p>`;
      if (!isDryRun && submitBtn) submitBtn.disabled = true;
      try {
        const bodyObj = { target, component, dry_run: !!isDryRun, refetch: !!(refetchEl && refetchEl.checked) };
        if (effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        const resp = await fetch(apiUrlFor("kb.regenerate", null, null, state.themeId), {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(bodyObj)
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || data.error) {
          const errText = `${tr(isDryRun ? "ws.common.dry_run_failed" : "ws.regen.failed")} ${data.detail || data.error || resp.status}`;
          if (isDryRun && resDiv) resDiv.innerHTML = `<p class="synd-note">${esc(errText)}</p>`;
          else if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("regen-modal-msg", errText, true);
          return;
        }
        if (isDryRun) {
          const tgts = data.targets || [];
          let h = `<div style="padding:10px;background:var(--bg);border:1px solid var(--border);border-radius:6px"><p class="synd-note">${esc(tr("ws.regen.dry_counts", { count: data.count || tgts.length, component }))}</p>`;
          if (tgts.length) {
            h += "<ul style='margin:6px 0;padding-left:18px;font-size:12px'>" + tgts.map((t) => `<li><b>${esc(t.title || t.document_id)}</b> <small>(${esc(t.document_id)})</small></li>`).join("") + "</ul>";
          } else {
            h += `<p class="synd-note">${esc(tr("ws.common.no_matching_doc"))}</p>`;
          }
          h += "</div>";
          if (resDiv) resDiv.innerHTML = h;
          return;
        }
        // A target with an error failed: the dialog stays open and shows the error.
        const failedTgt = (data.targets || []).find((t) => t.error);
        if (failedTgt) {
          const errText = `${tr("ws.regen.failed")} ${failedTgt.error}`;
          if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("regen-modal-msg", errText, true);
          ticker(errText);
          await syncLiveThemeDb();
          return;
        }
        if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.closeDialog("modal-regen");
        ticker(tr("ws.regen.done"));
        await syncLiveThemeDb();
      } catch (err) {
        const errText = `${tr("ws.regen.failed")} ${err.message || err}`;
        if (window.ClaireIngestDialogs) window.ClaireIngestDialogs.showMsg("regen-modal-msg", errText, true);
      } finally {
        if (!isDryRun && submitBtn) submitBtn.disabled = false;
      }
    }

    if (window.ClaireIngestDialogs) {
      window.ClaireIngestDialogs.init({
        openIngest: openIngestModal,
        submitIngest: submitIngestModal,
        openReingest: openReingestModal,
        submitReingest: submitReingestModal,
        openRegen: openRegenModal,
        submitRegen: submitRegenModal
      });
      refreshSyndEffortSpec(true);
    }
    bridge.openIngestModal = openIngestModal;

    document.addEventListener("keydown", (e) => {
      if (e.target.matches("input, textarea, select") || document.querySelector("dialog[open]")) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      // The keys below are for the knowledge base view. The federation client view (stage 1) has its own keys.
      if (document.body.getAttribute("data-stage") === "collect") return;
      // The publish view: Esc closes it, and the keys of the list do nothing while it is open.
      if (state.publishView) {
        if (e.key === "Escape") { e.preventDefault(); closePublishView(); }
        return;
      }

      if (e.key === "l" || e.key === "L") { cycleListStyle(); return; }
      if (e.key === "m" || e.key === "M") { toggleLayoutMode(); return; }
      if (e.key === "r" || e.key === "R") { syncLiveThemeDb(); return; }

      const vis = getVisibleDocuments();
      if (!vis.length) return;
      const idx = vis.findIndex((x) => x.id === state.selectedDocId);

      if (e.key === "j" || e.key === "k") {
        const nextIdx = e.key === "j" ? Math.min(vis.length - 1, idx + 1) : Math.max(0, idx - 1);
        const target = vis[nextIdx] || vis[0];
        state.selectedDocId = target.id;
        if (prefs.autoMarkReadOnOpen) markDocumentSeen(target);
        hydrateLiveDocument(target);
        renderAll();
      } else if (e.key === "p") {
        const cur = vis[idx >= 0 ? idx : 0];
        if (cur) openPublishView(cur.id);
      } else if (e.key === "d") {
        const cur = vis[idx >= 0 ? idx : 0];
        if (cur) openDispatchModal(cur.id);
      } else if (e.key === "f") {
        const cur = vis[idx >= 0 ? idx : 0];
        if (cur) togglePinDocument(cur);
      }
    });
  }

  function renderAll() {
    applyLayoutAttr();
    document.querySelectorAll("[data-needs-other-theme]").forEach((el) => { el.hidden = !hasOtherTheme(); });
    renderTopBar();
    renderTree();
    renderStreamAndReader();
    if (typeof bridge.onRender === "function") bridge.onRender();
  }

  function selectTheme(themeKey) {
    if (state.publishView) closePublishView({ replace: true });
    state.themeId = String(themeKey);
    const nextPrefs = loadPrefs(state.themeId);
    Object.keys(prefs).forEach((k) => { delete prefs[k]; });
    Object.assign(prefs, nextPrefs);
    state.layoutMode = prefs.layoutMode === "two-panel" ? "two-panel" : "three-panel";
    state.listStyle = prefs.listStyle;
    state.treeSel = { kind: "virtual", value: "all", label: tr("synd.kb.stream.all") };
    state.checkedIds.clear();
    state.selectedDocId = null;
  }

  // The interface for the federation client view (syndication_client.js, FP4-5). The client and the knowledge base are two views of this page (design Section 1.3 rule 3).
  const bridge = {
    themes: THEMES,
    state,
    curTheme,
    themeRefOf,
    ticker,
    renderAll,
    reload: syncLiveThemeDb,
    openDispatchModal,
    openPublishView,
    closePublishView,
    // Shows one document of a theme in the knowledge base view.
    showDocument(themeKey, docId) {
      if (THEMES[String(themeKey)] && String(themeKey) !== String(state.themeId)) selectTheme(themeKey);
      state.selectedDocId = docId;
      return syncLiveThemeDb();
    },
    setPublishFilter(filter, publishedKeys) {
      state.pubFilter = filter;
      if (publishedKeys) state.publishedKeys = publishedKeys;
      renderAll();
    },
    onRender: null,
    onOpenDocument: null,
    onPublished: null,
    // Set by syndication_client.js: changes the stage of the stage bar.
    requestStage: null
  };
  window.ClaireSyndication = bridge;

  bindGlobalControls();
  renderAll();
  syncLiveThemeDb();
})();
