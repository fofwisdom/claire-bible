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
  const REASON_CODES = (window.ClaireKbDialogs && window.ClaireKbDialogs.REASON_CODES) || ["off_subject", "wrong_knowledge_type", "duplicate", "low_quality", "spam", "other"];

  const M = {
    host: null,
    filter: "all",
    selectedKey: "",
    loading: false,
    loaded: false,
    error: "",
    data: { contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] },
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
    seq: 0
  };

  function bridgeGraphHref(kbNum, entityId) {
    const base = (!kbNum || kbNum === "personal") ? "/" : `/kb/${encodeURIComponent(kbNum)}/`;
    const q = new URLSearchParams({ view: "graph", layers: "1" });
    if (entityId) q.set("node", String(entityId));
    return `${base}?${q.toString()}`;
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

  function wvTag(wv) {
    if (wv === "fictional") return `<span class="claire-tag fic">${esc(tr("kb.knowledge_type.fictional"))}</span>`;
    if (wv === "real") return `<span class="claire-tag acc">${esc(tr("kb.knowledge_type.real"))}</span>`;
    return `<span class="claire-tag warn">${esc(tr("kb.dlg.worldview_unverified"))}</span>`;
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
    (M.data.worldview_unverified || []).forEach((w) => {
      list.push({ kind: "worldview", key: `wv:${w.document_id}`, data: w });
    });
    return M.filter === "all" ? list : list.filter((it) => it.kind === M.filter);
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
    const tabs = [
      { id: "all", label: tr("synd.mediate.filter_all"), count: Number(c.total || 0) },
      { id: "contributions", label: tr("synd.mediate.filter_contributions"), count: Number(c.contributions || 0) },
      { id: "bridges", label: tr("synd.mediate.filter_bridges"), count: Number(c.bridges || 0) },
      { id: "worldview", label: tr("synd.mediate.filter_worldview"), count: Number(c.worldview_unverified || 0) }
    ];
    el.innerHTML = tabs.map((tab) => `<button type="button" role="tab" class="tt-btn ${M.filter === tab.id ? "tt-btn-pri" : ""}" data-mediate-filter="${tab.id}" aria-selected="${M.filter === tab.id ? "true" : "false"}">${esc(tab.label)} <span class="tt-count-pill ${tab.count > 0 ? "fresh" : ""}">${esc(tab.count)}</span></button>`).join("");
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
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span>${esc(c.kb_label || c.kb_number)}</span></div><div class="synd-mediate-item-title">${esc(c.title || c.document_id)}</div><div class="synd-mediate-item-sub">${esc(who)}${who && c.summary ? " · " : ""}${c.summary ? esc(c.summary) : ""}</div></button>`;
      }
      if (it.kind === "bridges") {
        const b = it.data;
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag fic">${esc(tr("synd.mediate.filter_bridges"))}</span><span>${esc(b.source_kb_label || b.source_kb_number)} → ${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</span></div><div class="synd-mediate-item-title">${esc(b.source_entity_name)} ⇢ ${esc(b.target_entity_name)}</div><div class="synd-mediate-item-sub">${esc(tr("synd.layers.bridge_kind." + b.proposed_bridge_kind))} · ${esc(Number(b.score || 0).toFixed(2))}</div></button>`;
      }
      const w = it.data;
      return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_worldview"))}</span><span>${esc(tr("kb.dlg.worldview_unverified"))}</span></div><div class="synd-mediate-item-title">${esc(w.title || w.document_id)}</div><div class="synd-mediate-item-sub">${esc(w.summary || w.document_id)}</div></button>`;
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
        <div class="claire-tags"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span><strong>${esc(c.kb_label || c.kb_number)}</strong></span>${wvTag(c.kb_knowledge_type)}</div>
        <h2>${esc(c.title || c.document_id)}</h2>
        <div class="synd-note">${esc(tr("synd.mediate.contributor"))}: <strong>${esc(who)}</strong> · <code>${esc(c.document_id)}</code></div>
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
            <div class="claire-tags"><strong>${esc(b.source_kb_label || b.source_kb_number)}</strong>${wvTag(b.source_kb_worldview)}</div>
            <div><strong>[[${esc(b.source_entity_name)}]]</strong> <span class="synd-note">${esc(b.source_entity_type || "")}</span></div>
            ${b.source_document_title ? `<div class="synd-note">${esc(b.source_document_title)}</div>` : ""}
            ${b.source_excerpt ? `<p class="synd-note">${esc(b.source_excerpt)}</p>` : ""}
          </section>
          <section class="synd-mediate-side">
            <h3>${esc(tr("synd.mediate.target_side"))}</h3>
            <div class="claire-tags"><span class="claire-tag acc">${esc(targetKindLbl)}</span><strong>${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</strong>${wvTag(b.target_worldview)}</div>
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
    const w = item.data;
    const entChips = (w.entities || []).slice(0, 12).map((name) => `<span class="tt-entity-chip resolved">[[${esc(typeof name === "string" ? name : (name.name || name.label || ""))}]]</span>`).join("");
    const realKbs = (M.data.routable_kbs || []).filter((k) => k.knowledge_type === "real");
    const kbOpts = `<option value="">${esc(tr("synd.mediate.no_contrib_after"))}</option>` + realKbs.map((k) => `<option value="${esc(k.number)}">${esc(k.label)}</option>`).join("");
    el.innerHTML = banner + `<article class="synd-mediate-card" data-mediate-detail="worldview">
      <div class="claire-tags"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_worldview"))}</span><span class="claire-tag warn">${esc(tr("kb.dlg.worldview_unverified"))}</span></div>
      <h2>${esc(w.title || w.document_id)}</h2>
      <div class="synd-note"><code>${esc(w.document_id)}</code></div>
      ${w.summary ? `<div class="tt-card-claire-summary">${esc(w.summary)}</div>` : ""}
      ${entChips ? `<div class="claire-tags">${entChips}</div>` : ""}
      ${realKbs.length ? `<div><label for="mediate-wv-target-kb" class="synd-note">${esc(tr("synd.mediate.target_kb_optional"))}</label><select id="mediate-wv-target-kb" class="tt-search">${kbOpts}</select></div>` : ""}
      <div class="synd-mediate-actions">
        <button type="button" class="tt-btn tt-btn-pri" data-mediate-verify-real="${esc(w.document_id)}">${esc(tr(realKbs.length ? "synd.mediate.verify_and_contrib" : "synd.mediate.verify_real"))}</button>
        <button type="button" class="tt-btn" data-mediate-mark-fictional="${esc(w.document_id)}">${esc(tr("synd.mediate.mark_fictional"))}</button>
      </div>
    </article>`;
  }

  const MANUAL_BRIDGE_KINDS = ["based_on_real", "about_work", "discusses_fictional", "same_subject_cross_layer", "canon_variant_of"];

  async function loadEntitiesForKb(kbRef) {
    if (!kbRef) return [];
    const res = await api("GET", `/api/v1/kbs/${encodeURIComponent(kbRef)}/graph?include_inferred=false`);
    if (!res.ok || !res.data || !Array.isArray(res.data.entities)) return [];
    return res.data.entities.slice().sort((a, b) => (b.degree || 0) - (a.degree || 0) || String(a.name || "").localeCompare(String(b.name || ""))).slice(0, 100);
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
    renderFilters();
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
      M.data = Object.assign({ contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] }, res.data || {});
    }
    render();
    if (M.host && typeof M.host.onLoaded === "function") M.host.onLoaded(M.data);
  }

  async function handleAction(e) {
    const filterBtn = e.target.closest("[data-mediate-filter]");
    if (filterBtn) {
      M.filter = filterBtn.getAttribute("data-mediate-filter") || "all";
      render();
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
    const verifyBtn = e.target.closest("[data-mediate-verify-real]");
    if (verifyBtn) {
      verifyBtn.disabled = true;
      const docId = verifyBtn.getAttribute("data-mediate-verify-real");
      const targetSel = $("mediate-wv-target-kb");
      const targetKb = targetSel ? targetSel.value : "";
      const pRes = await api("PATCH", `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}`, { worldview_hint: "real" });
      if (!pRes.ok) { verifyBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(pRes) }), "danger"); return; }
      if (targetKb) {
        const cRes = await api("POST", `/kb/${encodeURIComponent(targetKb)}/contributions`, { document: docId });
        if (!cRes.ok) {
          notify(tr("synd.mediate.failed", { error: errText(cRes) }), "danger");
          await load();
          return;
        }
        notify(tr("synd.mediate.verified_and_sent"), "ok");
      } else {
        notify(tr("synd.mediate.verified_done"), "ok");
      }
      if (window.ClaireSyndication && typeof window.ClaireSyndication.reload === "function") window.ClaireSyndication.reload();
      await load();
      return;
    }
    const ficBtn = e.target.closest("[data-mediate-mark-fictional]");
    if (ficBtn) {
      ficBtn.disabled = true;
      const docId = ficBtn.getAttribute("data-mediate-mark-fictional");
      const pRes = await api("PATCH", `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}`, { worldview_hint: "fictional" });
      if (!pRes.ok) { ficBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(pRes) }), "danger"); return; }
      notify(tr("synd.mediate.marked_fictional"), "ok");
      if (window.ClaireSyndication && typeof window.ClaireSyndication.reload === "function") window.ClaireSyndication.reload();
      await load();
    }
  }

  const panel = $("panel-mediate");
  if (panel) {
    panel.addEventListener("click", handleAction);
    panel.addEventListener("change", (ev) => {
      const t = ev.target;
      if (!t) return;
      if (t.id === "mediate-manual-src-kb") { M.manual.sourceKb = t.value || "personal"; M.manual.sourceEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-src-ent") { M.manual.sourceEntityId = t.value; renderManualBridgePanel(); }
      else if (t.id === "mediate-manual-tgt-kind") { M.manual.targetKind = t.value === "theme" ? "theme" : "kb"; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-kb") { M.manual.targetKb = t.value; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-theme") { M.manual.targetTheme = t.value; M.manual.targetEntityId = ""; refreshManualBridgeData(); }
      else if (t.id === "mediate-manual-tgt-ent") { M.manual.targetEntityId = t.value; renderManualBridgePanel(); }
      else if (t.id === "mediate-manual-kind") { M.manual.bridgeKind = t.value; }
      else if (t.id === "mediate-manual-share-theme") { M.manual.shareTheme = Boolean(t.checked); }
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
  if (refreshBtn) refreshBtn.addEventListener("click", () => load());

  window.ClaireSyndicationMediation = {
    init(host) {
      M.host = host || null;
      if (IS_OWNER) load();
    },
    open() {
      load();
    },
    load,
    getCounts() {
      return M.data.counts || { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 };
    },
    getRoutableKbs() {
      return M.data.routable_kbs || [];
    }
  };
})();
