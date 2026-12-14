/* --- Claire Bible: Unified Silvercord Shell, Pull-Out Local Graph, and the 의견 Tab (silvercord_opinions.js) --- */
(function () {
  "use strict";

  var TYPE_COLORS = {
    Tool: "#1f6feb",
    Framework: "#8957e5",
    Model: "#bf3989",
    Paper: "#bf8700",
    Article: "#1a7f37",
    Repo: "#1b7c83",
    Concept: "#cf222e",
    Person: "#bc4c00",
    Org: "#9a6700",
    Event: "#0969da",
    Place: "#6e8b00",
    CreativeWork: "#a626a4",
    PhysicalObject: "#7d5a3c",
    Note: "#6e7781"
  };

  function readDocData() {
    if (window.dc && typeof window.dc === "object") return window.dc;
    var el = document.getElementById("docdata");
    if (!el) return null;
    try {
      return JSON.parse(el.textContent || "{}");
    } catch (_) {
      return null;
    }
  }

  var dc = readDocData();
  if (!dc || !dc.silvercord || typeof dc.silvercord !== "object") {
    return;
  }

  var sc = dc.silvercord;
  var escFn = typeof window.esc === "function" ? window.esc : function (v) {
    return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  };
  var rtrFn = typeof window.rtr === "function" ? window.rtr : function (k) { return k; };

  // The mark of an entity: 현실, 허구, or 혼합 (a real entity with a fictional statement, rule U5). An entity that is not judged gets no mark.
  function entityWorldviewMark(ent) {
    var kind = ent.mixed ? "mixed" : ent.worldview;
    if (kind !== "real" && kind !== "fictional" && kind !== "mixed") return "";
    return '<span class="sc-wv ' + kind + '" data-worldview="' + kind + '" title="' + escFn(rtrFn("worldview.unit." + kind + "_title")) + '">' + escFn(rtrFn("worldview.unit." + kind)) + "</span>";
  }

  // The mark of a statement (an observation or a relation) that is true only in a fiction. Other statements get no mark.
  function statementFictionMark(worldview) {
    if (worldview !== "fictional") return "";
    return ' <span class="sc-wv-mark" data-worldview-mark="fictional" title="' + escFn(rtrFn("worldview.statement.fictional_title")) + '">' + escFn(rtrFn("worldview.statement.fictional")) + "</span>";
  }

  function statementDisputedMark(disputed) {
    if (!disputed) return "";
    return ' <span class="sc-wv-mark disputed" data-worldview-disputed="1" title="' + escFn(rtrFn("worldview.statement.disputed_title")) + '">' + escFn(rtrFn("worldview.statement.disputed")) + "</span>";
  }

  function worldviewSourceHint(source) {
    if (source !== "human_curated") return "";
    return ' <span class="sc-wv-mark curated" data-worldview-source="human_curated" title="' + escFn(rtrFn("worldview.unit.source_human_curated_title")) + '">' + escFn(rtrFn("worldview.unit.source_human_curated")) + "</span>";
  }

  function worldviewSegHtml(opts) {
    var o = opts || {};
    var kind = o.kind === "proposition" ? "proposition" : "entity";
    var id = String(o.id || "");
    if (!id) return "";
    var current = o.worldview === "real" || o.worldview === "fictional" ? o.worldview : null;
    var label = rtrFn(kind === "proposition" ? "worldview.statement.curate_label" : "worldview.unit.curate_label");
    return ' <span class="sc-wv-seg" role="group" aria-label="' + escFn(label) + '" data-sc-wv-kind="' + escFn(kind) + '" data-sc-wv-id="' + escFn(id) + '">' +
      '<button type="button" class="sc-wv-seg-btn' + (current === "real" ? " is-active" : "") + '" data-sc-wv-set="real" aria-pressed="' + (current === "real" ? "true" : "false") + '">' + escFn(rtrFn("worldview.unit.real")) + "</button>" +
      '<button type="button" class="sc-wv-seg-btn' + (current === "fictional" ? " is-active" : "") + '" data-sc-wv-set="fictional" aria-pressed="' + (current === "fictional" ? "true" : "false") + '">' + escFn(rtrFn("worldview.unit.fictional")) + "</button>" +
      "</span>";
  }

  function ensureScCurationStyles() {
    if (document.getElementById("sc-wv-curation-css") || !document.head) return;
    var st = document.createElement("style");
    st.id = "sc-wv-curation-css";
    st.textContent =
      ".sc-wv-mark.disputed{border:1px solid var(--warn,#9a6700);background:var(--warn-bg,var(--chip-bg));color:var(--warn,#9a6700)}" +
      ".sc-wv-mark.curated{border:1px solid var(--ok,#1a7f37);background:var(--ok-bg,var(--chip-bg));color:var(--ok,#1a7f37)}" +
      ".sc-wv-curation-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px}" +
      ".sc-wv-seg{display:inline-flex;align-items:stretch;border:1px solid var(--border);border-radius:999px;overflow:hidden;background:var(--card-bg);vertical-align:middle}" +
      ".sc-wv-seg-btn{border:0;background:transparent;color:var(--muted);font:inherit;font-size:10.5px;font-weight:600;padding:1px 7px;min-height:20px;cursor:pointer;line-height:1.2}" +
      ".sc-wv-seg-btn+.sc-wv-seg-btn{border-left:1px solid var(--border)}" +
      ".sc-wv-seg-btn:hover:not(:disabled){background:var(--hover);color:var(--fg)}" +
      ".sc-wv-seg-btn.is-active[data-sc-wv-set=real]{background:var(--active);color:var(--accent)}" +
      ".sc-wv-seg-btn.is-active[data-sc-wv-set=fictional]{background:var(--fic-bg);color:var(--fic)}" +
      ".sc-wv-seg-btn:disabled{opacity:.55;cursor:progress}" +
      ".sc-wv-qs-dlg{margin:auto;padding:0;border:1px solid var(--border);border-radius:10px;background:var(--card-bg);color:var(--fg);width:min(520px,calc(100vw - 24px))}" +
      ".sc-wv-qs-head,.sc-wv-qs-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 14px}" +
      ".sc-wv-qs-head{border-bottom:1px solid var(--border)}.sc-wv-qs-foot{border-top:1px solid var(--border);justify-content:flex-end}" +
      ".sc-wv-qs-body{padding:12px 14px}.sc-wv-qs-pre{margin:0;padding:10px;border:1px solid var(--border);border-radius:6px;background:var(--bg);color:var(--fg);font-family:monospace;font-size:12px;white-space:pre-wrap;word-break:break-word;max-height:280px;overflow:auto}" +
      ".sc-wv-live{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}" +
      "@media (forced-colors: active){.sc-wv,.sc-wv-mark,.sc-wv-seg{forced-color-adjust:none;border:1px solid CanvasText;background:Canvas;color:CanvasText}.sc-wv-seg-btn.is-active{background:Highlight;color:HighlightText}}";
    document.head.appendChild(st);
  }

  function announceSc(msg) {
    if (!document.body || !msg) return;
    var el = document.getElementById("sc-wv-live");
    if (!el) {
      el = document.createElement("div");
      el.id = "sc-wv-live";
      el.className = "sc-wv-live";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    el.textContent = msg;
  }

  function iconSvg(name, cls) {
    if (window.ClaireIcons && typeof window.ClaireIcons.svg === "function") {
      return window.ClaireIcons.svg(name, cls);
    }
    return "";
  }

  function applyStoredTheme() {
    var theme = "light";
    try {
      var stored = localStorage.getItem("claireTheme");
      if (stored === "dark" || stored === "light") {
        theme = stored;
      } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
        theme = "dark";
      }
    } catch (_) {}
    document.documentElement.setAttribute("data-theme", theme);
    return theme;
  }

  function syncThemeButton(theme) {
    var btn = document.getElementById("sc-theme-btn");
    if (!btn) return;
    btn.innerHTML = iconSvg(theme === "dark" ? "sun" : "moon");
    btn.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
  }

  function toggleTheme() {
    var cur = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    var next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("claireTheme", next); } catch (_) {}
    syncThemeButton(next);
  }

  var initialTheme = applyStoredTheme();
  document.documentElement.classList.add("sc-enabled");
  if (document.body) document.body.classList.add("sc-enabled");

  var scBar = document.getElementById("sc-bar");
  var scBottomBar = document.getElementById("sc-bottom-bar");
  var scKbBadge = document.getElementById("sc-kb-badge");
  var scWsLink = document.getElementById("sc-ws-link");
  var scThemeBtn = document.getElementById("sc-theme-btn");
  var scGraphToggleTop = document.getElementById("sc-graph-toggle-top");
  var scGraphToggleBot = document.getElementById("sc-graph-toggle-bot");
  var scGraphCountTop = document.getElementById("sc-graph-count-top");
  var scGraphCountBot = document.getElementById("sc-graph-count-bot");
  var scMainCol = document.getElementById("sc-main-col");
  var panelDoc = document.getElementById("sc-panel-doc");
  var panelOpinions = document.getElementById("sc-panel-opinions");
  var opinionsInner = document.getElementById("sc-opinions-inner");
  var desktopAside = document.getElementById("sc-desktop-aside");
  var mobileDialog = document.getElementById("sc-mobile-dialog");
  var srail = document.getElementById("srail");

  if (!scBar || !panelDoc || !panelOpinions || !desktopAside || !mobileDialog) {
    return;
  }

  scBar.hidden = false;
  if (scBottomBar) scBottomBar.hidden = false;
  desktopAside.hidden = false;

  var token = String(sc.token || "");
  var kbLabel = String(sc.kb_label || "").trim();
  var kbPublic = Boolean(sc.kb_public);
  var canWorkspace = Boolean(sc.can_open_workspace && sc.workspace_url);
  var workspaceUrl = String(sc.workspace_url || "");
  var graphUrl = String(sc.graph_url || (token ? ("/silvercord/" + encodeURIComponent(token) + "/graph") : ""));
  var initialEntityCount = Number(sc.entity_count || 0);

  if (scKbBadge) {
    scKbBadge.textContent = kbLabel || rtrFn("share.sc.link_only_badge");
  }
  if (scWsLink) {
    if (canWorkspace) {
      scWsLink.setAttribute("href", workspaceUrl);
      scWsLink.hidden = false;
    } else {
      scWsLink.hidden = true;
    }
  }
  if (scGraphCountTop) scGraphCountTop.textContent = String(initialEntityCount);
  if (scGraphCountBot) scGraphCountBot.textContent = String(initialEntityCount);
  syncThemeButton(initialTheme);
  if (scThemeBtn) {
    scThemeBtn.addEventListener("click", toggleTheme);
  }

  var state = {
    activeTab: "doc",
    savedDocScrollY: 0,
    graphOpen: false,
    graphSubtab: "graph",
    selectedEntityId: null,
    graphData: null,
    graphLoading: false,
    graphError: false
  };

  var mqDesktopChrome = window.matchMedia ? window.matchMedia("(min-width: 820px)") : null;
  var mqDesktopGraph = window.matchMedia ? window.matchMedia("(min-width: 1100px)") : null;

  function isDesktopChrome() {
    return mqDesktopChrome ? mqDesktopChrome.matches : window.innerWidth >= 820;
  }

  function isDesktopGraph() {
    return mqDesktopGraph ? mqDesktopGraph.matches : window.innerWidth >= 1100;
  }

  function currentHost() {
    return isDesktopGraph() ? desktopAside : mobileDialog;
  }

  function syncPanelLabels() {
    var desktop = isDesktopChrome();
    panelDoc.setAttribute("aria-labelledby", desktop ? "tab-doc-top" : "tab-doc-bot");
    panelOpinions.setAttribute("aria-labelledby", desktop ? "tab-op-top" : "tab-op-bot");
    if (scGraphToggleTop) {
      scGraphToggleTop.setAttribute("aria-controls", isDesktopGraph() ? "sc-desktop-aside" : "sc-mobile-dialog");
    }
  }

  // The 의견 tab (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 D). A document of a private knowledge base is not published: the tab keeps the notice that it is not federated and asks nothing (rule D6). Else the tab asks for its JSON when the reader opens it the first time (rule D7).
  var opinionsTab = null;
  function renderOpinionsPrivate() {
    if (!opinionsInner) return;
    opinionsInner.innerHTML = '<div id="op-private-content" class="op-private-box">' +
      "<strong>" + iconSvg("lock") + " " + escFn(rtrFn("share.sc.op_private_title")) + "</strong>" +
      "<span>" + escFn(rtrFn("share.sc.op_private_desc")) + "</span>" +
      "</div>";
  }
  function openOpinions() {
    if (opinionsTab) opinionsTab.open();
  }
  if (opinionsInner && kbPublic && sc.opinions_url && window.ClaireSilvercordOpinions) {
    // The rendition script of the page (share.html) can show a rendition of another server before this script runs: it keeps the address of the opinions of the shown rendition in data-opinions-url.
    opinionsTab = window.ClaireSilvercordOpinions.create({ root: opinionsInner, url: String(document.documentElement.dataset.opinionsUrl || sc.opinions_url), rtr: rtrFn, live: document.getElementById("sc-live") });
    document.addEventListener("claire:opinions-source", function (event) {
      if (event.detail && event.detail.url) opinionsTab.setUrl(String(event.detail.url));
    });
  }

  /* --- Translation of the document (translation.js, FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4) --- */
  // dc.translation names the published object of the page and its content language; the server gives it only to a reader with an account. The control is below the metadata of the document (share.html). While the translation shows, the title has the translated name and the body area has the translated body. The translated body goes through the render path of the original body (ClaireDocView.renderBodyHtml and enhanceDocumentBody).
  var trSource = dc.translation && typeof dc.translation === "object" && dc.translation.object ? dc.translation : null;
  var trHost = document.getElementById("sc-translate");
  var trHub = window.ClaireSilvercordOpinions ? window.ClaireSilvercordOpinions.translation : null;
  var trDocView = window.ClaireDocView;
  if (trSource && trHost && trHub && trDocView) {
    var trObject = String(trSource.object);
    var trLanguage = trSource.language ? String(trSource.language) : null;
    var trTitle = document.getElementById("sc-doc-title-text");
    var trOriginalTitle = trTitle ? trTitle.textContent : "";
    var trApi = null;
    // The fields of the translation that the body area shows now, or null for the original body.
    var trShown = null;

    // True while the body area shows a rendition of another server (a sandbox frame): the object of the page is not the text on the screen.
    var trRemoteShown = function () {
      var select = document.getElementById("sc-rendition-select");
      return Boolean(select && String(select.value || "").indexOf("remote:") === 0);
    };

    var trRenderBody = function (fields) {
      var bodyEl = document.getElementById("sc-rendition-body");
      if (!bodyEl) return;
      var data = fields && fields.content_html ? Object.assign({}, dc, { detail_html: fields.content_html, content_language: fields.target_language }) : dc;
      bodyEl.innerHTML = trDocView.renderBodyHtml(data, { t: rtrFn });
      trDocView.enhanceDocumentBody(bodyEl, { t: rtrFn });
      if (typeof window.reapplySilvercordEntityMarks === "function") window.reapplySilvercordEntityMarks();
      if (typeof window.updateSharedRail === "function") window.updateSharedRail();
    };

    // The abstract card of the page with the translated summary, or with the original one. The card escapes its text (renderAbstractHtml).
    var trAbstractShown = null;
    var trRenderAbstract = function (fields) {
      var summary = fields && fields.summary ? String(fields.summary) : null;
      var card = document.querySelector("section.doc-abstract-card");
      if (!card || !dc.summary || summary === trAbstractShown) return;
      var holder = document.createElement("div");
      holder.innerHTML = trDocView.renderAbstractHtml(summary ? Object.assign({}, dc, { summary: summary }) : dc, { t: rtrFn });
      var next = holder.firstElementChild;
      if (!next) return;
      if (summary && fields.target_language) next.setAttribute("lang", String(fields.target_language));
      card.replaceWith(next);
      trAbstractShown = summary;
      if (typeof window.updateSharedRail === "function") window.updateSharedRail();
    };

    // bodyReplaced: the rendition bar put a body into the body area (the original body of the page, or the frame of another server).
    var trSync = function (bodyReplaced) {
      if (!trApi) return;
      if (bodyReplaced) trShown = null;
      var remote = trRemoteShown();
      var fields = remote ? null : trApi.fieldsFor(trObject, "body");
      if (!remote && fields !== trShown) {
        trRenderBody(fields);
        trShown = fields;
      }
      trRenderAbstract(fields);
      if (trTitle) {
        trTitle.textContent = fields && fields.name ? String(fields.name) : trOriginalTitle;
        if (fields && fields.name && fields.target_language) trTitle.setAttribute("lang", String(fields.target_language));
        else trTitle.removeAttribute("lang");
      }
      trHub.show(trHost, remote ? "" : trApi.controlHtml({ object: trObject, part: "body", language: trLanguage }));
      trApi.observe(trHost);
    };

    // share.html calls this function after each change of the body area by the rendition bar.
    window.syncSilvercordTranslation = function () { trSync(true); };
    trHub.connect(function (object, part) {
      if (object === trObject && part === "body") trSync(false);
    }).then(function (api) {
      trApi = api;
      trSync(false);
    });
  }

  function syncRailVisibility() {
    if (!srail) return;
    var hide = state.activeTab !== "doc" || mobileDialog.open;
    srail.hidden = hide;
    if (!hide && typeof window.updateSharedRail === "function") {
      window.updateSharedRail();
    }
  }

  function switchTab(nextTab, focusTab, opts) {
    var preserveScroll = !opts || opts.preserveScroll !== false;
    if (state.activeTab === "doc" && nextTab === "opinions") {
      state.savedDocScrollY = window.scrollY || window.pageYOffset || 0;
    }
    state.activeTab = nextTab;

    var showDoc = nextTab === "doc";
    if (showDoc) {
      panelDoc.removeAttribute("hidden");
      panelOpinions.setAttribute("hidden", "until-found");
      document.body.classList.remove("sc-opinions-active");
    } else {
      panelDoc.setAttribute("hidden", "until-found");
      panelOpinions.removeAttribute("hidden");
      document.body.classList.add("sc-opinions-active");
      openOpinions();
    }

    document.querySelectorAll(".sc-tab[data-tab]").forEach(function (btn) {
      var sel = btn.dataset.tab === nextTab;
      btn.setAttribute("aria-selected", sel ? "true" : "false");
      btn.toggleAttribute("focusgroupstart", sel);
      if (focusTab && sel && btn.offsetParent !== null) {
        btn.focus();
      }
    });

    if (preserveScroll) {
      if (showDoc) {
        window.scrollTo({ top: state.savedDocScrollY, behavior: "instant" });
      } else {
        window.scrollTo({ top: 0, behavior: "instant" });
      }
    }
    syncRailVisibility();
  }

  function syncGraphToggleState(expanded) {
    var val = expanded ? "true" : "false";
    if (scGraphToggleTop) scGraphToggleTop.setAttribute("aria-expanded", val);
    if (scGraphToggleBot) scGraphToggleBot.setAttribute("aria-expanded", val);
  }

  // The worldview of a unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 16): "real", "fictional", or null (not judged).
  function worldviewOf(value) {
    return value === "real" || value === "fictional" ? value : null;
  }

  function normalizeGraphPayload(raw) {
    var data = raw && typeof raw === "object" ? raw : {};
    var scope = data.scope === "link_only" ? "link_only" : "full";
    var rawEdges = Array.isArray(data.edges) ? data.edges : [];
    var edges = rawEdges.map(function (e) {
      var isProv = Boolean(e && (e.provisional || e.dashes));
      return {
        from: String((e && e.from) || ""),
        to: String((e && e.to) || ""),
        rel: String((e && (e.rel || e.label)) || ""),
        provisional: isProv,
        dashes: isProv,
        worldview: worldviewOf(e && e.worldview),
        proposition_id: e && e.proposition_id ? String(e.proposition_id) : null,
        worldview_source: e && e.worldview_source ? String(e.worldview_source) : null,
        worldview_disputed: Boolean(e && e.worldview_disputed)
      };
    });

    function normNode(n) {
      var obs = Array.isArray(n && n.observations) ? n.observations : (Array.isArray(n && n.obs) ? n.obs : []);
      var aliases = Array.isArray(n && n.aliases) ? n.aliases : [];
      var otherDocs = Array.isArray(n && n.other_docs) ? n.other_docs : [];
      var r1Conn = Array.isArray(n && n.connectedR1) ? n.connectedR1 : [];
      var obsWorldviews = Array.isArray(n && n.observation_worldviews) ? n.observation_worldviews : [];
      var obsPropIds = Array.isArray(n && n.observation_proposition_ids) ? n.observation_proposition_ids : [];
      var obsWvSources = Array.isArray(n && n.observation_worldview_sources) ? n.observation_worldview_sources : [];
      var obsWvDisputed = Array.isArray(n && n.observation_worldview_disputed) ? n.observation_worldview_disputed : [];
      return {
        id: String((n && n.id) || ""),
        label: String((n && (n.label || n.name)) || (n && n.id) || ""),
        name: String((n && (n.name || n.label)) || (n && n.id) || ""),
        group: String((n && (n.group || n.type)) || "Concept"),
        degree: n && n.degree != null ? Number(n.degree) : null,
        aliases: aliases.map(String),
        observations: obs.map(String),
        observation_worldviews: obs.map(function (_, i) { return worldviewOf(obsWorldviews[i]); }),
        observation_proposition_ids: obs.map(function (_, i) { return obsPropIds[i] ? String(obsPropIds[i]) : null; }),
        observation_worldview_sources: obs.map(function (_, i) { return obsWvSources[i] ? String(obsWvSources[i]) : null; }),
        observation_worldview_disputed: obs.map(function (_, i) { return Boolean(obsWvDisputed[i]); }),
        worldview: worldviewOf(n && n.worldview),
        worldview_source: n && n.worldview_source ? String(n.worldview_source) : null,
        mixed: Boolean(n && n.mixed),
        wikidata_qid: n && n.wikidata_qid ? String(n.wikidata_qid) : null,
        entity_path: n && n.entity_path ? String(n.entity_path) : null,
        other_docs: otherDocs,
        hidden_other_docs_count: Number((n && n.hidden_other_docs_count) || 0),
        connectedR1: r1Conn
      };
    }

    var r1 = (Array.isArray(data.ring1) ? data.ring1 : []).map(normNode);
    var r1Ids = new Set(r1.map(function (n) { return n.id; }));
    var r2 = (Array.isArray(data.ring2) ? data.ring2 : []).map(function (rawN) {
      var n = normNode(rawN);
      if (!n.connectedR1.length) {
        var conn = [];
        edges.forEach(function (e) {
          if (e.from === n.id && r1Ids.has(e.to)) conn.push(e.to);
          else if (e.to === n.id && r1Ids.has(e.from)) conn.push(e.from);
        });
        n.connectedR1 = conn;
      }
      return n;
    });

    return {
      scope: scope,
      document: data.document || {},
      ring1: r1,
      ring2: r2,
      edges: edges,
      unshown_r1: Number(data.unshown_r1 || 0),
      unshown_r2: Number(data.unshown_r2 || 0),
      shared_docs: Array.isArray(data.shared_docs) ? data.shared_docs : [],
      hidden_shared_docs_count: Number(data.hidden_shared_docs_count || 0),
      can_edit_worldview: Boolean(data.can_edit_worldview),
      kb_number: data.kb_number ? String(data.kb_number) : null
    };
  }

  function findEntity(id) {
    if (!state.graphData || !id) return null;
    var all = state.graphData.ring1.concat(state.graphData.ring2);
    for (var i = 0; i < all.length; i++) {
      if (all[i].id === id) return all[i];
    }
    return null;
  }

  /* --- CSS Custom Highlight API for Document Body Entity Marks (delegated to ClaireDocView) --- */
  var entityMarksCtrl = (window.ClaireDocView && typeof window.ClaireDocView.createEntityMarksController === "function")
    ? window.ClaireDocView.createEntityMarksController({
        t: rtrFn,
        hoverTarget: panelDoc,
        getLegendEl: function () { return document.getElementById("sc-mark-legend"); },
        onHoverEntity: function (entityId) { setUnifiedHover(entityId); },
        onClearHover: function () { clearUnifiedHover(); },
        onClickEntity: function (entityId) {
          state.selectedEntityId = entityId;
          openGraphPanel();
        }
      })
    : null;

  function setMarkHover(entityId) {
    if (entityMarksCtrl) entityMarksCtrl.setHover(entityId);
  }

  function clearMarkHover() {
    if (entityMarksCtrl) entityMarksCtrl.clearHover();
  }

  window.setReaderEntityMarkHover = setMarkHover;
  window.clearReaderEntityMarkHover = clearMarkHover;

  function setUnifiedHover(entityId) {
    if (!entityId) return;
    var host = currentHost();
    if (window.ClaireLocalGraph && typeof window.ClaireLocalGraph.setEntityHoverHighlight === "function") {
      window.ClaireLocalGraph.setEntityHoverHighlight(entityId, host);
    } else {
      document.querySelectorAll(".ctx-local-graph").forEach(function (el) { el.classList.add("has-hover"); });
      document.querySelectorAll('.ctx-lg-node[data-entity-id="' + entityId + '"]').forEach(function (el) { el.classList.add("hover-active"); });
      document.querySelectorAll('.ctx-lg-edge[data-from="' + entityId + '"], .ctx-lg-edge[data-to="' + entityId + '"]').forEach(function (el) { el.classList.add("hover-active"); });
      document.querySelectorAll('.ctx-lg-doc-edge[data-entity-id="' + entityId + '"]').forEach(function (el) { el.classList.add("hover-active"); });
      document.querySelectorAll('.sc-gp-row[data-entity-id="' + entityId + '"]').forEach(function (el) { el.classList.add("hover-active"); });
      setMarkHover(entityId);
    }
  }

  function clearUnifiedHover() {
    var host = currentHost();
    if (window.ClaireLocalGraph && typeof window.ClaireLocalGraph.clearEntityHoverHighlight === "function") {
      window.ClaireLocalGraph.clearEntityHoverHighlight(host);
    } else {
      document.querySelectorAll(".ctx-local-graph").forEach(function (el) { el.classList.remove("has-hover"); });
      document.querySelectorAll(".ctx-lg-node.hover-active, .ctx-lg-edge.hover-active, .ctx-lg-doc-edge.hover-active, .sc-gp-row.hover-active").forEach(function (el) { el.classList.remove("hover-active"); });
      clearMarkHover();
    }
  }

  function applySilvercordEntityMarks(data) {
    if (!entityMarksCtrl) return;
    var wrap = document.getElementById("wrap");
    if (!wrap) return;
    entityMarksCtrl.apply(wrap, data && data.ring1);
  }

  window.reapplySilvercordEntityMarks = function () {
    if (state.graphData) applySilvercordEntityMarks(state.graphData);
  };

  /* --- Fallback Radial SVG Renderer (when local_graph.js is not yet merged) --- */
  function buildLocalGraphFallbackHtml(opts) {
    var r1 = (opts.r1 || []).slice(0, 24);
    var r2 = (opts.r2 || []).slice(0, 12);
    var edges = opts.edges || [];
    var pos = {};

    r1.forEach(function (n, i) {
      var angle = -Math.PI / 2 + (i * 2 * Math.PI / Math.max(r1.length, 1));
      pos[n.id] = { x: Math.round(Math.cos(angle) * 78 * 10) / 10, y: Math.round(Math.sin(angle) * 78 * 10) / 10, angle: angle };
    });

    r2.forEach(function (cand, idx) {
      var sinSum = 0;
      var cosSum = 0;
      var count = 0;
      (cand.connectedR1 || []).forEach(function (rid) {
        if (pos[rid]) {
          sinSum += Math.sin(pos[rid].angle);
          cosSum += Math.cos(pos[rid].angle);
          count += 1;
        }
      });
      var targetAngle = count > 0 ? Math.atan2(sinSum, cosSum) : (-Math.PI / 2 + idx * 2 * Math.PI / Math.max(r2.length, 1));
      cand._targetAngle = targetAngle;
    });
    var sortedR2 = r2.slice().sort(function (a, b) { return a._targetAngle - b._targetAngle; });
    sortedR2.forEach(function (cand, idx) {
      var angle = sortedR2.length <= 4 ? cand._targetAngle : (-Math.PI / 2 + (idx * 2 * Math.PI / sortedR2.length));
      pos[cand.id] = { x: Math.round(Math.cos(angle) * 148 * 10) / 10, y: Math.round(Math.sin(angle) * 148 * 10) / 10, angle: angle };
    });

    var linesHtml = "";
    r1.forEach(function (n) {
      var p = pos[n.id];
      linesHtml += '<line class="ctx-lg-doc-edge" data-entity-id="' + escFn(n.id) + '" x1="0" y1="0" x2="' + p.x + '" y2="' + p.y + '" />';
    });
    edges.forEach(function (e) {
      var p1 = pos[e.from];
      var p2 = pos[e.to];
      if (!p1 || !p2) return;
      var prov = Boolean(e.provisional || e.dashes);
      linesHtml += '<line class="ctx-lg-edge' + (prov ? ' provisional" stroke-dasharray="3 3' : "") + '" data-from="' + escFn(e.from) + '" data-to="' + escFn(e.to) + '" x1="' + p1.x + '" y1="' + p1.y + '" x2="' + p2.x + '" y2="' + p2.y + '" />';
    });

    var docTitle = opts.docTitle || rtrFn("share.sc.center_doc_aria");
    var nodesHtml = '<g class="ctx-lg-center" role="img" aria-label="' + escFn(docTitle) + '"><circle cx="0" cy="0" r="14" /><path d="M4 2.5h5l3 3v8H4zM9 2.5v3h3M6 8.5h4M6 11h4" transform="translate(-8,-8)" fill="none" stroke="var(--fg)" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/></g>';

    function renderNode(n, isR1) {
      var p = pos[n.id];
      if (!p) return "";
      var color = TYPE_COLORS[n.group] || "#8b949e";
      var label = n.label || n.name || n.id;
      var trunc = label.length > 10 ? (label.slice(0, 9) + "…") : label;
      var anchor = p.x >= 0 ? "start" : "end";
      var tx = p.x >= 0 ? (p.x + 8) : (p.x - 8);
      var ty = p.y + 3;
      var r = isR1 ? 6 : 4.5;
      return '<g class="ctx-lg-node ' + (isR1 ? "ring-1" : "ring-2") + '" role="button" tabindex="0" aria-label="' + escFn(label) + '" data-entity-id="' + escFn(n.id) + '">' +
        '<circle cx="' + p.x + '" cy="' + p.y + '" r="14" fill="none" pointer-events="all" />' +
        '<circle cx="' + p.x + '" cy="' + p.y + '" r="' + r + '" fill="' + escFn(color) + '" stroke="var(--bg)" stroke-width="1.2" />' +
        '<text x="' + tx + '" y="' + ty + '" text-anchor="' + anchor + '">' + escFn(trunc) + "</text></g>";
    }

    r1.forEach(function (n) { nodesHtml += renderNode(n, true); });
    sortedR2.forEach(function (n) { nodesHtml += renderNode(n, false); });

    var html = '<svg class="ctx-local-graph" viewBox="-160 -160 320 320" role="region" aria-label="' + escFn(opts.ariaLabel || rtrFn("share.sc.local_graph_aria")) + '">' + linesHtml + nodesHtml + "</svg>";
    if (opts.unshownCount > 0 && opts.unshownText) {
      html += '<p class="ctx-local-graph-unshown">' + escFn(opts.unshownText) + "</p>";
    }
    return html;
  }

  function renderLocalGraphSvgHtml(data) {
    var unshownCount = (data.unshown_r1 || 0) + (data.unshown_r2 || 0);
    var opts = {
      docTitle: (data.document && data.document.title) || dc.title || rtrFn("share.sc.center_doc_aria"),
      r1: data.ring1,
      r2: data.ring2,
      edges: data.edges,
      unshownCount: unshownCount,
      ariaLabel: rtrFn("share.sc.local_graph_aria"),
      unshownText: unshownCount > 0 ? rtrFn("share.sc.graph_unshown", { count: unshownCount }) : "",
      interactiveAttrs: false
    };
    if (window.ClaireLocalGraph && typeof window.ClaireLocalGraph.renderSvg === "function") {
      return window.ClaireLocalGraph.renderSvg(opts);
    }
    return buildLocalGraphFallbackHtml(opts);
  }

  function renderPanelBody() {
    var host = currentHost();
    var body = host.querySelector("#gp-body");
    var scopeNote = host.querySelector("#gp-scope-note");
    if (!body) return;

    var data = state.graphData;
    var isLinkOnly = data ? data.scope === "link_only" : Boolean(sc.link_only);
    var r1Count = data ? data.ring1.length : initialEntityCount;
    var r2Count = data ? data.ring2.length : 0;

    if (scopeNote) {
      if (isLinkOnly) {
        scopeNote.innerHTML = iconSvg("lock") + "<span>" + escFn(rtrFn("share.sc.scope_link_only")) + "</span>";
      } else {
        scopeNote.innerHTML = iconSvg("globe") + "<span>" + escFn(rtrFn("share.sc.scope_full", { r1: r1Count, r2: r2Count })) + "</span>";
      }
    }

    host.querySelectorAll(".gp-subtab").forEach(function (btn) {
      if (btn.dataset.gsub === "entities") {
        btn.textContent = rtrFn("share.sc.subtab_entities", { count: r1Count });
      }
      var sel = btn.dataset.gsub === state.graphSubtab && !state.selectedEntityId;
      btn.setAttribute("aria-selected", sel ? "true" : "false");
    });

    if (state.graphLoading) {
      body.innerHTML = '<div class="gp-state-box"><span>' + escFn(rtrFn("share.sc.graph_loading")) + "</span></div>";
      return;
    }

    if (state.graphError) {
      body.innerHTML = '<div class="gp-state-box"><span>' + escFn(rtrFn("share.sc.graph_error")) + '</span><button type="button" class="sc-btn" id="gp-retry-btn">' + escFn(rtrFn("share.sc.graph_retry")) + "</button></div>";
      var retryBtn = body.querySelector("#gp-retry-btn");
      if (retryBtn) {
        retryBtn.addEventListener("click", function () { fetchGraphData(true); });
      }
      return;
    }

    if (!data) {
      body.innerHTML = '<div class="gp-state-box"><span>' + escFn(rtrFn("share.sc.graph_loading")) + "</span></div>";
      return;
    }

    if (state.selectedEntityId) {
      var ent = findEntity(state.selectedEntityId);
      if (!ent) {
        state.selectedEntityId = null;
        renderPanelBody();
        return;
      }
      ensureScCurationStyles();
      var canEditWv = Boolean(data.can_edit_worldview && data.kb_number && !isLinkOnly);
      var rels = data.edges.filter(function (e) { return e.from === ent.id || e.to === ent.id; });
      var color = TYPE_COLORS[ent.group] || "#8b949e";
      var detailHtml = '<button type="button" class="gp-back-btn" id="gp-back-btn">' + escFn(rtrFn("share.sc.back_to_graph")) + "</button>";
      detailHtml += '<div class="gp-detail-card">';
      detailHtml += '<h3><span class="gp-dot" style="background:' + escFn(color) + '"></span>' + escFn(ent.label) + ' <span class="chip-pill">' + escFn(ent.group) + "</span>" + entityWorldviewMark(ent) + worldviewSourceHint(ent.worldview_source) + "</h3>";
      if (canEditWv || (ent.worldview === "real" && ent.wikidata_qid && data.kb_number)) {
        detailHtml += '<div class="sc-wv-curation-row">';
        if (canEditWv) detailHtml += worldviewSegHtml({ kind: "entity", id: ent.id, worldview: ent.worldview });
        if (ent.worldview === "real" && ent.wikidata_qid && data.kb_number) {
          detailHtml += '<button type="button" class="sc-btn" data-sc-wikidata-export="' + escFn(ent.id) + '" title="' + escFn(rtrFn("worldview.unit.wikidata_export_title")) + '">' + escFn(rtrFn("worldview.unit.wikidata_export")) + "</button>";
        }
        detailHtml += "</div>";
      }
      detailHtml += '<div class="gp-detail-id">' + escFn(rtrFn("share.sc.entity_id_label")) + ": <code>" + escFn(ent.id) + "</code></div>";

      if (ent.aliases && ent.aliases.length) {
        detailHtml += '<div><div class="gp-detail-sec">' + escFn(rtrFn("share.sc.entity_aliases")) + '</div><div class="gp-detail-chips">' + ent.aliases.map(function (a) { return '<span class="chip-pill">' + escFn(a) + "</span>"; }).join("") + "</div></div>";
      }
      if (ent.observations && ent.observations.length) {
        detailHtml += '<div><div class="gp-detail-sec">' + escFn(rtrFn("share.sc.entity_observations")) + '</div><ul class="gp-detail-list">' + ent.observations.map(function (o, i) {
          var propId = ent.observation_proposition_ids ? ent.observation_proposition_ids[i] : null;
          var obsSrc = ent.observation_worldview_sources ? ent.observation_worldview_sources[i] : null;
          var obsDisp = ent.observation_worldview_disputed ? ent.observation_worldview_disputed[i] : false;
          var seg = (canEditWv && propId) ? worldviewSegHtml({ kind: "proposition", id: propId, worldview: ent.observation_worldviews[i] }) : "";
          return "<li>" + escFn(o) + statementFictionMark(ent.observation_worldviews[i]) + statementDisputedMark(obsDisp) + worldviewSourceHint(obsSrc) + seg + "</li>";
        }).join("") + "</ul></div>";
      }

      detailHtml += '<div><div class="gp-detail-sec">' + escFn(rtrFn("share.sc.entity_relations", { count: rels.length })) + '</div><ul class="gp-detail-list">';
      rels.forEach(function (r) {
        var otherId = r.from === ent.id ? r.to : r.from;
        var other = findEntity(otherId);
        var arrow = r.from === ent.id ? "→" : "←";
        var relText = arrow + " " + r.rel + (r.provisional ? (" " + rtrFn("share.sc.rel_provisional")) : "");
        var otherLabel = other ? other.label : otherId;
        var targetHtml = other ? ('<button type="button" class="gp-rel-jump" data-jump-entity="' + escFn(other.id) + '">' + escFn(otherLabel) + "</button>") : escFn(otherLabel);
        var relSeg = (canEditWv && r.proposition_id) ? worldviewSegHtml({ kind: "proposition", id: r.proposition_id, worldview: r.worldview }) : "";
        detailHtml += "<li><code>" + escFn(relText) + "</code> " + targetHtml + statementFictionMark(r.worldview) + statementDisputedMark(r.worldview_disputed) + worldviewSourceHint(r.worldview_source) + relSeg + "</li>";
      });
      detailHtml += "</ul></div>";

      if (isLinkOnly) {
        if (ent.hidden_other_docs_count > 0) {
          detailHtml += '<div class="gp-detail-note">' + escFn(rtrFn("share.sc.entity_other_docs_blocked", { count: ent.hidden_other_docs_count })) + "</div>";
        }
      } else if (ent.other_docs && ent.other_docs.length) {
        detailHtml += '<div><div class="gp-detail-sec">' + escFn(rtrFn("share.sc.entity_other_docs")) + '</div><ul class="gp-detail-list">';
        ent.other_docs.forEach(function (d) {
          if (d && d.path) {
            detailHtml += '<li><a href="' + escFn(d.path) + '">' + escFn(d.title || d.path) + "</a></li>";
          } else if (d && d.title) {
            detailHtml += "<li>" + escFn(d.title) + "</li>";
          }
        });
        detailHtml += "</ul></div>";
      }

      if (ent.entity_path) {
        detailHtml += '<div><a class="sc-btn" href="' + escFn(ent.entity_path) + '">' + escFn(rtrFn("share.sc.entity_open_page")) + "</a></div>";
      } else if (isLinkOnly) {
        detailHtml += '<div class="gp-detail-note">' + escFn(rtrFn("share.sc.entity_private_note")) + "</div>";
      }

      detailHtml += "</div>";
      body.innerHTML = detailHtml;

      var backBtn = body.querySelector("#gp-back-btn");
      if (backBtn) {
        backBtn.addEventListener("click", function () {
          state.selectedEntityId = null;
          renderPanelBody();
        });
      }
      body.querySelectorAll("[data-jump-entity]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          state.selectedEntityId = btn.dataset.jumpEntity;
          renderPanelBody();
        });
      });
      body.querySelectorAll("[data-sc-wv-set]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var grp = btn.closest("[data-sc-wv-id]");
          if (!grp || !data.kb_number) return;
          var kind = grp.getAttribute("data-sc-wv-kind");
          var targetId = grp.getAttribute("data-sc-wv-id");
          var nextWv = btn.getAttribute("data-sc-wv-set");
          grp.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
          var segment = kind === "proposition" ? "propositions" : "entities";
          fetch("/api/v1/kbs/" + encodeURIComponent(data.kb_number) + "/" + segment + "/" + encodeURIComponent(targetId) + "/worldview", {
            method: "PATCH",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ worldview: nextWv })
          }).then(function (resp) {
            return resp.json().catch(function () { return null; }).then(function (resData) {
              if (!resp.ok) {
                var errMsg = (resData && resData.error && resData.error.message) || ("HTTP " + resp.status);
                announceSc(rtrFn("worldview.unit.curate_error", { error: errMsg }));
                grp.querySelectorAll("button").forEach(function (b) { b.disabled = false; });
                return;
              }
              var wvLabel = rtrFn("worldview.unit." + nextWv);
              announceSc(kind === "proposition" ? rtrFn("worldview.statement.curate_saved", { worldview: wvLabel }) : rtrFn("worldview.unit.curate_saved", { name: ent.label, worldview: wvLabel }));
              fetchGraphData(true);
            });
          }).catch(function () {
            grp.querySelectorAll("button").forEach(function (b) { b.disabled = false; });
          });
        });
      });
      body.querySelectorAll("[data-sc-wikidata-export]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          if (!data.kb_number) return;
          var eid = btn.getAttribute("data-sc-wikidata-export");
          fetch("/api/v1/kbs/" + encodeURIComponent(data.kb_number) + "/entities/" + encodeURIComponent(eid) + "/wikidata-export", {
            credentials: "same-origin",
            headers: { Accept: "application/json" }
          }).then(function (resp) { return resp.json().catch(function () { return null; }).then(function (d) { return { ok: resp.ok, data: d }; }); })
            .then(function (res) {
              if (!res.ok || !res.data) return;
              var dlg = document.createElement("dialog");
              dlg.className = "sc-wv-qs-dlg";
              var head = document.createElement("div");
              head.className = "sc-wv-qs-head";
              var titleEl = document.createElement("strong");
              titleEl.textContent = rtrFn("worldview.unit.wikidata_export_heading", { qid: res.data.qid || "" });
              head.appendChild(titleEl);
              var bdy = document.createElement("div");
              bdy.className = "sc-wv-qs-body";
              var qsText = res.data.quickstatements || "";
              if (qsText) {
                var pre = document.createElement("pre");
                pre.className = "sc-wv-qs-pre";
                pre.textContent = qsText;
                bdy.appendChild(pre);
              } else {
                var p = document.createElement("p");
                p.textContent = rtrFn("worldview.unit.wikidata_export_empty");
                bdy.appendChild(p);
              }
              var foot = document.createElement("div");
              foot.className = "sc-wv-qs-foot";
              if (qsText && navigator.clipboard) {
                var cp = document.createElement("button");
                cp.type = "button";
                cp.className = "sc-btn";
                cp.textContent = rtrFn("worldview.unit.wikidata_export_copy");
                cp.addEventListener("click", function () {
                  navigator.clipboard.writeText(qsText).then(function () { announceSc(rtrFn("worldview.unit.wikidata_export_copied")); }).catch(function () {});
                });
                foot.appendChild(cp);
              }
              var cl = document.createElement("button");
              cl.type = "button";
              cl.className = "sc-btn";
              cl.textContent = rtrFn("worldview.unit.wikidata_export_close");
              cl.addEventListener("click", function () { dlg.close(); });
              foot.appendChild(cl);
              dlg.appendChild(head);
              dlg.appendChild(bdy);
              dlg.appendChild(foot);
              dlg.addEventListener("close", function () { dlg.remove(); });
              document.body.appendChild(dlg);
              dlg.showModal();
            });
        });
      });
      return;
    }

    if (state.graphSubtab === "entities") {
      var listHtml = '<div class="gp-sec-title"><span>' + escFn(rtrFn("share.sc.entities_section", { count: data.ring1.length })) + "</span></div>";
      if (!data.ring1.length) {
        listHtml += '<p class="gp-empty-note">' + escFn(rtrFn("share.sc.graph_empty")) + "</p>";
      } else {
        listHtml += '<div class="gp-row-list">';
        data.ring1.forEach(function (n) {
          var c = TYPE_COLORS[n.group] || "#8b949e";
          listHtml += '<button type="button" class="sc-gp-row" data-entity-id="' + escFn(n.id) + '">' +
            '<span class="gp-row-top"><span><span class="gp-dot" style="background:' + escFn(c) + '"></span>' + escFn(n.label) + ' <small class="gp-row-type">' + escFn(n.group) + "</small></span>" +
            (n.degree != null ? ('<span class="chip-pill">' + escFn(rtrFn("share.sc.degree_count", { count: n.degree })) + "</span>") : "") + "</span>" +
            (n.observations[0] ? ('<span class="gp-row-sub">' + escFn(n.observations[0]) + "</span>") : "") +
            "</button>";
        });
        listHtml += "</div>";
      }
      body.innerHTML = listHtml;
    } else {
      var graphHtml = "";
      if (!data.ring1.length) {
        graphHtml += '<p class="gp-empty-note">' + escFn(rtrFn("share.sc.graph_empty")) + "</p>";
      } else {
        graphHtml += renderLocalGraphSvgHtml(data);
        graphHtml += '<div class="gp-legend">' +
          '<span class="gp-legend-item"><span class="gp-legend-line"></span>' + escFn(rtrFn("share.sc.legend_confirmed")) + "</span>" +
          '<span class="gp-legend-item"><span class="gp-legend-line is-provisional"></span>' + escFn(rtrFn("share.sc.legend_provisional")) + "</span>" +
          '<span class="gp-legend-item">' + escFn(rtrFn("share.sc.legend_ring2", { count: data.ring2.length })) + "</span>" +
          "</div>";
      }

      graphHtml += '<div class="gp-sec-title"><span>' + escFn(rtrFn("share.sc.shared_docs_title")) + "</span></div>";
      if (isLinkOnly) {
        var blockedText = data.hidden_shared_docs_count > 0 ? rtrFn("share.sc.blocked_docs_desc", { count: data.hidden_shared_docs_count }) : rtrFn("share.sc.blocked_docs_desc_zero");
        graphHtml += '<div class="gp-blocked-box">' +
          "<strong>" + iconSvg("lock") + " " + escFn(rtrFn("share.sc.blocked_docs_title")) + "</strong>" +
          "<span>" + escFn(blockedText) + "</span>" +
          "</div>";
      } else if (data.shared_docs.length) {
        graphHtml += '<div class="gp-row-list">';
        data.shared_docs.forEach(function (d) {
          var count = d.shared_count != null ? d.shared_count : (d.count != null ? d.count : 0);
          var sub = [d.source_type, d.path].filter(Boolean).join(" · ");
          graphHtml += '<a class="sc-gp-row" href="' + escFn(d.path || "#") + '">' +
            '<span class="gp-row-top"><span>' + escFn(d.title || d.path || "") + '</span><span class="chip-pill">' + escFn(rtrFn("share.sc.shared_count", { count: count })) + "</span></span>" +
            (sub ? ('<span class="gp-row-sub">' + escFn(sub) + "</span>") : "") +
            "</a>";
        });
        graphHtml += "</div>";
      } else {
        graphHtml += '<p class="gp-empty-note">' + escFn(rtrFn("share.sc.shared_docs_empty")) + "</p>";
      }
      body.innerHTML = graphHtml;
    }

    function selectEntity(eid) {
      clearUnifiedHover();
      state.selectedEntityId = eid;
      renderPanelBody();
    }

    if (window.ClaireLocalGraph && typeof window.ClaireLocalGraph.bindInteractions === "function") {
      window.ClaireLocalGraph.bindInteractions(body, {
        onSelect: selectEntity,
        onHover: setUnifiedHover,
        onLeave: clearUnifiedHover
      });
    } else {
      body.querySelectorAll(".ctx-lg-node[data-entity-id]").forEach(function (el) {
        var eid = el.dataset.entityId;
        el.addEventListener("mouseenter", function () { setUnifiedHover(eid); });
        el.addEventListener("mouseleave", clearUnifiedHover);
        el.addEventListener("focus", function () { setUnifiedHover(eid); });
        el.addEventListener("blur", clearUnifiedHover);
        el.addEventListener("click", function () { selectEntity(eid); });
        el.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            selectEntity(eid);
          }
        });
      });
    }

    body.querySelectorAll(".sc-gp-row[data-entity-id]").forEach(function (el) {
      var eid = el.dataset.entityId;
      el.addEventListener("mouseenter", function () { setUnifiedHover(eid); });
      el.addEventListener("mouseleave", clearUnifiedHover);
      el.addEventListener("focus", function () { setUnifiedHover(eid); });
      el.addEventListener("blur", clearUnifiedHover);
      el.addEventListener("click", function () { selectEntity(eid); });
      el.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectEntity(eid);
        }
      });
    });
  }

  function fetchGraphData(force) {
    if (!graphUrl) {
      state.graphError = true;
      renderPanelBody();
      return;
    }
    if (state.graphLoading) return;
    if (state.graphData && !force) return;

    if (!force) state.graphLoading = true;
    state.graphError = false;
    if (state.graphOpen && !force) renderPanelBody();

    fetch(graphUrl, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (payload) {
        var norm = normalizeGraphPayload(payload);
        state.graphData = norm;
        state.graphLoading = false;
        state.graphError = false;
        var totalR1 = norm.ring1.length + (norm.unshown_r1 || 0);
        if (scGraphCountTop) scGraphCountTop.textContent = String(totalR1);
        if (scGraphCountBot) scGraphCountBot.textContent = String(totalR1);
        applySilvercordEntityMarks(norm);
        if (state.graphOpen) renderPanelBody();
      })
      .catch(function () {
        state.graphLoading = false;
        state.graphError = true;
        if (state.graphOpen) renderPanelBody();
      });
  }

  function mountGraphPanel() {
    var tmpl = document.getElementById("sc-graph-panel-template");
    desktopAside.replaceChildren();
    mobileDialog.replaceChildren();
    if (!state.graphOpen || !tmpl) return;

    var host = currentHost();
    host.appendChild(tmpl.content.cloneNode(true));
    if (window.ClaireIcons && typeof window.ClaireIcons.hydrate === "function") {
      window.ClaireIcons.hydrate(host);
    }

    var closeBtn = host.querySelector(".gp-close-btn");
    if (closeBtn) closeBtn.addEventListener("click", closeGraphPanel);

    var subtabs = Array.from(host.querySelectorAll(".gp-subtab"));
    subtabs.forEach(function (btn, idx) {
      btn.addEventListener("click", function () {
        state.graphSubtab = btn.dataset.gsub;
        state.selectedEntityId = null;
        renderPanelBody();
      });
      btn.addEventListener("keydown", function (ev) {
        var nextIdx = -1;
        if (ev.key === "ArrowRight") nextIdx = (idx + 1) % subtabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + subtabs.length) % subtabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = subtabs.length - 1;
        if (nextIdx !== -1) {
          ev.preventDefault();
          state.graphSubtab = subtabs[nextIdx].dataset.gsub;
          state.selectedEntityId = null;
          renderPanelBody();
          subtabs[nextIdx].focus();
        }
      });
    });

    renderPanelBody();
  }

  function openGraphPanel() {
    state.graphOpen = true;
    syncGraphToggleState(true);

    if (isDesktopGraph()) {
      if (mobileDialog.open) mobileDialog.close();
      document.body.classList.add("sc-graph-open");
      document.body.classList.remove("sc-dialog-open");
      mountGraphPanel();
    } else {
      document.body.classList.remove("sc-graph-open");
      document.body.classList.add("sc-dialog-open");
      mountGraphPanel();
      if (!mobileDialog.open) mobileDialog.showModal();
    }
    syncRailVisibility();

    if (!state.graphData && !state.graphLoading) {
      fetchGraphData(false);
    }
  }

  function closeGraphPanel() {
    state.graphOpen = false;
    syncGraphToggleState(false);
    document.body.classList.remove("sc-graph-open");
    document.body.classList.remove("sc-dialog-open");
    if (mobileDialog.open) mobileDialog.close();
    desktopAside.replaceChildren();
    mobileDialog.replaceChildren();
    clearUnifiedHover();
    syncRailVisibility();
  }

  function bindDialogDismiss(dlg) {
    if (!dlg || dlg.dataset.cbBound === "1") return;
    dlg.dataset.cbBound = "1";
    var pressedOutside = false;
    function outside(ev) {
      var r = dlg.getBoundingClientRect();
      return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
    }
    dlg.addEventListener("pointerdown", function (ev) {
      pressedOutside = ev.target === dlg && outside(ev);
    });
    dlg.addEventListener("pointerup", function (ev) {
      if (pressedOutside && ev.target === dlg && outside(ev) && dlg.open) {
        closeGraphPanel();
      }
      pressedOutside = false;
    });
    dlg.addEventListener("cancel", function (ev) {
      ev.preventDefault();
      closeGraphPanel();
    });
    dlg.addEventListener("close", function () {
      if (state.graphOpen && !isDesktopGraph()) {
        closeGraphPanel();
      } else {
        document.body.classList.remove("sc-dialog-open");
        syncRailVisibility();
      }
    });
  }

  bindDialogDismiss(mobileDialog);

  [scGraphToggleTop, scGraphToggleBot].forEach(function (btn) {
    if (!btn) return;
    btn.addEventListener("click", function () {
      if (state.graphOpen) closeGraphPanel();
      else openGraphPanel();
    });
  });

  document.querySelectorAll(".sc-tab[data-tab]").forEach(function (tab) {
    tab.addEventListener("click", function () {
      switchTab(tab.dataset.tab, false);
    });
    tab.addEventListener("keydown", function (ev) {
      var list = tab.closest(".sc-tablist");
      if (!list) return;
      var tabs = Array.from(list.querySelectorAll(".sc-tab[data-tab]"));
      var idx = tabs.indexOf(tab);
      var next = -1;
      if (ev.key === "ArrowRight") next = (idx + 1) % tabs.length;
      else if (ev.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
      else if (ev.key === "Home") next = 0;
      else if (ev.key === "End") next = tabs.length - 1;
      if (next !== -1) {
        ev.preventDefault();
        switchTab(tabs[next].dataset.tab, true);
      }
    });
  });

  if (scMainCol) {
    scMainCol.addEventListener("beforematch", function (ev) {
      var target = ev.target;
      var panel = target && target.closest ? target.closest("#sc-panel-doc, #sc-panel-opinions") : null;
      if (panel === panelOpinions) {
        switchTab("opinions", false, { preserveScroll: false });
      } else if (panel === panelDoc) {
        switchTab("doc", false, { preserveScroll: false });
      }
    });
  }

  function handleViewportChange() {
    syncPanelLabels();
    if (state.graphOpen) {
      openGraphPanel();
    }
  }

  if (mqDesktopChrome && mqDesktopChrome.addEventListener) {
    mqDesktopChrome.addEventListener("change", syncPanelLabels);
  }
  if (mqDesktopGraph && mqDesktopGraph.addEventListener) {
    mqDesktopGraph.addEventListener("change", handleViewportChange);
  }

  syncPanelLabels();
  if (!opinionsTab) renderOpinionsPrivate();
  syncRailVisibility();
})();
