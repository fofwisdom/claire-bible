/* Claire Bible — Stage 3 Unified Inline Moderation Hub (/syndication?stage=mediate) */
(function () {
  "use strict";

  const I18n = window.ClaireI18n;
  const cfg = window.__CLAIRE_CONFIG || {};
  if (!I18n) return;
  const tr = (key, params) => I18n.t(key, params);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (id) => document.getElementById(id);
  const IS_OWNER = cfg.authScope === "owner";
  const IS_ADMIN = () => Boolean(cfg.isAdmin && $("mediate-oversight-panel") && $("mediate-themes-panel"));
  const REASON_CODES = (window.ClaireKbDialogs && window.ClaireKbDialogs.REASON_CODES) || ["off_subject", "wrong_knowledge_type", "duplicate", "low_quality", "spam", "other"];

  const M = {
    host: null,
    view: "queue",
    filter: "all",
    selectedKey: "",
    loading: false,
    loaded: false,
    error: "",
    data: { contributions: [], bridges: [], counts: { total: 0, contributions: 0, bridges: 0, unjudged_documents: 0 }, routable_kbs: [], curatable_kbs: [], personal_worldview_summary: { unjudged_documents: 0, documents: [] } },
    kbManage: { kb: "", subtab: "", merge: "" },
    mountedKey: "",
    lastAcceptedBridge: null,
    manualOpen: false,
    manual: {
      sourceKb: "personal",
      targetKind: "kb",
      targetKb: "",
      targetTheme: "",
      sourceEntityId: "",
      targetEntityId: "",
      bridgeKind: "based_on_real",
      shareTheme: false,
      rationale: "",
      layersData: null,
      sourceEntities: [],
      targetEntitiesByKb: {},
      createdBridge: null
    },
    wv: {
      kb: "personal",
      filter: "all",
      search: "",
      loading: false,
      loadedKb: "",
      entities: [],
      selectedId: "",
      detailLoading: false,
      detail: null,
      judging: false,
      judgeMsg: "",
      seq: 0,
      detailSeq: 0
    },
    seq: 0
  };

  function bridgeGraphHref(kbNum, entityId) {
    const base = kbHrefBase(kbNum).replace(/\/?$/, "/");
    return entityId ? `${base}graph/${encodeURIComponent(entityId)}?layers=1` : `${base}graph?layers=1`;
  }

  async function api(method, path, body) {
    const init = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(path, init);
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function errText(res) {
    const errObj = res && res.data && res.data.error;
    const code = errObj && typeof errObj === "object" ? String(errObj.code || "") : (typeof errObj === "string" ? errObj : "");
    if (code) {
      const layerKey = `synd.layers.err.${code}`;
      const localized = tr(layerKey);
      if (localized !== layerKey) return localized;
    }
    if (window.ClaireUi && typeof window.ClaireUi.errorText === "function") return window.ClaireUi.errorText({ error: code || `HTTP ${res && res.status}` });
    return String((res && res.data && (res.data.detail || (errObj && errObj.message) || errObj)) || `HTTP ${res && res.status}`);
  }

  function notify(msg, tone) {
    if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, tone || "ok");
    if (window.ClaireSyndication && typeof window.ClaireSyndication.ticker === "function") window.ClaireSyndication.ticker(msg);
  }

  // The knowledge type of a shared knowledge base or of a theme. A personal knowledge base has none (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U1), thus no tag.
  function kbTypeTag(wv) {
    if (wv === "fictional") return `<span class="claire-tag fic">${esc(tr("kb.knowledge_type.fictional"))}</span>`;
    if (wv === "real") return `<span class="claire-tag acc">${esc(tr("kb.knowledge_type.real"))}</span>`;
    return "";
  }

  const UI = () => window.ClaireUi || null;

  // The worldview mark of an entity (shared_ui.js): 현실, 허구, or 혼합; no mark when it is not judged.
  function worldviewBadge(unit) {
    const ui = UI();
    return (ui && typeof ui.worldviewBadge === "function") ? ui.worldviewBadge(unit) : "";
  }

  function entityBadge(wv) {
    return worldviewBadge({ worldview: wv || null });
  }

  function fictionMark(wv) {
    const ui = UI();
    return (ui && typeof ui.fictionMark === "function") ? ui.fictionMark(wv) : "";
  }

  function worldviewDisputedMark(disputed) {
    const ui = UI();
    return (ui && typeof ui.worldviewDisputedMark === "function") ? ui.worldviewDisputedMark(disputed) : "";
  }

  function worldviewSourceHint(src) {
    const ui = UI();
    return (ui && typeof ui.worldviewSourceHint === "function") ? ui.worldviewSourceHint(src) : "";
  }

  function worldviewSegmentedHtml(opts) {
    const ui = UI();
    return (ui && typeof ui.worldviewSegmentedHtml === "function") ? ui.worldviewSegmentedHtml(opts) : "";
  }

  function statementCountsHtml(counts) {
    const ui = UI();
    return (ui && typeof ui.statementCountsHtml === "function") ? ui.statementCountsHtml(counts) : "";
  }

  function contributorLabel(v) {
    if (!v) return "";
    if (typeof v === "string") return v;
    return String(v.display_name || (v.username ? `@${v.username}` : "") || v.account || "");
  }

  function buildQueueItems() {
    const list = [];
    (M.data.contributions || []).forEach((c) => {
      list.push({ kind: "contributions", key: `contrib:${c.kb_number}:${c.contribution_number}`, data: c });
    });
    (M.data.bridges || []).forEach((b) => {
      list.push({ kind: "bridges", key: `bridge:${b.source_kb_number}:${b.suggestion_id}`, data: b });
    });
    const unjudgedDocs = (M.data.personal_worldview_summary && Array.isArray(M.data.personal_worldview_summary.documents)) ? M.data.personal_worldview_summary.documents : [];
    unjudgedDocs.forEach((doc) => {
      list.push({ kind: "unjudged", key: `unjudged:${doc.id}`, data: doc });
    });
    return M.filter === "all" ? list : list.filter((it) => it.kind === M.filter);
  }

  function unjudgedCount() {
    const c = M.data.counts || {};
    if (c.unjudged_documents != null) return Number(c.unjudged_documents) || 0;
    const s = M.data.personal_worldview_summary;
    return s ? (Number(s.unjudged_documents) || 0) : 0;
  }

  function availableViews() {
    const unjudged = unjudgedCount();
    const total = Number((M.data.counts && M.data.counts.total) || 0);
    const views = [
      { id: "worldview", label: tr("synd.mediate.view.worldview"), count: unjudged > 0 ? unjudged : null },
      { id: "queue", label: tr("synd.mediate.view.queue"), count: total },
      { id: "kb_manage", label: tr("synd.mediate.view.kb_manage"), count: null }
    ];
    if (IS_ADMIN()) {
      views.push({ id: "oversight", label: tr("synd.mediate.view.oversight"), count: null });
      views.push({ id: "themes", label: tr("synd.mediate.view.themes"), count: null });
    }
    return views;
  }

  function renderWorkflow() {
    const el = $("mediate-workflow");
    if (!el) return;
    const views = availableViews();
    el.innerHTML = views.map((v, idx) => {
      const active = M.view === v.id;
      const countHtml = v.count === null ? "" : ` <span class="tt-count-pill ${v.count > 0 ? "fresh" : ""}">${esc(v.count)}</span>`;
      const arrow = idx > 0 ? '<span class="synd-mediate-wf-arrow" aria-hidden="true">→</span>' : "";
      return `${arrow}<button type="button" role="tab" class="synd-mediate-wf-node${active ? " is-active" : ""}" data-mediate-view="${v.id}" aria-selected="${active ? "true" : "false"}" tabindex="${active ? "0" : "-1"}">${esc(v.label)}${countHtml}</button>`;
    }).join("");
  }

  function mountActiveEmbeddedPanel(opts) {
    const force = Boolean(opts && opts.force);
    if (M.view === "kb_manage") {
      const host = $("settings-kb-manage-host");
      if (host && window.ClaireConsoleKb && typeof window.ClaireConsoleKb.mountManage === "function") {
        const sp = new URLSearchParams(window.location.search);
        const kbNum = sp.get("kb") || M.kbManage.kb || "";
        const subtab = sp.get("subtab") || M.kbManage.subtab || "";
        const merge = sp.get("merge") || M.kbManage.merge || "";
        const key = `kb_manage:${kbNum}:${subtab}:${merge}`;
        if (!force && M.mountedKey === key) return true;
        M.kbManage.kb = kbNum;
        M.kbManage.subtab = subtab;
        M.kbManage.merge = merge;
        M.mountedKey = key;
        window.ClaireConsoleKb.mountManage(host, {
          section: "kb_manage",
          area: "syndication",
          embedded_in_syndication: true,
          is_admin: IS_ADMIN(),
          kb_number: kbNum,
          subtab: subtab,
          merge: merge
        });
        return true;
      }
      return false;
    }
    if (M.view === "oversight" && IS_ADMIN()) {
      if (window.ClaireConsoleAdmin && typeof window.ClaireConsoleAdmin.mountKbOversight === "function") {
        if (!force && M.mountedKey === "oversight") return true;
        M.mountedKey = "oversight";
        window.ClaireConsoleAdmin.mountKbOversight({ reload: force });
        return true;
      }
      return false;
    }
    if (M.view === "themes" && IS_ADMIN()) {
      if (window.ClaireConsoleAdmin && typeof window.ClaireConsoleAdmin.mountThemes === "function") {
        if (!force && M.mountedKey === "themes") return true;
        M.mountedKey = "themes";
        window.ClaireConsoleAdmin.mountThemes({ reload: force });
        return true;
      }
      return false;
    }
    return true;
  }

  let deferredMountBound = false;
  function syncViewPanels() {
    const showQueueOrWv = M.view === "queue" || M.view === "worldview";
    if ($("mediate-queue-view")) $("mediate-queue-view").hidden = !showQueueOrWv;
    if ($("mediate-kb-manage-panel")) $("mediate-kb-manage-panel").hidden = M.view !== "kb_manage";
    if ($("mediate-oversight-panel")) $("mediate-oversight-panel").hidden = M.view !== "oversight";
    if ($("mediate-themes-panel")) $("mediate-themes-panel").hidden = M.view !== "themes";
    if (!showQueueOrWv && !mountActiveEmbeddedPanel() && !deferredMountBound) {
      deferredMountBound = true;
      document.addEventListener("DOMContentLoaded", () => {
        deferredMountBound = false;
        mountActiveEmbeddedPanel();
      }, { once: true });
    }
  }

  function updateStageBadge() {
    const el = $("stage-mediate-counts");
    if (!el || !IS_OWNER) return;
    const total = Number((M.data.counts && M.data.counts.total) || 0);
    el.textContent = M.loaded ? (total > 0 ? tr("synd.stage.mediate_pending", { count: total }) : tr("synd.stage.mediate_clear")) : "";
  }

  function renderFilters() {
    const el = $("mediate-filters");
    if (!el) return;
    const c = M.data.counts || {};
    const unjudgedDocs = unjudgedCount();
    const tabs = [
      { id: "all", label: tr("synd.mediate.filter_all"), count: Number(c.total || 0) },
      { id: "contributions", label: tr("synd.mediate.filter_contributions"), count: Number(c.contributions || 0) },
      { id: "bridges", label: tr("synd.mediate.filter_bridges"), count: Number(c.bridges || 0) },
      { id: "unjudged", label: tr("synd.mediate.filter_unjudged"), count: unjudgedDocs },
      { id: "worldview", label: tr("synd.mediate.filter_worldview"), count: unjudgedDocs > 0 ? unjudgedDocs : null }
    ];
    el.innerHTML = tabs.map((tab) => {
      const countHtml = tab.count === null ? "" : ` <span class="tt-count-pill ${tab.count > 0 ? "fresh" : ""}">${esc(tab.count)}</span>`;
      return `<button type="button" role="tab" class="tt-btn ${M.filter === tab.id ? "tt-btn-pri" : ""}" data-mediate-filter="${tab.id}" aria-selected="${M.filter === tab.id ? "true" : "false"}">${esc(tab.label)}${countHtml}</button>`;
    }).join("");
  }

  function curatableKbs() {
    if (Array.isArray(M.data.curatable_kbs) && M.data.curatable_kbs.length) return M.data.curatable_kbs;
    return [{ number: "personal", label: tr("synd.onestop.target_personal"), knowledge_type: null }];
  }

  function personalWorkspaceBase() {
    const el = $("centertab-home");
    const raw = el ? (el.getAttribute("href") || "/") : "/";
    return raw.endsWith("/") ? raw : `${raw}/`;
  }

  function kbHrefBase(kb) {
    if (!kb || kb === "personal") return personalWorkspaceBase();
    return `/kb/${encodeURIComponent(kb)}/`;
  }

  function worldviewEntityRank(e) {
    if (e && e.mixed) return 0;
    if (e && e.worldview === "fictional") return 1;
    if (!e || !e.worldview) return 2;
    return 3;
  }

  function sortWorldviewEntities(list) {
    return (list || []).slice().sort((a, b) => {
      const rankDiff = worldviewEntityRank(a) - worldviewEntityRank(b);
      if (rankDiff !== 0) return rankDiff;
      const degDiff = Number(b.degree || 0) - Number(a.degree || 0);
      if (degDiff !== 0) return degDiff;
      return String(a.name || "").localeCompare(String(b.name || ""));
    });
  }

  function filteredWorldviewEntities() {
    const q = M.wv.search.trim().toLowerCase();
    return (M.wv.entities || []).filter((e) => {
      if (M.wv.filter === "mixed" && !e.mixed) return false;
      if (M.wv.filter === "fictional" && e.worldview !== "fictional") return false;
      if (M.wv.filter === "real" && !(e.worldview === "real" && !e.mixed)) return false;
      if (M.wv.filter === "unjudged" && Boolean(e.worldview)) return false;
      if (M.wv.filter === "curated" && e.worldview_source !== "human_curated") return false;
      if (q) {
        const nameMatch = String(e.name || "").toLowerCase().includes(q);
        const typeMatch = String(e.type || "").toLowerCase().includes(q);
        if (!nameMatch && !typeMatch) return false;
      }
      return true;
    });
  }

  function worldviewUnjudgedBarHtml() {
    const summary = M.data.personal_worldview_summary;
    const count = summary ? Number(summary.unjudged_documents || 0) : 0;
    if (M.wv.kb !== "personal" || count <= 0) {
      return M.wv.judgeMsg ? `<div id="mediate-wv-judge-msg" class="synd-note synd-wv-judge-status" role="status">${esc(M.wv.judgeMsg)}</div>` : "";
    }
    const docs = Array.isArray(summary.documents) ? summary.documents : [];
    const busyAttr = M.wv.judging ? ' disabled aria-busy="true"' : "";
    const msgText = M.wv.judging ? tr("worldview.judge.running") : M.wv.judgeMsg;
    const rowsHtml = docs.map((doc) => `<div class="synd-wv-unjudged-row" data-wv-unjudged-doc="${esc(doc.id)}">
      <div class="synd-wv-unjudged-doc-info">
        <strong class="synd-wv-unjudged-doc-title">${esc(doc.title || doc.id)}</strong>
        ${statementCountsHtml(doc.statement_counts)}
      </div>
      <button type="button" class="tt-btn" data-wv-judge-doc="${esc(doc.id)}" title="${esc(tr("worldview.judge.tokens_note"))}"${busyAttr}>${esc(tr("synd.mediate.wv.judge_doc_btn"))}</button>
    </div>`).join("");
    return `<div id="mediate-wv-unjudged-bar" class="synd-wv-unjudged-bar">
      <div class="synd-wv-unjudged-head">
        <strong>${esc(tr("synd.mediate.wv.unjudged_banner", { count }))}</strong>
        <button type="button" id="mediate-wv-judge-all-btn" class="tt-btn tt-btn-pri" title="${esc(tr("worldview.judge.tokens_note"))}"${busyAttr}>${esc(tr("worldview.judge.all_button"))}</button>
      </div>
      <div id="mediate-wv-judge-msg" class="synd-note" role="status"${msgText ? "" : " hidden"}>${esc(msgText)}</div>
      ${rowsHtml ? `<div class="synd-wv-unjudged-list">${rowsHtml}</div>` : ""}
    </div>`;
  }

  function worldviewListHtml() {
    if (M.wv.loading && M.wv.loadedKb !== M.wv.kb) {
      return `<div class="synd-empty">${esc(tr("synd.mediate.wv.loading"))}</div>`;
    }
    const items = filteredWorldviewEntities();
    if (!items.length) {
      return `<div class="synd-empty">${esc(tr("synd.mediate.wv.empty"))}</div>`;
    }
    return items.map((e) => {
      const sel = String(e.id) === String(M.wv.selectedId) ? "is-selected" : "";
      const mark = worldviewBadge({ worldview: e.worldview, mixed: !!e.mixed }) || `<span class="synd-wv-unjudged-tag">${esc(tr("synd.mediate.wv.unjudged_label"))}</span>`;
      const srcHint = worldviewSourceHint(e.worldview_source);
      return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-wv-entity="${esc(e.id)}">
        <div class="synd-mediate-item-head">
          <span>${esc(e.type || "")}</span>
          <span class="synd-wv-item-marks">${mark}${srcHint}</span>
        </div>
        <div class="synd-mediate-item-title">${esc(e.name || e.id)}</div>
        <div class="synd-mediate-item-sub">${esc(tr("synd.mediate.wv.degree", { count: Number(e.degree || 0) }))}</div>
      </button>`;
    }).join("");
  }

  function renderWorldviewQueue() {
    const el = $("mediate-queue");
    if (!el) return;
    const kbs = curatableKbs();
    const kbOpts = kbs.map((k) => `<option value="${esc(k.number)}"${String(M.wv.kb) === String(k.number) ? " selected" : ""}>${esc(k.label)}</option>`).join("");
    const filterOpts = ["all", "mixed", "fictional", "real", "unjudged", "curated"].map((opt) => `<option value="${esc(opt)}"${M.wv.filter === opt ? " selected" : ""}>${esc(tr("synd.mediate.wv.filter_" + opt))}</option>`).join("");
    el.innerHTML = `<div id="mediate-wv-controls" class="synd-wv-controls">
        <div class="synd-wv-control-row">
          <label for="mediate-wv-kb">${esc(tr("synd.mediate.wv.kb_label"))}<select id="mediate-wv-kb" class="tt-search">${kbOpts}</select></label>
          <label for="mediate-wv-filter">${esc(tr("synd.mediate.wv.filter_label"))}<select id="mediate-wv-filter" class="tt-search">${filterOpts}</select></label>
        </div>
        <input id="mediate-wv-search" type="search" class="tt-search synd-wv-search" value="${esc(M.wv.search)}" placeholder="${esc(tr("synd.mediate.wv.search_placeholder"))}" aria-label="${esc(tr("synd.mediate.wv.search_label"))}"/>
      </div>
      ${worldviewUnjudgedBarHtml()}
      <div id="mediate-wv-list" class="synd-wv-list">${worldviewListHtml()}</div>`;
  }

  function renderWorldviewDetail() {
    const el = $("mediate-detail");
    if (!el) return;
    if (!M.wv.selectedId) {
      el.innerHTML = `<div class="synd-empty">${esc(tr(M.wv.entities.length ? "synd.mediate.wv.select_prompt" : "synd.mediate.wv.empty"))}</div>`;
      return;
    }
    if (M.wv.detailLoading && (!M.wv.detail || String(M.wv.detail.id) !== String(M.wv.selectedId))) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.wv.loading"))}</div>`;
      return;
    }
    const d = M.wv.detail;
    if (!d) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.wv.select_prompt"))}</div>`;
      return;
    }
    const baseHref = kbHrefBase(M.wv.kb).replace(/\/?$/, "/");
    const graphHref = `${baseHref}graph/${encodeURIComponent(d.id)}`;
    const badgeHtml = worldviewBadge(d) || `<span class="synd-wv-unjudged-tag">${esc(tr("synd.mediate.wv.unjudged_label"))}</span>`;
    const actionControl = d.can_edit_worldview
      ? worldviewSegmentedHtml({ kind: "entity", id: d.id, worldview: d.worldview })
      : `<span class="synd-note">${esc(tr("synd.mediate.wv.readonly_notice"))}</span>`;

    const obs = Array.isArray(d.observations) ? d.observations : [];
    const obsWv = Array.isArray(d.observation_worldviews) ? d.observation_worldviews : [];
    const obsPropIds = Array.isArray(d.observation_proposition_ids) ? d.observation_proposition_ids : [];
    const obsSrc = Array.isArray(d.observation_worldview_sources) ? d.observation_worldview_sources : [];
    const obsDisp = Array.isArray(d.observation_worldview_disputed) ? d.observation_worldview_disputed : [];
    const obsHtml = obs.length
      ? `<ul class="synd-wv-obs-list">${obs.map((o, i) => {
        const metaParts = [
          fictionMark(obsWv[i]),
          worldviewDisputedMark(obsDisp[i]),
          worldviewSourceHint(obsSrc[i]),
          (d.can_edit_worldview && obsPropIds[i]) ? worldviewSegmentedHtml({ kind: "proposition", id: obsPropIds[i], worldview: obsWv[i], compact: true }) : ""
        ].filter(Boolean).join("");
        return `<li class="synd-wv-row-item"><span class="synd-wv-row-text">${esc(o)}</span>${metaParts ? `<span class="synd-wv-row-meta">${metaParts}</span>` : ""}</li>`;
      }).join("")}</ul>`
      : `<p class="synd-note">${esc(tr("synd.mediate.wv.no_observations"))}</p>`;

    const rels = Array.isArray(d.relations) ? d.relations : [];
    const relsHtml = rels.length
      ? `<ul class="synd-wv-rel-list">${rels.map((r) => {
        const arrow = r.direction === "out" ? "→" : "←";
        const metaParts = [
          fictionMark(r.relation_worldview),
          worldviewDisputedMark(r.worldview_disputed),
          worldviewSourceHint(r.worldview_source),
          (d.can_edit_worldview && r.proposition_id) ? worldviewSegmentedHtml({ kind: "proposition", id: r.proposition_id, worldview: r.relation_worldview, compact: true }) : ""
        ].filter(Boolean).join("");
        return `<li class="synd-wv-row-item" data-rel="${esc(r.relation)}"><span class="synd-wv-row-text">${arrow} <code>${esc(r.relation)}</code> <strong>${esc(r.name)}</strong> <small>${esc(r.type)}</small></span>${metaParts ? `<span class="synd-wv-row-meta">${metaParts}</span>` : ""}</li>`;
      }).join("")}</ul>`
      : `<p class="synd-note">${esc(tr("synd.mediate.wv.no_relations"))}</p>`;

    const docs = Array.isArray(d.documents) ? d.documents : [];
    const docsHtml = docs.length
      ? `<ul class="synd-wv-rel-list">${docs.map((doc) => `<li class="synd-wv-row-item"><span class="synd-wv-row-text"><a href="${esc(`${baseHref}read/${encodeURIComponent(doc.id)}`)}" target="_blank" rel="noopener noreferrer">${esc(doc.title || doc.id)}</a></span></li>`).join("")}</ul>`
      : `<p class="synd-note">${esc(tr("synd.mediate.wv.no_sources"))}</p>`;

    el.innerHTML = `<article class="synd-mediate-card" data-mediate-detail="worldview">
      <h2>${esc(d.name)} <small>${esc(d.type)}</small> ${badgeHtml} ${worldviewSourceHint(d.worldview_source)}</h2>
      <div class="wv-curation-row synd-wv-detail-actions">
        ${actionControl}
        <a class="tt-btn" href="${esc(graphHref)}" target="_blank" rel="noopener noreferrer">${esc(tr("synd.mediate.wv.open_in_graph"))}</a>
      </div>
      <section class="synd-wv-section">
        <h3>${esc(tr("synd.mediate.wv.observations"))}</h3>
        ${obsHtml}
      </section>
      <section class="synd-wv-section">
        <h3>${esc(tr("synd.mediate.wv.relations"))}</h3>
        ${relsHtml}
      </section>
      <section class="synd-wv-section">
        <h3>${esc(tr("synd.mediate.wv.sources"))}</h3>
        ${docsHtml}
      </section>
    </article>`;
  }

  async function loadWorldviewEntityDetail(kb, entityId) {
    if (!kb || !entityId) {
      M.wv.detail = null;
      M.wv.detailLoading = false;
      if (M.filter === "worldview") renderWorldviewDetail();
      return;
    }
    const seq = ++M.wv.detailSeq;
    M.wv.detailLoading = true;
    if (M.filter === "worldview") renderWorldviewDetail();
    const res = await api("GET", `/api/v1/kbs/${encodeURIComponent(kb)}/entities/${encodeURIComponent(entityId)}?docs=brief`);
    if (seq !== M.wv.detailSeq || kb !== M.wv.kb) return;
    M.wv.detailLoading = false;
    if (res.ok && res.data) {
      M.wv.detail = res.data;
    } else {
      M.wv.detail = null;
      notify(errText(res), "danger");
    }
    if (M.filter === "worldview") renderWorldviewDetail();
  }

  async function loadWorldviewEntities(kb, opts) {
    const targetKb = kb || M.wv.kb || "personal";
    const keepSelection = Boolean(opts && opts.keepSelection);
    const seq = ++M.wv.seq;
    M.wv.loading = true;
    if (M.filter === "worldview" && M.wv.loadedKb !== targetKb) renderWorldviewQueue();
    const res = await api("GET", `/api/v1/kbs/${encodeURIComponent(targetKb)}/graph?include_inferred=false`);
    if (seq !== M.wv.seq || targetKb !== M.wv.kb) return;
    M.wv.loading = false;
    M.wv.loadedKb = targetKb;
    M.wv.entities = (res.ok && res.data && Array.isArray(res.data.entities)) ? sortWorldviewEntities(res.data.entities) : [];
    const filtered = filteredWorldviewEntities();
    const prevSelected = M.wv.selectedId;
    if (keepSelection && prevSelected && M.wv.entities.some((e) => String(e.id) === String(prevSelected))) {
      M.wv.selectedId = prevSelected;
    } else if (filtered.length) {
      M.wv.selectedId = String(filtered[0].id);
    } else {
      M.wv.selectedId = "";
      M.wv.detail = null;
    }
    if (M.filter === "worldview") {
      renderWorldviewQueue();
      if (M.wv.selectedId && (!keepSelection || String(M.wv.selectedId) !== String(prevSelected) || !M.wv.detail)) {
        await loadWorldviewEntityDetail(targetKb, M.wv.selectedId);
      } else {
        renderWorldviewDetail();
      }
    }
  }

  function ensureWorldviewLoaded() {
    if (M.filter !== "worldview" || !IS_OWNER) return;
    if (M.wv.loadedKb !== M.wv.kb && !M.wv.loading) {
      loadWorldviewEntities(M.wv.kb);
    }
  }

  function syncUrl(opts) {
    if (document.body.getAttribute("data-stage") !== "mediate") return;
    const url = new URL(window.location.href);
    const curStage = url.searchParams.get("stage");
    url.searchParams.set("stage", curStage === "contribute" ? "contribute" : "mediate");
    if (M.view === "worldview") {
      url.searchParams.set("tab", "worldview");
      ["kb", "subtab", "merge"].forEach((k) => url.searchParams.delete(k));
    } else if (M.view === "kb_manage") {
      url.searchParams.set("tab", "kb_manage");
      if (M.kbManage.kb) url.searchParams.set("kb", M.kbManage.kb);
      else url.searchParams.delete("kb");
      if (M.kbManage.subtab && M.kbManage.subtab !== "queue") url.searchParams.set("subtab", M.kbManage.subtab);
      else url.searchParams.delete("subtab");
      if (M.kbManage.merge) url.searchParams.set("merge", M.kbManage.merge);
      else url.searchParams.delete("merge");
    } else if ((M.view === "oversight" || M.view === "themes") && IS_ADMIN()) {
      url.searchParams.set("tab", M.view);
      ["kb", "subtab", "merge"].forEach((k) => url.searchParams.delete(k));
    } else {
      if (M.filter && M.filter !== "all") url.searchParams.set("tab", M.filter);
      else url.searchParams.delete("tab");
      ["kb", "subtab", "merge"].forEach((k) => url.searchParams.delete(k));
    }
    if (url.toString() === window.location.href) return;
    const stateObj = { stage: url.searchParams.get("stage"), tab: M.view, filter: M.filter };
    if (opts && opts.pushHistory) window.history.pushState(stateObj, "", url);
    else window.history.replaceState(stateObj, "", url);
  }

  function applyStateFromUrl() {
    const sp = new URLSearchParams(window.location.search);
    const tab = (sp.get("tab") || "").trim();
    M.kbManage.kb = (sp.get("kb") || "").trim();
    M.kbManage.subtab = (sp.get("subtab") || "").trim();
    M.kbManage.merge = (sp.get("merge") || "").trim();
    if (tab === "worldview") {
      M.view = "worldview";
      M.filter = "worldview";
    } else if (tab === "kb_manage") {
      M.view = "kb_manage";
      if (M.filter === "worldview") M.filter = "all";
    } else if ((tab === "oversight" || tab === "themes") && IS_ADMIN()) {
      M.view = tab;
      if (M.filter === "worldview") M.filter = "all";
    } else {
      M.view = "queue";
      if (["all", "contributions", "bridges", "unjudged"].includes(tab)) M.filter = tab;
      else M.filter = "all";
    }
  }

  function setWorkflowView(viewId, opts) {
    const valid = availableViews().map((v) => v.id);
    const nextView = valid.includes(viewId) ? viewId : "queue";
    M.view = nextView;
    if (nextView === "worldview") {
      M.filter = "worldview";
    } else if (nextView === "queue" && M.filter === "worldview") {
      M.filter = "all";
    }
    if (opts && opts.kb !== undefined) M.kbManage.kb = String(opts.kb || "");
    if (opts && opts.subtab !== undefined) M.kbManage.subtab = String(opts.subtab || "");
    if (opts && opts.merge !== undefined) M.kbManage.merge = String(opts.merge || "");
    if (!(opts && opts.keepUrl)) {
      syncUrl({ pushHistory: Boolean(opts && opts.pushHistory) });
    }
    render();
    if (M.view === "worldview") ensureWorldviewLoaded();
  }

  async function runWorldviewJudgement(docId) {
    if (M.wv.judging) return;
    M.wv.judging = true;
    M.wv.judgeMsg = "";
    render();
    const path = docId
      ? `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}/worldview-judgement`
      : "/api/v1/kbs/personal/worldview-judgement";
    const ui = UI();
    const res = (ui && typeof ui.request === "function")
      ? await ui.request(path, { method: "POST" })
      : await api("POST", path);
    M.wv.judging = false;
    M.wv.judgeMsg = (ui && typeof ui.judgementText === "function")
      ? ui.judgementText(res)
      : (res.ok ? tr("worldview.judge.status.judged") : errText(res));
    const okTone = res.ok && !(res.data && (res.data.stopped_reason || res.data.cancelled));
    notify(M.wv.judgeMsg, okTone ? "ok" : "warn");
    if (M.view !== "worldview") M.wv.loadedKb = "";
    await Promise.all([
      load(),
      M.view === "worldview" ? loadWorldviewEntities(M.wv.kb, { keepSelection: true }) : Promise.resolve(),
      (M.view === "worldview" && M.wv.selectedId) ? loadWorldviewEntityDetail(M.wv.kb, M.wv.selectedId) : Promise.resolve()
    ]);
  }

  function renderQueue(items) {
    const el = $("mediate-queue");
    if (!el) return;
    if (M.loading && !M.loaded) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.loading"))}</div>`;
      return;
    }
    if (M.error) {
      el.innerHTML = `<div class="synd-empty">${esc(M.error)}</div>`;
      return;
    }
    if (!items.length) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.empty"))}</div>`;
      return;
    }
    el.innerHTML = items.map((it) => {
      const sel = it.key === M.selectedKey ? "is-selected" : "";
      if (it.kind === "contributions") {
        const c = it.data;
        const who = contributorLabel(c.contributor);
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span>${esc(c.kb_label || c.kb_number)}</span></div><div class="synd-mediate-item-title">${esc(c.title || c.document_id)}</div><div class="synd-mediate-item-sub">${esc(who)}${who && c.summary ? ", " : ""}${c.summary ? esc(c.summary) : ""}</div></button>`;
      }
      if (it.kind === "bridges") {
        const b = it.data;
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag fic">${esc(tr("synd.mediate.filter_bridges"))}</span><span>${esc(b.source_kb_label || b.source_kb_number)} → ${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</span></div><div class="synd-mediate-item-title">${esc(b.source_entity_name)} ⇢ ${esc(b.target_entity_name)}</div><div class="synd-mediate-item-sub">${esc(tr("synd.layers.bridge_kind." + b.proposed_bridge_kind))}, ${esc(Number(b.score || 0).toFixed(2))}</div></button>`;
      }
      if (it.kind === "unjudged") {
        const d = it.data;
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_unjudged"))}</span><span>${esc(tr("synd.onestop.target_personal"))}</span></div><div class="synd-mediate-item-title">${esc(d.title || d.id)}</div><div class="synd-mediate-item-sub">${statementCountsHtml(d.statement_counts)}</div></button>`;
      }
      return "";
    }).join("");
  }

  function acceptedBannerHtml() {
    if (!M.lastAcceptedBridge) return "";
    const a = M.lastAcceptedBridge;
    const href = bridgeGraphHref(a.sourceKbNumber, a.sourceEntityId);
    return `<div class="synd-mediate-accepted-banner" data-mediate-accepted-banner="1">
      <div class="synd-mediate-accepted-banner-text">
        <strong>${esc(tr("synd.mediate.accepted_banner_title", { source: a.sourceEntityName, target: a.targetEntityName }))}</strong>
        <span class="synd-note">${esc(tr("synd.mediate.accepted_banner_desc", { kb: a.sourceKbLabel || a.sourceKbNumber }))}</span>
      </div>
      <div class="synd-mediate-actions" style="border-top:0;padding-top:0">
        <a class="tt-btn tt-btn-pri" href="${esc(href)}" target="_blank" rel="noopener noreferrer" data-mediate-open-accepted-graph="1">${esc(tr("synd.mediate.open_graph_now"))}</a>
        <button type="button" class="tt-btn" data-mediate-dismiss-banner="1">${esc(tr("common.action.close"))}</button>
      </div>
    </div>`;
  }

  function renderDetail(item) {
    const el = $("mediate-detail");
    if (!el) return;
    const banner = acceptedBannerHtml();
    if (!item) {
      el.innerHTML = banner + `<div class="synd-empty">${esc(tr(M.loaded && !buildQueueItems().length ? "synd.mediate.empty" : "synd.mediate.select_prompt"))}</div>`;
      return;
    }
    if (item.kind === "contributions") {
      const c = item.data;
      const entChips = (c.entities || []).slice(0, 12).map((name) => `<span class="tt-entity-chip resolved">[[${esc(typeof name === "string" ? name : (name.name || name.label || ""))}]]</span>`).join("");
      const reasonOpts = REASON_CODES.map((code) => `<option value="${esc(code)}">${esc(tr("kb.reason." + code))}</option>`).join("");
      const who = contributorLabel(c.contributor) || "—";
      el.innerHTML = banner + `<article class="synd-mediate-card" data-mediate-detail="contribution">
        <div class="claire-tags"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span><strong>${esc(c.kb_label || c.kb_number)}</strong></span>${kbTypeTag(c.kb_knowledge_type)}</div>
        <h2>${esc(c.title || c.document_id)}</h2>
        ${statementCountsHtml(c.source_statement_counts) ? `<div class="synd-note" data-mediate-statements>${statementCountsHtml(c.source_statement_counts)}</div>` : ""}
        <div class="synd-note synd-mediate-meta-line"><span>${esc(tr("synd.mediate.contributor"))}: <strong>${esc(who)}</strong></span> <code>${esc(c.document_id)}</code></div>
        ${c.summary ? `<div class="tt-card-claire-summary">${esc(c.summary)}</div>` : ""}
        ${entChips ? `<div class="claire-tags">${entChips}</div>` : ""}
        <div class="synd-mediate-actions">
          <button type="button" class="tt-btn tt-btn-pri" data-mediate-approve-kb="${esc(c.kb_number)}" data-mediate-approve-num="${esc(c.contribution_number)}">${esc(tr("synd.mediate.approve"))}</button>
          <div class="synd-mediate-reject-row">
            <label for="mediate-reject-reason" class="sr-only">${esc(tr("synd.mediate.reject_reason"))}</label>
            <select id="mediate-reject-reason" class="tt-search">${reasonOpts}</select>
            <button type="button" class="tt-btn synd-btn-danger" data-mediate-reject-kb="${esc(c.kb_number)}" data-mediate-reject-num="${esc(c.contribution_number)}">${esc(tr("synd.mediate.reject"))}</button>
          </div>
        </div>
      </article>`;
      return;
    }
    if (item.kind === "bridges") {
      const b = item.data;
      const targetKindLbl = b.target_kind === "kb" ? tr("synd.layers.kind_kb") : tr("synd.layers.kind_theme");
      const graphHref = bridgeGraphHref(b.source_kb_number, b.source_entity_id);
      el.innerHTML = banner + `<article class="synd-mediate-card" data-mediate-detail="bridge">
        <div class="claire-tags"><span class="claire-tag fic">${esc(tr("synd.mediate.filter_bridges"))}</span><span class="claire-tag">${esc(tr("synd.layers.bridge_kind." + b.proposed_bridge_kind))}</span><span class="synd-note">${esc(tr("synd.mediate.score"))}: ${esc(Number(b.score || 0).toFixed(2))}</span></div>
        <h2>${esc(b.source_entity_name)} ⇢ ${esc(b.target_entity_name)}</h2>
        <div class="synd-mediate-compare">
          <section class="synd-mediate-side">
            <h3>${esc(tr("synd.mediate.source_side"))}</h3>
            <div class="claire-tags"><strong>${esc(b.source_kb_label || b.source_kb_number)}</strong>${kbTypeTag(b.source_kb_worldview)}</div>
            <div><strong>[[${esc(b.source_entity_name)}]]</strong> ${entityBadge(b.source_worldview)} <span class="synd-note">${esc(b.source_entity_type || "")}</span></div>
            ${b.source_document_title ? `<div class="synd-note">${esc(b.source_document_title)}</div>` : ""}
            ${b.source_excerpt ? `<p class="synd-note">${esc(b.source_excerpt)}</p>` : ""}
          </section>
          <section class="synd-mediate-side">
            <h3>${esc(tr("synd.mediate.target_side"))}</h3>
            <div class="claire-tags"><span class="claire-tag acc">${esc(targetKindLbl)}</span><strong>${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</strong>${kbTypeTag(b.target_worldview)}</div>
            <div><strong>[[${esc(b.target_entity_name)}]]</strong> <span class="synd-note">${esc(b.target_entity_type || "")}</span></div>
            ${b.target_excerpt ? `<p class="synd-note">${esc(b.target_excerpt)}</p>` : ""}
          </section>
        </div>
        <div class="synd-mediate-actions">
          <button type="button" class="tt-btn tt-btn-pri" data-mediate-accept-kb="${esc(b.source_kb_number)}" data-mediate-accept-id="${esc(b.suggestion_id)}">${esc(tr("synd.mediate.accept_bridge"))}</button>
          <button type="button" class="tt-btn synd-btn-danger" data-mediate-dismiss-kb="${esc(b.source_kb_number)}" data-mediate-dismiss-id="${esc(b.suggestion_id)}">${esc(tr("synd.mediate.dismiss_bridge"))}</button>
          <a class="tt-btn" href="${esc(graphHref)}" target="_blank" rel="noopener noreferrer" data-mediate-open-graph="1">${esc(tr("synd.mediate.open_graph"))}</a>
        </div>
      </article>`;
      return;
    }
    if (item.kind === "unjudged") {
      const d = item.data;
      const busyAttr = M.wv.judging ? ' disabled aria-busy="true"' : "";
      el.innerHTML = banner + `<article class="synd-mediate-card" data-mediate-detail="unjudged">
        <div class="claire-tags"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_unjudged"))}</span><span><strong>${esc(tr("synd.onestop.target_personal"))}</strong></span></div>
        <h2>${esc(d.title || d.id)}</h2>
        ${statementCountsHtml(d.statement_counts) ? `<div class="synd-note" data-mediate-statements>${statementCountsHtml(d.statement_counts)}</div>` : ""}
        <div class="synd-note">${esc(tr("worldview.judge.tokens_note"))}</div>
        <div class="synd-mediate-actions">
          <button type="button" class="tt-btn tt-btn-pri" data-wv-judge-doc="${esc(d.id)}" title="${esc(tr("worldview.judge.tokens_note"))}"${busyAttr}>${esc(tr("synd.mediate.wv.judge_doc_btn"))}</button>
          <button type="button" class="tt-btn" id="mediate-queue-judge-all-btn" title="${esc(tr("worldview.judge.tokens_note"))}"${busyAttr}>${esc(tr("worldview.judge.all_button"))}</button>
          <button type="button" class="tt-btn" data-mediate-open-wv="1">${esc(tr("synd.mediate.unjudged_open_workbench"))}</button>
        </div>
      </article>`;
      return;
    }
  }

  const MANUAL_BRIDGE_KINDS = ["based_on_real", "about_work", "discusses_fictional", "same_subject_cross_layer", "canon_variant_of"];

  async function loadEntitiesForKb(kbRef) {
    if (!kbRef) return [];
    const endpoint = (window.ClaireApi && typeof window.ClaireApi.url === "function" && window.ClaireApi.ENDPOINTS && window.ClaireApi.ENDPOINTS.v1ListEntities)
      ? window.ClaireApi.url("v1ListEntities", { kb: kbRef }, { limit: 100 })
      : `/api/v1/kbs/${encodeURIComponent(kbRef)}/entities?limit=100`;
    const res = await api("GET", endpoint);
    if (!res.ok || !res.data) return [];
    const list = Array.isArray(res.data.items) ? res.data.items : (Array.isArray(res.data.entities) ? res.data.entities : []);
    return list.slice().sort((a, b) => (b.degree || 0) - (a.degree || 0) || String(a.name || "").localeCompare(String(b.name || ""))).slice(0, 100);
  }

  function resolvedManualTargetKb() {
    const ld = M.manual.layersData || {};
    if (M.manual.targetKind === "kb") {
      const k = (ld.available_kbs || []).find((it) => String(it.kb_number) === String(M.manual.targetKb));
      return k ? String(k.kb_number) : "";
    }
    const th = (ld.available_themes || []).find((it) => String(it.theme_number) === String(M.manual.targetTheme));
    return (th && th.canonical_kb_number) ? String(th.canonical_kb_number) : "";
  }

  async function refreshManualBridgeData() {
    const kbRef = M.manual.sourceKb || "personal";
    const [layersRes, srcEnts] = await Promise.all([
      api("GET", `/api/v1/kbs/${encodeURIComponent(kbRef)}/layers`),
      loadEntitiesForKb(kbRef)
    ]);
    M.manual.layersData = layersRes.ok && layersRes.data ? layersRes.data : { available_kbs: [], available_themes: [] };
    M.manual.sourceEntities = srcEnts;
    const availKbs = M.manual.layersData.available_kbs || [];
    const availThemes = M.manual.layersData.available_themes || [];
    if (!availKbs.some((k) => String(k.kb_number) === String(M.manual.targetKb))) {
      M.manual.targetKb = availKbs.length ? String(availKbs[0].kb_number) : "";
    }
    if (!availThemes.some((t) => String(t.theme_number) === String(M.manual.targetTheme))) {
      M.manual.targetTheme = availThemes.length ? String(availThemes[0].theme_number) : "";
    }
    if (!M.manual.targetKind || (M.manual.targetKind === "kb" && !availKbs.length && availThemes.length) || (M.manual.targetKind === "theme" && !availThemes.length && availKbs.length)) {
      M.manual.targetKind = availKbs.length ? "kb" : "theme";
    }
    if (!srcEnts.some((e) => String(e.id) === String(M.manual.sourceEntityId))) {
      M.manual.sourceEntityId = srcEnts.length ? String(srcEnts[0].id) : "";
    }
    const tgtKb = resolvedManualTargetKb();
    if (tgtKb && !M.manual.targetEntitiesByKb[tgtKb]) {
      M.manual.targetEntitiesByKb[tgtKb] = await loadEntitiesForKb(tgtKb);
    }
    const tgtEnts = tgtKb ? (M.manual.targetEntitiesByKb[tgtKb] || []) : [];
    if (!tgtEnts.some((e) => String(e.id) === String(M.manual.targetEntityId))) {
      M.manual.targetEntityId = tgtEnts.length ? String(tgtEnts[0].id) : "";
    }
    renderManualBridgePanel();
  }

  function renderManualBridgePanel() {
    const panelEl = $("mediate-manual-panel");
    const toggleBtn = $("btn-mediate-manual-toggle");
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", M.manualOpen ? "true" : "false");
    if (!panelEl) return;
    panelEl.hidden = !M.manualOpen;
    if (!M.manualOpen) {
      panelEl.replaceChildren();
      return;
    }
    const ld = M.manual.layersData || {};
    const availKbs = ld.available_kbs || [];
    const availThemes = ld.available_themes || [];
    const srcKbs = [{ number: "personal", label: tr("synd.onestop.target_personal") }].concat(M.data.routable_kbs || []);
    const srcKbOpts = srcKbs.map((k) => `<option value="${esc(k.number)}"${String(M.manual.sourceKb) === String(k.number) ? " selected" : ""}>${esc(k.label)}</option>`).join("");
    const srcEnts = M.manual.sourceEntities || [];
    const srcEntOpts = srcEnts.length
      ? srcEnts.map((e) => `<option value="${esc(e.id)}"${String(M.manual.sourceEntityId) === String(e.id) ? " selected" : ""}>${esc(e.name)} [${esc(e.type)}]</option>`).join("")
      : `<option value="">${esc(tr("synd.mediate.manual_no_entities"))}</option>`;
    const tgtKbNum = resolvedManualTargetKb();
    const tgtEnts = tgtKbNum ? (M.manual.targetEntitiesByKb[tgtKbNum] || []) : [];
    const tgtEntOpts = tgtEnts.length
      ? tgtEnts.map((e) => `<option value="${esc(e.id)}"${String(M.manual.targetEntityId) === String(e.id) ? " selected" : ""}>${esc(e.name)} [${esc(e.type)}]</option>`).join("")
      : `<option value="">${esc(tr("synd.mediate.manual_no_entities"))}</option>`;
    const targetSelectHtml = M.manual.targetKind === "theme"
      ? `<select id="mediate-manual-tgt-theme" class="tt-search">${availThemes.map((t) => `<option value="${esc(t.theme_number)}"${String(M.manual.targetTheme) === String(t.theme_number) ? " selected" : ""}>${esc(t.label)}</option>`).join("")}</select>`
      : `<select id="mediate-manual-tgt-kb" class="tt-search">${availKbs.map((k) => `<option value="${esc(k.kb_number)}"${String(M.manual.targetKb) === String(k.kb_number) ? " selected" : ""}>${esc(k.label)}</option>`).join("")}</select>`;
    const kindOpts = MANUAL_BRIDGE_KINDS.map((k) => `<option value="${esc(k)}"${M.manual.bridgeKind === k ? " selected" : ""}>${esc(tr("synd.layers.bridge_kind." + k))}</option>`).join("");
    const canShareTheme = M.manual.sourceKb && M.manual.sourceKb !== "personal";
    const createdNotice = M.manual.createdBridge
      ? `<div class="synd-mediate-accepted-banner" style="margin-bottom:0">
          <div class="synd-mediate-accepted-banner-text"><strong>${esc(tr("synd.mediate.manual_created"))}</strong><span class="synd-note">${esc(M.manual.createdBridge.label)}</span></div>
          <a class="tt-btn tt-btn-pri" href="${esc(bridgeGraphHref(M.manual.createdBridge.kb, M.manual.createdBridge.entityId))}" target="_blank" rel="noopener noreferrer">${esc(tr("synd.mediate.open_graph_now"))}</a>
        </div>`
      : "";

    panelEl.innerHTML = `<div class="synd-mediate-item-head"><strong>${esc(tr("synd.mediate.manual_title"))}</strong><button type="button" class="tt-btn" data-mediate-manual-close="1">${esc(tr("common.action.close"))}</button></div>
      <ol class="synd-mediate-guide">
        <li>${esc(tr("synd.mediate.guide_auto"))}</li>
        <li>${esc(tr("synd.mediate.guide_manual"))}</li>
        <li>${esc(tr("synd.mediate.guide_theme_share"))}</li>
      </ol>
      <form id="mediate-manual-form" class="synd-mediate-manual-form">
        <div class="synd-mediate-manual-grid">
          <label>${esc(tr("synd.mediate.manual_source_kb"))}<select id="mediate-manual-src-kb" class="tt-search">${srcKbOpts}</select></label>
          <label>${esc(tr("synd.mediate.manual_source_entity"))}<select id="mediate-manual-src-ent" class="tt-search">${srcEntOpts}</select></label>
          <label>${esc(tr("synd.mediate.manual_target_kind"))}<select id="mediate-manual-tgt-kind" class="tt-search"><option value="kb"${M.manual.targetKind === "kb" ? " selected" : ""}>${esc(tr("synd.layers.kind_kb"))}</option><option value="theme"${M.manual.targetKind === "theme" ? " selected" : ""}>${esc(tr("synd.layers.kind_theme"))}</option></select></label>
          <label>${esc(tr(M.manual.targetKind === "theme" ? "synd.mediate.manual_target_theme" : "synd.mediate.manual_target_kb"))}${targetSelectHtml}</label>
          <label>${esc(tr("synd.mediate.manual_target_entity"))}<select id="mediate-manual-tgt-ent" class="tt-search">${tgtEntOpts}</select></label>
          <label>${esc(tr("synd.mediate.manual_bridge_kind"))}<select id="mediate-manual-kind" class="tt-search">${kindOpts}</select></label>
        </div>
        ${canShareTheme ? `<label class="synd-note" style="display:flex;align-items:center;gap:8px;margin-top:8px"><input type="checkbox" switch id="mediate-manual-share-theme"${M.manual.shareTheme ? " checked" : ""}/><span>${esc(tr("synd.mediate.share_with_theme"))}</span></label>` : ""}
        <div class="synd-mediate-actions" style="margin-top:8px">
          <button type="submit" id="mediate-manual-submit" class="tt-btn tt-btn-pri"${!(M.manual.sourceEntityId && tgtKbNum && M.manual.targetEntityId) ? " disabled" : ""}>${esc(tr("synd.mediate.manual_submit"))}</button>
        </div>
      </form>${createdNotice}`;
  }

  function render() {
    updateStageBadge();
    renderWorkflow();
    syncViewPanels();
    if (M.view === "kb_manage" || M.view === "oversight" || M.view === "themes") return;
    renderFilters();
    if (M.view === "worldview" || M.filter === "worldview") {
      renderWorldviewQueue();
      renderWorldviewDetail();
      return;
    }
    const items = buildQueueItems();
    if (!items.some((it) => it.key === M.selectedKey)) {
      M.selectedKey = items.length ? items[0].key : "";
    }
    renderQueue(items);
    renderDetail(items.find((it) => it.key === M.selectedKey) || null);
  }

  async function load() {
    if (!IS_OWNER) return;
    const seq = ++M.seq;
    M.loading = true;
    render();
    const res = await api("GET", "/api/syndication/mediation");
    if (seq !== M.seq) return;
    M.loading = false;
    M.loaded = true;
    if (!res.ok) {
      M.error = errText(res);
    } else {
      M.error = "";
      M.data = Object.assign({ contributions: [], bridges: [], counts: { total: 0, contributions: 0, bridges: 0, unjudged_documents: 0 }, routable_kbs: [], curatable_kbs: [], personal_worldview_summary: { unjudged_documents: 0, documents: [] } }, res.data || {});
      const validKbs = curatableKbs();
      if (!validKbs.some((k) => String(k.number) === String(M.wv.kb))) {
        M.wv.kb = String(validKbs[0].number);
        M.wv.loadedKb = "";
        M.wv.selectedId = "";
        M.wv.detail = null;
      }
    }
    render();
    ensureWorldviewLoaded();
    if (M.host && typeof M.host.onLoaded === "function") M.host.onLoaded(M.data);
  }

  async function handleAction(e) {
    const viewBtn = e.target.closest("[data-mediate-view]");
    if (viewBtn) {
      setWorkflowView(viewBtn.getAttribute("data-mediate-view"), { pushHistory: true });
      return;
    }
    const filterBtn = e.target.closest("[data-mediate-filter]");
    if (filterBtn) {
      const nextFilter = filterBtn.getAttribute("data-mediate-filter") || "all";
      if (nextFilter === "worldview") {
        setWorkflowView("worldview", { pushHistory: true });
      } else {
        M.filter = nextFilter;
        setWorkflowView("queue", { pushHistory: true });
      }
      return;
    }
    if (e.target.closest("[data-mediate-open-wv]")) {
      setWorkflowView("worldview", { pushHistory: true });
      return;
    }
    const wvEntityBtn = e.target.closest("[data-mediate-wv-entity]");
    if (wvEntityBtn) {
      const entityId = wvEntityBtn.getAttribute("data-mediate-wv-entity") || "";
      M.wv.selectedId = entityId;
      renderWorldviewQueue();
      await loadWorldviewEntityDetail(M.wv.kb, entityId);
      return;
    }
    if (e.target.closest("#mediate-wv-judge-all-btn") || e.target.closest("#mediate-queue-judge-all-btn")) {
      await runWorldviewJudgement(null);
      return;
    }
    const judgeDocBtn = e.target.closest("[data-wv-judge-doc]");
    if (judgeDocBtn) {
      const docId = judgeDocBtn.getAttribute("data-wv-judge-doc") || "";
      if (docId) await runWorldviewJudgement(docId);
      return;
    }
    const wvSetBtn = e.target.closest("[data-wv-set]");
    if (wvSetBtn && e.target.closest("#mediate-detail")) {
      const group = wvSetBtn.closest("[data-wv-curate-kind][data-wv-curate-id]");
      if (!group) return;
      const kind = group.getAttribute("data-wv-curate-kind");
      const targetId = group.getAttribute("data-wv-curate-id");
      const nextWv = wvSetBtn.getAttribute("data-wv-set");
      if (!targetId || (nextWv !== "real" && nextWv !== "fictional")) return;
      const buttons = [...group.querySelectorAll("button")];
      buttons.forEach((b) => { b.disabled = true; });
      const segment = kind === "proposition" ? "propositions" : "entities";
      const res = await api("PATCH", `/api/v1/kbs/${encodeURIComponent(M.wv.kb)}/${segment}/${encodeURIComponent(targetId)}/worldview`, { worldview: nextWv });
      if (!res.ok) {
        buttons.forEach((b) => { b.disabled = false; });
        notify(tr("worldview.unit.curate_error", { error: errText(res) }), "danger");
        return;
      }
      const wvLabel = tr("worldview.unit." + nextWv);
      const entName = (M.wv.detail && M.wv.detail.name) || targetId;
      const okMsg = kind === "proposition"
        ? tr("worldview.statement.curate_saved", { worldview: wvLabel })
        : tr("worldview.unit.curate_saved", { name: entName, worldview: wvLabel });
      notify(okMsg, "ok");
      const activeId = (M.wv.detail && M.wv.detail.id) || M.wv.selectedId;
      await Promise.all([
        loadWorldviewEntities(M.wv.kb, { keepSelection: true }),
        activeId ? loadWorldviewEntityDetail(M.wv.kb, activeId) : Promise.resolve()
      ]);
      return;
    }
    const itemBtn = e.target.closest("[data-mediate-key]");
    if (itemBtn) {
      M.selectedKey = itemBtn.getAttribute("data-mediate-key") || "";
      M.lastAcceptedBridge = null;
      render();
      return;
    }
    if (e.target.closest("[data-mediate-dismiss-banner]")) {
      M.lastAcceptedBridge = null;
      render();
      return;
    }
    if (e.target.closest("[data-mediate-manual-close]")) {
      M.manualOpen = false;
      renderManualBridgePanel();
      return;
    }
    const appBtn = e.target.closest("[data-mediate-approve-kb]");
    if (appBtn) {
      appBtn.disabled = true;
      const kb = appBtn.getAttribute("data-mediate-approve-kb");
      const num = appBtn.getAttribute("data-mediate-approve-num");
      const res = await api("PATCH", `/kb/${encodeURIComponent(kb)}/contributions/${encodeURIComponent(num)}`, { action: "approve" });
      if (!res.ok) { appBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.approved_done"), "ok");
      await load();
      return;
    }
    const rejBtn = e.target.closest("[data-mediate-reject-kb]");
    if (rejBtn) {
      rejBtn.disabled = true;
      const kb = rejBtn.getAttribute("data-mediate-reject-kb");
      const num = rejBtn.getAttribute("data-mediate-reject-num");
      const reasonSel = $("mediate-reject-reason");
      const reason = (reasonSel && reasonSel.value) || "other";
      const res = await api("PATCH", `/kb/${encodeURIComponent(kb)}/contributions/${encodeURIComponent(num)}`, { action: "reject", reason });
      if (!res.ok) { rejBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.rejected_done"), "ok");
      await load();
      return;
    }
    const accBtn = e.target.closest("[data-mediate-accept-kb]");
    if (accBtn) {
      accBtn.disabled = true;
      const kb = accBtn.getAttribute("data-mediate-accept-kb");
      const id = accBtn.getAttribute("data-mediate-accept-id");
      const acceptedItem = (M.data.bridges || []).find((b) => String(b.source_kb_number) === String(kb) && String(b.suggestion_id) === String(id)) || null;
      const res = await api("POST", `/api/v1/kbs/${encodeURIComponent(kb)}/bridge-suggestions/${encodeURIComponent(id)}/accept`, { subscribe: true });
      if (!res.ok) { accBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      if (acceptedItem) {
        M.lastAcceptedBridge = {
          sourceKbNumber: acceptedItem.source_kb_number,
          sourceKbLabel: acceptedItem.source_kb_label,
          sourceEntityId: acceptedItem.source_entity_id,
          sourceEntityName: acceptedItem.source_entity_name,
          targetLabel: acceptedItem.target_label || acceptedItem.target_kb_number || acceptedItem.target_theme_number || "",
          targetEntityName: acceptedItem.target_entity_name
        };
      }
      notify(tr("synd.mediate.bridge_accepted"), "ok");
      await load();
      return;
    }
    const disBtn = e.target.closest("[data-mediate-dismiss-kb]");
    if (disBtn) {
      disBtn.disabled = true;
      const kb = disBtn.getAttribute("data-mediate-dismiss-kb");
      const id = disBtn.getAttribute("data-mediate-dismiss-id");
      const res = await api("POST", `/api/v1/kbs/${encodeURIComponent(kb)}/bridge-suggestions/${encodeURIComponent(id)}/dismiss`);
      if (!res.ok) { disBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.bridge_dismissed"), "ok");
      await load();
      return;
    }
  }

  const panel = $("panel-mediate");
  if (panel) {
    panel.addEventListener("click", handleAction);
    const workflowNav = $("mediate-workflow");
    if (workflowNav) {
      workflowNav.addEventListener("keydown", (ev) => {
        const tabs = [...workflowNav.querySelectorAll('[role="tab"]')];
        const curIdx = tabs.indexOf(document.activeElement);
        if (curIdx < 0 || !tabs.length) return;
        let nextIdx = -1;
        if (ev.key === "ArrowRight") nextIdx = (curIdx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (curIdx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx >= 0) {
          ev.preventDefault();
          const nextTab = tabs[nextIdx];
          nextTab.focus();
          setWorkflowView(nextTab.getAttribute("data-mediate-view"), { pushHistory: true });
        }
      });
    }
    panel.addEventListener("change", (ev) => {
      const t = ev.target;
      if (!t) return;
      if (t.id === "mediate-wv-kb") {
        M.wv.kb = t.value || "personal";
        M.wv.selectedId = "";
        M.wv.detail = null;
        M.wv.loadedKb = "";
        loadWorldviewEntities(M.wv.kb);
      } else if (t.id === "mediate-wv-filter") {
        M.wv.filter = t.value || "all";
        const filtered = filteredWorldviewEntities();
        if (!filtered.some((e) => String(e.id) === String(M.wv.selectedId))) {
          M.wv.selectedId = filtered.length ? String(filtered[0].id) : "";
          loadWorldviewEntityDetail(M.wv.kb, M.wv.selectedId);
        }
        const listEl = $("mediate-wv-list");
        if (listEl) listEl.innerHTML = worldviewListHtml();
      } else if (t.id === "mediate-manual-src-kb") { M.manual.sourceKb = t.value || "personal"; M.manual.sourceEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-src-ent") { M.manual.sourceEntityId = t.value; renderManualBridgePanel(); }
      else if (t.id === "mediate-manual-tgt-kind") { M.manual.targetKind = t.value === "theme" ? "theme" : "kb"; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-kb") { M.manual.targetKb = t.value; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-theme") { M.manual.targetTheme = t.value; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-ent") { M.manual.targetEntityId = t.value; renderManualBridgePanel(); }
      else if (t.id === "mediate-manual-kind") { M.manual.bridgeKind = t.value; }
      else if (t.id === "mediate-manual-share-theme") { M.manual.shareTheme = Boolean(t.checked); }
    });
    panel.addEventListener("input", (ev) => {
      const t = ev.target;
      if (!t || t.id !== "mediate-wv-search") return;
      M.wv.search = t.value || "";
      const filtered = filteredWorldviewEntities();
      if (!filtered.some((e) => String(e.id) === String(M.wv.selectedId))) {
        M.wv.selectedId = filtered.length ? String(filtered[0].id) : "";
        loadWorldviewEntityDetail(M.wv.kb, M.wv.selectedId);
      }
      const listEl = $("mediate-wv-list");
      if (listEl) listEl.innerHTML = worldviewListHtml();
    });
    panel.addEventListener("submit", async (ev) => {
      if (!ev.target || ev.target.id !== "mediate-manual-form") return;
      ev.preventDefault();
      const submitBtn = $("mediate-manual-submit");
      const tgtKb = resolvedManualTargetKb();
      if (!M.manual.sourceEntityId || !tgtKb || !M.manual.targetEntityId) return;
      if (submitBtn) submitBtn.disabled = true;
      const body = {
        source_entity_id: M.manual.sourceEntityId,
        target_entity_id: M.manual.targetEntityId,
        bridge_kind: M.manual.bridgeKind,
        scope: (M.manual.sourceKb !== "personal" && M.manual.shareTheme) ? "theme" : "kb"
      };
      if (M.manual.targetKind === "theme") body.target_theme_number = M.manual.targetTheme;
      else body.target_kb_number = M.manual.targetKb;
      const res = await api("POST", `/api/v1/kbs/${encodeURIComponent(M.manual.sourceKb)}/bridges`, body);
      if (submitBtn) submitBtn.disabled = false;
      if (!res.ok) { notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      const srcEnt = (M.manual.sourceEntities || []).find((e) => String(e.id) === String(M.manual.sourceEntityId));
      M.manual.createdBridge = { kb: M.manual.sourceKb, entityId: M.manual.sourceEntityId, label: srcEnt ? `${srcEnt.name}` : M.manual.sourceEntityId };
      notify(tr("synd.mediate.manual_created"), "ok");
      renderManualBridgePanel();
    });
  }
  const manualToggleBtn = $("btn-mediate-manual-toggle");
  if (manualToggleBtn) {
    manualToggleBtn.addEventListener("click", () => {
      M.manualOpen = !M.manualOpen;
      if (M.manualOpen) refreshManualBridgeData();
      else renderManualBridgePanel();
    });
  }
  const refreshBtn = $("btn-mediate-refresh");
  if (refreshBtn) refreshBtn.addEventListener("click", () => {
    load();
    if (M.view === "worldview" || M.filter === "worldview") loadWorldviewEntities(M.wv.kb, { keepSelection: true });
    else if (M.view === "kb_manage" || M.view === "oversight" || M.view === "themes") mountActiveEmbeddedPanel({ force: true });
  });

  window.ClaireSyndicationMediation = {
    init(host) {
      M.host = host || null;
      applyStateFromUrl();
      if (IS_OWNER) load();
    },
    open() {
      applyStateFromUrl();
      load();
      ensureWorldviewLoaded();
    },
    syncFromUrl() {
      applyStateFromUrl();
      render();
      ensureWorldviewLoaded();
    },
    openKbManage(kbNum, subtab) {
      setWorkflowView("kb_manage", { kb: kbNum != null ? String(kbNum) : "", subtab: subtab || "", pushHistory: true });
    },
    openOversight() {
      if (IS_ADMIN()) setWorkflowView("oversight", { pushHistory: true });
    },
    load,
    getCounts() {
      return M.data.counts || { total: 0, contributions: 0, bridges: 0, unjudged_documents: 0 };
    },
    getRoutableKbs() {
      return M.data.routable_kbs || [];
    }
  };
})();
