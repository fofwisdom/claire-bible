/* Claire Bible — Live Syndication & Cross-Theme Knowledge Workspace (/syndication) */
(function () {
  "use strict";

  // Line icon as inline SVG (static/js/icons.js).
  const ic = (name) => (window.ClaireIcons ? window.ClaireIcons.svg(name) : "");

  const ST = {
    PREFS_SLOT_PREFIX: "claire_synd_prefs_v2:",
    LIST_STYLES: ["list", "compact", "card", "roomy"],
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
  const LANG_TAG_RE = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$/;
  const langAttr = (tag) => ` lang="${esc(tag && LANG_TAG_RE.test(String(tag)) ? String(tag) : "")}"`;
  function i18n(key) { return tr(key); }
  function esc(s) { return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;"); }
  // A link target from data: the trimmed URL when its scheme is http or https, else "" (no link).
  function webUrl(v) { const u = String(v == null ? "" : v).trim(); return /^https?:\/\//i.test(u) ? u : ""; }

  const cfg = window.__CLAIRE_CONFIG || {};
  const RAW_THEMES = Array.isArray(cfg.kbs) && cfg.kbs.length
    ? cfg.kbs
    : [{ id: 0, seq: 0, number: "0", label: tr("synd.kb.default_theme"), is_personal: true, is_public: true }];

  const THEMES = {};
  RAW_THEMES.forEach((srv) => {
    const k = String(srv.id);
    THEMES[k] = {
      id: srv.id,
      seq: srv.seq != null ? srv.seq : srv.id,
      number: srv.number != null ? String(srv.number) : String(srv.id),
      label: srv.label || tr("synd.kb.theme_number", { id: srv.id }),
      isPublic: srv.is_public !== false,
      isPersonal: !!srv.is_personal,
      isShared: srv.account_id === null || Boolean(srv.is_shared),
      knowledgeType: srv.knowledge_type === "fictional" ? "fictional" : (srv.knowledge_type === "real" ? "real" : null),
      documents: [],
      entities: [],
      dispatches: [],
      loaded: false
    };
  });

  function personalWorkspaceBase() {
    const el = document.getElementById("centertab-home");
    const raw = el ? (el.getAttribute("href") || "/") : "/";
    return raw.endsWith("/") ? raw : `${raw}/`;
  }

  function normalizeListStyle(v) {
    return ST.LIST_STYLES.includes(v) ? v : ST.DEFAULT_PREFS.listStyle;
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
    const activeKey = String(cfg.activeKbId != null ? cfg.activeKbId : "0");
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
    publishView: null,
    // Active rendition template per document ID (in-memory selection, UDV4 / DQ5=A).
    activeRenditionByDoc: {},
    routableKbs: [],
    routedDocIds: new Set(),
    routedKbsByDoc: new Map(),
    contribByCopyKey: new Map(),
    sharedKbContribsByCopy: new Map(),
    layersData: { subscriptions: [], available_themes: [], available_kbs: [] },
    latestExtractionModes: null,
    pendingGuardrail: null,
    oneStopShareEnabled: true
  };

  function syncReadingPrefsOnLoad() {
    if (!window.ClaireDocView) return;
    let hasGlobalFs = false;
    let hasGlobalFont = false;
    try {
      hasGlobalFs = localStorage.getItem("claireReadFS") !== null;
      hasGlobalFont = localStorage.getItem("claireReadFont") !== null;
    } catch (_) {}
    const slot = readSlot(state.themeId);
    if (!hasGlobalFs && slot && slot.prefs && slot.prefs.readerFontSize != null) {
      window.ClaireDocView.setReadFS(slot.prefs.readerFontSize);
    }
    if (!hasGlobalFont && slot && slot.prefs && slot.prefs.readerFont) {
      window.ClaireDocView.setReadFont(slot.prefs.readerFont);
    }
    prefs.readerFontSize = window.ClaireDocView.getReadFS();
    prefs.readerFont = window.ClaireDocView.getReadFont();
  }
  syncReadingPrefsOnLoad();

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

  function personalThemeKey() {
    const k = Object.keys(THEMES).find((id) => THEMES[id] && THEMES[id].isPersonal);
    return k || Object.keys(THEMES)[0] || "0";
  }

  function syncKbUrlParam(themeKey) {
    const url = new URL(window.location.href);
    const t = THEMES[String(themeKey)];
    if (t && !t.isPersonal && t.number != null) url.searchParams.set("kb", String(t.number));
    else url.searchParams.delete("kb");
    window.history.replaceState(null, "", url);
  }

  function personalThemes() {
    return Object.values(THEMES).filter((t) => !t.isShared);
  }

  // Cross-theme dispatch needs a personal target theme that is not the current theme (never targets shared KBs).
  function hasOtherTheme() {
    const cur = curTheme();
    return Boolean(cur && !cur.isShared && personalThemes().length > 1);
  }

  function isPublished(theme, doc) {
    return !!(theme && doc && state.publishedKeys.has(`${theme.id}:${doc.id}`));
  }

  function currentKbApiRef() {
    const theme = curTheme();
    return !theme || theme.isPersonal || String(state.themeId) === "0" ? "personal" : themeRefOf(state.themeId);
  }

  function isSafeHttpUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url.trim());
  }

  // options.withOwnUrl false: only the links of the body. A post of the stream has its own address in its menu; a feed item needs it here.
  function extractSafeLinks(item, options) {
    const out = [];
    const seen = new Set();
    const push = (url, label) => {
      if (!isSafeHttpUrl(url)) return;
      const clean = url.trim();
      if (seen.has(clean)) return;
      seen.add(clean);
      out.push({ url: clean, label: String(label || clean).trim() || clean });
    };
    if (item && Array.isArray(item.links)) {
      item.links.forEach((lk) => { if (lk && lk.url) push(lk.url, lk.label || lk.url); });
    }
    if (item && item.url && !(options && options.withOwnUrl === false)) push(item.url, item.title || item.name || item.url);
    return out;
  }

  function isApiProviderAvailable() {
    return !(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.isApiProviderAvailable === "function") || window.ClaireIngestDialogs.isApiProviderAvailable();
  }

  function syncApiDependentControls() {
    const avail = isApiProviderAvailable();
    const onestopReason = tr("synd.onestop.disabled_no_api");
    const ingestReason = tr("nav.ingest_disabled_no_api");
    const rendReason = tr("reader.rendition.add_disabled_no_api");
    const bar = document.getElementById("synd-onestop-bar");
    if (bar) {
      bar.classList.toggle("is-api-disabled", !avail);
      if (!avail) bar.setAttribute("data-api-disabled", "1");
      else bar.removeAttribute("data-api-disabled");
    }
    const note = document.getElementById("synd-onestop-disabled-note");
    if (note) note.hidden = avail;
    ["synd-onestop-url", "synd-onestop-submit"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.disabled = !avail;
      if (!avail) {
        el.setAttribute("aria-disabled", "true");
        el.setAttribute("title", onestopReason);
        el.setAttribute("aria-describedby", "synd-onestop-disabled-note");
      } else {
        el.removeAttribute("aria-disabled");
        el.removeAttribute("title");
        el.removeAttribute("aria-describedby");
      }
    });
    const linkBtn = document.getElementById("btn-link-reader-ingest");
    if (linkBtn) {
      linkBtn.disabled = !avail;
      if (!avail) {
        linkBtn.setAttribute("aria-disabled", "true");
        linkBtn.setAttribute("data-api-disabled", "1");
        linkBtn.setAttribute("title", ingestReason);
      } else {
        linkBtn.removeAttribute("aria-disabled");
        linkBtn.removeAttribute("data-api-disabled");
        linkBtn.removeAttribute("title");
      }
    }
    document.querySelectorAll("[data-send-url-stage2]").forEach((btn) => {
      btn.disabled = !avail;
      if (!avail) {
        btn.setAttribute("aria-disabled", "true");
        btn.setAttribute("data-api-disabled", "1");
        btn.setAttribute("title", ingestReason);
      } else {
        btn.removeAttribute("aria-disabled");
        btn.removeAttribute("data-api-disabled");
        btn.removeAttribute("title");
      }
    });
    const syndRendBtn = document.getElementById("synd-rendition-add-btn");
    if (syndRendBtn) {
      syndRendBtn.disabled = !avail;
      if (!avail) {
        syndRendBtn.setAttribute("aria-disabled", "true");
        syndRendBtn.setAttribute("data-api-disabled", "1");
        syndRendBtn.setAttribute("title", rendReason);
        syndRendBtn.setAttribute("aria-description", rendReason);
      } else {
        syndRendBtn.removeAttribute("aria-disabled");
        syndRendBtn.removeAttribute("data-api-disabled");
        syndRendBtn.removeAttribute("title");
        syndRendBtn.removeAttribute("aria-description");
      }
    }
    document.querySelectorAll("#synd-rendition-add [data-add-rendition]").forEach((opt) => {
      opt.disabled = !avail;
      if (!avail) opt.setAttribute("aria-disabled", "true");
      else opt.removeAttribute("aria-disabled");
    });
    syncOneStopTargetInfo();
  }

  function renderLinkChipsHtml(item, options) {
    const links = extractSafeLinks(item, options);
    if (!links.length) return "";
    const avail = isApiProviderAvailable();
    const disAttr = avail ? "" : ` disabled aria-disabled="true" data-api-disabled="1" title="${esc(tr("nav.ingest_disabled_no_api"))}"`;
    const chips = links.slice(0, 8).map((lk) => `<span class="synd-link-chip-group"><button type="button" class="synd-link-chip" data-preview-url="${esc(lk.url)}" data-preview-label="${esc(lk.label)}" title="${esc(tr("synd.link.preview_btn"))}: ${esc(lk.url)}">${ic("link")} ${esc(lk.label)}</button><button type="button" class="tt-btn synd-mini" data-send-url-stage2="${esc(lk.url)}"${disAttr}>${esc(tr("synd.link.ingest_btn"))}</button></span>`).join("");
    return `<div class="synd-link-chips"><span class="synd-link-chips-label">${esc(tr("synd.link.links_label"))}:</span>${chips}</div>`;
  }

  async function openLinkReader(url, label) {
    if (!isSafeHttpUrl(url)) return;
    const dlg = document.getElementById("modal-link-reader");
    const titleEl = document.getElementById("link-reader-title");
    const urlEl = document.getElementById("link-reader-url");
    const bodyEl = document.getElementById("link-reader-body");
    const origEl = document.getElementById("link-reader-original");
    const ingestBtn = document.getElementById("btn-link-reader-ingest");
    if (!dlg || !bodyEl) return;
    if (titleEl) titleEl.textContent = label || tr("synd.link.reader_title");
    if (urlEl) urlEl.textContent = url;
    if (origEl) origEl.setAttribute("href", url);
    if (ingestBtn) {
      ingestBtn.setAttribute("data-send-url-stage2", url);
      const avail = isApiProviderAvailable();
      ingestBtn.disabled = !avail;
      if (!avail) {
        ingestBtn.setAttribute("aria-disabled", "true");
        ingestBtn.setAttribute("data-api-disabled", "1");
        ingestBtn.setAttribute("title", tr("nav.ingest_disabled_no_api"));
      } else {
        ingestBtn.removeAttribute("aria-disabled");
        ingestBtn.removeAttribute("data-api-disabled");
        ingestBtn.removeAttribute("title");
      }
    }
    bodyEl.classList.remove("cb-prose");
    bodyEl.removeAttribute("lang");
    bodyEl.replaceChildren();
    const loadingP = document.createElement("p");
    loadingP.className = "synd-note";
    loadingP.textContent = tr("synd.link.loading");
    bodyEl.appendChild(loadingP);
    if (!dlg.open) dlg.showModal();
    try {
      const resp = await fetch("/api/syndication/link-preview", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ url }) });
      const data = await resp.json().catch(() => ({}));
      bodyEl.replaceChildren();
      if (!resp.ok || !data || data.ok === false) {
        const errP = document.createElement("p");
        errP.className = "synd-note";
        errP.textContent = tr("synd.link.failed", { error: (data && (data.detail || data.error)) || `HTTP ${resp.status}` });
        bodyEl.appendChild(errP);
        return;
      }
      if (titleEl && data.title) titleEl.textContent = String(data.title);
      if (urlEl && data.final_url) urlEl.textContent = String(data.final_url);
      if (origEl && isSafeHttpUrl(data.final_url)) origEl.setAttribute("href", String(data.final_url));
      const paras = Array.isArray(data.paragraphs) && data.paragraphs.length ? data.paragraphs : String(data.text || "").split(/\n{2,}/).map((s) => s.trim()).filter(Boolean);
      if (!paras.length) {
        const emptyP = document.createElement("p");
        emptyP.className = "synd-note";
        emptyP.textContent = tr("synd.link.empty");
        bodyEl.appendChild(emptyP);
      } else {
        bodyEl.classList.add("cb-prose");
        bodyEl.setAttribute("lang", data.language && LANG_TAG_RE.test(String(data.language)) ? String(data.language) : "");
        paras.forEach((txt) => {
          const p = document.createElement("p");
          p.textContent = String(txt);
          bodyEl.appendChild(p);
        });
      }
      if (data.truncated) {
        const truncP = document.createElement("p");
        truncP.className = "synd-note";
        truncP.textContent = tr("synd.link.truncated");
        bodyEl.appendChild(truncP);
      }
    } catch (err) {
      bodyEl.replaceChildren();
      const errP = document.createElement("p");
      errP.className = "synd-note";
      errP.textContent = tr("synd.link.failed", { error: err && err.message ? err.message : String(err) });
      bodyEl.appendChild(errP);
    }
  }

  function sendUrlToStage2(url) {
    if (!url || !isApiProviderAvailable()) return;
    const dlg = document.getElementById("modal-link-reader");
    if (dlg && dlg.open) dlg.close();
    if (typeof bridge.requestStage === "function") bridge.requestStage("ingest");
    const input = document.getElementById("synd-onestop-url");
    if (input) {
      input.value = String(url);
      input.focus();
    }
    showOneStopStatus(tr("synd.link.sent_to_stage2"), "ok");
  }

  window.ClaireSyndicationLinks = { extractSafeLinks, renderLinkChipsHtml, openLinkReader, sendUrlToStage2 };

  function setOneStopStepState(stepMap) {
    ["fetch", "extract", "contrib"].forEach((key) => {
      const chip = document.querySelector(`[data-onestop-step="${key}"]`);
      if (!chip) return;
      chip.classList.remove("is-active", "is-done", "is-warn");
      if (stepMap && stepMap[key]) chip.classList.add(`is-${stepMap[key]}`);
    });
  }

  function showOneStopStatus(text, tone, actionBtn) {
    const box = document.getElementById("synd-onestop-status");
    if (!box) return;
    box.replaceChildren();
    if (!text) { box.hidden = true; box.removeAttribute("data-tone"); return; }
    if (tone) box.setAttribute("data-tone", tone); else box.removeAttribute("data-tone");
    const span = document.createElement("span");
    span.textContent = text;
    box.appendChild(span);
    if (actionBtn) box.appendChild(actionBtn);
    box.hidden = false;
  }

  function mergeSharedKbsIntoThemes(kbs) {
    let added = false;
    (kbs || []).forEach((k) => {
      if (!k || !k.number) return;
      const existing = Object.values(THEMES).find((t) => t.isShared && String(t.number) === String(k.number));
      if (!existing) {
        const key = String(k.id || `kb:${k.number}`);
        THEMES[key] = {
          id: k.id || key,
          seq: k.id || 0,
          number: String(k.number),
          label: k.label,
          isPublic: true,
          isPersonal: false,
          isShared: true,
          knowledgeType: k.knowledge_type === "fictional" ? "fictional" : (k.knowledge_type === "real" ? "real" : null),
          documents: [],
          entities: [],
          dispatches: [],
          loaded: false
        };
        added = true;
      }
    });
    return added;
  }

  function canRemoveInKb(kbNumber) {
    if (cfg.isAdmin === true) return true;
    const kb = (state.routableKbs || []).find((k) => String(k.number) === String(kbNumber));
    return Boolean(kb && kb.role === "moderator");
  }

  function isActiveContribState(st) {
    const s = String(st || "").toLowerCase();
    return s !== "rejected" && s !== "withdrawn" && s !== "failed" && s !== "removed";
  }

  function resolveContributeContext(theme, doc) {
    if (!theme || !doc) return null;
    if (theme.isPersonal) {
      return {
        sourceDocId: String(doc.id),
        currentKbNumber: null,
        activeMap: state.routedKbsByDoc.get(String(doc.id)) || new Map(),
        canAddOthers: true
      };
    }
    if (theme.isShared && theme.number) {
      const kbNum = String(theme.number);
      const copyKey = `${kbNum}:${doc.id}`;
      const own = state.contribByCopyKey.get(copyKey);
      if (own && own.sourceDocId) {
        return {
          sourceDocId: own.sourceDocId,
          currentKbNumber: kbNum,
          activeMap: state.routedKbsByDoc.get(own.sourceDocId) || new Map([[kbNum, own]]),
          canAddOthers: true
        };
      }
      const shared = state.sharedKbContribsByCopy.get(copyKey);
      if (shared) {
        return {
          sourceDocId: shared.sourceDocId || null,
          currentKbNumber: kbNum,
          activeMap: new Map([[kbNum, shared]]),
          canAddOthers: Boolean(shared.sourceDocId)
        };
      }
    }
    return null;
  }

  async function loadRoutableKbs() {
    if (cfg.authScope !== "owner") return;
    try {
      const resp = await fetch("/kb?joined=true", { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!resp.ok) return;
      const data = await resp.json().catch(() => ({}));
      const list = Array.isArray(data.knowledge_bases) ? data.knowledge_bases : [];
      state.routableKbs = list.filter((k) => k && k.state !== "archived" && k.number).map((k) => ({ id: k.id, number: String(k.number), label: k.label || String(k.number), knowledge_type: k.knowledge_type === "fictional" ? "fictional" : "real", role: String(k.role || ""), doc_count: Number((k.stats && k.stats.documents) || 0) }));
      const addedNewTheme = mergeSharedKbsIntoThemes(state.routableKbs);
      const reqKb = new URLSearchParams(window.location.search).get("kb");
      const reqMatchKey = reqKb ? Object.keys(THEMES).find((k) => THEMES[k] && !THEMES[k].isPersonal && String(THEMES[k].number) === String(reqKb)) : null;
      if (reqMatchKey && String(state.themeId) !== String(reqMatchKey)) {
        selectTheme(reqMatchKey);
        renderTopBar();
        await syncLiveThemeDb();
        loadReferenceLayers();
        return;
      }
      renderTopBar();
      renderTree();
      renderBatchBar();
      renderStreamAndReader();
    } catch (_) {}
  }

  async function loadContributionsIndex() {
    if (cfg.authScope !== "owner") return;
    try {
      const resp = await fetch("/api/contributions", { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!resp.ok) return;
      const data = await resp.json().catch(() => ({}));
      const items = Array.isArray(data.contributions) ? data.contributions : [];
      const nextDocs = new Set();
      const nextByDoc = new Map();
      const nextByCopy = new Map();
      items.forEach((c) => {
        if (!c) return;
        const docId = c.source_document_id || (c.origin === "auto" ? c.document : null);
        if (!isActiveContribState(c.state)) return;
        const kbNum = c.knowledge_base != null ? String(c.knowledge_base) : (c.kb_number != null ? String(c.kb_number) : "");
        const contribNum = c.number != null ? String(c.number) : "";
        const copyDocId = c.document != null ? String(c.document) : "";
        const entry = {
          kbNumber: kbNum,
          number: contribNum,
          state: String(c.state || ""),
          approved: Boolean(c.approved),
          documentId: copyDocId || null,
          sourceDocId: docId ? String(docId) : null
        };
        if (docId) {
          const docKey = String(docId);
          nextDocs.add(docKey);
          if (kbNum) {
            if (!nextByDoc.has(docKey)) nextByDoc.set(docKey, new Map());
            nextByDoc.get(docKey).set(kbNum, entry);
          }
        }
        if (kbNum && copyDocId && contribNum) {
          nextByCopy.set(`${kbNum}:${copyDocId}`, entry);
        }
      });
      state.routedDocIds = nextDocs;
      state.routedKbsByDoc = nextByDoc;
      state.contribByCopyKey = nextByCopy;
      renderTree();
      renderStreamAndReader();
    } catch (_) {}
  }

  async function loadReferenceLayers() {
    if (cfg.authScope !== "owner") return;
    try {
      const resp = await fetch(`/api/v1/kbs/${encodeURIComponent(currentKbApiRef())}/layers`, { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (!resp.ok) { state.layersData = { subscriptions: [], available_themes: [], available_kbs: [] }; renderRefLayersTree(); return; }
      const data = await resp.json().catch(() => ({}));
      state.layersData = {
        subscriptions: Array.isArray(data.subscriptions) ? data.subscriptions : [],
        available_themes: Array.isArray(data.available_themes) ? data.available_themes : [],
        available_kbs: Array.isArray(data.available_kbs) ? data.available_kbs : []
      };
      renderRefLayersTree();
      renderStreamAndReader();
    } catch (_) {}
  }

  function renderRefLayersTree() {
    const el = document.getElementById("tree-ref-layers");
    if (!el) return;
    const subs = (state.layersData && state.layersData.subscriptions) || [];
    if (!subs.length) {
      el.innerHTML = `<div class="synd-note">${esc(tr("synd.layers.empty"))}</div>`;
      return;
    }
    el.innerHTML = subs.map((s) => {
      const isKb = (s.target_kind || (s.target_kb_number && !s.target_theme_number && !s.theme_number ? "kb" : "theme")) === "kb";
      const targetNum = isKb ? String(s.target_kb_number || "") : String(s.target_theme_number || s.theme_number || "");
      const label = isKb ? (s.target_kb_label || targetNum) : (s.target_theme_label || s.theme_label || targetNum);
      const pill = `<span class="claire-tag ${isKb ? "acc" : ""}">${esc(tr(isKb ? "synd.layers.kind_kb" : "synd.layers.kind_theme"))}</span>`;
      return `<div class="synd-layer-row" data-ref-layer="${esc(targetNum)}" data-ref-layer-kind="${isKb ? "kb" : "theme"}">${pill}<span class="synd-layer-row-label" title="${esc(label)}">${esc(label)}</span><button type="button" class="tt-icon-btn" data-layer-disconnect="${esc(targetNum)}" title="${esc(tr("synd.layers.disconnect_btn"))}" aria-label="${esc(tr("synd.layers.disconnect_btn"))}">✕</button></div>`;
    }).join("");
  }

  function openLayerConnectModal() {
    const dlg = document.getElementById("modal-layer-connect");
    const kindSel = document.getElementById("layer-connect-kind");
    const kbSel = document.getElementById("layer-connect-kb");
    const thSel = document.getElementById("layer-connect-theme");
    const kbWrap = document.getElementById("layer-connect-kb-wrap");
    const thWrap = document.getElementById("layer-connect-theme-wrap");
    const msgEl = document.getElementById("layer-connect-msg");
    const submitBtn = document.getElementById("btn-layer-connect-submit");
    if (!dlg || !kindSel || !kbSel || !thSel) return;
    const subs = (state.layersData && state.layersData.subscriptions) || [];
    const subKbNums = new Set(subs.filter((s) => (s.target_kind || "theme") === "kb" && s.target_kb_number).map((s) => String(s.target_kb_number)));
    const availKbs = ((state.layersData && state.layersData.available_kbs) || []).filter((k) => !subKbNums.has(String(k.kb_number)));
    const availThemes = ((state.layersData && state.layersData.available_themes) || []).filter((t) => !t.subscribed);
    kbSel.innerHTML = availKbs.length
      ? availKbs.map((k) => `<option value="${esc(k.kb_number)}">${esc(k.label)} (${esc(tr(k.knowledge_type === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real"))})</option>`).join("")
      : `<option value="">${esc(tr("synd.layers.no_candidates"))}</option>`;
    thSel.innerHTML = availThemes.length
      ? availThemes.map((t) => `<option value="${esc(t.theme_number)}">${esc(t.label)} (${esc(tr(t.knowledge_type === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real"))})</option>`).join("")
      : `<option value="">${esc(tr("synd.layers.no_candidates"))}</option>`;
    kindSel.value = availKbs.length ? "kb" : (availThemes.length ? "theme" : "kb");
    const syncKind = () => {
      const isKb = kindSel.value === "kb";
      if (kbWrap) kbWrap.hidden = !isKb;
      if (thWrap) thWrap.hidden = isKb;
      if (submitBtn) submitBtn.disabled = isKb ? !availKbs.length : !availThemes.length;
    };
    kindSel.onchange = syncKind;
    syncKind();
    if (msgEl) msgEl.textContent = "";
    if (!dlg.open) dlg.showModal();
  }

  function documentWorldviewKind(doc) {
    const counts = doc && doc.statementCounts && typeof doc.statementCounts === "object" ? doc.statementCounts : null;
    const real = counts ? (Number(counts.real) || 0) : 0;
    const fictional = counts ? (Number(counts.fictional) || 0) : 0;
    const unjudged = counts ? (Number(counts.unjudged) || 0) : 0;
    const total = real + fictional + unjudged;
    if (total === 0) return "";
    if (real > 0 && fictional > 0) return "mixed";
    if (real > 0 && fictional === 0 && unjudged === 0) return "real";
    if (fictional > 0 && real === 0 && unjudged === 0) return "fictional";
    if (unjudged > 0 && real === 0 && fictional === 0) return "unjudged";
    return "partial";
  }

  function syncOneStopTargetInfo() {
    const el = document.getElementById("synd-onestop-target-info");
    if (!el) return;
    const activeTheme = curTheme();
    if (!activeTheme || !activeTheme.isShared || !activeTheme.number) {
      el.innerHTML = `<span class="synd-onestop-target-personal" data-onestop-target-kind="personal">${esc(tr("synd.onestop.target_personal"))}</span>`;
      return;
    }
    const typeLabel = tr(activeTheme.knowledgeType === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real");
    el.innerHTML = `<label class="synd-onestop-share-toggle" data-onestop-target-kind="shared"><input type="checkbox" id="synd-onestop-share-check" ${state.oneStopShareEnabled !== false ? "checked" : ""} ${!isApiProviderAvailable() ? "disabled" : ""}/><span>${esc(tr("synd.onestop.also_contribute_shared", { kb: activeTheme.label, type: typeLabel }))}</span></label>`;
    const chk = el.querySelector("#synd-onestop-share-check");
    if (chk) {
      chk.addEventListener("change", () => {
        state.oneStopShareEnabled = Boolean(chk.checked);
      });
    }
  }

  function renderBatchBar() {
    const bar = document.getElementById("synd-batch-bar");
    if (!bar) return;
    const count = state.checkedIds.size;
    const kbs = state.routableKbs || [];
    if (!count || !kbs.length || !curTheme().isPersonal) {
      bar.hidden = true;
      bar.replaceChildren();
      return;
    }
    const opts = kbs.map((k) => {
      const typeLabel = tr(k.knowledge_type === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real");
      return `<option value="${esc(k.number)}">${esc(`${k.label} (${typeLabel})`)}</option>`;
    }).join("");
    const selEl = document.getElementById("synd-batch-target");
    const chosenNum = (selEl && selEl.value) || kbs[0].number;
    const chosenKb = kbs.find((k) => String(k.number) === String(chosenNum)) || kbs[0];
    let batchPreviewHtml = "";
    const docs = (curTheme().documents || []).filter((d) => state.checkedIds.has(d.id));
    if (chosenKb && chosenKb.knowledge_type === "real") {
      const droppedTotal = docs.reduce((acc, d) => acc + (Number((d.statementCounts || {}).fictional) || 0), 0);
      const realTotal = docs.reduce((acc, d) => acc + (Number((d.statementCounts || {}).real) || 0), 0);
      if (droppedTotal > 0 && realTotal > 0) {
        const firstMixed = docs.find((d) => (Number((d.statementCounts || {}).fictional) || 0) > 0 && (Number((d.statementCounts || {}).real) || 0) > 0);
        const inspectLink = firstMixed ? `<a class="tt-btn synd-mini" href="${esc(personalWorkspaceBase() + "documents")}">${esc(tr("synd.route.inspect_doc"))}</a>` : "";
        batchPreviewHtml = `<span class="synd-note" data-synd-projection-preview="1">${esc(tr("kb.dlg.preview_projection_notice", { dropped: droppedTotal }))} ${inspectLink}</span>`;
      }
    } else if (chosenKb && chosenKb.knowledge_type === "fictional") {
      const realOnlyCount = docs.filter((d) => documentWorldviewKind(d) === "real").length;
      if (realOnlyCount > 0) {
        batchPreviewHtml = `<span class="synd-note" data-synd-batch-worldview-warn="1">${esc(tr("synd.route.batch_real_to_fictional_note", { count: realOnlyCount }))}</span>`;
      }
    }
    bar.innerHTML = `<strong>${esc(tr("synd.route.batch_label", { count }))}</strong><select id="synd-batch-target" class="tt-search" style="width:auto;min-width:150px">${opts}</select><button type="button" id="synd-batch-route-btn" class="tt-btn tt-btn-pri">${esc(tr("synd.route.batch_submit"))}</button><button type="button" id="synd-batch-clear-btn" class="tt-btn">${esc(tr("synd.route.batch_clear"))}</button>${batchPreviewHtml}`;
    bar.hidden = false;
    const newSel = document.getElementById("synd-batch-target");
    if (newSel) {
      newSel.value = String(chosenNum);
      newSel.addEventListener("change", renderBatchBar);
    }
  }

  // A contribution that the firewall refused with ``worldview_unjudged`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): the banner names the target and has the action that judges the documents and sends them again (Section 14).
  function renderGuardrailBanner() {
    const box = document.getElementById("synd-route-guardrail");
    if (!box) return;
    const g = state.pendingGuardrail;
    if (!g || !g.docIds || !g.docIds.length || !g.targets || !g.targets.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.replaceChildren();
    const kbSummary = g.targets.map((t) => t.label || t.number).join(", ");
    const span = document.createElement("span");
    span.textContent = tr("synd.route.blocked_refused", { kb: kbSummary, reason: errorTextOf("worldview_unjudged") });
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tt-btn tt-btn-pri";
    btn.setAttribute("data-guardrail-judge-route", "1");
    btn.textContent = tr("synd.route.judge_and_route");
    const note = document.createElement("span");
    note.className = "synd-note";
    note.textContent = tr("worldview.judge.tokens_note");
    box.appendChild(span);
    box.appendChild(btn);
    box.appendChild(note);
    box.hidden = false;
  }

  function errorTextOf(code) {
    return (window.ClaireUi && typeof window.ClaireUi.errorText === "function") ? window.ClaireUi.errorText({ error: code }) : String(code);
  }

  // POST /api/v1/kbs/personal/documents/{id}/worldview-judgement for each document (Section 14). The result is true when each judgement completed.
  async function judgeDocuments(docIds) {
    const ui = window.ClaireUi;
    if (!ui || typeof ui.request !== "function") return false;
    const open = [];
    for (const docId of docIds) {
      const res = await ui.request(`/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}/worldview-judgement`, { method: "POST" });
      const first = res.ok && res.data && res.data.documents ? res.data.documents[0] : null;
      if (!ui.judgementDone(first)) open.push(ui.judgementText(res));
    }
    if (open.length) {
      ticker(open[0]);
      ui.toast(open.join(" · "), "warn");
      return false;
    }
    return true;
  }

  async function judgeDocsAndRoute(docIds, targetsOrKbNum, kbLabel) {
    const ok = await judgeDocuments(docIds);
    if (!ok) return false;
    state.pendingGuardrail = null;
    renderGuardrailBanner();
    return routeDocumentsToKbs(docIds, targetsOrKbNum, kbLabel);
  }

  async function routeDocumentsToKbs(docIds, targetsOrKbNum, kbLabel) {
    const targets = Array.isArray(targetsOrKbNum)
      ? targetsOrKbNum.filter((t) => t && t.number).map((t) => ({ number: String(t.number), label: t.label || String(t.number) }))
      : (targetsOrKbNum ? [{ number: String(targetsOrKbNum), label: kbLabel || String(targetsOrKbNum) }] : []);
    if (!docIds || !docIds.length || !targets.length) return false;
    let okCount = 0;
    let kept = 0;
    let dropped = 0;
    const unjudgedDocIds = new Set();
    const unjudgedTargets = [];
    const errors = [];
    for (const target of targets) {
      let targetNeedsJudge = false;
      for (const docId of docIds) {
        const resp = await fetch(`/kb/${encodeURIComponent(target.number)}/contributions`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ document: docId }) });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok) {
          okCount += 1;
          kept += Number(data.kept_statements) || 0;
          dropped += Number(data.dropped_statements) || 0;
          const docKey = String(docId);
          state.routedDocIds.add(docKey);
          if (!state.routedKbsByDoc.has(docKey)) state.routedKbsByDoc.set(docKey, new Map());
          const entry = {
            kbNumber: target.number,
            number: data.number != null ? String(data.number) : (data.contribution_number != null ? String(data.contribution_number) : ""),
            state: String(data.state || "visible"),
            approved: Boolean(data.approved),
            documentId: data.document ? String(data.document) : null,
            sourceDocId: docKey
          };
          state.routedKbsByDoc.get(docKey).set(target.number, entry);
          if (entry.documentId && entry.number) {
            state.contribByCopyKey.set(`${target.number}:${entry.documentId}`, entry);
          }
        } else if (data && data.error === "worldview_unjudged") {
          unjudgedDocIds.add(String(docId));
          targetNeedsJudge = true;
        } else {
          errors.push(errorTextOf(data.error || `HTTP ${resp.status}`));
        }
      }
      if (targetNeedsJudge) unjudgedTargets.push(target);
    }
    if (okCount > 0) {
      // The counts of the firewall: the statements that went in and the fictional statements that stayed out.
      const kbSummary = targets.map((t) => t.label || t.number).join(", ");
      let msg = tr("synd.route.sent_ok", { count: okCount, kb: kbSummary }) + " " + tr("kb.dlg.contrib_counts", { kept, dropped });
      if (dropped > 0) msg += " " + tr("synd.route.projection_notice", { dropped });
      ticker(msg);
      if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, dropped > 0 ? "warn" : "ok");
      state.checkedIds.clear();
      await loadContributionsIndex();
      loadRoutableKbs();
      if (window.ClaireSyndicationMediation && typeof window.ClaireSyndicationMediation.load === "function") window.ClaireSyndicationMediation.load();
    }
    if (unjudgedDocIds.size > 0) {
      state.pendingGuardrail = { docIds: Array.from(unjudgedDocIds), targets: unjudgedTargets };
      renderGuardrailBanner();
      ticker(tr("synd.route.blocked_refused", { kb: unjudgedTargets.map((t) => t.label || t.number).join(", "), reason: errorTextOf("worldview_unjudged") }));
    } else if (errors.length > 0) {
      const msg = tr("synd.route.failed", { reason: errors[0] });
      ticker(msg);
      if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, "danger");
    }
    renderAll();
    return okCount > 0;
  }

  function getVisibleDocuments() {
    const theme = curTheme();
    if (state.treeSel.kind === "virtual" && state.treeSel.value === "dispatches") return [];
    const q = state.searchQuery.trim().toLowerCase();
    const list = (theme.documents || []).filter((doc) => {
      const wantPublished = state.pubFilter === "published" || (state.treeSel.kind === "virtual" && state.treeSel.value === "published");
      if (wantPublished && !isPublished(theme, doc)) return false;
      const s = state.treeSel;
      if (s.kind === "virtual") {
        if (s.value === "unread" && !doc.unread) return false;
        if (s.value === "starred" && !doc.starred) return false;
        if (s.value === "unrouted" && state.routedDocIds.has(String(doc.id))) return false;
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

  function orderedThemes() {
    return Object.values(THEMES).sort((a, b) => {
      const rankA = a.isPersonal ? 0 : (a.isShared ? 2 : 1);
      const rankB = b.isPersonal ? 0 : (b.isShared ? 2 : 1);
      if (rankA !== rankB) return rankA - rankB;
      const seqDiff = (Number(a.seq) || 0) - (Number(b.seq) || 0);
      if (seqDiff !== 0) return seqDiff;
      return String(a.label || "").localeCompare(String(b.label || ""));
    });
  }

  function renderTopBar() {
    const sel = document.getElementById("kb-select-control");
    if (sel) {
      sel.innerHTML = orderedThemes().map((t) => {
        const typeSuffix = t.isShared && (t.knowledgeType === "fictional" || t.knowledgeType === "real")
          ? ` (${tr(t.knowledgeType === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real")})`
          : "";
        return `<option value="${esc(t.id)}" data-kb-number="${esc(t.number)}" ${String(t.id) === String(state.themeId) ? "selected" : ""}>${esc(t.label + typeSuffix)}</option>`;
      }).join("");
      const wrap = sel.closest(".kb-picker-wrap");
      if (wrap) wrap.hidden = false;
    }
    const streamTitle = document.getElementById("active-stream-title");
    if (streamTitle) streamTitle.textContent = state.treeSel.label;
    const cntEl = document.getElementById("selected-count-label");
    if (cntEl) cntEl.textContent = state.checkedIds.size > 0 ? tr("synd.kb.selected", { count: state.checkedIds.size }) : "";
    const sortEl = document.getElementById("btn-sort-label");
    if (sortEl) sortEl.textContent = tr("synd.kb.sort." + (["newest", "oldest", "entities"].includes(state.sortBy) ? state.sortBy : "newest"));
    syncOneStopTargetInfo();
  }

  function renderTree() {
    const theme = curTheme();
    const docs = theme.documents || [];
    const unreadCnt = docs.filter((d) => d.unread).length;
    const starredCnt = docs.filter((d) => d.starred).length;
    const publishedCnt = docs.filter((d) => isPublished(theme, d)).length;
    const unroutedCnt = docs.filter((d) => !state.routedDocIds.has(String(d.id))).length;
    const dispatchCnt = (theme.dispatches || []).length;

    const specials = [
      { v: "all", icon: ic("inbox"), label: tr("synd.kb.stream.all"), cnt: docs.length, fresh: false },
      { v: "unread", icon: ic("dot"), label: tr("synd.kb.stream.unread"), cnt: unreadCnt, fresh: unreadCnt > 0 },
      { v: "starred", icon: "★", label: tr("synd.kb.stream.starred"), cnt: starredCnt, fresh: false }
    ];
    if (theme.isPersonal) {
      specials.push(
        { v: "published", icon: ic("megaphone"), label: tr("synd.kb.stream.published"), cnt: publishedCnt, fresh: false },
        { v: "unrouted", icon: ic("folder-arrow"), label: tr("synd.kb.stream.unrouted"), cnt: unroutedCnt, fresh: false },
        { v: "dispatches", icon: ic("merge"), label: tr("synd.kb.stream.dispatches"), cnt: dispatchCnt, fresh: false }
      );
    }
    const specEl = document.getElementById("tree-specials");
    if (specEl) {
      specEl.innerHTML = specials.map((s) => {
        const act = state.treeSel.kind === "virtual" && state.treeSel.value === s.v ? "active" : "";
        return `<button type="button" class="tt-tree-item ${act}" data-tree-kind="virtual" data-tree-val="${esc(s.v)}" data-tree-lbl="${esc(s.label)}"><span>${s.icon} ${esc(s.label)}</span><span class="tt-count-pill ${s.fresh ? "fresh" : ""}">${s.cnt}</span></button>`;
      }).join("");
    }
    renderRefLayersTree();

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
        const kind = btn.getAttribute("data-tree-kind");
        const value = btn.getAttribute("data-tree-val");
        state.treeSel = { kind, value, label: btn.getAttribute("data-tree-lbl") };
        state.pubFilter = (kind === "virtual" && value === "published") ? "published" : "all";
        renderAll();
      });
    });

    document.querySelectorAll("[data-layer-disconnect]").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const targetNum = btn.getAttribute("data-layer-disconnect");
        if (!targetNum) return;
        btn.disabled = true;
        const resp = await fetch(`/api/v1/kbs/${encodeURIComponent(currentKbApiRef())}/layers/${encodeURIComponent(targetNum)}`, { method: "DELETE", credentials: "same-origin", headers: { Accept: "application/json" } });
        if (!resp.ok) { btn.disabled = false; return; }
        ticker(tr("synd.layers.disconnected_done"));
        await loadReferenceLayers();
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

  const sttModalCtrl = window.ClaireDocView ? window.ClaireDocView.createSttModalController({ t: tr }) : null;
  let syndRailCtrl = null;
  let lastRenderedDocId = null;

  function setChipHoverState(entityId) {
    const readerPane = document.getElementById("reader-content");
    if (!readerPane) return;
    readerPane.querySelectorAll(".doc-ent-chip[data-ent-id]").forEach((chip) => {
      chip.classList.toggle("is-hover", entityId !== null && chip.getAttribute("data-ent-id") === String(entityId));
    });
  }

  const syndMarksCtrl = window.ClaireDocView ? window.ClaireDocView.createEntityMarksController({
    t: tr,
    getLegendEl: () => document.getElementById("synd-mark-legend"),
    onHoverEntity: (entityId) => {
      if (syndMarksCtrl) syndMarksCtrl.setHover(entityId);
      setChipHoverState(entityId);
    },
    onClearHover: () => {
      if (syndMarksCtrl) syndMarksCtrl.clearHover();
      setChipHoverState(null);
    },
    onClickEntity: (entityId) => {
      const theme = curTheme();
      const doc = (theme && theme.documents || []).find((x) => x.id === state.selectedDocId);
      const ent = doc && (doc.entities || []).find((e) => String(e.id) === String(entityId));
      const chip = document.querySelector(`#reader-content .doc-ent-chip[data-ent-id="${CSS.escape(String(entityId))}"]`);
      const entName = (ent && ent.name) || (chip ? chip.getAttribute("data-filter-entity") : "");
      if (entName) {
        state.treeSel = { kind: "entity", value: entName, label: `[[${entName}]]` };
        renderAll();
      }
    }
  }) : null;

  function clearUnifiedReaderDecorations() {
    if (syndRailCtrl) {
      syndRailCtrl.destroy();
      syndRailCtrl = null;
    }
    const railEl = document.getElementById("synd-rail");
    if (railEl) railEl.classList.remove("visible");
    if (syndMarksCtrl) syndMarksCtrl.clear();
  }

  function buildFullDocPayload(doc) {
    if (!doc) return null;
    const raw = doc.rawDoc && typeof doc.rawDoc === "object" ? doc.rawDoc : {};
    const renditions = Array.isArray(doc.renditions) ? doc.renditions : (Array.isArray(raw.renditions) ? raw.renditions : []);
    const activeTpl = state.activeRenditionByDoc[doc.id] || "";
    const activeRend = (activeTpl && renditions.find((r) => r && r.template === activeTpl)) || renditions.find((r) => r && (r.is_primary || r.primary)) || renditions[0] || null;
    const isPrimary = !activeRend || Boolean(activeRend.is_primary || activeRend.primary);
    const activeDetailHtml = activeRend
      ? ((activeRend.detail_html != null && activeRend.detail_html !== "") ? activeRend.detail_html : (activeRend.detail ? `<p>${esc(activeRend.detail)}</p>` : (isPrimary ? (doc.detail_html || raw.detail_html || doc.detailHtml || "") : "")))
      : (doc.detail_html || raw.detail_html || doc.detailHtml || "");
    const activeDetailText = activeRend && activeRend.detail != null ? activeRend.detail : (raw.detail || "");
    return Object.assign({}, raw, {
      id: doc.id,
      title: doc.title || raw.title || doc.id,
      url: raw.url !== undefined ? raw.url : (doc.url || null),
      source_type: doc.sourceType || raw.source_type || "web",
      lang: doc.lang || raw.lang || null,
      summary_language: doc.summary_language || raw.summary_language || null,
      content_language: (activeRend && activeRend.language) || doc.content_language || raw.content_language || null,
      summary: doc.summary != null ? doc.summary : (raw.summary || ""),
      detail: activeDetailText,
      detail_html: activeDetailHtml,
      nodes: Array.isArray(doc.nodes) ? doc.nodes : (Array.isArray(raw.nodes) ? raw.nodes : []),
      renditions: renditions,
      missing_renditions: Array.isArray(doc.missing_renditions) ? doc.missing_renditions : (Array.isArray(raw.missing_renditions) ? raw.missing_renditions : []),
      can_add_renditions: Boolean(doc.can_add_renditions || raw.can_add_renditions),
      extraction_model: doc.extraction_model || raw.extraction_model || "",
      extraction_provider: doc.extraction_provider || raw.extraction_provider || "",
      extraction_client: doc.extraction_client || raw.extraction_client || "",
      raw_chars: doc.raw_chars != null ? doc.raw_chars : raw.raw_chars,
      orig_chars: doc.orig_chars != null ? doc.orig_chars : raw.orig_chars,
      raw_truncated: Boolean(doc.raw_truncated || raw.raw_truncated),
      appendix_truncated: Boolean(doc.appendix_truncated || raw.appendix_truncated),
      references_truncated: Boolean(doc.references_truncated || raw.references_truncated),
      pdf_parser_requested: doc.pdf_parser_requested || raw.pdf_parser_requested,
      pdf_parser_used: doc.pdf_parser_used || raw.pdf_parser_used,
      pdf_parser_fallback: Boolean(doc.pdf_parser_fallback || raw.pdf_parser_fallback),
      pdf_parser_fallback_reason: doc.pdf_parser_fallback_reason || raw.pdf_parser_fallback_reason,
      pdf_encoding_flaw_detected: Boolean(doc.pdf_encoding_flaw_detected || raw.pdf_encoding_flaw_detected),
      pdf_encoding_flaws: doc.pdf_encoding_flaws || raw.pdf_encoding_flaws || [],
      pdf_is_scanned: Boolean(doc.pdf_is_scanned || raw.pdf_is_scanned),
      is_stt: Boolean(doc.is_stt || raw.is_stt),
      stt_truncated: Boolean(doc.stt_truncated || raw.stt_truncated),
      stt_transcript: doc.stt_transcript || raw.stt_transcript || "",
      transcript_segments: doc.transcript_segments || raw.transcript_segments || [],
      stt_orig_chars: doc.stt_orig_chars != null ? doc.stt_orig_chars : raw.stt_orig_chars,
      stt_raw_chars: doc.stt_raw_chars != null ? doc.stt_raw_chars : raw.stt_raw_chars,
      stt_language: doc.stt_language || raw.stt_language,
      has_transcript: Boolean(doc.has_transcript || raw.has_transcript),
      transcript_source: doc.transcript_source || raw.transcript_source,
      caption_status: doc.caption_status || raw.caption_status,
      caption_language: doc.caption_language || raw.caption_language,
      vlm_transcribed: Boolean(doc.vlm_transcribed || raw.vlm_transcribed),
      vlm_images_count: doc.vlm_images_count != null ? doc.vlm_images_count : raw.vlm_images_count,
      vlm_model: doc.vlm_model || raw.vlm_model,
      vlm_language: doc.vlm_language || raw.vlm_language,
      extra_sources: Array.isArray(doc.extra_sources) ? doc.extra_sources : (Array.isArray(raw.extra_sources) ? raw.extra_sources : []),
      presentation_pdf: doc.presentation_pdf || raw.presentation_pdf || {},
      has_raw_file: Boolean(doc.has_raw_file || raw.has_raw_file),
      can_access_raw: Boolean(doc.can_access_raw || raw.can_access_raw) || cfg.authScope === "owner" || cfg.authScope === "write",
      meta: doc.meta && typeof doc.meta === "object" ? doc.meta : (raw.meta || {})
    });
  }

  function entityWorldviewLabel(ent) {
    if (!ent) return "";
    if (ent.mixed) return tr("worldview.unit.mixed");
    if (ent.worldview === "real") return tr("worldview.unit.real");
    if (ent.worldview === "fictional") return tr("worldview.unit.fictional");
    return "";
  }

  function readerWorldviewHtml(theme, doc) {
    const counts = doc && doc.statementCounts && typeof doc.statementCounts === "object" ? doc.statementCounts : null;
    const real = counts ? (Number(counts.real) || 0) : 0;
    const fictional = counts ? (Number(counts.fictional) || 0) : 0;
    const unjudged = counts ? (Number(counts.unjudged) || 0) : 0;
    const total = real + fictional + unjudged;
    let kind = "";
    if (total > 0) {
      if (real > 0 && fictional > 0) kind = "mixed";
      else if (real > 0) kind = "real";
      else if (fictional > 0) kind = "fictional";
      else kind = "unjudged";
    } else if (theme && theme.isShared && (theme.knowledgeType === "real" || theme.knowledgeType === "fictional")) {
      kind = theme.knowledgeType;
    } else {
      return "";
    }
    const labelKey = kind === "unjudged" ? "synd.kb.reader.worldview_unjudged" : `worldview.unit.${kind}`;
    const countsHtml = (total > 0 && window.ClaireUi && typeof window.ClaireUi.statementCountsHtml === "function")
      ? window.ClaireUi.statementCountsHtml(counts)
      : "";
    return `<span class="synd-reader-wv" data-reader-worldview="${esc(kind)}"><span class="synd-reader-wv-label">${esc(tr("synd.kb.reader.worldview_label"))}</span><strong class="synd-reader-wv-kind" data-reader-worldview-kind="${esc(kind)}">${esc(tr(labelKey))}</strong>${countsHtml ? `<span class="synd-reader-wv-sep" aria-hidden="true">·</span>${countsHtml}` : ""}</span>`;
  }

  function buildReaderHtml(doc) {
    const theme = curTheme();
    const docView = window.ClaireDocView;
    const fullDoc = buildFullDocPayload(doc);
    const fs = docView ? docView.getReadFS() : (prefs.readerFontSize || 16);
    const font = docView ? docView.getReadFont() : (prefs.readerFont || "sans");
    const fontCls = font === "serif" ? " font-serif" : "";

    const readControlsHtml = docView ? docView.renderReadingControlsHtml({ t: tr }) : "";
    // The raw link comes from `fullDoc.address.raw_path` (`U8`); without an address, doc_view.js omits the link.
    const docMetaHtml = docView ? docView.renderDocMetaHtml(fullDoc, { t: tr, sttOnclick: "return false;" }) : "";

    const syndNote = doc.syndicationMeta ? ` · ${tr("synd.kb.reader.cross_source", { theme: doc.syndicationMeta.source_kb_id, document: doc.syndicationMeta.source_document_id })}` : "";
    const abstractMeta = `${tr("synd.kb.reader.summary_meta", { time: doc.timeAgo, entities: doc.entityCount || 0, relations: doc.relationCount || 0 })}${syndNote}`;
    const abstractHtml = docView ? docView.renderAbstractHtml(fullDoc, { t: tr, metaText: abstractMeta }) : "";

    const isStt = Boolean(fullDoc.is_stt || (fullDoc.meta && (fullDoc.meta.is_stt || fullDoc.meta.stt_applied || fullDoc.meta.stt)));
    const isSttTrunc = isStt && Boolean(fullDoc.stt_truncated || (fullDoc.meta && fullDoc.meta.stt_truncated) || fullDoc.raw_truncated || (fullDoc.meta && fullDoc.meta.raw_truncated));
    const sttBannerHtml = isSttTrunc
      ? `<div class="stt-trunc-banner">${ic("warning")} ${tr("reader.banner.stt_trunc", { command: `<code>./cb-manuscript app video-reprocess --doc-id ${esc(doc.id || "")} --apply --full-content</code>` })}</div>`
      : "";
    const extraSourcesHtml = docView ? docView.extraSourcesHtml(fullDoc, { t: tr }) : "";

    const bodyHtml = (!doc.hydrated && !fullDoc.detail_html)
      ? `<div class="doc-content"><p style="color:var(--muted)">${esc(tr("common.status.loading"))}</p></div>`
      : (docView ? docView.renderBodyHtml(fullDoc, { t: tr }) : `<div class="doc-content cb-prose"${langAttr(fullDoc.content_language || fullDoc.lang)}><p>${esc(doc.summary || doc.title || "")}</p></div>`);
    const renditions = Array.isArray(fullDoc.renditions) ? fullDoc.renditions : [];
    const missingRenditions = Array.isArray(fullDoc.missing_renditions) ? fullDoc.missing_renditions : [];
    const activeTpl = state.activeRenditionByDoc[doc.id] || ((renditions.find((r) => r && (r.is_primary || r.primary)) || renditions[0] || {}).template || "");
    const kbRef = theme.isPersonal ? "personal" : themeRefOf(state.themeId);
    const addUrl = apiUrlFor("v1.documentRenditions", { kb: kbRef, doc_id: doc.id });
    const canAdd = Boolean(fullDoc.can_add_renditions) && cfg.authScope === "owner" && missingRenditions.length > 0;
    const addDisabled = !isApiProviderAvailable();
    const renditionAndBodyHtml = docView
      ? docView.renderRenditionSectionHtml({ t: tr, idPrefix: "synd-", renditions, activeTemplate: activeTpl, missingRenditions, canAdd, addDisabled, addDisabledReason: tr("reader.rendition.add_disabled_no_api"), addUrl, hasAddHandler: true, bodyHtml })
      : bodyHtml;

    const entities = doc.entities || [];
    const entChips = entities.map((ent) => {
      const wvLbl = entityWorldviewLabel(ent);
      const entMeta = wvLbl ? `${ent.type || "Concept"} · ${wvLbl}` : (ent.type || "Concept");
      const wvAttr = ent.mixed ? ' data-entity-worldview="mixed"' : (ent.worldview ? ` data-entity-worldview="${esc(ent.worldview)}"` : "");
      return `<button type="button" class="doc-ent-chip tt-entity-chip resolved" data-filter-entity="${esc(ent.name)}"${ent.id ? ` data-ent-id="${esc(ent.id)}"` : ""}${wvAttr} title="${esc(tr("synd.kb.entity_filter_title"))}">[[${esc(ent.name)}]] <small style="opacity:0.8">(${esc(entMeta)})</small></button>`;
    }).join("");
    const sourceTags = doc.sourceTags || [];
    const tagChips = sourceTags.map((tag) => `<span class="doc-tag-chip tt-entity-chip candidate">#${esc(tag)}</span>`).join("");

    const bottomMetaBar = `<footer class="doc-footer-entities tt-entity-bar" aria-label="${esc(tr("synd.kb.reader.meta_bar"))}">
      <div class="doc-chip-row">
        <span style="font-weight:700;color:var(--accent)">${ic("link")} ${esc(tr("synd.kb.reader.entities_label"))}:</span>
        ${entChips || `<span style="color:var(--muted)">${esc(tr("synd.kb.reader.no_entities"))}</span>`}
      </div>
      ${sourceTags.length ? `<div class="doc-chip-row"><span style="font-weight:700;color:var(--muted)">${ic("tag")} ${esc(tr("synd.kb.reader.tags_label"))}:</span>${tagChips}</div>` : ""}
    </footer>
    <div id="synd-mark-legend" class="doc-mark-legend" aria-live="polite"></div>`;

    const dispatchBtn = hasOtherTheme()
      ? `<button type="button" class="tt-btn" data-open-dispatch="${esc(doc.id)}" title="${esc(tr("synd.kb.dispatch.action_title"))}">${ic("folder-arrow")} ${esc(tr("synd.kb.dispatch.action"))}</button>`
      : "";
    const contribCtx = (state.routableKbs || []).length > 0 ? resolveContributeContext(theme, doc) : null;
    const contributeBtn = contribCtx
      ? `<button type="button" class="tt-btn" id="btn-reader-contribute-kb" popovertarget="pop-contribute-kb" data-contribute-doc="${esc(doc.id)}" title="${esc(tr("synd.route.quick_title"))}">${ic("merge")} ${esc(tr("synd.route.reader_btn"))} ▾</button>`
      : "";

    const titleHtml = webUrl(doc.url)
      ? `<a href="${esc(webUrl(doc.url))}" target="_blank" rel="noopener noreferrer">${esc(doc.title)}</a>`
      : esc(doc.title);

    const flowHasShared = state.routedDocIds.has(String(doc.id)) || !theme.isPersonal;
    const flowHasBridge = ((state.layersData && state.layersData.subscriptions) || []).length > 0;
    const flowHasPub = isPublished(theme, doc);
    const flowStripHtml = `<div id="synd-doc-flow" class="synd-flow-strip" aria-label="${esc(tr("synd.flow.title"))}"><span class="synd-flow-label">${esc(tr("synd.flow.title"))}</span><span class="synd-flow-node is-on">${esc(tr("synd.flow.personal"))}</span><span class="synd-flow-arrow">→</span><span class="synd-flow-node ${flowHasShared ? "is-on" : ""}">${esc(tr("synd.flow.shared"))}</span><span class="synd-flow-arrow">→</span><span class="synd-flow-node ${flowHasBridge ? "is-on" : ""}">${esc(tr("synd.flow.bridges"))}</span><span class="synd-flow-arrow">→</span><span class="synd-flow-node ${flowHasPub ? "is-on" : ""}">${esc(tr("synd.flow.published"))}</span></div>`;

    return `<div class="doc-stage${fontCls}" style="--doc-fs:${fs}px;--read-fs:${fs}px">
      <div class="doc-shell tt-article-card" data-reader-for="${esc(doc.id)}">
        <header class="doc-header tt-art-header">
          <div class="doc-title-row">
            <h1 class="doc-title tt-art-title">${titleHtml}<span class="rmeta">${esc(doc.sourceType || "web")}</span></h1>
            <div style="display:inline-flex;align-items:center;gap:4px;flex-shrink:0">
              ${readControlsHtml}
              <button type="button" class="doc-ctl-btn" popovertarget="pop-article-actions" data-art-menu-doc="${esc(doc.id)}" title="${esc(tr("synd.kb.reader.more_actions"))}">⋯</button>
            </div>
          </div>
          <div class="doc-sub-context tt-art-meta">
            <span><strong>${esc(theme.label)}</strong> · ${esc(tr("synd.kb.reader.author"))}: ${esc(doc.author)} · ${esc(doc.timeAgo)} · ${esc(tr("synd.kb.reader.type"))}: <code>${esc((doc.sourceType || "web").toUpperCase())}</code></span>
          </div>
          ${readerWorldviewHtml(theme, doc) ? `<div class="synd-reader-wv-row">${readerWorldviewHtml(theme, doc)}</div>` : ""}
          ${docMetaHtml}
        </header>

        <div class="doc-host-strip tt-view-switcher" role="toolbar" aria-label="${esc(tr("synd.kb.reader.actions_label"))}">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="doc-pill-id">${ic("link")} ${esc(doc.id)}</span>
            ${publishedBadgeHtml(theme, doc)}
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            ${dispatchBtn}
            ${contributeBtn}
            ${publishButtonHtml(theme, doc)}
          </div>
        </div>
        ${flowStripHtml}

        <div class="tt-reader-body" id="synd-reader-body">
          ${abstractHtml}
          ${sttBannerHtml}
          ${extraSourcesHtml}
          ${renditionAndBodyHtml}
        </div>
        ${bottomMetaBar}
      </div>
    </div>`;
  }

  function mountUnifiedReader(readerPane, doc) {
    if (!readerPane || !doc) return;
    if (lastRenderedDocId !== doc.id) {
      readerPane.scrollTop = 0;
      lastRenderedDocId = doc.id;
    }
    if (window.ClaireIcons && typeof window.ClaireIcons.hydrate === "function") {
      window.ClaireIcons.hydrate(readerPane);
    }
    const docView = window.ClaireDocView;
    const fullDoc = buildFullDocPayload(doc);
    const stageEl = readerPane.querySelector(".doc-stage");
    const articleCard = readerPane.querySelector(".tt-article-card");

    if (docView && articleCard && stageEl) {
      docView.bindReadingControls(articleCard, stageEl, {
        t: tr,
        onChange: (st) => {
          prefs.readerFontSize = st.fontSize;
          prefs.readerFont = st.fontFamily;
          savePrefs();
          if (syndRailCtrl) syndRailCtrl.update();
        }
      });
    }

    if (docView) {
      docView.enhanceDocumentBody(readerPane, { t: tr });
    }

    const renditions = Array.isArray(fullDoc.renditions) ? fullDoc.renditions : [];
    const missingRenditions = Array.isArray(fullDoc.missing_renditions) ? fullDoc.missing_renditions : [];
    const activeTpl = state.activeRenditionByDoc[doc.id] || ((renditions.find((r) => r && (r.is_primary || r.primary)) || renditions[0] || {}).template || "");
    const kbRef = curTheme().isPersonal ? "personal" : themeRefOf(state.themeId);
    const addUrl = apiUrlFor("v1.documentRenditions", { kb: kbRef, doc_id: doc.id });
    if (docView && articleCard && renditions.length > 0) {
      docView.bindRenditionBar(articleCard, {
        t: tr,
        idPrefix: "synd-",
        renditions: renditions,
        activeTemplate: activeTpl,
        missingRenditions: missingRenditions,
        canAdd: Boolean(fullDoc.can_add_renditions) && cfg.authScope === "owner" && missingRenditions.length > 0,
        addDisabled: !isApiProviderAvailable(),
        addDisabledReason: tr("reader.rendition.add_disabled_no_api"),
        addUrl: addUrl,
        hasAddHandler: true,
        syncUrlQuery: false,
        onSelectLocal: (entry, ctx) => {
          if (!entry || !ctx || !ctx.bodyEl) return;
          state.activeRenditionByDoc[doc.id] = entry.template;
          const isPrimary = Boolean(entry.is_primary || entry.primary);
          const nextHtml = (entry.detail_html != null && entry.detail_html !== "") ? entry.detail_html : (entry.detail ? `<p>${esc(entry.detail)}</p>` : (isPrimary ? (doc.detail_html || "") : ""));
          const nextDoc = Object.assign({}, fullDoc, {
            detail_html: nextHtml,
            detail: entry.detail != null ? entry.detail : fullDoc.detail,
            content_language: entry.language || fullDoc.content_language || ""
          });
          ctx.bodyEl.innerHTML = docView.renderBodyHtml(nextDoc, { t: tr });
          docView.enhanceDocumentBody(ctx.bodyEl, { t: tr });
          if (window.ClaireIcons && typeof window.ClaireIcons.hydrate === "function") window.ClaireIcons.hydrate(ctx.bodyEl);
          if (syndRailCtrl) syndRailCtrl.update();
          if (syndMarksCtrl) syndMarksCtrl.apply(articleCard, fullDoc.nodes || []);
        },
        onAdded: async (template) => {
          state.activeRenditionByDoc[doc.id] = template;
          await hydrateLiveDocument(doc, { force: true });
        }
      });
    }

    const railEl = document.getElementById("synd-rail");
    if (docView && railEl) {
      syndRailCtrl = docView.attachHeadingRail({
        scrollMode: "container",
        contentRoot: readerPane,
        scrollEl: readerPane,
        railEl: railEl,
        isActive: () => Boolean(document.body.getAttribute("data-stage") === "ingest" && !state.publishView && state.selectedDocId)
      });
    }

    if (syndMarksCtrl && articleCard) {
      syndMarksCtrl.apply(articleCard, fullDoc.nodes || []);
      readerPane.querySelectorAll(".doc-ent-chip[data-ent-id]").forEach((chip) => {
        const entId = chip.getAttribute("data-ent-id");
        chip.addEventListener("mouseenter", () => {
          syndMarksCtrl.setHover(entId);
          chip.classList.add("is-hover");
        });
        chip.addEventListener("mouseleave", () => {
          syndMarksCtrl.clearHover();
          chip.classList.remove("is-hover");
        });
        chip.addEventListener("focus", () => {
          syndMarksCtrl.setHover(entId);
          chip.classList.add("is-hover");
        });
        chip.addEventListener("blur", () => {
          syndMarksCtrl.clearHover();
          chip.classList.remove("is-hover");
        });
      });
    }

    readerPane.querySelectorAll("[data-doc-open-stt]").forEach((link) => {
      link.addEventListener("click", (e) => {
        e.preventDefault();
        if (sttModalCtrl) sttModalCtrl.open(buildFullDocPayload(doc));
      });
    });
  }

  function renderDispatchesStream(container, readerPane, theme) {
    clearUnifiedReaderDecorations();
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
        mountUnifiedReader(readerPane, pvDoc);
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
            summaryHtml = `<p class="tt-card-snippet cb-prose cb-prose-clamp"${langAttr(doc.summary_language || doc.lang)}>${esc(doc.summary || "")}</p>`;
          } else if (state.listStyle === "roomy") {
            summaryHtml = `<p class="tt-card-snippet is-full cb-prose"${langAttr(doc.summary_language || doc.lang)}>${esc(doc.summary || "")}</p>`;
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
                ${webUrl(doc.url) ? `<a class="tt-ext-link" href="${esc(webUrl(doc.url))}" target="_blank" rel="noopener noreferrer" title="${esc(tr("synd.kb.row.open_new_tab"))}">↗</a>` : ""}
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
              ${webUrl(doc.url) ? `<a class="tt-ext-link" href="${esc(webUrl(doc.url))}" target="_blank" rel="noopener noreferrer" title="${esc(tr("synd.kb.row.open_source"))}">→</a>` : ""}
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
    if (selDoc) mountUnifiedReader(readerPane, selDoc);
    else clearUnifiedReaderDecorations();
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
    return `${t.label} (#${themeRefOf(t.id)})`;
  }

  // Cross-theme dispatch: the target theme ingests the document again. This function does not send anything to other servers.
  function openDispatchModal(docId) {
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => x.id === docId);
    const targets = personalThemes().filter((t) => String(t.id) !== String(theme.id));
    if (!doc || theme.isShared || !targets.length) return;
    const modal = document.getElementById("modal-dispatch");
    const body = document.getElementById("modal-dispatch-body");
    if (!modal || !body) return;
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
    if (document.body.getAttribute("data-stage") !== "ingest" || !openPublishView(docId, { fromHistory: true })) window.history.replaceState(null, "", publishUrl(null));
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

  function previewCutCaptionHtml(p) {
    return p.summary && p.summary.endsWith("…") ? `<p class="synd-pv-caption" data-preview-cut>${esc(tr("synd.kb.publish.preview.cut"))}</p>` : "";
  }

  function previewOtherHtml(p, doc) {
    const lang = langAttr(p.language || (doc && (doc.summary_language || doc.lang)));
    const link = webUrl(p.url) ? `<p><a href="${esc(webUrl(p.url))}" target="_blank" rel="noopener noreferrer">${esc(webUrl(p.url).replace(/^https?:\/\//, ""))}</a></p>` : `<p class="synd-pv-muted">${esc(tr("synd.kb.publish.preview.url_pending"))}</p>`;
    const host = p.url ? new URL(p.url).host : window.location.host;
    return `      <article class="synd-pv-post synd-pv-other" data-preview-post="other">
        ${previewMetaHtml(p.published)}
        <div class="synd-pv-post-body"><p><strong data-preview-name>${esc(p.name)}</strong></p>${p.summary ? `<div class="synd-pv-abstract cb-prose"${lang} data-preview-summary>${previewParagraphsHtml(p.summary)}</div>` : ""}${link}</div>
        <div class="synd-pv-card ${p.card.large ? "" : "is-small"}">${cardImageHtml(p.card.image, p.card.large)}<span class="synd-pv-card-text"><span class="synd-pv-muted">${esc(host)}</span><b>${esc(p.card.title)}</b><span class="synd-pv-muted">${esc(p.card.description)}</span></span></div>
      </article>
      ${previewCutCaptionHtml(p)}
      <p class="synd-pv-caption">${esc(tr("synd.kb.publish.preview.other_caption"))}</p>`;
  }

  function previewClaireHtml(p, doc) {
    // The list of the client view shows the plain text of the content in one block of three lines at most (usercontent.remote_item_text): the preview has the same form.
    const lang = langAttr(p.language || (doc && (doc.summary_language || doc.lang)));
    const link = webUrl(p.url) ? ` <a href="${esc(webUrl(p.url))}" target="_blank" rel="noopener noreferrer">${esc(webUrl(p.url))}</a>` : "";
    return `      <article class="synd-post synd-pv-post" data-preview-post="claire">
        <div class="synd-post-meta"><span class="synd-post-author">${esc(actorStatus.handle.replace(/^@/, "").split("@")[0])}</span><span class="synd-post-handle">${esc(actorStatus.handle)}</span><span class="synd-post-time">${esc(tr(p.published ? "synd.kb.publish.published_badge" : "synd.kb.publish.preview.now"))}</span></div>
        <div class="synd-post-title" data-preview-name>${esc(p.name)}</div>
        <div class="synd-post-text cb-prose cb-prose-clamp"${lang}>${esc(String(p.text || "").replace(/\s*\n+\s*/g, " "))}${link}</div>
      </article>
      ${previewCutCaptionHtml(p)}
      <div class="synd-pv-hint"><span>${esc(tr("synd.kb.publish.preview.claire_open"))}</span><span class="synd-publish-rendition-chips">${renditionChipsHtml(p.renditions || [])}</span></div>`;
  }

  function previewPublicHtml(p, doc) {
    const lang = langAttr(p.language || (doc && (doc.summary_language || doc.lang)));
    const url = p.url || tr("synd.kb.publish.preview.url_pending");
    return `<div class="synd-pv-page" data-preview-post="public">
        <div class="synd-pv-page-bar"><span class="synd-pv-page-url">${esc(url)}</span></div>
        <div class="synd-pv-page-body"><b class="synd-pv-page-title">${esc(p.name)}</b><span class="synd-pv-muted">${esc(actorStatus.handle)}</span><span class="synd-publish-rendition-chips">${renditionChipsHtml(p.renditions || [])}</span>${p.summary ? `<div class="synd-pv-page-abstract cb-prose"${lang}>${previewParagraphsHtml(p.summary)}</div>` : ""}<span class="synd-pv-muted">${esc(doc.title)}</span></div>
      </div>
      <p class="synd-pv-caption"><b>${esc(tr("synd.kb.publish.preview.public_caption"))}</b></p>`;
  }

  function previewPaneHtml(view, doc) {
    if (view.previewError) return `<p class="synd-pv-error" role="alert">${esc(tr("synd.kb.publish.preview_failed", { error: view.previewError }))}</p>`;
    if (!view.preview) return `<p class="synd-pv-muted">${esc(tr("synd.kb.loading"))}</p>`;
    if (view.tab === "claire") return previewClaireHtml(view.preview, doc);
    if (view.tab === "public") return previewPublicHtml(view.preview, doc);
    return previewOtherHtml(view.preview, doc);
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

  function syncContributePopoverState(pop) {
    if (!pop) return;
    const docKind = pop.dataset.docWorldview || "";
    const isMixedDoc = docKind === "mixed";
    const isPureRealDoc = docKind === "real";
    const isPureFictionalDoc = docKind === "fictional";
    const inputs = Array.from(pop.querySelectorAll("input[data-contrib-kb-check]"));
    const checked = inputs.filter((inp) => inp.checked);
    const modifiableChecked = checked.filter((inp) => inp.getAttribute("data-contrib-locked-approved") !== "1");
    const realChecked = checked.filter((inp) => inp.getAttribute("data-contrib-kb-type") === "real");
    const modReal = modifiableChecked.filter((inp) => inp.getAttribute("data-contrib-kb-type") === "real");
    const modFic = modifiableChecked.filter((inp) => inp.getAttribute("data-contrib-kb-type") === "fictional");
    const toAdd = checked.filter((inp) => inp.getAttribute("data-already-contributed") !== "1");
    const toRemove = inputs.filter((inp) => !inp.checked && inp.getAttribute("data-already-contributed") === "1");
    const hasConflict = !isMixedDoc && modReal.length > 0 && modFic.length > 0;
    const hasChanges = toAdd.length > 0 || toRemove.length > 0;
    const lockNote = pop.querySelector("[data-contrib-lock-note]");
    const conflictEl = pop.querySelector('[data-contrib-conflict="1"]');
    const submitBtn = pop.querySelector("#btn-contribute-kb-submit");

    inputs.forEach((inp) => {
      const lockedApproved = inp.getAttribute("data-contrib-locked-approved") === "1";
      const lockedNoSource = inp.getAttribute("data-contrib-no-source") === "1";
      const type = inp.getAttribute("data-contrib-kb-type");
      inp.removeAttribute("data-contrib-incompatible");
      if (lockedApproved || lockedNoSource) {
        inp.disabled = true;
        inp.removeAttribute("data-worldview-locked");
      } else if (inp.checked) {
        // Keep checked boxes enabled so users can uncheck to fix conflicts or remove wrong contributions.
        inp.disabled = false;
        inp.removeAttribute("data-worldview-locked");
      } else if (isPureFictionalDoc && type === "real") {
        inp.disabled = true;
        inp.removeAttribute("data-worldview-locked");
        inp.setAttribute("data-contrib-incompatible", "real");
      } else if (!isMixedDoc) {
        if (hasConflict || (modReal.length > 0 && type === "fictional") || (modFic.length > 0 && type === "real")) {
          inp.disabled = true;
          inp.setAttribute("data-worldview-locked", "1");
        } else {
          inp.disabled = false;
          inp.removeAttribute("data-worldview-locked");
        }
      } else {
        inp.disabled = false;
        inp.removeAttribute("data-worldview-locked");
      }
      const row = inp.closest(".synd-contrib-pop-row");
      if (row) row.classList.toggle("is-disabled", inp.disabled);
    });

    if (conflictEl) conflictEl.hidden = !hasConflict;
    if (lockNote) {
      if (isMixedDoc && realChecked.length > 0) {
        lockNote.textContent = tr("kb.dlg.preview_projection_notice", { dropped: Number(pop.dataset.fictionalCount) || 0 });
        lockNote.hidden = false;
      } else if (isPureRealDoc && toAdd.some((inp) => inp.getAttribute("data-contrib-kb-type") === "fictional")) {
        lockNote.textContent = tr("synd.route.real_to_fictional_warn");
        lockNote.hidden = false;
      } else if (!hasConflict && modReal.length > 0 && !isMixedDoc) {
        lockNote.textContent = tr("synd.route.worldview_lock_real");
        lockNote.hidden = false;
      } else if (!hasConflict && modFic.length > 0 && !isMixedDoc) {
        lockNote.textContent = tr("synd.route.worldview_lock_fictional");
        lockNote.hidden = false;
      } else {
        lockNote.textContent = "";
        lockNote.hidden = true;
      }
    }
    if (submitBtn) {
      submitBtn.disabled = hasConflict || !hasChanges;
      if (toAdd.length > 0 && toRemove.length > 0) {
        submitBtn.textContent = tr("synd.route.picker_apply", { add: toAdd.length, remove: toRemove.length });
      } else if (toAdd.length > 0) {
        submitBtn.textContent = tr("synd.route.picker_submit", { count: toAdd.length });
      } else if (toRemove.length > 0) {
        submitBtn.textContent = tr("synd.route.picker_remove", { count: toRemove.length });
      } else {
        submitBtn.textContent = tr("synd.route.picker_submit_empty");
      }
    }
  }

  function positionContributePopoverFallback(pop) {
    if (typeof CSS !== "undefined" && CSS.supports && CSS.supports("position-area", "block-end")) return;
    const anchor = document.getElementById("btn-reader-contribute-kb");
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    const popW = pop.offsetWidth || 320;
    const left = Math.max(8, Math.min(window.innerWidth - popW - 8, rect.right - popW));
    const top = Math.max(8, Math.min(window.innerHeight - 240, rect.bottom + 4));
    pop.style.position = "fixed";
    pop.style.margin = "0";
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
  }

  function populateContributePopover(docId) {
    const pop = document.getElementById("pop-contribute-kb");
    if (!pop) return;
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => String(x.id) === String(docId || "")) || null;
    const ctx = resolveContributeContext(theme, doc);
    pop.dataset.docId = String(docId || "");
    pop.dataset.sourceDocId = (ctx && ctx.sourceDocId) ? ctx.sourceDocId : "";
    const counts = doc && doc.statementCounts && typeof doc.statementCounts === "object" ? doc.statementCounts : {};
    pop.dataset.docWorldview = doc ? documentWorldviewKind(doc) : "";
    pop.dataset.fictionalCount = String(Number(counts.fictional) || 0);
    const kbs = state.routableKbs || [];
    const activeMap = ctx ? ctx.activeMap : new Map();
    const canAddOthers = ctx ? ctx.canAddOthers : false;
    const rowsHtml = kbs.map((k) => {
      const num = String(k.number);
      const type = k.knowledge_type === "fictional" ? "fictional" : "real";
      const existing = activeMap.get(num) || null;
      const isChecked = Boolean(existing);
      const canUncheck = !existing || !existing.approved || canRemoveInKb(num);
      const lockedApproved = Boolean(existing && !canUncheck);
      const lockedNoSource = Boolean(!existing && !canAddOthers);
      const typeLabel = tr(type === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real");
      const extraAttrs = [
        isChecked ? 'checked data-already-contributed="1"' : "",
        lockedApproved ? `data-contrib-locked-approved="1" disabled title="${esc(tr("synd.route.approved_locked_hint"))}"` : "",
        lockedNoSource ? 'data-contrib-no-source="1" disabled' : ""
      ].filter(Boolean).join(" ");
      const rowTitle = lockedApproved ? ` title="${esc(tr("synd.route.approved_locked_hint"))}"` : "";
      return `<label class="synd-contrib-pop-row${(lockedApproved || lockedNoSource) ? " is-disabled" : ""}"${rowTitle}>
        <span class="synd-contrib-pop-left">
          <input type="checkbox" data-contrib-kb-check="${esc(num)}" data-contrib-kb-type="${esc(type)}"${extraAttrs ? ` ${extraAttrs}` : ""}/>
          <span class="synd-contrib-pop-name">${esc(k.label)}</span>
        </span>
        <span class="synd-contrib-pop-meta">
          <span>${esc(typeLabel)}</span>
          ${existing ? `<span class="synd-contrib-pop-status">${esc(tr("synd.route.already_contributed"))}</span>` : ""}
        </span>
      </label>`;
    }).join("");
    const docWvHtml = doc ? readerWorldviewHtml(theme, doc) : "";
    pop.innerHTML = `<div class="synd-contrib-pop-head">${esc(tr("synd.route.picker_title"))}</div>
      ${docWvHtml ? `<div class="synd-contrib-pop-doc-wv">${docWvHtml}</div>` : ""}
      <div class="synd-contrib-pop-list">${rowsHtml}</div>
      <div class="synd-contrib-pop-note" data-contrib-lock-note hidden></div>
      <div class="synd-contrib-pop-alert" role="alert" data-contrib-conflict="1" hidden>${esc(tr("synd.route.worldview_conflict"))}</div>
      <div class="synd-contrib-pop-foot">
        <button type="button" class="tt-btn" data-contrib-cancel="1">${esc(tr("common.action.cancel"))}</button>
        <button type="button" id="btn-contribute-kb-submit" class="tt-btn tt-btn-pri" disabled>${esc(tr("synd.route.picker_submit_empty"))}</button>
      </div>`;
    syncContributePopoverState(pop);
  }

  async function applyContributePopoverChanges(pop) {
    const docId = pop.dataset.docId || state.selectedDocId || "";
    const theme = curTheme();
    const doc = (theme.documents || []).find((x) => String(x.id) === String(docId)) || null;
    const ctx = resolveContributeContext(theme, doc);
    if (!ctx) return;

    const inputs = Array.from(pop.querySelectorAll("input[data-contrib-kb-check]"));
    const remainingChecked = inputs.filter((inp) => inp.checked);
    const remainingTypes = new Set(remainingChecked.map((inp) => inp.getAttribute("data-contrib-kb-type")));
    const toAdd = remainingChecked
      .filter((inp) => inp.getAttribute("data-already-contributed") !== "1")
      .map((inp) => {
        const num = inp.getAttribute("data-contrib-kb-check");
        const kb = (state.routableKbs || []).find((k) => String(k.number) === String(num));
        return { number: String(num), label: kb ? kb.label : String(num) };
      });
    const toRemove = inputs
      .filter((inp) => !inp.checked && inp.getAttribute("data-already-contributed") === "1")
      .map((inp) => {
        const num = String(inp.getAttribute("data-contrib-kb-check"));
        const type = inp.getAttribute("data-contrib-kb-type");
        const kb = (state.routableKbs || []).find((k) => String(k.number) === num);
        return { number: num, label: kb ? kb.label : num, type, entry: ctx.activeMap.get(num) || null };
      })
      .filter((r) => r.entry && r.entry.number);

    const removedLabels = [];
    const errors = [];
    let removedCurrentShared = false;
    for (const item of toRemove) {
      const e = item.entry;
      let resp;
      if (!e.approved) {
        resp = await fetch(`/kb/${encodeURIComponent(item.number)}/contributions/${encodeURIComponent(e.number)}`, {
          method: "DELETE",
          credentials: "same-origin",
          headers: { Accept: "application/json" }
        });
      } else {
        const oppositeType = item.type === "fictional" ? "real" : "fictional";
        const reason = (pop.dataset.docWorldview !== "mixed" && remainingTypes.has(oppositeType)) ? "wrong_knowledge_type" : "other";
        resp = await fetch(`/kb/${encodeURIComponent(item.number)}/contributions/${encodeURIComponent(e.number)}/remove`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ reason })
        });
      }
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        removedLabels.push(item.label);
        if (theme.isShared && String(theme.number) === item.number) removedCurrentShared = true;
        if (e.documentId) {
          state.contribByCopyKey.delete(`${item.number}:${e.documentId}`);
          state.sharedKbContribsByCopy.delete(`${item.number}:${e.documentId}`);
        }
      } else {
        errors.push(errorTextOf(data.error || data.detail || `HTTP ${resp.status}`));
      }
    }

    if (removedLabels.length > 0) {
      const msg = tr("synd.route.removed_ok", { count: removedLabels.length, kb: removedLabels.join(", ") });
      ticker(msg);
      if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, "ok");
    }
    if (errors.length > 0) {
      const msg = tr("synd.route.remove_failed", { reason: errors[0] });
      ticker(msg);
      if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, "danger");
    }

    if (toAdd.length > 0 && ctx.sourceDocId) {
      await routeDocumentsToKbs([ctx.sourceDocId], toAdd);
    } else if (removedLabels.length > 0) {
      await loadContributionsIndex();
      loadRoutableKbs();
      if (window.ClaireSyndicationMediation && typeof window.ClaireSyndicationMediation.load === "function") window.ClaireSyndicationMediation.load();
    }

    if (removedCurrentShared) {
      state.selectedDocId = null;
      await syncLiveThemeDb();
    }
  }

  function bindStreamAndReaderEvents() {
    document.querySelectorAll("[data-check-id]").forEach((chk) => {
      chk.addEventListener("click", (e) => e.stopPropagation());
      chk.addEventListener("change", (e) => {
        const id = chk.getAttribute("data-check-id");
        if (e.target.checked) state.checkedIds.add(id); else state.checkedIds.delete(id);
        renderTopBar();
        renderBatchBar();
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

  async function hydrateLiveDocument(doc, opts) {
    const force = Boolean(opts && opts.force);
    if (!doc || (doc.hydrated && !force)) return;
    try {
      const resp = await fetch(apiUrlFor("kb.document", null, { id: doc.id }, state.themeId), { headers: { Accept: "application/json" } });
      if (!resp.ok) return;
      const d = await resp.json();
      doc.hydrated = true;
      doc.rawDoc = d;
      if (typeof d.title === "string" && d.title) doc.title = d.title;
      if (typeof d.url === "string" && d.url) doc.url = d.url;
      if (typeof d.source_type === "string" && d.source_type) doc.sourceType = d.source_type;
      if (typeof d.author === "string" && d.author) doc.author = d.author;
      if (d.statement_counts) doc.statementCounts = d.statement_counts;
      doc.summary = typeof d.summary === "string" ? d.summary : "";
      doc.lang = d.lang || null;
      doc.summary_language = d.summary_language || null;
      doc.content_language = d.content_language || null;
      if (d.detail_html) doc.detail_html = d.detail_html;
      else if (d.detail) doc.detail_html = `<p>${esc(d.detail)}</p>`;
      else doc.detail_html = "";
      doc.detailHtml = doc.detail_html;
      doc.nodes = Array.isArray(d.nodes) ? d.nodes : [];
      doc.renditions = Array.isArray(d.renditions) ? d.renditions : [];
      doc.missing_renditions = Array.isArray(d.missing_renditions) ? d.missing_renditions : [];
      doc.can_add_renditions = Boolean(d.can_add_renditions);
      doc.extraction_model = d.extraction_model || null;
      doc.extraction_provider = d.extraction_provider || null;
      doc.extraction_client = d.extraction_client || null;
      doc.raw_chars = d.raw_chars;
      doc.orig_chars = d.orig_chars;
      doc.raw_truncated = Boolean(d.raw_truncated);
      doc.appendix_truncated = Boolean(d.appendix_truncated);
      doc.references_truncated = Boolean(d.references_truncated);
      doc.pdf_parser_requested = d.pdf_parser_requested;
      doc.pdf_parser_used = d.pdf_parser_used;
      doc.pdf_parser_fallback = Boolean(d.pdf_parser_fallback);
      doc.pdf_parser_fallback_reason = d.pdf_parser_fallback_reason;
      doc.pdf_encoding_flaw_detected = Boolean(d.pdf_encoding_flaw_detected);
      doc.pdf_encoding_flaws = Array.isArray(d.pdf_encoding_flaws) ? d.pdf_encoding_flaws : [];
      doc.pdf_is_scanned = Boolean(d.pdf_is_scanned);
      doc.is_stt = Boolean(d.is_stt);
      doc.stt_truncated = Boolean(d.stt_truncated);
      doc.stt_transcript = d.stt_transcript || "";
      doc.transcript_segments = Array.isArray(d.transcript_segments) ? d.transcript_segments : [];
      doc.stt_orig_chars = d.stt_orig_chars;
      doc.stt_raw_chars = d.stt_raw_chars;
      doc.stt_language = d.stt_language;
      doc.has_transcript = Boolean(d.has_transcript);
      doc.transcript_source = d.transcript_source;
      doc.caption_status = d.caption_status;
      doc.caption_language = d.caption_language;
      doc.vlm_transcribed = Boolean(d.vlm_transcribed);
      doc.vlm_images_count = d.vlm_images_count;
      doc.vlm_model = d.vlm_model;
      doc.vlm_language = d.vlm_language;
      doc.extra_sources = Array.isArray(d.extra_sources) ? d.extra_sources : [];
      doc.presentation_pdf = d.presentation_pdf || {};
      doc.has_raw_file = Boolean(d.has_raw_file);
      doc.can_access_raw = Boolean(d.can_access_raw) || cfg.authScope === "owner" || cfg.authScope === "write";
      doc.meta = d.meta && typeof d.meta === "object" ? d.meta : {};

      if (Array.isArray(d.nodes) && d.nodes.length) {
        doc.entities = d.nodes.map((n) => ({
          id: n.id,
          label: String(n.label || n.name || n.id || "").trim(),
          name: String(n.label || n.name || n.id || "").trim(),
          type: n.group || n.type || "Concept",
          aliases: Array.isArray(n.aliases) ? n.aliases : [],
          worldview: n.worldview === "real" || n.worldview === "fictional" ? n.worldview : null,
          mixed: Boolean(n.mixed)
        })).filter((e) => e.name);
        doc.entityCount = doc.entities.length;
      }
      if (doc.meta) {
        if (Array.isArray(doc.meta.tags)) doc.sourceTags = doc.meta.tags.map(String);
        if (doc.meta.syndication) doc.syndicationMeta = doc.meta.syndication;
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
      const dispPromise = theme.isShared
        ? Promise.resolve(null)
        : fetch(apiUrlFor("syndication.dispatches", null, { kb_id: theme.id }), { headers: { Accept: "application/json" } });
      const sharedContribsPromise = (theme.isShared && theme.number && canRemoveInKb(theme.number))
        ? fetch(`/kb/${encodeURIComponent(theme.number)}/contributions`, { credentials: "same-origin", headers: { Accept: "application/json" } })
        : Promise.resolve(null);
      const [gResp, dResp, dispResp, sharedContribsResp] = await Promise.all([
        fetch(apiUrlFor("kb.graph", null, null, state.themeId), { headers: { Accept: "application/json" } }),
        fetch(apiUrlFor("kb.documents", null, null, state.themeId), { headers: { Accept: "application/json" } }),
        dispPromise,
        sharedContribsPromise
      ]);

      if (sharedContribsResp && sharedContribsResp.ok && theme.number) {
        const scJson = await sharedContribsResp.json().catch(() => ({}));
        const scItems = Array.isArray(scJson.contributions) ? scJson.contributions : [];
        const kbNum = String(theme.number);
        scItems.forEach((c) => {
          if (!c || !c.document || !c.number || !isActiveContribState(c.state)) return;
          const copyDocId = String(c.document);
          state.sharedKbContribsByCopy.set(`${kbNum}:${copyDocId}`, {
            kbNumber: kbNum,
            number: String(c.number),
            state: String(c.state || ""),
            approved: Boolean(c.approved),
            documentId: copyDocId,
            sourceDocId: c.source_document_id ? String(c.source_document_id) : null
          });
        });
      }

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
          url: doc.url || doc.permalink || (doc.address && doc.address.path) || "",
          sourceType: doc.source_type || "web",
          timestamp: Number(doc.fetched_at || 0),
          timeAgo: formatTimestamp(doc.fetched_at),
          unread: !doc.seen,
          starred: !!doc.pinned,
          statementCounts: doc.statement_counts || null,
          summary: doc.summary || "",
          lang: doc.lang || null,
          summary_language: doc.summary_language || null,
          content_language: doc.content_language || null,
          detail_html: doc.detail_html || "",
          detailHtml: doc.detail_html || "",
          entityCount: Number(doc.entity_count || 0),
          relationCount: Number(doc.relation_count || 0),
          entities: [],
          sourceTags: [],
          syndicationMeta: null,
          hydrated: false
        }));
      }

      if (theme.isShared) {
        theme.dispatches = [];
      } else if (dispResp && dispResp.ok) {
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

    const themeSel = document.getElementById("kb-select-control");
    if (themeSel) {
      themeSel.addEventListener("change", (e) => {
        selectTheme(e.target.value);
        syncKbUrlParam(state.themeId);
        renderTopBar();
        syncLiveThemeDb();
        loadReferenceLayers();
      });
    }

    const contribPop = document.getElementById("pop-contribute-kb");
    if (contribPop) {
      const openPopulate = () => {
        const btn = document.getElementById("btn-reader-contribute-kb");
        const docId = (btn && btn.getAttribute("data-contribute-doc")) || state.selectedDocId || "";
        populateContributePopover(docId);
        positionContributePopoverFallback(contribPop);
      };
      contribPop.addEventListener("beforetoggle", (ev) => {
        if (ev.newState === "open") openPopulate();
      });
      contribPop.addEventListener("toggle", (ev) => {
        if (ev.newState === "open") positionContributePopoverFallback(contribPop);
      });
      contribPop.addEventListener("change", (ev) => {
        if (ev.target && ev.target.matches("input[data-contrib-kb-check]")) syncContributePopoverState(contribPop);
      });
      contribPop.addEventListener("click", async (ev) => {
        if (ev.target.closest("[data-contrib-cancel]")) {
          try { contribPop.hidePopover(); } catch (_) {}
          return;
        }
        const submitBtn = ev.target.closest("#btn-contribute-kb-submit");
        if (!submitBtn || submitBtn.disabled) return;
        submitBtn.disabled = true;
        await applyContributePopoverChanges(contribPop);
        try { contribPop.hidePopover(); } catch (_) {}
      });
    }

    document.addEventListener("click", (e) => {
      const previewBtn = e.target.closest("[data-preview-url]");
      if (previewBtn) {
        e.preventDefault();
        e.stopPropagation();
        openLinkReader(previewBtn.getAttribute("data-preview-url"), previewBtn.getAttribute("data-preview-label"));
        return;
      }
      const sendBtn = e.target.closest("[data-send-url-stage2]");
      if (sendBtn) {
        e.preventDefault();
        e.stopPropagation();
        sendUrlToStage2(sendBtn.getAttribute("data-send-url-stage2"));
        return;
      }
      if (e.target.closest("#btn-layer-connect")) {
        e.preventDefault();
        e.stopPropagation();
        openLayerConnectModal();
        return;
      }
      if (e.target.closest("#synd-batch-route-btn")) {
        const sel = document.getElementById("synd-batch-target");
        const kbNum = sel ? sel.value : "";
        const kb = (state.routableKbs || []).find((k) => String(k.number) === String(kbNum));
        if (kbNum && state.checkedIds.size > 0) {
          const targetType = kb && kb.knowledge_type === "fictional" ? "fictional" : "real";
          const oppositeType = targetType === "fictional" ? "real" : "fictional";
          const kbTypeByNum = new Map((state.routableKbs || []).map((k) => [String(k.number), k.knowledge_type === "fictional" ? "fictional" : "real"]));
          const docsById = new Map((curTheme().documents || []).map((d) => [String(d.id), d]));
          const validDocIds = [];
          let skippedCount = 0;
          for (const docId of state.checkedIds) {
            const doc = docsById.get(String(docId));
            const activeMap = state.routedKbsByDoc.get(String(docId));
            let hasOpposite = false;
            if (documentWorldviewKind(doc) !== "mixed" && activeMap && activeMap.size > 0) {
              for (const activeKbNum of activeMap.keys()) {
                if (kbTypeByNum.get(String(activeKbNum)) === oppositeType) {
                  hasOpposite = true;
                  break;
                }
              }
            }
            if (hasOpposite) skippedCount += 1;
            else validDocIds.push(docId);
          }
          if (skippedCount > 0) {
            const skipMsg = tr("synd.route.batch_opposite_skipped", { count: skippedCount });
            ticker(skipMsg);
            if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(skipMsg, "warn");
          }
          if (validDocIds.length > 0) routeDocumentsToKbs(validDocIds, [{ number: kbNum, label: kb ? kb.label : kbNum }]);
        }
        return;
      }
      if (e.target.closest("#synd-batch-clear-btn")) {
        state.checkedIds.clear();
        renderAll();
        return;
      }
      const guardBtn = e.target.closest("[data-guardrail-judge-route]");
      if (guardBtn && state.pendingGuardrail) {
        guardBtn.disabled = true;
        guardBtn.setAttribute("aria-busy", "true");
        judgeDocsAndRoute(state.pendingGuardrail.docIds, state.pendingGuardrail.targets).then((ok) => {
          if (!ok && guardBtn.isConnected) {
            guardBtn.disabled = false;
            guardBtn.removeAttribute("aria-busy");
          }
        });
      }
    });

    const onestopForm = document.getElementById("synd-onestop-form");
    if (onestopForm) {
      onestopForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (!isApiProviderAvailable()) return;
        const urlEl = document.getElementById("synd-onestop-url");
        const submitBtn = document.getElementById("synd-onestop-submit");
        const payload = urlEl ? urlEl.value.trim() : "";
        const activeTheme = curTheme();
        const targetKb = (activeTheme && activeTheme.isShared && activeTheme.number && state.oneStopShareEnabled !== false) ? String(activeTheme.number) : "";
        if (!payload) return;
        const extractionMode = (Array.isArray(state.latestExtractionModes) && !state.latestExtractionModes.includes("provider")) ? "client" : "provider";
        if (submitBtn) submitBtn.disabled = true;
        setOneStopStepState({ fetch: "active", extract: "", contrib: "" });
        showOneStopStatus(tr("synd.kb.ingest.sending"), "");
        try {
          const bodyObj = { payload, extraction_mode: extractionMode, renditions: [] };
          if (targetKb) bodyObj.target_kb_number = targetKb;
          setOneStopStepState({ fetch: "done", extract: "active", contrib: targetKb ? "active" : "" });
          const resp = await fetch("/api/v1/kbs/personal/ingest", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(bodyObj) });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok || data.error) {
            const errStr = (data && data.error && typeof data.error === "object") ? (data.error.message || data.error.code) : (data.detail || data.error || `HTTP ${resp.status}`);
            setOneStopStepState({ fetch: "warn", extract: "", contrib: "" });
            showOneStopStatus(tr("synd.kb.ingest.failed", { error: errStr }), "warn");
            return;
          }
          if (urlEl) urlEl.value = "";
          if (data.document_id && !data.staged) state.selectedDocId = data.document_id;
          if (data.staged && targetKb) {
            setOneStopStepState({ fetch: "done", extract: "active", contrib: "" });
            showOneStopStatus(tr("synd.onestop.staged_target"), "ok");
          } else if (data.contribution_error === "worldview_unjudged" && data.document_id && targetKb) {
            // The document has statements that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): judge it and contribute it again (Section 14).
            setOneStopStepState({ fetch: "done", extract: "done", contrib: "warn" });
            const kbObj = (state.routableKbs || []).find((k) => String(k.number) === String(targetKb));
            const judgeBtn = document.createElement("button");
            judgeBtn.type = "button";
            judgeBtn.className = "tt-btn tt-btn-pri";
            judgeBtn.setAttribute("data-onestop-judge-retry", "1");
            judgeBtn.title = tr("worldview.judge.tokens_note");
            judgeBtn.textContent = tr("synd.route.judge_and_route");
            judgeBtn.addEventListener("click", async () => {
              judgeBtn.disabled = true;
              judgeBtn.setAttribute("aria-busy", "true");
              const ok = await judgeDocsAndRoute([data.document_id], targetKb, kbObj ? kbObj.label : targetKb);
              if (ok) {
                setOneStopStepState({ fetch: "done", extract: "done", contrib: "done" });
                showOneStopStatus(tr("synd.onestop.done_contributed", { state: tr("kb.state.pending") }), "ok");
              } else {
                judgeBtn.disabled = false;
                judgeBtn.removeAttribute("aria-busy");
              }
            });
            showOneStopStatus(tr("synd.onestop.contrib_failed", { reason: errorTextOf(data.contribution_error) }), "warn", judgeBtn);
          } else if (data.contribution_error === "worldview_no_fictional_statement" && data.document_id && targetKb) {
            setOneStopStepState({ fetch: "done", extract: "done", contrib: "warn" });
            const kbObj = (state.routableKbs || []).find((k) => String(k.number) === String(targetKb));
            const kbLabel = kbObj ? kbObj.label : (activeTheme && String(activeTheme.number) === String(targetKb) ? activeTheme.label : targetKb);
            const confirmBtn = document.createElement("button");
            confirmBtn.type = "button";
            confirmBtn.className = "tt-btn";
            confirmBtn.setAttribute("data-onestop-confirm-fictional", "1");
            confirmBtn.textContent = tr("synd.onestop.confirm_fictional_btn");
            confirmBtn.addEventListener("click", async () => {
              confirmBtn.disabled = true;
              confirmBtn.setAttribute("aria-busy", "true");
              const ok = await routeDocumentsToKbs([data.document_id], [{ number: targetKb, label: kbLabel }]);
              if (ok) {
                setOneStopStepState({ fetch: "done", extract: "done", contrib: "done" });
                showOneStopStatus(tr("synd.onestop.done_contributed", { state: tr("kb.state.pending") }), "ok");
              } else {
                confirmBtn.disabled = false;
                confirmBtn.removeAttribute("aria-busy");
              }
            });
            showOneStopStatus(tr("synd.onestop.no_fictional_skipped", { kb: kbLabel }), "warn", confirmBtn);
          } else if (data.contribution_error) {
            setOneStopStepState({ fetch: "done", extract: "done", contrib: "warn" });
            showOneStopStatus(tr("synd.onestop.contrib_failed", { reason: errorTextOf(data.contribution_error) }), "warn");
          } else if (data.contribution_number) {
            const docKey = String(data.document_id);
            state.routedDocIds.add(docKey);
            if (targetKb) {
              loadContributionsIndex();
            }
            setOneStopStepState({ fetch: "done", extract: "done", contrib: "done" });
            const stLbl = (window.ClaireKbDialogs && typeof window.ClaireKbDialogs.stateLabel === "function") ? window.ClaireKbDialogs.stateLabel(data.contribution_state || "pending") : String(data.contribution_state || "pending");
            // The counts of the firewall of the copy: the statements that went in and the fictional statements that stayed out (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
            const droppedCount = Number(data.contribution_dropped_statements) || 0;
            const countsTxt = data.contribution_kept_statements != null ? " " + tr("kb.dlg.contrib_counts", { kept: Number(data.contribution_kept_statements) || 0, dropped: droppedCount }) : "";
            const projTxt = (droppedCount > 0 || data.projected_from_mixed || data.requires_text_review) ? " " + tr("synd.route.projection_notice", { dropped: droppedCount }) : "";
            let inspectLink = null;
            if ((droppedCount > 0 || data.projected_from_mixed || data.requires_text_review) && data.document_id) {
              inspectLink = document.createElement("a");
              inspectLink.className = "tt-btn synd-mini";
              inspectLink.href = personalWorkspaceBase() + "documents";
              inspectLink.textContent = tr("synd.route.inspect_doc");
            }
            showOneStopStatus(tr("synd.onestop.done_contributed", { state: stLbl }) + countsTxt + projTxt, droppedCount > 0 ? "warn" : "ok", inspectLink);
          } else {
            setOneStopStepState({ fetch: "done", extract: "done", contrib: "" });
            showOneStopStatus(tr("synd.onestop.done", { id: data.document_id || "" }), "ok");
          }
          if (window.ClaireSyndicationMediation && typeof window.ClaireSyndicationMediation.load === "function") window.ClaireSyndicationMediation.load();
          await syncLiveThemeDb();
        } catch (err) {
          setOneStopStepState({ fetch: "warn", extract: "", contrib: "" });
          showOneStopStatus(tr("synd.kb.ingest.failed", { error: err && err.message ? err.message : String(err) }), "warn");
        } finally {
          if (submitBtn) submitBtn.disabled = !isApiProviderAvailable();
        }
      });
    }

    const layerConnectForm = document.getElementById("form-layer-connect");
    if (layerConnectForm) {
      layerConnectForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const kindSel = document.getElementById("layer-connect-kind");
        const kbSel = document.getElementById("layer-connect-kb");
        const thSel = document.getElementById("layer-connect-theme");
        const autoChk = document.getElementById("layer-connect-auto");
        const msgEl = document.getElementById("layer-connect-msg");
        const btn = document.getElementById("btn-layer-connect-submit");
        const isKb = !kindSel || kindSel.value === "kb";
        const body = { mode: "active", auto_ground_ingest: autoChk ? Boolean(autoChk.checked) : true };
        if (isKb) {
          if (!kbSel || !kbSel.value) return;
          body.target_kb_number = kbSel.value;
        } else {
          if (!thSel || !thSel.value) return;
          body.target_theme_number = thSel.value;
        }
        if (btn) btn.disabled = true;
        try {
          const resp = await fetch(`/api/v1/kbs/${encodeURIComponent(currentKbApiRef())}/layers`, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok) {
            const errStr = (data && data.error && typeof data.error === "object") ? (data.error.message || data.error.code) : (data.detail || data.error || `HTTP ${resp.status}`);
            if (msgEl) msgEl.textContent = errStr;
            return;
          }
          const dlg = document.getElementById("modal-layer-connect");
          if (dlg && dlg.open) dlg.close();
          ticker(tr("synd.layers.connected_done"));
          await loadReferenceLayers();
        } finally {
          if (btn) btn.disabled = false;
        }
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
        if (cmd === "open-url") { if (doc.url) window.open(doc.url, "_blank", "noopener"); }
        else if (cmd === "show-url") { if (doc.url) window.prompt(tr("synd.kb.url_prompt"), doc.url); }
        else if (cmd === "toggle-unread") { markDocumentSeen(doc); renderAll(); }
        else if (cmd === "toggle-star") togglePinDocument(doc);
        else if (cmd === "dispatch") openDispatchModal(doc.id);
        else if (cmd === "publish") openPublishView(doc.id);
        // MD-3: the Markdown export of a knowledge base document. The response is a file (Content-Disposition: attachment). The path is `address.export_markdown_path` of `GET /document` (`U8`); no address, no export.
        else if (cmd === "export-md") {
          hydrateLiveDocument(doc).then(() => {
            const addr = doc.rawDoc && doc.rawDoc.address;
            if (addr && addr.export_markdown_path) window.location.assign(addr.export_markdown_path);
          });
        }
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
        if (d && Array.isArray(d.extraction_modes)) {
      state.latestExtractionModes = d.extraction_modes.slice();
    }
    if (d && Array.isArray(d.extraction_modes) && window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.setExtractionModes === "function") {
          window.ClaireIngestDialogs.setExtractionModes(d.extraction_modes);
        }
        syncApiDependentControls();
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
      if (!window.ClaireIngestDialogs || !isApiProviderAvailable()) return;
      // Ingest writes only to the personal knowledge base of the account: the form has no knowledge base selector.
      window.ClaireIngestDialogs.openIngestDialog({ effortSpec: latestSyndEffortSpec });
      refreshSyndEffortSpec(true);
    }

    async function submitIngestModal() {
      const payloadEl = document.getElementById("ingin");
      const submitBtn = document.getElementById("btn-submit-ingest");
      const payload = payloadEl ? payloadEl.value.trim() : "";
      const effortChoice = document.querySelector('input[name="ingest-effort"]:checked');
      const extractionMode = window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedExtractionMode === "function" ? window.ClaireIngestDialogs.selectedExtractionMode("ingest-extraction") : "";
      const toClient = extractionMode === "client";
      if (!payload) return;
      if (submitBtn) submitBtn.disabled = true;
      ticker(tr("synd.kb.ingest.sending"));
      try {
        // The queue of the agent client keeps the full source and calls no LLM: effort does not apply.
        const renditions = window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedRenditions === "function" ? window.ClaireIngestDialogs.selectedRenditions() : [];
        const bodyObj = { payload, full_content: true, extraction_mode: extractionMode, renditions, async_renditions: true };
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
          if (hasRendErr && window.ClaireIngestDialogs) {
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
      if (!window.ClaireIngestDialogs || !isApiProviderAvailable()) return;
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
      const effortChoice = document.querySelector('input[name="reingest-effort"]:checked');
      if (!target) return;
      if (submitBtn) submitBtn.disabled = true;
      ticker(tr("ws.reingest.starting"));
      try {
        const bodyObj = { target, full_content: true, untombstone: !!(untombEl && untombEl.checked) };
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
      if (!window.ClaireIngestDialogs || !isApiProviderAvailable()) return;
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
      const renditions = window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.selectedRegenRenditions === "function" ? window.ClaireIngestDialogs.selectedRegenRenditions() : null;
      if (renditions !== null && !renditions.length) {
        window.ClaireIngestDialogs.showMsg("regen-modal-msg", tr("ws.regen.need_rendition"), true);
        return;
      }
      if (isDryRun && resDiv) resDiv.innerHTML = `<p class="synd-note">${esc(tr("ws.regen.analyzing"))}</p>`;
      if (!isDryRun && submitBtn) submitBtn.disabled = true;
      try {
        const bodyObj = { target, component, dry_run: !!isDryRun, refetch: !!(refetchEl && refetchEl.checked) };
        if (renditions !== null) bodyObj.renditions = renditions;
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
      syncApiDependentControls();
      refreshSyndEffortSpec(true);
    }
    document.addEventListener("claire:api-provider-change", syncApiDependentControls);
    bridge.isApiProviderAvailable = isApiProviderAvailable;
    bridge.openIngestModal = openIngestModal;

    document.addEventListener("keydown", (e) => {
      if (e.target.matches("input, textarea, select") || document.querySelector("dialog[open]")) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      // The keys below are for the knowledge base view (stage 2). Stages 1 and 3 have their own views.
      if (document.body.getAttribute("data-stage") !== "ingest") return;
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
    renderBatchBar();
    renderGuardrailBanner();
    renderStreamAndReader();
    if (typeof bridge.onRender === "function") bridge.onRender();
  }

  function selectTheme(themeKey) {
    if (state.publishView) closePublishView({ replace: true });
    const nextKey = String(themeKey);
    const nextTheme = THEMES[nextKey];
    if (nextKey !== String(state.themeId) && nextTheme && nextTheme.isShared) {
      state.oneStopShareEnabled = true;
    }
    state.themeId = nextKey;
    const nextPrefs = loadPrefs(state.themeId);
    Object.keys(prefs).forEach((k) => { delete prefs[k]; });
    Object.assign(prefs, nextPrefs);
    state.layoutMode = prefs.layoutMode === "two-panel" ? "two-panel" : "three-panel";
    state.listStyle = prefs.listStyle;
    state.treeSel = { kind: "virtual", value: "all", label: tr("synd.kb.stream.all") };
    state.checkedIds.clear();
    state.selectedDocId = null;
    syncReadingPrefsOnLoad();
    syncOneStopTargetInfo();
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
    selectPublishedStream() {
      state.pubFilter = "published";
      state.treeSel = { kind: "virtual", value: "published", label: tr("synd.kb.stream.published") };
      renderAll();
    },
    selectAllStream() {
      state.pubFilter = "all";
      state.treeSel = { kind: "virtual", value: "all", label: tr("synd.kb.stream.all") };
      renderAll();
    },
    syncRoutableKbs(list) {
      if (!Array.isArray(list) || !list.length) return;
      if (!state.routableKbs.length) {
        state.routableKbs = list.map((k) => ({ id: k.id, number: String(k.number), label: k.label || String(k.number), knowledge_type: k.knowledge_type === "fictional" ? "fictional" : "real", role: String(k.role || ""), doc_count: Number(k.doc_count || 0) }));
        mergeSharedKbsIntoThemes(state.routableKbs);
        renderTopBar();
        renderTree();
        renderBatchBar();
        renderStreamAndReader();
      }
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
  loadRoutableKbs();
  loadContributionsIndex();
  loadReferenceLayers();
})();
